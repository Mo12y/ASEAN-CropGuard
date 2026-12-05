# -*- coding: utf-8 -*-
"""V9 early2 API：上传→识别→严重度→3/5/7→预警，六页数据源。

设计取舍（记录）：
  - 权限按 V9 §8.6 后置，本期不做登录；接口只读/写本机 data_v9/app.db；
  - 预测走独立服务（8032，Spark PipelineModel），失败返回 503，不返回随机值；
  - 识别结果只走识别 + 严重度 + 条件推演，前端不算等级；
  - 幂等：forecast UNIQUE(diagnosis_id, forecast_days, model_version)；
          warning UNIQUE(diagnosis_id, warning_type, threshold_version, model_version)。
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
import secrets
import shutil
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import (APIRouter, Cookie, Depends, File, Form, HTTPException, Query,
                     Response, UploadFile)
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import schema
from .inference import Predictor, lad_features
from . import analysis, auth, playbook, progression, warning_brief, weather_now
from . import risk_model, thresholds, forecast_warning
from . import forecast_flow
from . import crops
from . import warnings as warn_lifecycle
from . import knowledge as knowledge_v2
from . import cases, case_brief, warning_view, rules
from .. import taxonomy
from ..config import REGIONS

log = logging.getLogger("cropguard.case")

# 13.2：等级阈值缺失/非法时启动即报错（不写死在代码里）
progression.validate()

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "cropguard" / "static" / "ew2"
UPLOAD = Path(os.environ.get("CG_UPLOAD_DIR") or (ROOT / "data_v9" / "uploads"))
FORECAST_URL = os.environ.get("CG_E2_FORECAST", "http://127.0.0.1:8032")


def _case_on() -> bool:
    """case 流水线开关：签收口径默认**开**（CG_CASE_PIPELINE=0 才回旧路径）。"""
    return os.environ.get("CG_CASE_PIPELINE", "1").strip().lower() in ("1", "true", "yes")

router = APIRouter()
_predictor: Predictor | None = None
_STARTED_TS = time.time()


def predictor() -> Predictor:
    global _predictor
    if _predictor is None:
        _predictor = Predictor()
    return _predictor


# 系统默认时区：用户未指定时间时按 Asia/Ho_Chi_Minh 解释当前时间。
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _now_dt() -> datetime:
    return datetime.now(VN_TZ)


def _now() -> str:
    return _now_dt().strftime("%Y-%m-%dT%H:%M:%S")


# 开题报告统一预测事件：未来 30 天内严重度是否越过干预阈值。
# 这里把 30 天完整气象序列交给原 progression 逐日推进，不裁剪曲线、不改模型参数。
PROJECTION_HORIZON = 30


def _parse_date_text(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt, width in (("%Y-%m-%d", 10), ("%Y:%m:%d %H:%M:%S", 19),
                       ("%Y-%m-%d %H:%M:%S", 19), ("%Y/%m/%d", 10)):
        try:
            return datetime.strptime(text[:width], fmt)
        except ValueError:
            continue
    return None


def _capture_meta(im, given: str | None, upload_dt: datetime) -> tuple[str, str, datetime]:
    """区分拍摄时间 / 上传时间 / 系统当前时间。

    口径：全部强制用默认日期（今天），除非用户在表单手动选择。
    不再读取 EXIF：很多网图/截图的 EXIF 是很早或无关的日期，会把正常识别误判成历史拍摄，
    导致天气抓取被跳过、只剩当前状态。EXIF 只作为文件元数据保留，不参与预警时间口径。
    """
    today = upload_dt.date()
    dt = _parse_date_text(given)
    source = "user"
    if dt is None:
        return today.isoformat(), "assumed", upload_dt
    if dt.date() > today + timedelta(days=1):
        return today.isoformat(), "assumed", upload_dt
    dt = dt.replace(tzinfo=VN_TZ)
    if dt.date() > today:
        dt = upload_dt
        source = "assumed"
    return dt.date().isoformat(), source, dt


def _active_model(c) -> dict:
    r = c.execute("SELECT * FROM model_bundle WHERE status='active' LIMIT 1").fetchone()
    return dict(r) if r else {}


def _active_rule(c) -> dict:
    r = c.execute("SELECT * FROM rule_bundle WHERE status='active' LIMIT 1").fetchone()
    return dict(r) if r else {}


PARAM_META = ROOT / "data_v9" / "labels" / "param_meta.json"
LEVEL_CN = {"high": "高", "medium": "中", "low": "低"}
REASON_CN = {"low_confidence": "识别置信度不足", "unknown_class": "病种未能判定",
             "no_params": "缺少该病种的环境参数", "weather_unavailable": "天气数据不可用",
             "stale_weather": "天气数据过期", "historical_capture": "历史拍摄日期无法对应当前预报",
             "no_threshold": "该病种缺少有效干预阈值",
             "image_quality": "图片分辨率不足（短边小于 224 像素）"}
# 复查间隔：档位 → warning_thresholds 配置键（值来自配置，不写在代码里）
REVIEW_KEYS = {"high": "review_days_high", "medium": "review_days_medium",
               "low": "review_days_low"}


def _theta_for(class_name: str | None) -> float | None:
    """从 theta_by_class 读该类的干预阈值；读不到返回 None（由调用方给 no_threshold）。"""
    try:
        _, theta = progression._load()
        if class_name and class_name in theta.index:
            return float(theta.loc[class_name, "theta"])
    except Exception:  # noqa: BLE001
        pass
    return None


def _sat_lags(site_key: str, disease: str, today) -> tuple:
    """同地块·同病害 1/3/7 天前的 s0；查不到的位置给 None（由模型按中位数填补）。"""
    if not site_key or not disease or today is None:
        return (None, None, None)
    try:
        with schema.connect() as c:
            rows = c.execute(
                "SELECT created_at, s0 FROM diagnosis_record WHERE "
                "COALESCE(site_key,'')=? AND disease_class=? AND s0 IS NOT NULL "
                "ORDER BY created_at DESC LIMIT 60", (site_key, disease)).fetchall()
    except Exception:      # noqa: BLE001  历史查不到就按无滞后处理
        return (None, None, None)
    by_date: dict = {}
    for r in rows:
        d = str(r["created_at"] or "")[:10]
        if d and d not in by_date:
            by_date[d] = float(r["s0"])
    out = []
    for lag in (1, 3, 7):
        key = (today - timedelta(days=lag)).isoformat()
        out.append(by_date.get(key))
    return tuple(out)


def _energy_threshold(crop: str | None) -> float | None:
    """该作物的 OOD 能量阈值：读当前模型组 <crop> 模型目录下 triage.json 的 energy_threshold。"""
    if not crop or crop == "unknown":
        return None
    from .inference import model_dir
    p = model_dir(crop) / "triage.json"
    try:
        j = json.loads(p.read_text(encoding="utf-8"))
    except Exception:      # noqa: BLE001
        return None
    v = j.get("energy_threshold")
    if v is None:
        print(f"[warn] {p} 缺少 energy_threshold，OOD 分诊不生效（先跑 scripts/v9/eval_ood_calibration.py）")
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _risk_of(row: dict) -> dict | None:
    try:
        return json.loads(row.get("risk_json") or "null")
    except Exception:  # noqa: BLE001
        return None


def _review_config(c) -> dict:
    rb = _active_rule(c)
    if not rb:
        return {}
    return {r["key"]: r["value"] for r in c.execute(
        "SELECT key,value FROM warning_thresholds WHERE version=?", (rb.get("version"),))}


def _bands(row: dict) -> dict:
    """由真实字段派生两维档位与展示辅助字段（不落库，不产生新证据）。"""
    risk = _risk_of(row)
    th = (risk or {}).get("theta")
    if th is None:
        th = _theta_for(row.get("disease_class"))
    sb = progression.state_band(row.get("disease_class"), row.get("s0"), th,
                                row.get("triage") or "auto")
    rb = progression.risk_band(risk)
    out = {
        "state_band": sb["band"], "state_reason": sb["reason"], "r_state": sb["r"],
        "risk_band": rb["band"], "risk_reason": rb["reason"],
        "risk_state_only": rb["state_only"],
        "confidence_band": progression.confidence_band(row.get("triage")),
        "place_name": ((risk or {}).get("site") or {}).get("name"),
        "assessment_days": ((risk or {}).get("weather") or {}).get("window_days"),
        "risk_prob": (risk or {}).get("risk_prob"),
        "risk_band_model": (risk or {}).get("risk_band_model"),
        "risk_model_version": (risk or {}).get("risk_model_version"),
    }
    # 缺地点/缺 s0/缺 θ/拒识：当前状态不能说"轻度/中度"，那是没有依据的档位
    err = str(row.get("case_error") or row.get("error_code") or "")
    if err and err not in ("OK", "LOW_CONF"):
        out.update({"state_band": "unknown", "state_reason": err, "r_state": None})
    return out


def _review_due(created_at: str | None, days) -> str | None:
    if not created_at or not days:
        return None
    try:
        base = datetime.strptime(str(created_at)[:19], "%Y-%m-%dT%H:%M:%S")
        return (base + timedelta(days=int(days))).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return None


def _param_meta() -> dict:
    """WP5 产出版本文件；未生成时按设计写 unknown。"""
    try:
        return json.loads(PARAM_META.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _severity_version(crop: str) -> str:
    p = ROOT / "models_v9" / f"{crop}_clf" / "severity.json"
    try:
        fp = str(json.loads(p.read_text(encoding="utf-8")).get("fingerprint") or "")
        return f"{crop}_sev@{fp[:12]}" if fp else "unknown"
    except Exception:
        return "unknown"


def _kb_version(c) -> str:
    r = c.execute("SELECT version FROM kb_entry ORDER BY id DESC LIMIT 1").fetchone()
    return (r["version"] or "unknown") if r else "unknown"


def _trace(c, user_id: int | None, entity_type: str, entity_id, action: str,
           payload: dict | None = None) -> None:
    """管理员操作审计（WP1）：必须记录操作人，否则审计无法追责。"""
    c.execute("INSERT INTO trace_event(run_id,entity_type,entity_id,action,payload_json,"
              "created_at,user_id) VALUES(?,?,?,?,?,?,?)",
              (None, entity_type, str(entity_id), action,
               json.dumps(payload or {}, ensure_ascii=False), _now(), user_id))


def _track_owned(c, tid: int, user: dict | None) -> dict | None:
    r = c.execute("SELECT * FROM track_series WHERE id=?", (tid,)).fetchone()
    if not r:
        return None
    # 匿名序列与匿名记录同规则：不属于任何账号，任何人（含管理员）都不可见
    if r["user_id"] is None:
        return None
    if (user or {}).get("role") != "admin" and r["user_id"] != (user or {}).get("id"):
        return None
    return dict(r)


def _level_from_risk_json(risk_json: str | None) -> str | None:
    try:
        return (json.loads(risk_json or "null") or {}).get("level")
    except Exception:
        return None


# ---------------------------------------------------------------- 页面
@router.get("/ew2")
def page():
    p = STATIC / "index.html"
    if not p.exists():
        raise HTTPException(404, "ew2 未构建")
    return FileResponse(str(p))


@router.get("/ew3")
def page3():
    """六模块工作台（2026-11-26 起的主页面）。"""
    p = ROOT / "cropguard" / "static" / "ew3" / "index.html"
    if not p.exists():
        raise HTTPException(404, "ew3 未构建")
    return FileResponse(str(p))


@router.get("/ew4")
def page4():
    """七模块工作台（WP7，管理员 01–07 / 普通用户 01–02）。"""
    p = ROOT / "cropguard" / "static" / "ew4" / "index.html"
    if not p.exists():
        raise HTTPException(404, "ew4 未构建")
    return FileResponse(str(p))


# ---------------------------------------------------------------- 地点
@router.get("/api/e2/geo/catalog")
def geo_catalog():
    """东盟 10 国一级行政区目录（官方中文名 + 行政中心近似坐标）。

    地点只用于取当地气候；目录覆盖全部东盟一级行政区，不限于数据集采集点。
    前端还支持直接输入经纬度，因此任何地点都能用。
    """
    import csv
    p = ROOT / "data_v9" / "weather" / "asean_admin_divisions.csv"
    rows = []
    if p.exists():
        with p.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    countries = {}
    for r in rows:
        countries.setdefault(r["iso2"], {"iso2": r["iso2"], "zh": r["country_zh"],
                                         "en": r["country_en"], "n": 0})
        countries[r["iso2"]]["n"] += 1
    return {"ok": True, "countries": list(countries.values()),
            "divisions": [{"iso2": r["iso2"], "country_zh": r["country_zh"],
                           "admin1_zh": r["admin1_zh"], "admin1_en": r["admin1_en"],
                           "lat": float(r["lat"]), "lon": float(r["lon"]),
                           "coord_note": r["coord_note"]} for r in rows]}


@router.get("/api/e2/sites")
def sites():
    """东盟国家 → 省市目录（只用于确定气候输入，不做地块管理）。"""
    out = []
    for key, v in REGIONS.items():
        out.append({"key": key, "country": v["country"], "name": v["name"],
                    "name_en": v["name_en"], "lat": v["lat"], "lng": v["lng"],
                    "crops": v.get("crops", [])})
    return {"ok": True, "n": len(out), "sites": out}


# ---------------------------------------------------------------- 上传识别
@router.post("/api/e2/diagnose")
async def diagnose(file: UploadFile = File(...),
                    site_key: str = Form(""),
                    lat: float | None = Form(None),
                    lon: float | None = Form(None),
                    place_name: str = Form(""),
                    use_default_site: bool = Form(False),
                    track_id: int | None = Form(None),
                    capture_date: str = Form(""),
                    user: dict = Depends(auth.require_user)):
    raw = await file.read()
    sha, im = _prepare_upload(raw)
    return _run_diagnosis(im, sha, site_key=site_key, lat=lat, lon=lon,
                          place_name=place_name, track_id=track_id,
                          capture_date=capture_date, user=user,
                          use_default_site=use_default_site)


def _prepare_upload(raw: bytes):
    """校验并解码上传字节；空文件/超限/解码失败按原错误码拒绝。"""
    if not raw:
        raise HTTPException(400, "空文件")
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(400, "文件超过 20MB")
    sha = hashlib.sha256(raw).hexdigest()
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        raise HTTPException(422, "无法解码为图像")
    return sha, im


def _run_diagnosis(im, raw_sha: str, *, site_key: str, lat, lon, place_name: str,
                    track_id, capture_date: str, user: dict,
                    batch_id: str | None = None,
                    use_default_site: bool = False) -> dict:
    """读图→识别→s0→风险→入库 的唯一主体；单次上传与批次共用（T7.2）。"""
    sha = raw_sha
    # 地点规则（2026-12-04 UI 整改）：未选地点时直接按河内（默认首都）气候估算，
    # 不再返回 NO_GEO，也不要求用户勾选默认地点。显式坐标/行政区仍然优先。
    has_geo = lat is not None and lon is not None
    if not has_geo and not place_name and site_key not in REGIONS:
        site_key = "ha_noi_vn"
        reg_default = REGIONS.get("ha_noi_vn") or {}
        lat, lon = reg_default.get("lat"), reg_default.get("lng")
        site_default = True
    else:
        site_default = False
    reg = REGIONS.get(site_key) or {}
    if lat is None and lon is None and reg:
        lat, lon = reg.get("lat"), reg.get("lng")
    # 短边 <224 与训练输入尺寸差距过大：预测照常执行，只在 risk 上加质量标注
    image_ok = min(im.size) >= 224

    schema.init()
    with schema.connect() as c:
        model = _active_model(c)
        if not model:
            raise HTTPException(503, "没有 active 模型")
        rule = _active_rule(c)
        try:
            pr = predictor().predict(im)
        except FileNotFoundError as e:
            raise HTTPException(503, f"模型未导出：{e}")
        # T5.2 OOD 联动分诊：能量分数超过该作物域内 95% 分位即拒识。
        # 统一模型走的是 Mahalanobis 分诊（inference 已算好），不能再用 per-crop 的
        # 能量阈值二次覆盖，否则咖啡/香蕉会被别的模型包的阈值误杀。
        if pr.get("od_score") is not None and pr.get("triage_source") != "unified_mahalanobis":
            thr_e = _energy_threshold(pr.get("crop"))
            if thr_e is not None and float(pr["od_score"]) > float(thr_e):
                pr["triage"] = "reject"
        f = lad_features(im)
        # taxonomy v2：复合症在风险/严重度侧映射到具体子类（risk_subclass），
        # 24 类 θ/K/参数表与风险模型类别数一概不动。
        risk_cls = pr.get("risk_subclass") or pr["class"]
        sev, sev_src, sev_conf = predictor().severity_for(im, risk_cls, f["lad"])
        # 13.2 / WP4：连续严重度 s0 与未来窗口风险；无法评估必须给出明确 reason
        s0 = predictor().severity_s0(im, pr["crop"], f)
        upload_dt = _now_dt()
        cap_date, cap_source, cap_dt = _capture_meta(im, capture_date, upload_dt)
        cap_lag = max(0, (upload_dt.date() - cap_dt.date()).days)
        time_meta = {
            "projection_horizon_days": PROJECTION_HORIZON,
            "projection_start": upload_dt.date().isoformat(),
            "upload_time": upload_dt.isoformat(timespec="seconds"),
            "system_time": upload_dt.isoformat(timespec="seconds"),
            "capture_time": cap_dt.isoformat(timespec="seconds"),
            "capture_date": cap_date,
            "capture_date_source": cap_source,
            "capture_lag_days": cap_lag,
            # 历史拍摄图不能用当前天气预报冒充拍摄时气象；本次只做当前状态评估。
            "time_alignment": ("capture_before_projection" if cap_lag > 0 else "aligned"),
        }
        # T2：case 流水线（CG_CASE_PIPELINE=1 才启用；关闭时与旧路径完全一致）
        cid = None
        case_err = "OK"
        if _case_on():
            try:
                cid = cases.create("single", image_sha=sha, t0=cap_date,
                                   site_key=site_key or None, lat=lat, lon=lon)
                # 错误码优先级：健康 → 拒识 → 无地点 → 无 s0 → 低置信。
                # 健康类即使只到 review 也不能判 REJECT（G15：健康叶显示"识别未通过"）。
                is_healthy = str(pr["class"]).endswith(
                    ("_healthy", "_healthy_leaf", "_healthy_fruit"))
                geo_ok = ((lat is not None and lon is not None)
                          or bool(site_key and site_key in REGIONS))
                if is_healthy:
                    case_err = "OK" if pr["triage"] == "auto" else "LOW_CONF"
                elif pr["triage"] == "reject":
                    case_err = "REJECT"
                elif not geo_ok:
                    # §8：缺地点不猜坐标，显式记 NO_GEO（不允许默认坐标）
                    case_err = "NO_GEO"
                elif s0 is None:
                    case_err = "NO_S0"
                elif pr["triage"] != "auto":
                    case_err = "LOW_CONF"
                cases.update_fields(
                    cid, crop=pr["crop"],
                    disease=pr.get("risk_subclass") or pr["class"],
                    s0=(None if s0 is None else round(float(s0), 6)),
                    uncertain=(1 if pr["triage"] != "auto" else 0),
                    error_code=case_err)
                cases.advance(cid, "recognized",
                              detail={"crop": pr["crop"], "disease": pr["class"],
                                      "s0": None if s0 is None else float(s0),
                                      "error_code": case_err})
            except Exception:      # noqa: BLE001  case 出问题不阻断诊断主链
                cid = None
        risk: dict | None = None
        fut_rows: list[dict] = []
        wx = None
        weather_basis = None
        climate_meta: dict = {}
        # 历史拍摄图：天气抓取被显式跳过，而不是把当前天气伪装成历史天气。
        weather_reason = "historical_capture" if cap_lag > 0 else None
        weather_err = None
        # 地点优先级：显式经纬度（任意地点）> 目录 key
        place_lat = lat if (lat is not None and lon is not None) else None
        place_lon = lon if place_lat is not None else None
        place_label = place_name or ""
        if site_default:
            place_label = "河内"
        elif place_lat is None and site_key and site_key in REGIONS:
            place_lat, place_lon = REGIONS[site_key]["lat"], REGIONS[site_key]["lng"]
            place_label = REGIONS[site_key]["name"]
        if place_lat is None:
            # §8：没有地点就不取气象、不拿默认坐标冒充；显式标 no_geo
            weather_reason = weather_reason or "no_geo"
        site_meta = ({"key": site_key,
                      "name": place_label or f"{place_lat:.3f},{place_lon:.3f}",
                      "label": ("河内" if site_default else
                                (place_label or f"{place_lat:.3f},{place_lon:.3f}")),
                      "default": site_default,
                      "country": (REGIONS.get(site_key, {}) or {}).get("country", "")
                      if site_key in REGIONS else "",
                      "lat": place_lat, "lon": place_lon}
                     if place_lat is not None else None)
        # W2：先按 国家·作物·病害 解析阈值；只有国家级/区域级正式规则才替换 θ，
        # bootstrap（P75）只作为展示兜底，不参与判定。
        # 物候必须真算：空 stage 会让 thresholds.resolve 永远走 off_season（G20）
        _country = (site_meta or {}).get("country") or ""
        _stage, _stage_basis = thresholds.stage_of(pr["crop"], _country, cap_date or None)
        threshold_rule = None
        try:
            threshold_rule = thresholds.resolve(
                _country, pr["crop"], risk_cls, _stage or None)
        except Exception:       # noqa: BLE001 阈值表缺失不阻断识别主链
            threshold_rule = None
        _rule_for_judge = threshold_rule if thresholds.is_formal(threshold_rule) else None
        if s0 is None:
            risk = {"ok": False, "level": None, "reason": "no_params",
                    "note": "该作物没有严重度头，暂无法评估", "site": site_meta,
                    "s0": None, **time_meta}
        else:
            # §14.4：拒识也要出预测（等级降一级 + uncertain），所以低置信同样要取气象；
            # 没有地点时仍跳过，退回规则并标注
            if place_lat is not None and not weather_reason:
                try:
                    wx = weather_now.fetch(place_lat, place_lon)
                    # 预报段 + 17–30 天用气候态补齐：先同国最近站点，再跨国最近
                    # 补齐日标 extended，不冒充预报
                    fut_rows, weather_basis, climate_meta = weather_now.pad_to_30(
                        wx["days"], site_key=site_key, lat=place_lat, lon=place_lon,
                        horizon=PROJECTION_HORIZON, country=_country or None)
                    if not fut_rows:
                        weather_reason = "weather_unavailable"
                except Exception as e:      # noqa: BLE001
                    weather_reason = "weather_unavailable"
                    weather_err = type(e).__name__
            proj = progression.project(risk_cls, s0, fut_rows or None,
                                       triage=pr["triage"], weather_reason=weather_reason,
                                       theta_rule=_rule_for_judge)
            risk = {"site": site_meta, "s0": round(float(s0), 6),
                    "weather": (weather_now.summarize(
                        wx["days"], horizon=PROJECTION_HORIZON) if wx else None),
                    "weather_basis": weather_basis,
                    "climate_site": climate_meta,
                    "fetched_at": wx.get("fetched_at") if wx else None,
                    **time_meta, **proj}
            if weather_err:
                risk["reason_detail"] = f"open_meteo:{weather_err}"
        # 判定线：正式规则 → v10 的 63 类 θ → v9 旧类回退；都没有就是 NO_THETA，
        # 不拿 theta_class_p75 或 0.5 冒充专家阈值。来源要写进响应（§5.1）。
        theta_source = {"theta": None, "source": None, "rule_id": None, "formal": False}
        if _rule_for_judge:
            _theta_dec = float(_rule_for_judge["theta"])
            theta_source.update({"theta": _theta_dec, "source": "threshold_rule",
                                 "rule_id": _rule_for_judge.get("rule_id"), "formal": True})
        else:
            _theta_dec = forecast_flow.theta_of_v2(risk_cls)
            _src = "disease_params_v2"
            if _theta_dec is None:
                _theta_dec = forecast_flow.theta_of_v9(risk_cls) or (risk or {}).get("theta")
                _src = "theta_by_class_v9"
            if _theta_dec is not None:
                theta_source.update({"theta": float(_theta_dec), "source": _src,
                                     "formal": False})
        if _theta_dec is None and case_err in ("OK", "LOW_CONF"):
            case_err = "NO_THETA"
        # 预测链路（§3 第 3–5 步）：v10 特征 → 本地/集群概率 → forecast_warning 五项
        # 硬拒识（REJECT）不跑预测：病都没认出来，再算"未来 30 天越线概率"就是无源之水；
        # 缺地点/缺 θ/缺 s0 同样不出 p30（insufficient），低置信才降一级并标 uncertain。
        if s0 is not None and case_err in ("OK", "LOW_CONF"):
            _today = None
            try:
                _today = datetime.fromisoformat(cap_date).date() if cap_date else None
            except Exception:      # noqa: BLE001
                _today = None
            # sat_lags：同地块·同病害最近 7 天的 s0（1/3/7 天前），查不到就是 None，
            # 由模型用训练中位数填补——不再用"历史诊断次数 <2"把新图一律推给机理冷启动
            sat_lags = _sat_lags(site_key or "", risk_cls, _today)
            _common = dict(
                s0=float(s0), theta=_theta_dec, disease=risk_cls,
                crop=pr["crop"], country=(site_meta or {}).get("country") or "",
                stage=_stage or "", weather_days=fut_rows,
                today=_today, lad=f.get("lad"))
            fc = forecast_flow.forecast_for(
                **{**_common, "uncertain": pr["triage"] != "auto", "sat_lags": sat_lags})
            # 学习模型不可用（本地与集群都失败）才走机理冷启动，并如实标 model_basis
            if fc.get("fallback_rules") and forecast_flow.is_model_failure(fc.get("reason")):
                if risk_model.MODE in ("local", "auto") and not risk_model.local_available():
                    # §5.8 / WP4 验收：模型文件本身缺失时明说 NO_MODEL，
                    # 不用机理推演把"没有模型"盖过去（机理只接运行时失败）
                    fc["error_code"] = fc.get("error_code") or "NO_MODEL"
                else:
                    fc = forecast_flow.cold_forecast_for(**_common)
                    fc["model_basis"] = "mechanistic"
                    fc["fallback_reason"] = "learned_unavailable"
            risk["forecast"] = fc
            risk.update({
                # 单轴：对外只认 p_star（没有 p_star 就是 None，不拿 p14 顶替）
                "risk_prob": fc.get("p_star"),
                "risk_band_model": fc.get("level"),
                "risk_model_version": fc.get("model_version"),
                # §5.1：θ 的来源必须随响应一起给（规则 / v10 / v9 回退）
                "theta_source": theta_source,
            })
            # T2：把 featured / decided 两段写回 case（失败不影响响应）
            if cid:
                try:
                    # 冷启动路径只回 theta_used（没走推导阈值），也要落库：
                    # 否则 theta_decision/ratio 为空，事后无法按 p_star 复算等级（T9 一致性闸门）
                    fc_theta = (fc.get("theta_decision") or fc.get("theta_used")
                                or risk.get("theta"))
                    ratio = ((float(s0) / float(fc_theta))
                             if (s0 is not None and fc_theta) else None)
                    tunit = (str(fc.get("theta_country_metric")) if fc.get("theta_applied")
                             else "class_p75_ratio")
                    win = fc.get("spray_window") or [None, None]
                    # 累计概率必须落单调化后的值；没有概率就写 None，
                    # 绝不把"模型没给概率"写成 p30=0（那等于用 0 冒充低风险）
                    raw_probs = fc.get("probabilities") or {}
                    probs = forecast_warning.monotone(raw_probs) if raw_probs else {}
                    cases.update_fields(
                        cid, theta_class_p75=risk.get("theta"), theta_decision=fc_theta,
                        theta_unit=tunit, theta_rule_ref=fc.get("theta_rule_ref"),
                        ratio=ratio,
                        features_json=json.dumps(
                            {**(fc.get("features") or {}),
                             "_stage": _stage, "_stage_basis": _stage_basis,
                             "_location_default": bool(site_default),
                             "_weather_basis": weather_basis,
                             "_climate_site": climate_meta},
                            ensure_ascii=False),
                        feature_version="features_v10_no_fc",
                        p3=probs.get("p3"), p7=probs.get("p7"),
                        p14=probs.get("p14"), p30=probs.get("p30"),
                        p_star=fc.get("p_star"), p_star_horizon=fc.get("p_star_horizon"),
                        path=fc.get("path"), risk_index=fc.get("risk_index"),
                        level=fc.get("level"), lead_days=fc.get("lead_days"),
                        # §3 规则 3：校准器版本必须落库；当前 v10 产物未带 isotonic，如实写 none
                        calibrator_version=(fc.get("calibrator_version") or "none(raw_proba)"),
                        spray_window_start=win[0], spray_window_end=win[1],
                        curve_json=json.dumps(fc.get("curve") or [], ensure_ascii=False),
                        drivers_json=json.dumps(fc.get("drivers") or [], ensure_ascii=False),
                        severity_json=(json.dumps({
                            "s_curve": risk.get("s_curve"),
                            "theta": risk.get("theta"),
                            "s0": risk.get("s0"),
                            "s_end": risk.get("s_end"),
                            "crossed": risk.get("crossed"),
                            "day": risk.get("day"),
                            "projection_start": risk.get("projection_start"),
                        }, ensure_ascii=False) if (risk.get("s_curve") or []) else None),
                        uncertain=(1 if fc.get("uncertain") else 0))
                    if case_err == "NO_GEO":
                        cases.update_fields(cid, error_code="NO_GEO")
                    elif weather_reason == "weather_unavailable":
                        cases.update_fields(cid, error_code="NO_WEATHER")
                    cases.advance(cid, "featured",
                                  detail={"theta": fc_theta, "ratio": ratio})
                    if fc.get("p_star") is None:
                        # 单轴：没有 p_star 就不许进 decided（不拿规则等级冒充模型判定）；
                        # 已有明确错误码（NO_GEO/NO_THETA/REJECT/LOW_CONF）优先保留
                        err = (case_err if case_err != "OK"
                               else (fc.get("error_code") or "NO_P_STAR"))
                        cases.update_fields(cid, error_code=err)
                    else:
                        cases.advance(cid, "forecasted",
                                      detail={"p3": probs.get("p3"), "p7": probs.get("p7"),
                                              "p14": probs.get("p14"), "p30": probs.get("p30"),
                                              "p_star": fc.get("p_star"),
                                              "p_star_horizon": fc.get("p_star_horizon")})
                        cases.advance(cid, "decided",
                                      detail={"level": fc.get("level"),
                                              "lead_days": fc.get("lead_days"),
                                              "risk_index": fc.get("risk_index"),
                                              "advice_source": (
                                                  (fc.get("advice") or [{}])[0]
                                                  .get("advice_source") or "specific")})
                except Exception as exc:      # noqa: BLE001  case 失败必须留痕，不许静默
                    log.exception("case write-back failed: %s", cid)
                    case_err = "CASE_WRITE_FAILED"
                    try:
                        with schema.connect() as _c2:
                            _c2.execute(
                                "INSERT INTO case_event(case_id,from_state,to_state,actor,"
                                "detail_json,created_at) VALUES(?,?,?,?,?,?)",
                                (cid, None, "write_failed", "app",
                                 json.dumps({"error": f"{type(exc).__name__}: "
                                                      f"{str(exc)[:300]}"},
                                            ensure_ascii=False), _now()))
                            _c2.commit()
                    except Exception:      # noqa: BLE001  连事件都写不进时只能记日志
                        log.exception("case_event write failed after case error: %s", cid)
        if risk:
            # DoD §15.1：expected_days = 规则模拟的首次越线日（§4.3 定义的辅助解释，不冒充模型预测天数）
            risk["expected_days"] = risk.get("day")
            # W2：把"用哪条阈值判的"写进结果，前端与记录都能追溯来源
            if threshold_rule:
                risk.update({
                    "threshold_scope": threshold_rule["scope"],
                    "threshold_source": threshold_rule["source_type"],
                    "threshold_source_ref": threshold_rule["source_ref"],
                    "threshold_version": threshold_rule["version"],
                    "threshold_rule_id": threshold_rule["rule_id"],
                    "threshold_metric": threshold_rule["metric"],
                    "threshold_country": threshold_rule["country_code"],
                    "threshold_formal": thresholds.is_formal(threshold_rule),
                })
        # 图像质量只做标注，不改变预测：小图仍按同一前向窗口推演，结论由后端如实给出
        if not image_ok and risk:
            risk["quality_warning"] = "image_quality"

        UPLOAD.mkdir(parents=True, exist_ok=True)
        dst = UPLOAD / f"{sha[:16]}.jpg"
        if not dst.exists():
            im.save(dst, "JPEG", quality=92)
        try:
            img_rel = str(dst.relative_to(ROOT))
        except ValueError:      # 测试隔离目录不在仓库内：存绝对路径，读取逻辑同样支持
            img_rel = str(dst)

        status = ("healthy" if pr["crop"] == "rice" and pr["class"] == "rice_healthy"
                  or pr["class"] == "durian_healthy" else
                  "pest" if pr["class"].endswith(("_hispa", "_stem_borer")) else
                  "low_confidence" if pr["triage"] != "auto" else "supported")
        # WP2：版本快照 + 逐日天气（30 天窗口，逐日标注 extended）
        meta = _param_meta()
        theta_version = str(meta.get("theta_version") or "unknown")
        # W2：有正式阈值规则时，记录里存的是"这次用的规则版本"，不是训练分位数的版本
        if _rule_for_judge:
            theta_version = f"rule:{_rule_for_judge['version']}"
        param_version = str(meta.get("param_version") or "unknown")
        kb_version = _kb_version(c)
        sev_version = _severity_version(pr["crop"])
        try:
            sev_head_src = predictor().severity_source(pr["crop"]) or "none"
        except Exception:      # noqa: BLE001  旧预测器/测试替身没有这个方法时如实写 none
            sev_head_src = "none"
        weather_days_json = None
        if fut_rows:
            weather_days_json = json.dumps(
                [{"date": d.get("date"), "t_max": d.get("t2m_max"),
                  "t_min": d.get("t2m_min"), "rain": d.get("rain"),
                  "rh": d.get("rh2m"), "extended": bool(d.get("extended"))}
                 for d in fut_rows], ensure_ascii=False)
        given_track = None
        if track_id is not None:
            tr = _track_owned(c, int(track_id), user)
            if not tr:
                raise HTTPException(404, "跟踪序列不存在")
            given_track = int(track_id)
        _fc = (risk or {}).get("forecast") or {}
        cur = c.execute(
            """INSERT INTO diagnosis_record(pack_id,model_bundle_id,rule_bundle_id,image_path,
               sha256,crop,disease_class,confidence,raw_conf,calibrated_conf,ood_score,triage,
               severity,severity_source,severity_conf,lad,lesion_count,mean_lesion_area,color_contrast,
               progression_score,diagnosis_status,model_version,data_version,created_by,created_at,
               s0,site_key,risk_json,user_id,severity_model_version,theta_version,param_version,
               kb_version,weather_days_json,track_id,capture_date,risk_prob,risk_model_version,
               batch_id,risk_subclass,
               risk_index,level,lead_days,spray_window,curve,drivers,uncertain,forecast_source)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("pack-A-v9", model["model_bundle_id"], rule.get("rule_bundle_id"),
             img_rel, sha, pr["crop"], pr["class"], pr["confidence"],
             pr["raw_conf"], pr["calibrated_conf"], pr["ood_score"], pr["triage"],
             sev, sev_src, sev_conf, f["lad"], f["lesion_count"], f["mean_lesion_area"],
             f["color_contrast"], f["progression_score"], status,
             model["version"], "v9.0-20261120", "api", _now(),
              (round(float(s0), 6) if s0 is not None else None), site_key or None,
              (json.dumps(risk, ensure_ascii=False) if risk else None),
              (user or {}).get("id"), sev_version, theta_version, param_version,
              kb_version, weather_days_json, given_track, cap_date,
              (risk or {}).get("risk_prob"), (risk or {}).get("risk_model_version"),
              batch_id, pr.get("risk_subclass"),
              _fc.get("risk_index"), _fc.get("level"), _fc.get("lead_days"),
              (json.dumps(_fc.get("spray_window"), ensure_ascii=False)
               if _fc.get("spray_window") else None),
              (json.dumps(_fc.get("curve"), ensure_ascii=False) if _fc.get("curve") else None),
              (json.dumps(_fc.get("drivers"), ensure_ascii=False) if _fc.get("drivers") else None),
              (1 if _fc.get("uncertain") else 0), _fc.get("source")))
        did = cur.lastrowid
        # WP6：首次上传无 track_id 自动建序列（首图即起点，不推断同一植株）
        if given_track is None:
            label = f"{pr['crop']}·{place_label or site_key or '未标注地点'}·{_now()[:10]}"
            tc = c.execute("INSERT INTO track_series(user_id,crop,site_key,label,created_at) "
                           "VALUES(?,?,?,?,?)",
                           ((user or {}).get("id"), pr["crop"], site_key or None,
                            label, _now()))
            given_track = int(tc.lastrowid)
            c.execute("UPDATE diagnosis_record SET track_id=? WHERE id=?", (given_track, did))
        row = dict(c.execute("SELECT * FROM diagnosis_record WHERE id=?", (did,)).fetchone())
        dc = c.execute("SELECT disease_name FROM disease_class WHERE class_code=?",
                       (pr["class"],)).fetchone()
    row["disease_name"] = dc["disease_name"] if dc else pr["class"]
    # T4：识别侧模型版本与复合症子类（加法式字段，不改旧字段语义）
    row["recognition_model_version"] = pr.get("model_version")
    row["recognition_model_set"] = pr.get("model_set")
    if pr.get("risk_subclass"):
        row["risk_subclass"] = pr["risk_subclass"]
        row["risk_subclass_uncertain"] = bool(pr.get("risk_subclass_uncertain"))
    if pr.get("multilabel"):
        row["multilabel"] = pr["multilabel"]
    if pr.get("taxonomy"):
        row["taxonomy"] = pr["taxonomy"]
    row["top3"] = pr["top3"]
    row["severity_conf"] = sev_conf
    row["s0"] = (round(float(s0), 6) if s0 is not None else None)
    row["risk"] = risk
    # T2：响应带 case_id / state / error_code（开关关闭时不出现，旧断言不受影响）
    if cid:
        try:
            _case_row = cases.get(cid)
            row["case_id"] = cid
            row["state"] = _case_row["state"]
            row["error_code"] = _case_row.get("error_code") or "OK"
            row["case_error"] = None if case_err == "OK" else case_err
        except Exception:      # noqa: BLE001
            row["case_id"] = cid
        # §16 版本向量：{data, model_set, forecaster, theta, kb, prompt} 六项，出问题按向量定位
        try:
            cases.update_fields(cid, version_vector_json=json.dumps({
                "data": "v9.0-20261120",
                "model_set": pr.get("model_set"),
                "recognition": (f"{pr.get('recognition_mode') or 'per_crop'}"
                                f"-{pr.get('class')}"),
                # 严重度头来源必须能看见回退：v10 缺头时用 v1 头，标 (fallback)
                "severity": sev_head_src,
                "forecaster": (_fc.get("model_version") or _fc.get("path")
                               or ("rules" if _fc.get("fallback_rules") else None)),
                "risk": (_fc.get("model_version") or _fc.get("source")
                         or ("mechanistic" if _fc.get("model_basis") == "mechanistic" else None)),
                "theta": theta_version,
                "axis": "p30_v2",
                "kb": kb_version,
                "prompt": case_brief.PROMPT_VERSION,
            }, ensure_ascii=False))
        except Exception:      # noqa: BLE001 版本向量写不进去不阻断诊断
            pass
    row.update(_bands(row))
    row["review_days"] = None
    row["review_due"] = None
    # 基础预警的复查日期：只读现有 warning_thresholds，不新增表、不写死
    try:
        _cfg = _review_config(c)
        _lvl = (risk or {}).get("level")
        _days = _cfg.get(REVIEW_KEYS.get(_lvl, "")) if _lvl else None
        if _days is not None:
            row["review_days"] = int(float(_days))
            row["review_due"] = _review_due(row.get("created_at"), row["review_days"])
    except Exception:  # noqa: BLE001
        pass
    row["warning_brief"] = warning_brief.build(row, risk)
    # 概览卡片的发病周期：只读病种参数表（潜伏期/适温/侵染湿度），不改风险结论
    try:
        row["cycle"] = playbook.cycle(row.get("disease_class"))
        row["playbook"] = playbook.build(row, risk, brief=row.get("warning_brief"))
    except Exception:  # noqa: BLE001
        row["cycle"] = {"text": "", "incubation_days": None, "source": ""}
        row["playbook"] = None
    return row


@router.post("/api/e2/batch_diagnose")
async def batch_diagnose(files: list[UploadFile] = File(...),
                         site_key: str = Form(""),
                         lat: float | None = Form(None),
                         lon: float | None = Form(None),
                         place_name: str = Form(""),
                         capture_date: str = Form(""),
                         user: dict = Depends(auth.require_user)):
    """批次多对象：逐张走同一 _run_diagnosis，写一条 batch 台账。"""
    if not files:
        raise HTTPException(400, "未选择文件")
    if len(files) > 30:
        raise HTTPException(400, "单批最多 30 张")
    batch_id = "b" + secrets.token_hex(8)
    items = []
    for uf in files:
        raw = await uf.read()
        try:
            sha, im = _prepare_upload(raw)
            row = _run_diagnosis(im, sha, site_key=site_key, lat=lat, lon=lon,
                                 place_name=place_name, track_id=None,
                                 capture_date=capture_date, user=user, batch_id=batch_id)
        except HTTPException as e:
            items.append({"file": uf.filename, "error": e.detail})
            continue
        _f = ((row.get("risk") or {}).get("forecast")) or {}
        items.append({"id": row["id"], "file": uf.filename, "class": row.get("disease_class"),
                      "risk_prob": row.get("risk_prob"),
                      "risk_band": row.get("risk_band_model"),
                      # §14.2：批次内每个对象各算一次，五项随条目返回
                      "forecast": _f,
                      "risk_index": _f.get("risk_index"), "level": _f.get("level"),
                      "lead_days": _f.get("lead_days"),
                      "spray_window": _f.get("spray_window"),
                      "fallback": _f.get("fallback")})
    schema.init()
    dist: dict[str, int] = {}
    for it in items:
        if it.get("error"):
            continue
        b = it.get("risk_band") or "unassessable"
        dist[b] = dist.get(b, 0) + 1
    with schema.connect() as c:
        c.execute("INSERT INTO diagnosis_batch(batch_id,user_id,n_images,created_at) "
                  "VALUES(?,?,?,?)",
                  (batch_id, (user or {}).get("id"),
                   sum(1 for i in items if not i.get("error")), _now()))
    # §14.2：批内最高风险图（按 risk_index 取最大；全为空则不给，不编造）
    risked = [i for i in items if i.get("risk_index") is not None]
    top = max(risked, key=lambda i: i["risk_index"]) if risked else None
    return {"batch_id": batch_id, "n": sum(1 for i in items if not i.get("error")),
            "items": items, "distribution": dist,
            "top_risk": ({"id": top["id"], "file": top["file"],
                          "risk_index": top["risk_index"], "level": top["level"],
                          "forecast": top.get("forecast")} if top else None)}


@router.get("/api/e2/batches/{batch_id}")
def batch_detail(batch_id: str, user: dict = Depends(auth.require_user)):
    """批次详情：分布、最高等级、平均概率、图片列表；归属校验同 /diagnoses。"""
    schema.init()
    with schema.connect() as c:
        b = c.execute("SELECT * FROM diagnosis_batch WHERE batch_id=?", (batch_id,)).fetchone()
        if not b:
            raise HTTPException(404, "批次不存在")
        if user.get("role") != "admin" and b["user_id"] != user.get("id"):
            raise HTTPException(404, "批次不存在")
        rows = [dict(r) for r in c.execute(
            "SELECT id,disease_class,risk_prob,risk_model_version,image_path,s0,created_at,level "
            "FROM diagnosis_record WHERE batch_id=? ORDER BY id", (batch_id,))]
    rank = {"high": 3, "attention": 2, "low": 1}
    dist: dict[str, int] = {}
    _lv2band = {"severe": "high", "high": "high", "medium": "attention", "low": "low"}
    for r in rows:
        # T3 单轴：有决策层 level 就按 level 归档，不再用第二套 band_of 阈值
        lv = str(r.get("level") or "").lower()
        rb = _lv2band.get(lv)
        if not rb:
            rb = {"high": "high", "attention": "attention", "low": "low"}.get(
                risk_model.band_of(float(r["risk_prob"])) if r.get("risk_prob") is not None
                else "unassessable", "unassessable")
        r["risk_band"] = rb
        dist[rb] = dist.get(rb, 0) + 1
    probs = [float(r["risk_prob"]) for r in rows if r.get("risk_prob") is not None]
    top = max(dist, key=lambda k: rank.get(k, 0)) if dist else "unassessable"
    return {"batch_id": batch_id, "n": len(rows), "distribution": dist,
            "risk_band": top, "mean_risk_prob": round(sum(probs) / len(probs), 4) if probs else None,
            "items": rows}


@router.get("/api/e2/aggregates")
def aggregates(crop: str | None = None, class_: str | None = Query(None, alias="class"),
               user: dict = Depends(auth.require_user)):
    """作物/病害类别聚合：只统计真实诊断记录（user_id IS NOT NULL），空结果 n=0，不造数。"""
    schema.init()
    where = ["user_id IS NOT NULL"]
    fargs: list = []
    if crop:
        where.append("crop=?")
        fargs.append(crop)
    if class_:
        where.append("disease_class=?")
        fargs.append(class_)
    if user.get("role") != "admin":
        where.append("user_id=?")
        fargs.append(user.get("id"))
    with schema.connect() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT s0,risk_prob,risk_json,disease_class FROM diagnosis_record WHERE "
            + " AND ".join(where), fargs)]
    band_counts: dict[str, int] = {}
    s0s, probs = [], []
    for r in rows:
        if r.get("s0") is not None:
            s0s.append(float(r["s0"]))
        if r.get("risk_prob") is not None:
            probs.append(float(r["risk_prob"]))
        risk = _risk_of(r)
        b = (risk or {}).get("risk_band_model") or "unassessable"
        band_counts[b] = band_counts.get(b, 0) + 1
    return {"crop": crop, "class": class_, "n": len(rows),
            "mean_s0": round(sum(s0s) / len(s0s), 6) if s0s else None,
            "mean_risk_prob": round(sum(probs) / len(probs), 4) if probs else None,
            "band_counts": band_counts}


@router.get("/api/e2/thresholds")
def list_thresholds(country: str | None = None, crop: str | None = None,
                    disease: str | None = None, enabled: int | None = None,
                    user: dict = Depends(auth.require_user)):
    """W2：阈值规则清单。普通用户只读，管理员可写（见下方 POST）。"""
    schema.init()
    rows = thresholds.list_rules(country=country, crop=crop, disease=disease, enabled=enabled)
    return {"items": rows, "total": len(rows),
            "scopes": {"country_stage": "国家·作物·病害·生育期",
                       "country": "国家·作物·病害",
                       "country_crop": "国家·作物",
                       "regional": "区域通用",
                       "bootstrap": "技术默认值（训练集 P75，非防治标准）"}}


@router.get("/api/e2/thresholds/resolve")
def resolve_threshold(country: str = "", crop: str = "", disease: str = "",
                      stage: str = "", user: dict = Depends(auth.require_user)):
    """W2：按四级顺序解析一次，返回实际生效规则与回退层级。"""
    schema.init()
    r = thresholds.resolve(country or None, crop or None, disease or None, stage or None)
    if not r:
        raise HTTPException(409, "该国家/作物/病害没有可用阈值规则")
    r["formal"] = thresholds.is_formal(r)
    return r


class ThresholdIn(BaseModel):
    country_code: str
    crop: str
    disease: str | None = None
    stage: str | None = None
    theta: float
    metric: str = "lad_ratio"
    comparator: str = "gte"
    source_type: str
    source_ref: str
    source_date: str | None = None
    version: str
    enabled: int = 1
    note: str = ""


@router.post("/api/e2/thresholds")
def create_threshold(body: ThresholdIn, user: dict = Depends(auth.require_admin)):
    """W2：新增/更新阈值规则。正式规则必须带来源凭证。"""
    schema.init()
    if body.source_type != thresholds.BOOTSTRAP and body.enabled and not body.source_ref.strip():
        raise HTTPException(400, "正式阈值必须填写来源凭证 source_ref")
    try:
        rid = thresholds.upsert_rule(
            country_code=body.country_code, crop=body.crop, disease=body.disease,
            stage=body.stage, theta=body.theta, metric=body.metric,
            comparator=body.comparator, source_type=body.source_type,
            source_ref=body.source_ref, source_date=body.source_date,
            version=body.version, enabled=body.enabled, note=body.note,
            created_by=(user or {}).get("id"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"id": rid, "ok": True}


@router.patch("/api/e2/thresholds/{rid}")
def toggle_threshold(rid: int, enabled: bool = Query(...),
                     user: dict = Depends(auth.require_admin)):
    schema.init()
    try:
        return thresholds.toggle(rid, enabled)
    except KeyError:
        raise HTTPException(404, "阈值规则不存在")


@router.get("/api/e2/warnings/workbench")
def warnings_workbench(country: str = "", crop: str = "", level: str = "", state: str = "",
                       include_closed: bool = False,
                       user: dict = Depends(auth.require_user)):
    """W6：多对象风险工作台。每个对象一行（同地块同病害只留最新），按风险与越线时间排序。"""
    schema.init()
    return warn_lifecycle.workbench(country=country or None, crop=crop or None,
                                    level=level or None, state=state or None,
                                    include_closed=include_closed)


@router.get("/api/e2/warnings/analytics")
def warnings_analytics(user: dict = Depends(auth.require_user)):
    """W6：预警按国家/作物/等级/状态聚合（多对象工作台与图表的数据源）。"""
    schema.init()
    return warn_lifecycle.analytics()


def _warning_owned(wid: int, user: dict) -> dict:
    """预警归属校验：管理员可见全部，普通用户只能操作自己诊断产生的预警。"""
    try:
        d = warn_lifecycle.detail(wid)
    except KeyError:
        raise HTTPException(404, "预警不存在")
    diag = d.get("diagnosis") or {}
    if (user or {}).get("role") != "admin" and diag.get("user_id") != (user or {}).get("id"):
        raise HTTPException(403, "无权访问该预警")
    return d


@router.post("/api/e2/warnings")
def create_warning(diagnosis_id: int = Query(...), user: dict = Depends(auth.require_user)):
    """W6：把一次诊断的风险快照落成可跟踪的预警（幂等）。"""
    schema.init()
    with schema.connect() as c:
        d = c.execute("SELECT user_id, risk_json FROM diagnosis_record WHERE id=?",
                      (diagnosis_id,)).fetchone()
    if not d:
        raise HTTPException(404, "诊断记录不存在")
    if (user or {}).get("role") != "admin" and d["user_id"] != (user or {}).get("id"):
        raise HTTPException(403, "无权操作该诊断")
    try:
        w = warn_lifecycle.ensure_warning(diagnosis_id, user_id=(user or {}).get("id"))
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "warning_id": w["id"], "state": w["state"], "level": w.get("level")}


@router.get("/api/e2/warnings/{wid}")
def warning_detail(wid: int, user: dict = Depends(auth.require_user)):
    """W6：预警详情 = 诊断 + 触发依据 + 阈值规则 + 观察 + 处置 + 状态流水。"""
    schema.init()
    return _warning_owned(wid, user)


class ObservationIn(BaseModel):
    obs_date: str
    note: str = ""
    image_path: str | None = None
    severity: float | None = None


@router.post("/api/e2/warnings/{wid}/observations")
def add_observation(wid: int, body: ObservationIn, user: dict = Depends(auth.require_user)):
    schema.init()
    _warning_owned(wid, user)
    try:
        oid = warn_lifecycle.add_observation(wid, obs_date=body.obs_date, note=body.note,
                                       image_path=body.image_path, severity=body.severity,
                                       user_id=(user or {}).get("id"))
    except warn_lifecycle.IllegalTransition:
        raise HTTPException(409, "预警已解除，不能继续追加观察")
    return {"ok": True, "observation_id": oid, **_warning_owned(wid, user)}


class ActionIn(BaseModel):
    action_type: str = "other"
    content: str
    taken_at: str | None = None
    result: str | None = None
    knowledge_id: int | None = None


@router.post("/api/e2/warnings/{wid}/actions")
def add_action(wid: int, body: ActionIn, user: dict = Depends(auth.require_user)):
    schema.init()
    _warning_owned(wid, user)
    try:
        aid = warn_lifecycle.add_action(wid, action_type=body.action_type, content=body.content,
                                  taken_at=body.taken_at, result=body.result,
                                  knowledge_id=body.knowledge_id,
                                  user_id=(user or {}).get("id"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except warn_lifecycle.IllegalTransition:
        raise HTTPException(409, "预警已解除，不能继续记录处置")
    return {"ok": True, "action_id": aid, **_warning_owned(wid, user)}


class StateIn(BaseModel):
    to_state: str
    reason: str = ""


@router.patch("/api/e2/warnings/{wid}/state")
def change_state(wid: int, body: StateIn, user: dict = Depends(auth.require_user)):
    """W6：状态流转。非法流转 409，且不落任何记录。"""
    schema.init()
    _warning_owned(wid, user)
    try:
        w = warn_lifecycle.transition(wid, body.to_state, reason=body.reason,
                                user_id=(user or {}).get("id"))
    except warn_lifecycle.IllegalTransition as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "state": w["state"], **_warning_owned(wid, user)}


@router.get("/api/e2/knowledge/coverage")
def knowledge_coverage(user: dict = Depends(auth.require_user)):
    """W3：六国知识覆盖看板（哪国缺、缺哪些作物）。"""
    schema.init()
    return knowledge_v2.coverage()


@router.get("/api/e2/knowledge/matrix")
def knowledge_matrix(user: dict = Depends(auth.require_user)):
    """53 类模型类目 × 知识字段矩阵；按“病例量 × 缺口”排序，直接指出该补哪几类。

    与 /knowledge/coverage 的区别：那个看六国登记覆盖（旧 knowledge_entry），
    这个看当前上线模型能识别的每一类有没有症状/防治/来源/核实 + 具体分级建议。
    """
    schema.init()
    path = ROOT / "models_v9" / "unified_v2" / "classes.json"
    try:
        codes = json.loads(path.read_text(encoding="utf-8")).get("class_order") or []
    except OSError:
        codes = []
    with schema.connect() as c:
        kb = {r["class_code"]: dict(r) for r in c.execute(
            "SELECT * FROM kb_entry").fetchall()}
        case_n = {r[0]: r[1] for r in c.execute(
            'SELECT disease,COUNT(*) FROM "case" WHERE disease IS NOT NULL GROUP BY disease')}
        adv_n = {r[0]: r[1] for r in c.execute(
            "SELECT disease,COUNT(*) FROM disease_advice GROUP BY disease")}
    prefixes = ("rice", "durian", "coffee", "banana")
    items = []
    for code in codes:
        crop = code.split("_", 1)[0] if code.split("_", 1)[0] in prefixes else ""
        k = kb.get(code) or {}
        has_symptom = bool(str(k.get("symptom") or "").strip())
        has_prevention = bool(str(k.get("prevention") or "").strip())
        has_source = bool(str(k.get("source_ref") or "").strip())
        verified = str(k.get("verification_status") or "") == "verified"
        missing = [name for name, ok in
                   (("症状", has_symptom), ("防治", has_prevention),
                    ("来源", has_source), ("核实", verified)) if not ok]
        n = int(case_n.get(code, 0))
        items.append({
            "class_code": code, "crop": crop,
            "name_zh": taxonomy.label_zh(crop, code),
            "has_symptom": has_symptom, "has_prevention": has_prevention,
            "has_source": has_source, "verified": verified,
            "missing": missing, "case_n": n,
            "advice_n": int(adv_n.get(code, 0)),
            "advice_specific": bool((crop, code, "high") in rules.ADVICE
                                    or (crop, code, "medium") in rules.ADVICE
                                    or int(adv_n.get(code, 0)) > 0),
            "priority": n * (1 + len(missing)) + (0 if verified else 10) + (0 if n else 0),
        })
    items.sort(key=lambda x: (-x["priority"], -x["case_n"], x["class_code"]))
    full = sum(1 for x in items if not x["missing"])
    with_kb = sum(1 for x in items if x["has_symptom"] or x["has_prevention"])
    return {"ok": True, "total": len(items), "full": full, "with_kb": with_kb,
            "verified": sum(1 for x in items if x["verified"]),
            "missing_kb": sum(1 for x in items if not x["has_symptom"] and not x["has_prevention"]),
            "top_gaps": items[:10], "items": items}


@router.post("/api/e2/packs")
async def create_pack(files: list[UploadFile] = File(...),
                      user: dict = Depends(auth.require_user)):
    """T6：图包入口——落 inbox，建 pack 行；编排由 scripts/v10/run_pack.py 执行。"""
    schema.init()
    pack_id = "p" + secrets.token_hex(6)
    base = ROOT / "data_v9" / "packs" / "inbox" / pack_id
    base.mkdir(parents=True, exist_ok=True)
    saved = 0
    for f in files:
        name = Path(f.filename or f"img{saved}").name
        (base / name).write_bytes(await f.read())
        saved += 1
    with schema.connect() as c:
        c.execute("INSERT INTO pack(pack_id,source,n_total,n_done,n_failed,status,created_at) "
                  "VALUES(?,?,?,?,?,?,?)", (pack_id, "upload", saved, 0, 0, "pending", _now()))
        c.commit()
    return {"ok": True, "pack_id": pack_id, "n_total": saved,
            "next": f"python scripts/v10/run_pack.py --pack-id {pack_id}"}


@router.get("/api/e2/packs/{pack_id}")
def pack_status(pack_id: str, user: dict = Depends(auth.require_user)):
    """T6：进度与失败清单。"""
    schema.init()
    with schema.connect() as c:
        row = c.execute("SELECT * FROM pack WHERE pack_id=?", (pack_id,)).fetchone()
        if not row:
            raise HTTPException(404, "图包不存在")
        errs = [dict(r) for r in c.execute(
            "SELECT file,error_code FROM pack_error WHERE pack_id=? LIMIT 50", (pack_id,))]
    d = dict(row)
    d["errors"] = errs
    return d


@router.post("/api/e2/cases/{case_id}/brief")
def case_brief_api(case_id: str, user: dict = Depends(auth.require_user)):
    """T8：case 简报（读 case + 外部检索；失败回落规则简报）。"""
    schema.init()
    try:
        return case_brief.brief(case_id)
    except KeyError:
        raise HTTPException(404, "case 不存在")


class CaseAskIn(BaseModel):
    question: str = ""


@router.post("/api/e2/cases/{case_id}/ask")
def case_ask(case_id: str, body: CaseAskIn,
             user: dict = Depends(auth.require_user)):
    """追问：只解释这条 case 的判断与措施；无 LLM 时用 warning_v2 事实回答。"""
    schema.init()
    try:
        return case_brief.ask(case_id, body.question)
    except KeyError:
        raise HTTPException(404, "case 不存在")
    except ValueError as exc:
        raise HTTPException(400, str(exc))


_CASE_STATES = ("rejected", "healthy", "crossed", "forecast", "insufficient")


def _case_brief_row(row: dict) -> dict:
    """列表行：只给页面对账需要的字段，不放 features/severity 大 JSON。"""
    disease = row.get("disease") or ""
    crop = row.get("crop") or ""
    wstate = warning_view.state_of(row)
    thumb = ""
    sha = str(row.get("image_sha") or "")
    if len(sha) >= 16 and (UPLOAD / (sha[:16] + ".jpg")).exists():
        thumb = sha[:16] + ".jpg"
    shut = wstate in ("rejected", "healthy", "crossed")
    return {
        "case_id": row.get("case_id"),
        "created_at": row.get("created_at"),
        "t0": row.get("t0"),
        "crop": crop,
        "disease": disease,
        "disease_zh": taxonomy.label_zh(crop, disease) if disease else "未确认病害",
        "stage": row.get("state"),
        "wstate": wstate,
        "s0": None if wstate in ("rejected", "healthy") else row.get("s0"),
        "theta": None if wstate in ("rejected", "healthy") else (
            row.get("theta_decision") or row.get("theta_class_p75")),
        "p30": None if shut else (
            row.get("p30") if row.get("p30") is not None else row.get("p_star")),
        "level": row.get("level"),
        "error_code": row.get("error_code"),
        "thumb": thumb,
        "site_key": row.get("site_key"),
        "location_default": bool(row.get("site_key") == "ha_noi_vn"),
    }


@router.get("/api/e2/cases")
def list_cases(state: str = Query("open"), crop: str = Query(""),
               q: str = Query(""), days: int = Query(0, ge=0, le=3650),
               limit: int = Query(50, ge=1, le=200),
               offset: int = Query(0, ge=0),
               user: dict = Depends(auth.require_user)):
    """识别记录的唯一入口：按五态结论筛选 + 汇总；state=open 为全部未结案。

    五态是派生量（warning_view.state_of），不能直接 SQL 过滤，所以先取匹配行再分页。
    1170 行的量级足够轻；不引入第二套状态表。
    """
    schema.init()
    where, args = [], []
    if state and state != "all":
        if state == "open":
            where.append("state<>'closed'")
        elif state in cases.STATES:
            where.append("state=?")
            args.append(state)
        elif state in _CASE_STATES:
            pass  # 五态在后端派生后过滤
        else:
            raise HTTPException(400, "未知 state")
    if crop:
        where.append("crop=?")
        args.append(crop)
    if q:
        where.append("(disease LIKE ? OR site_key LIKE ? OR case_id LIKE ?)")
        args += [f"%{q}%"] * 3
    if days:
        where.append("created_at>=?")
        args.append((datetime.now() - timedelta(days=int(days))).strftime("%Y-%m-%dT%H:%M:%S"))
    sql = 'SELECT * FROM "case"'
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC"
    with schema.connect() as c:
        rows = [dict(r) for r in c.execute(sql, args).fetchall()]
    items = [_case_brief_row(r) for r in rows]
    if state in _CASE_STATES:
        items = [x for x in items if x["wstate"] == state]
    total = len(items)
    by_state = {k: 0 for k in _CASE_STATES}
    by_crop, by_day, by_error = {}, {}, {}
    for x in items:
        by_state[x["wstate"]] = by_state.get(x["wstate"], 0) + 1
        by_crop[x["crop"] or "unknown"] = by_crop.get(x["crop"] or "unknown", 0) + 1
        _e = x.get("error_code") or "LEGACY"
        by_error[_e] = by_error.get(_e, 0) + 1
        day = str(x.get("created_at") or "")[:10]
        if day:
            by_day[day] = by_day.get(day, 0) + 1
    page = items[offset:offset + limit]
    return {"ok": True, "n": len(page), "total": total, "offset": offset,
            "items": page,
            "summary": {"by_state": by_state, "by_crop": by_crop,
                        "by_day": by_day, "by_error": by_error,
                        "with_p30": sum(1 for x in items if x["p30"] is not None)}}


@router.get("/api/e2/cases/{case_id}")
def case_detail(case_id: str, user: dict = Depends(auth.require_user)):
    """T7/T8：单条 case 全字段 + 事件流，供页面比对与排查。"""
    schema.init()
    try:
        row = cases.get(case_id)
    except KeyError:
        raise HTTPException(404, "case 不存在")
    row["events"] = cases.events(case_id)
    return row


@router.get("/api/e2/cases/{case_id}/warning")
def case_warning(case_id: str, user: dict = Depends(auth.require_user)):
    """T2：页面唯一数据源（六态 + fact/warning/charts/actions）。"""
    schema.init()
    try:
        return warning_view.build(case_id)
    except warning_view.WarningNotFound:
        raise HTTPException(404, "case 不存在")


class CaseObserveIn(BaseModel):
    note: str = ""
    severity: float | None = None


class CaseCloseIn(BaseModel):
    outcome: str = ""
    note: str = ""


@router.post("/api/e2/cases/{case_id}/observe")
def case_observe(case_id: str, body: CaseObserveIn,
                 user: dict = Depends(auth.require_user)):
    """§5 闭环：观察/处置写回 case（decided/notified → observed）。"""
    schema.init()
    try:
        row = cases.advance(case_id, "observed",
                            actor=str((user or {}).get("username") or "user"),
                            detail={"note": (body.note or "")[:500],
                                    "severity": body.severity})
    except KeyError:
        raise HTTPException(404, "case 不存在")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "case_id": case_id, "state": row["state"]}


@router.post("/api/e2/cases/{case_id}/close")
def case_close(case_id: str, body: CaseCloseIn,
               user: dict = Depends(auth.require_user)):
    """§5 闭环：结案（任何未关闭态 → closed），记录结果与说明。"""
    schema.init()
    if not (body.outcome or "").strip() and not (body.note or "").strip():
        raise HTTPException(400, "结案必须写 outcome 或 note")
    try:
        row = cases.advance(case_id, "closed",
                            actor=str((user or {}).get("username") or "user"),
                            detail={"outcome": (body.outcome or "")[:200],
                                    "note": (body.note or "")[:500]})
    except KeyError:
        raise HTTPException(404, "case 不存在")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "case_id": case_id, "state": row["state"]}


@router.get("/api/e2/knowledge")
def search_knowledge(country: str = "", crop: str = "", disease: str = "",
                     category: str = "", stage: str = "", q: str = "", limit: int = 20,
                     user: dict = Depends(auth.require_user)):
    """W3：按国家硬过滤检索知识条目；区域通用条目单独标 scope=regional。"""
    schema.init()
    return knowledge_v2.search(country=country or None, crop=crop or None,
                               pest_or_disease=disease or None, category=category or None,
                               stage=stage or None, q=q or None, limit=limit)


class KnowledgeIn(BaseModel):
    country_code: str
    crop: str
    content: str
    source_ref: str
    pest_or_disease: str | None = None
    category: str = "management"
    applicable_stage: str | None = None
    language: str | None = None
    source_type: str = "legacy"
    source_date: str | None = None
    verified_status: str = "unverified"
    version: str = "kb-v2"


@router.post("/api/e2/knowledge")
def create_knowledge(body: KnowledgeIn, user: dict = Depends(auth.require_admin)):
    """W3：录入/更新国家知识条目。必须带来源凭证；verified 需管理员显式声明。"""
    schema.init()
    try:
        kid = knowledge_v2.upsert_entry(
            country_code=body.country_code, crop=body.crop, content=body.content,
            source_ref=body.source_ref, pest_or_disease=body.pest_or_disease,
            category=body.category, applicable_stage=body.applicable_stage,
            language=body.language, source_type=body.source_type,
            source_date=body.source_date, verified_status=body.verified_status,
            version=body.version, verified_by=(user or {}).get("id"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "id": kid}


@router.get("/api/e2/diagnoses")
def diagnoses(limit: int = Query(20, ge=1, le=200), offset: int = Query(0, ge=0),
              crop: str | None = None, state_band: str | None = None,
              risk_band: str | None = None, model_version: str | None = None,
              q: str | None = None,
              user: dict = Depends(auth.require_user)):
    """02 列表：普通用户只看自己的；管理员全量但排除匿名记录（user_id IS NULL）。"""
    schema.init()
    where: list[str] = []
    fargs: list = []
    if user.get("role") != "admin":
        where.append("user_id=?")
        fargs.append(user["id"])
    else:
        # 匿名历史记录不属于任何账号，管理员列表也不展示（详情同样 404）
        where.append("user_id IS NOT NULL")
    if crop:
        where.append("crop=?")
        fargs.append(crop)
    if model_version:
        where.append("model_version=?")
        fargs.append(model_version)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    sql = ("SELECT d.*, dc.disease_name FROM diagnosis_record d "
           "LEFT JOIN disease_class dc ON dc.class_code=d.disease_class" + clause +
           " ORDER BY d.id DESC")
    with schema.connect() as c:
        rows = [dict(r) for r in c.execute(sql, fargs)]
        # 同图重复上传（同 sha256）不删除，只在行上标重复次数，列表可据此折叠/打标
        sha_n: dict = {}
        for r in c.execute(
                "SELECT sha256, COUNT(*) n FROM diagnosis_record "
                "WHERE sha256 IS NOT NULL GROUP BY sha256 HAVING COUNT(*)>1"):
            sha_n[r["sha256"]] = int(r["n"])
        for r in rows:
            r["disease_name"] = r.get("disease_name") or r["disease_class"]
            r["duplicate_count"] = sha_n.get(r.get("sha256"), 1)
            r["duplicate"] = bool(r["duplicate_count"] > 1)
            r.update(_bands(r))
            adv = c.execute("SELECT id,review_days,created_at FROM advice_record "
                            "WHERE diagnosis_id=? ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
            r["review_days"] = adv["review_days"] if adv else None
            r["review_due"] = _review_due((adv["created_at"] if adv else r.get("created_at")),
                                          r["review_days"])
            r["thumbnail"] = Path(r.get("image_path") or "").name
            r["has_image"] = bool(r["thumbnail"]) and (ROOT / str(r.get("image_path"))).exists()
    if state_band:
        rows = [r for r in rows if r["state_band"] == state_band]
    if risk_band:
        rows = [r for r in rows if r["risk_band"] == risk_band]
    if q:
        needle = q.strip().lower()
        rows = [r for r in rows
                if needle in str(r.get("disease_name") or "").lower()
                or needle in str(r.get("place_name") or "").lower()
                or needle in str(r.get("disease_class") or "").lower()]
    total = len(rows)
    page = rows[offset:offset + limit]
    for r in page:
        r.pop("risk_json", None)
        r.pop("weather_days_json", None)
    # 筛选器选项取自真实记录（同一权限范围内的模型版本），不受当前 model_version 收窄影响
    versions: list[str] = []
    if offset == 0:
        vwhere = ["model_version IS NOT NULL", "model_version<>''"]
        vargs: list = []
        if user.get("role") != "admin":
            vwhere.append("user_id=?")
            vargs.append(user["id"])
        else:
            vwhere.append("user_id IS NOT NULL")
        with schema.connect() as c:
            versions = [r["model_version"] for r in c.execute(
                "SELECT DISTINCT model_version FROM diagnosis_record WHERE " +
                " AND ".join(vwhere) + " ORDER BY model_version", vargs)]
    return {"items": page, "total": total, "model_versions": versions}


@router.get("/api/e2/diagnoses/{did}")
def diagnosis(did: int, user: dict = Depends(auth.require_user)):
    with schema.connect() as c:
        r = c.execute("SELECT * FROM diagnosis_record WHERE id=?", (did,)).fetchone()
        if not r:
            raise HTTPException(404, "诊断不存在")
        out = dict(r)
        # 匿名历史记录不属于任何账号：任何人（含管理员）都不可见，避免越权拼接
        if out.get("user_id") is None:
            raise HTTPException(404, "诊断不存在")
        # 非本人且非管理员 → 404（不暴露是否存在）
        if user.get("role") != "admin" and out.get("user_id") != user["id"]:
            raise HTTPException(404, "诊断不存在")
        out["risk"] = _risk_of(out)
        out.pop("risk_json", None)
        _r = out["risk"] or {}
        out["capture_date_source"] = _r.get("capture_date_source")
        out["projection_start"] = _r.get("projection_start")
        out["projection_horizon_days"] = _r.get("projection_horizon_days")
        out["capture_lag_days"] = _r.get("capture_lag_days")
        out["time_alignment"] = _r.get("time_alignment")
        dc = c.execute("SELECT disease_name FROM disease_class WHERE class_code=?",
                       (out["disease_class"],)).fetchone()
        out["disease_name"] = dc["disease_name"] if dc else out["disease_class"]
        out["forecasts"] = [dict(x) for x in c.execute(
            "SELECT * FROM forecast_record WHERE diagnosis_id=? ORDER BY forecast_days", (did,))]
        out["warnings"] = [dict(x) for x in c.execute(
            "SELECT * FROM warning_record WHERE diagnosis_id=? ORDER BY id", (did,))]
        # WP2：版本与逐日天气分段
        vers = {k: out.get(k) for k in ("severity_model_version", "theta_version",
                                        "param_version", "kb_version")}
        out["versions"] = vers
        out["record_note"] = (None if any(v and v != "unknown" for v in vers.values())
                              else "历史记录（未记录版本）")
        wd = out.pop("weather_days_json", None)
        try:
            days = json.loads(wd) if wd else []
        except Exception:
            days = []
        out["weather_days"] = days
        out["weather_window"] = ({
            "days": len(days),
            "forecast_days": sum(1 for d in days if not d.get("extended")),
            "extended_days": sum(1 for d in days if d.get("extended")),
        } if days else None)
        out["thumbnail"] = Path(out.get("image_path") or "").name
        out["has_image"] = bool(out["thumbnail"]) and (ROOT / str(out.get("image_path"))).exists()
        adv = c.execute("SELECT * FROM advice_record WHERE diagnosis_id=? "
                        "ORDER BY id DESC LIMIT 1", (did,)).fetchone()
        if adv:
            a = dict(adv)
            try:
                a["sections"] = json.loads(a.get("sections_json") or "null")
            except Exception:  # noqa: BLE001
                a["sections"] = None
            try:
                a["citations"] = json.loads(a.pop("citations_json", "[]") or "[]")
            except Exception:  # noqa: BLE001
                a["citations"] = []
            out["advice"] = a
            out["review_days"] = a.get("review_days")
        else:
            out["advice"] = None
            out["review_days"] = None
        out["review_due"] = _review_due((adv["created_at"] if adv else out.get("created_at")),
                                        out["review_days"])
        out.update(_bands(dict(r)))
        if out.get("review_days") is None:
            try:
                _cfg = _review_config(c)
                _lvl = ((out.get("risk") or {}).get("level"))
                _days = _cfg.get(REVIEW_KEYS.get(_lvl, "")) if _lvl else None
                if _days is not None:
                    out["review_days"] = int(float(_days))
                    out["review_due"] = _review_due(out.get("created_at"), out["review_days"])
            except Exception:  # noqa: BLE001
                pass
        out["warning_brief"] = warning_brief.build(out, out.get("risk"))
        try:
            out["cycle"] = playbook.cycle(out.get("disease_class"))
            out["playbook"] = playbook.build(out, out.get("risk"), brief=out.get("warning_brief"))
        except Exception:  # noqa: BLE001
            out["cycle"] = {"text": "", "incubation_days": None, "source": ""}
            out["playbook"] = None
    return out


# ---------------------------------------------------------------- 02 跟踪序列（WP6）
class TrackIn(BaseModel):
    crop: str = ""
    site_key: str | None = None
    label: str = ""


class TrackAppendIn(BaseModel):
    diagnosis_id: int


def _point(r: dict) -> dict:
    try:
        wd = json.loads(r.get("weather_days_json") or "null") or []
    except Exception:
        wd = []
    return {"id": r["id"], "created_at": r.get("created_at"), "crop": r.get("crop"),
            "disease_class": r.get("disease_class"), "status": r.get("diagnosis_status"),
            "level": _level_from_risk_json(r.get("risk_json")),
            "image_name": Path(r.get("image_path") or "").name,
            "weather_days": len(wd),
            "extended_days": sum(1 for d in wd if d.get("extended"))}


@router.post("/api/e2/tracks")
def track_create(body: TrackIn, user: dict = Depends(auth.require_user)):
    schema.init()
    with schema.connect() as c:
        cur = c.execute("INSERT INTO track_series(user_id,crop,site_key,label,created_at) "
                        "VALUES(?,?,?,?,?)",
                        (user["id"], body.crop or None, body.site_key or None,
                         body.label or f"{body.crop or '未标注作物'}·{_now()[:10]}", _now()))
        tid = int(cur.lastrowid)
    return {"ok": True, "id": tid}


@router.get("/api/e2/tracks")
def track_list(user: dict = Depends(auth.require_user)):
    schema.init()
    with schema.connect() as c:
        if user.get("role") == "admin":
            rows = c.execute("SELECT * FROM track_series WHERE user_id IS NOT NULL "
                             "ORDER BY id DESC LIMIT 200").fetchall()
        else:
            rows = c.execute("SELECT * FROM track_series WHERE user_id=? ORDER BY id DESC "
                             "LIMIT 200", (user["id"],)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["n_points"] = c.execute("SELECT COUNT(*) n FROM diagnosis_record WHERE track_id=?",
                                      (r["id"],)).fetchone()["n"]
            out.append(d)
    return {"ok": True, "items": out}


@router.get("/api/e2/tracks/{tid}")
def track_detail(tid: int, user: dict = Depends(auth.require_user)):
    schema.init()
    with schema.connect() as c:
        t = _track_owned(c, tid, user)
        if not t:
            raise HTTPException(404, "跟踪序列不存在")
        # 匿名记录与匿名序列同规则：不进入任何人的时点列表
        if user.get("role") == "admin":
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM diagnosis_record WHERE track_id=? AND user_id IS NOT NULL "
                "ORDER BY id", (tid,))]
        else:
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM diagnosis_record WHERE track_id=? AND user_id=? ORDER BY id",
                (tid, user["id"]))]
    return {"ok": True, "track": t, "points": [_point(r) for r in rows]}


@router.post("/api/e2/tracks/{tid}/append")
def track_append(tid: int, body: TrackAppendIn, user: dict = Depends(auth.require_user)):
    schema.init()
    with schema.connect() as c:
        if not _track_owned(c, tid, user):
            raise HTTPException(404, "跟踪序列不存在")
        d = c.execute("SELECT * FROM diagnosis_record WHERE id=?",
                      (body.diagnosis_id,)).fetchone()
        if not d:
            raise HTTPException(404, "诊断不存在")
        if d["user_id"] is None:
            raise HTTPException(404, "诊断不存在")
        if user.get("role") != "admin" and d["user_id"] != user["id"]:
            raise HTTPException(404, "诊断不存在")
        c.execute("UPDATE diagnosis_record SET track_id=? WHERE id=?", (tid, body.diagnosis_id))
    return {"ok": True, "track_id": tid, "diagnosis_id": body.diagnosis_id}


@router.get("/api/e2/uploads/{name}")
def upload_file(name: str, user: dict = Depends(auth.require_user)):
    """02 缩略图：只允许访问 uploads 目录内、且属于本人（或管理员可见记录）的文件。"""
    if not name or Path(name).name != name:
        raise HTTPException(404, "文件不存在")
    base = UPLOAD.resolve()
    p = (UPLOAD / name).resolve()
    if base not in p.parents or not p.exists():
        raise HTTPException(404, "文件不存在")
    with schema.connect() as c:
        rows = c.execute("SELECT user_id FROM diagnosis_record WHERE image_path LIKE ?",
                         (f"%{name}",)).fetchall()
    # 同一张图可能挂在多条记录上：只要有一条对当前用户可见即可；无人认领一律不可见
    owners = [r["user_id"] for r in rows]
    if not owners:
        raise HTTPException(404, "文件不存在")
    if user.get("role") == "admin":
        if not any(uid is not None for uid in owners):
            raise HTTPException(404, "文件不存在")
    elif user["id"] not in owners:
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(p))


# ---------------------------------------------------------------- 旧预警接口（已下线）
# WP0：/forecast、/warning、/warnings 由条件推演（progression）替代，
# 旧接口统一返回 410；rules.py 保留为历史文件，不再被运行时导入。


@router.post("/api/e2/forecast")
def forecast_gone():
    raise HTTPException(410, "接口已下线：请使用 /api/e2/diagnose 的风险结果")


@router.post("/api/e2/warning")
def warning_gone():
    raise HTTPException(410, "接口已下线：请使用 /api/e2/diagnose 的风险结果")


# ---------------------------------------------------------------- 预警记录（只读派生）
@router.get("/api/e2/warnings")
def warnings(limit: int = Query(20, ge=1, le=200), offset: int = Query(0, ge=0),
             level: str | None = None, crop: str | None = None,
             date_from: str | None = None, date_to: str | None = None,
             q: str | None = None, user: dict = Depends(auth.require_user)):
    """预警记录：只读取识别时写入 diagnosis_record.risk_json 的风险快照。

    不重算等级、不回写记录、不因模型升级改写历史；等级为空的记录没有产生预警，
    不进入本列表（也不补造等级）。权限与识别记录一致：普通用户只看到自己的。
    """
    schema.init()
    where = ["risk_json IS NOT NULL", "risk_json<>''"]
    fargs: list = []
    if user.get("role") != "admin":
        where.append("user_id=?")
        fargs.append(user["id"])
    else:
        # 与 02 列表同规则：匿名历史记录不属于任何账号，不进入管理端列表
        where.append("user_id IS NOT NULL")
    if crop:
        where.append("crop=?")
        fargs.append(crop)
    if date_from:
        where.append("substr(created_at,1,10)>=?")
        fargs.append(date_from)
    if date_to:
        where.append("substr(created_at,1,10)<=?")
        fargs.append(date_to)
    sql = ("SELECT d.id, d.created_at, d.crop, d.disease_class, d.model_version, d.image_path, "
           "d.capture_date, d.risk_json, dc.disease_name FROM diagnosis_record d "
           "LEFT JOIN disease_class dc ON dc.class_code=d.disease_class "
           "WHERE " + " AND ".join(where) + " ORDER BY d.id DESC")
    with schema.connect() as c:
        rows = [dict(r) for r in c.execute(sql, fargs)]
    items = []
    counts = {"low": 0, "medium": 0, "high": 0}
    for r in rows:
        risk = _risk_of(r) or {}
        lvl = risk.get("level")
        if lvl not in counts:
            continue
        name = r.get("disease_name") or r.get("disease_class")
        place = (risk.get("site") or {}).get("name")
        if q:
            needle = q.strip().lower()
            if needle not in str(name).lower() and needle not in str(place).lower() \
                    and needle not in str(r.get("disease_class")).lower():
                continue
        # counts 是“等级分面”：跟随除等级以外的全部筛选条件，不随 level 收窄，
        # 这样用户切换等级时仍能看到各级分布（前端已标注“其他条件内”）。
        counts[lvl] += 1
        if level and lvl != level:
            continue
        thumb = Path(r.get("image_path") or "").name
        items.append({
            "alert_no": "W-%06d" % int(r["id"]),
            "diagnosis_id": r["id"],
            "created_at": r.get("created_at"),
            "crop": r.get("crop"),
            "disease_class": r.get("disease_class"),
            "disease_name": name,
            "level": lvl,
            "horizon_days": risk.get("projection_horizon_days"),
            "threshold": risk.get("theta"),
            "crossed": risk.get("crossed"),
            "cross_day": risk.get("day"),
            "s0": risk.get("s0"),
            "s_end": risk.get("s_end"),
            "r_state": risk.get("r_state"),
            "evidence": risk.get("evidence"),
            "theta_basis": risk.get("theta_basis"),
            "level_basis": risk.get("level_basis"),
            "place_name": place,
            "capture_date": r.get("capture_date"),
            "model_version": r.get("model_version"),
            "has_image": bool(thumb) and (UPLOAD / thumb).exists(),
            "thumbnail": thumb,
        })
    total = len(items)
    return {"items": items[offset:offset + limit], "total": total, "counts": counts}


# ---------------------------------------------------------------- 分类评估（离线产物）
EVAL_DIR = ROOT.parent / "AI_DOCS" / "reports" / "v9"
CLF_EVAL = EVAL_DIR / "clf_eval.json"
_eval_cache: dict = {"mtime": None, "data": None}


def _clf_eval() -> dict | None:
    if not CLF_EVAL.exists():
        return None
    m = CLF_EVAL.stat().st_mtime
    if _eval_cache["mtime"] != m:
        try:
            _eval_cache["data"] = json.loads(CLF_EVAL.read_text(encoding="utf-8"))
            _eval_cache["mtime"] = m
        except Exception:  # noqa: BLE001
            return None
    return _eval_cache["data"]


@router.get("/api/e2/eval/classification")
def eval_classification(admin: dict = Depends(auth.require_admin)):
    """分类表现：混淆矩阵与 per-class 指标均来自同一份 test 预测重算（离线产物）。"""
    art = _clf_eval()
    if not art:
        return {"ok": False, "reason": "clf_eval.json 未生成（运行 scripts/v9/build_clf_eval.py）"}
    crops = {}
    for k, v in (art.get("crops") or {}).items():
        crops[k] = {kk: vv for kk, vv in v.items() if kk != "errors"}
    return {"ok": True, "generated_at": art.get("generated_at"), "source": art.get("source"),
            "crops": crops}


@router.get("/api/e2/eval/errors")
def eval_errors(crop: str, true: str | None = None, pred: str | None = None,
                limit: int = Query(24, ge=1, le=200),
                admin: dict = Depends(auth.require_admin)):
    """某格错误样本：只返回可定位的 image_id 与置信度，图片另走 /eval/sample。"""
    art = _clf_eval()
    if not art:
        return {"ok": False, "reason": "clf_eval.json 未生成", "items": [], "total": 0}
    c = (art.get("crops") or {}).get(crop)
    if not c:
        raise HTTPException(404, "该作物没有评估产物")
    rows = c.get("errors") or []
    sel = [{"image_id": e["image_id"], "true": e["true"], "pred": e["pred"],
            "confidence": e["confidence"], "source": e.get("source")}
           for e in rows if (true is None or e["true"] == true)
           and (pred is None or e["pred"] == pred) and e.get("path")]
    return {"ok": True, "items": sel[:limit], "total": len(sel)}


@router.get("/api/e2/eval/sample")
def eval_sample(image_id: str, admin: dict = Depends(auth.require_admin)):
    """错误样本原图：只允许评估产物里登记过、且位于白名单根目录下的文件。"""
    art = _clf_eval() or {}
    allow = [ROOT / "data_v3", ROOT / "data_v9", ROOT.parent / "AI_DOCS" / "materials"]
    for c in (art.get("crops") or {}).values():
        for e in c.get("errors") or []:
            if e.get("image_id") != image_id:
                continue
            p = e.get("path")
            if not p or not Path(p).is_file():
                raise HTTPException(404, "样本图片不在盘上")
            rp = Path(p).resolve()
            if not any(rp.is_relative_to(a.resolve()) for a in allow):
                raise HTTPException(403, "样本路径不在允许范围内")
            return FileResponse(str(rp))
    raise HTTPException(404, "样本未登记")


@router.get("/api/e2/eval/versions")
def eval_versions(admin: dict = Depends(auth.require_admin)):
    """模型版本评估记录：口径随行下发，不同口径不得直接比较。"""
    art = _clf_eval()
    if not art:
        return {"ok": False, "items": []}
    deployed = {"rice": "rice_clf", "durian": "durian_clf",
                "coffee": "coffee_clf", "banana": "banana_clf"}
    items = []
    for v in art.get("versions") or []:
        v = dict(v)
        v["deployed"] = deployed.get(v.get("crop")) == v.get("dir")
        items.append(v)
    return {"ok": True, "items": items}


# ---------------------------------------------------------------- 数据管理（只读）
def _pack_quality(pack: dict) -> dict:
    try:
        return json.loads(pack.get("quality_json") or "{}")
    except Exception:  # noqa: BLE001
        return {}


@router.get("/api/e2/data/datasets")
def data_datasets(admin: dict = Depends(auth.require_admin)):
    """数据资源：数据集 + 版本 + 规模 + 类别数，全部取 data_pack 与 quality_json。"""
    schema.init()
    with schema.connect() as c:
        packs = [dict(r) for r in c.execute("SELECT * FROM data_pack ORDER BY created_at")]
    items = []
    for p in packs:
        q = _pack_quality(p)
        lic = q.get("license_table") or []
        items.append({
            "pack_id": p.get("pack_id"), "name": p.get("name"),
            "version": p.get("pack_version"), "mode": p.get("mode"),
            "source": p.get("source"), "license": p.get("license"),
            "image_count": p.get("image_count"), "status": p.get("status"),
            "created_at": p.get("created_at"), "activated_at": p.get("activated_at"),
            "total_rows": q.get("total_rows"),
            "in_scope_rows": q.get("in_scope_rows"),
            "class_count": q.get("class_count_in_scope"),
            "split_dist": q.get("split_dist"),
            "exact_duplicates_dropped": q.get("exact_duplicates_dropped"),
            "near_dup_groups": q.get("near_dup_groups"),
            "license_count": len(lic),
            "license_unclear": sum(1 for x in lic if x.get("license_status") == "unclear"),
        })
    return {"ok": True, "items": items}


@router.get("/api/e2/data/datasets/{pack_id}")
def data_dataset(pack_id: str, admin: dict = Depends(auth.require_admin)):
    schema.init()
    with schema.connect() as c:
        r = c.execute("SELECT * FROM data_pack WHERE pack_id=?", (pack_id,)).fetchone()
    if not r:
        raise HTTPException(404, "数据集不存在")
    p = dict(r)
    q = _pack_quality(p)
    p.pop("quality_json", None)
    return {"ok": True, "item": p, "quality": q}


@router.get("/api/e2/data/quality")
def data_quality(admin: dict = Depends(auth.require_admin)):
    """数据质量报告：读离线 dq_report.json 的逐项结果，不在接口里重算。"""
    rep = _spark_json("dq_report.json", None)
    if rep is None:
        return {"ok": False, "reason": "dq_report.json 未生成"}
    p = ROOT / "data_v9" / "spark" / "dq_report.json"
    checks = rep.get("checks") or []
    return {"ok": True, "generated_at": datetime.fromtimestamp(p.stat().st_mtime)
            .strftime("%Y-%m-%dT%H:%M:%S"), "source": "data_v9/spark/dq_report.json",
            "summary": rep.get("summary"), "checks": checks,
            "fails": [x for x in checks if not x.get("pass")]}


@router.get("/api/e2/data/tasks")
def data_tasks(admin: dict = Depends(auth.require_admin)):
    """处理任务记录：合并流水线运行记录与各作业 meta（有则显示真实耗时与行数）。"""
    runs = _spark_json("pipeline_run.json", []) or []
    metas = {}
    for f in sorted((ROOT.parent / "AI_DOCS" / "reports" / "v9").glob("*_meta.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        metas[f.stem.replace("_meta", "")] = {"finished_at": d.get("finished_at"),
                                              "elapsed_s": d.get("elapsed_s"),
                                              "meta": {k: d[k] for k in
                                                       ("input_rows", "output_rows",
                                                        "parity_vs_pack_pct", "group_cross_split",
                                                        "split_counts") if k in d}}
    items = []
    for r in runs:
        job = r.get("job")
        m = metas.get(job) or {}
        items.append({"job": job, "output": r.get("output"), "rows": r.get("rows"),
                      "bytes": r.get("bytes"), "updated_at": r.get("updated_at"),
                      "age_hours": r.get("age_hours"), "status": r.get("status"),
                      "finished_at": m.get("finished_at"), "elapsed_s": m.get("elapsed_s"),
                      "meta": m.get("meta") or {}})
    return {"ok": True, "items": items,
            "source": "data_v9/spark/pipeline_run.json + AI_DOCS/reports/v9/*_meta.json"}


# ---------------------------------------------------------------- 知识条目详情与维护
class KbPatch(BaseModel):
    symptom: str | None = None
    prevention: str | None = None
    source_ref: str | None = None
    verification_status: str | None = None


@router.get("/api/e2/kb/{kid}")
def kb_detail(kid: int, admin: dict = Depends(auth.require_admin)):
    schema.init()
    with schema.connect() as c:
        r = c.execute("SELECT * FROM kb_entry WHERE id=?", (kid,)).fetchone()
        if not r:
            raise HTTPException(404, "知识条目不存在")
        item = dict(r)
        dc = c.execute("SELECT * FROM disease_class WHERE class_code=?",
                       (item.get("class_code"),)).fetchone()
        adv = [dict(x) for x in c.execute(
            "SELECT level,advice,version FROM disease_advice WHERE disease=? "
            "ORDER BY CASE level WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END",
            (item.get("class_code"),))]
        rel = [dict(x) for x in c.execute(
            "SELECT id,source_ref,version,updated_at FROM kb_entry "
            "WHERE class_code=? AND id<>? ORDER BY id DESC LIMIT 10",
            (item.get("class_code"), kid))]
    return {"ok": True, "item": item, "disease": dict(dc) if dc else None,
            "advice": adv, "related": rel}


@router.patch("/api/e2/kb/{kid}")
def kb_update(kid: int, body: KbPatch, admin: dict = Depends(auth.require_admin)):
    """只允许维护内容与核实状态；标为已核实必须已有来源（不得凭 AI 生成就标核实）。"""
    if body.verification_status not in (None, "unverified", "verified"):
        raise HTTPException(400, "核实状态只能是 unverified / verified")
    schema.init()
    with schema.connect() as c:
        r = c.execute("SELECT * FROM kb_entry WHERE id=?", (kid,)).fetchone()
        if not r:
            raise HTTPException(404, "知识条目不存在")
        cur = dict(r)
        source_ref = body.source_ref if body.source_ref is not None else cur.get("source_ref")
        if body.verification_status == "verified" and not (source_ref or "").strip():
            raise HTTPException(400, "标为已核实前必须填写来源")
        c.execute("UPDATE kb_entry SET symptom=?,prevention=?,source_ref=?,"
                  "verification_status=?,updated_by=?,updated_at=? WHERE id=?",
                  (body.symptom if body.symptom is not None else cur.get("symptom"),
                   body.prevention if body.prevention is not None else cur.get("prevention"),
                   source_ref,
                   body.verification_status or cur.get("verification_status") or "unverified",
                   admin["id"], _now(), kid))
        _trace(c, admin["id"], "kb_entry", kid, "update",
               {"fields": [k for k, v in body.model_dump().items() if v is not None]})
    return {"ok": True}


# ---------------------------------------------------------------- 操作审计（只读）
@router.get("/api/e2/audit/logs")
def audit_logs(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
               action: str | None = None, entity_type: str | None = None,
               date_from: str | None = None, date_to: str | None = None,
               admin: dict = Depends(auth.require_admin)):
    schema.init()
    where, fargs = [], []
    if action:
        where.append("t.action=?")
        fargs.append(action)
    if entity_type:
        where.append("t.entity_type=?")
        fargs.append(entity_type)
    if date_from:
        where.append("substr(t.created_at,1,10)>=?")
        fargs.append(date_from)
    if date_to:
        where.append("substr(t.created_at,1,10)<=?")
        fargs.append(date_to)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with schema.connect() as c:
        total = c.execute("SELECT COUNT(*) n FROM trace_event t" + clause, fargs).fetchone()["n"]
        rows = [dict(r) for r in c.execute(
            "SELECT t.*, u.username, u.display_name FROM trace_event t "
            "LEFT JOIN app_user u ON u.id=t.user_id" + clause +
            " ORDER BY t.id DESC LIMIT ? OFFSET ?", fargs + [limit, offset])]
    for r in rows:
        try:
            r["payload"] = json.loads(r.pop("payload_json") or "{}")
        except Exception:  # noqa: BLE001
            r["payload"] = {}
    return {"items": rows, "total": total}


# ---------------------------------------------------------------- 资产/统计
@router.get("/api/e2/stats")
def stats(admin: dict = Depends(auth.require_admin)):
    schema.init()
    with schema.connect() as c:
        by_class = [dict(r) for r in c.execute(
            "SELECT disease_class, COUNT(*) n FROM diagnosis_record GROUP BY disease_class "
            "ORDER BY n DESC")]
        by_level = [dict(r) for r in c.execute(
            "SELECT warning_level, COUNT(*) n FROM warning_record GROUP BY warning_level")]
        by_source = [dict(r) for r in c.execute(
            "SELECT source, COUNT(*) n FROM (SELECT json_extract('{}','$') AS source)")] if False else []
        packs = [dict(r) for r in c.execute("SELECT * FROM data_pack ORDER BY created_at")]
        n_diag = c.execute("SELECT COUNT(*) n FROM diagnosis_record").fetchone()["n"]
        n_fore = c.execute("SELECT COUNT(*) n FROM forecast_record").fetchone()["n"]
        n_warn = c.execute("SELECT COUNT(*) n FROM warning_record").fetchone()["n"]
        classes = [dict(r) for r in c.execute("SELECT * FROM disease_class")]
    q = {}
    pq = ROOT / "data_v9" / "packs" / "A" / "pack_quality.json"
    if pq.exists():
        q = json.loads(pq.read_text(encoding="utf-8"))
    return {"n_diagnosis": n_diag, "n_forecast": n_fore, "n_warning": n_warn,
            "by_class": by_class, "by_level": by_level, "packs": packs,
            "classes": classes, "pack_quality": q, "by_source": by_source}


@router.get("/api/e2/models")
def models(admin: dict = Depends(auth.require_admin)):
    """06 模型包 + 四作物部署指标（读模型目录 metrics.json，不在前端猜键）。"""
    schema.init()
    with schema.connect() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM model_bundle ORDER BY created_at")]
    summary = []
    for crop in crops.names():      # §14.3：作物清单来自注册表，不写死
        p = ROOT / "models_v9" / f"{crop}_clf" / "metrics.json"
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        summary.append({
            "crop": crop,
            "n_classes": m.get("classes"),
            # 对外唯一口径：纳入类（test n>=10）macro-F1；全类只作附注
            "macro_f1": m.get("deployed_macro_f1_included",
                              m.get("deployed_test_macro_f1", m.get("test_macro_f1"))),
            "macro_f1_all": m.get("deployed_macro_f1_all", m.get("test_macro_f1")),
            "macro_f1_definition": m.get("deployed_metric_definition"),
            "acc": m.get("deployed_test_acc", m.get("test_acc")),
            "n_test": m.get("n_test"),
            "split": "test",
            "raw_macro_f1": m.get("test_macro_f1"),
        })
    return {"items": rows, "metrics_summary": summary}


@router.get("/api/e2/eval/severity")
def eval_severity(admin: dict = Depends(auth.require_admin)):
    p = ROOT.parent / "AI_DOCS" / "reports" / "v9" / "severity_eval.json"
    if not p.exists():
        return {"ok": False, "reason": "severity_eval.json 未生成"}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": type(e).__name__}
    # 主指标来自训练期留出测试（唯一严格留出结果），随响应下发，前端不写死数字
    mp = ROOT / "models_v9" / "severity" / "metrics.json"
    try:
        m = json.loads(mp.read_text(encoding="utf-8"))
        data["test_metrics"] = {k: m.get(k) for k in
                                ("model", "n_train", "n_val", "n_test", "test_acc",
                                 "val_ba_best", "per_disease")}
    except Exception:  # noqa: BLE001
        data["test_metrics"] = None
    # 真值覆盖率的分母取自流水线实际行数，不写死在页面
    runs = _spark_json("pipeline_run.json", [])
    src = next((r for r in runs if r.get("job") == "s1_ingest"), None)
    if src and src.get("rows"):
        data.setdefault("coverage", {})["total_rows"] = src["rows"]
    return {"ok": True, "data": data}


@router.get("/api/e2/eval/risk")
def eval_risk(admin: dict = Depends(auth.require_admin)):
    """06 模型管理：风险模型评估。先给外部泛化证据，再给内部（构造事件拟合）指标。"""
    rep = ROOT.parent / "AI_DOCS" / "reports" / "v9"
    j = None
    try:
        j = json.loads((rep / "risk_model_eval.json").read_text(encoding="utf-8"))
    except Exception:      # noqa: BLE001
        pass
    if j is None:
        return {"ok": False, "reason": "risk_model_eval.json 未生成"}
    ext = {}
    try:
        ext = json.loads((rep / "external_warning_eval.json").read_text(encoding="utf-8"))
    except Exception:      # noqa: BLE001
        ext = {}
    return {
        "ok": True,
        "version": j.get("version"),
        "label_source": j.get("label_source"),
        "circularity_warning": j.get("circularity_warning"),
        "internal_metric_scope": j.get("internal_metric_scope"),
        "internal_test": j.get("test"),
        "external_summary": j.get("external_summary") or (ext.get("summary") or {}),
        "external_cases": ext.get("cases") or {},
    }


@router.get("/api/e2/eval/pr-curve")
def eval_pr_curve(admin: dict = Depends(auth.require_admin), subset: str = "observed"):
    """按口径给出三模型的 PR 曲线点，供 ECharts 直接画。

    数据来自 models_v10/seq/test_scores.npz（真实测试集分数），
    subset=observed|constructed|all；不重训、不补点、不平滑。
    """
    import numpy as np
    from sklearn.metrics import average_precision_score, precision_recall_curve

    if subset not in ("observed", "constructed", "all"):
        raise HTTPException(status_code=400, detail="subset 只支持 observed/constructed/all")
    src = ROOT / "models_v10" / "seq" / "test_scores.npz"
    if not src.exists():
        raise HTTPException(status_code=404, detail="缺少 test_scores.npz")
    z = np.load(src, allow_pickle=True)
    keep = (np.ones(len(z["y"]), dtype=bool) if subset == "all"
            else z["case_type"] == subset)
    y = z["y"][keep].astype(int)
    curves = {}
    for name in ("gbt", "lstm", "tft", "fuse"):
        s = np.asarray(z[f"p_{name}"][keep], dtype=float)
        prec, rec, _ = precision_recall_curve(y, s)
        curves[name] = {
            "precision": [round(float(x), 4) for x in prec],
            "recall": [round(float(x), 4) for x in rec],
            "pr_auc": round(float(average_precision_score(y, s)), 4),
        }
    return {"ok": True, "subset": subset, "n": int(len(y)),
            "pos_rate": round(float(y.mean()), 4), "curves": curves}


@router.get("/api/e2/eval/external")
def eval_external(admin: dict = Depends(auth.require_admin)):
    out: dict = {"ok": True}
    for key, rel in (("external_validation", "data_v9/labels/external_validation.json"),
                     ("feasibility", "data_v9/labels/early_warning_feasibility.json")):
        p = ROOT / rel
        try:
            out[key] = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            out[key] = None
    return out


@router.get("/api/e2/spark")
def spark_jobs(admin: dict = Depends(auth.require_admin)):
    out = []
    for p in sorted((ROOT.parent / "AI_DOCS" / "reports" / "v9").glob("*_meta.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            out.append({"job": p.stem.replace("_meta", ""), "file": p.name,
                        "finished_at": d.get("finished_at"), "elapsed_s": d.get("elapsed_s"),
                        "meta": {k: d[k] for k in ("input_rows", "output_rows", "parity_vs_pack_pct",
                                                   "group_cross_split", "split_counts")
                                 if k in d}})
        except Exception:
            continue
    # 13.3：补运行元数据与 DQ 摘要（读 s12/s4 产出，不重算）
    runs, dq = [], None
    pr = ROOT / "data_v9" / "spark" / "pipeline_run.json"
    if pr.exists():
        try:
            runs = json.loads(pr.read_text(encoding="utf-8"))
        except Exception:
            runs = []
    dqp = ROOT / "data_v9" / "spark" / "dq_report.json"
    if dqp.exists():
        try:
            j = json.loads(dqp.read_text(encoding="utf-8"))
            dq = {"summary": j.get("summary"),
                  "fails": [c for c in j.get("checks", []) if not c.get("pass")]}
        except Exception:
            dq = None
    return {"items": out, "pipeline_run": runs, "dq": dq}


@router.post("/api/e2/admin/shutdown")
def shutdown(admin: dict = Depends(auth.require_admin)):
    """后台管理"关闭服务"：先返回响应，再结束本进程（一键启动脚本可重新拉起）。"""
    log.warning("admin shutdown requested by user=%s pid=%s", admin.get("username"), os.getpid())
    def _die():
        time.sleep(0.8)
        os._exit(0)
    threading.Thread(target=_die, daemon=True).start()
    return {"ok": True, "pid": os.getpid(), "message": "service stopping"}


@router.get("/api/e2/admin/usage")
def usage(admin: dict = Depends(auth.require_admin)):
    """API / 功能用量：识别次数、建议生成次数、用户数。"""
    schema.init()
    with schema.connect() as c:
        n_diag = c.execute("SELECT COUNT(*) n FROM diagnosis_record").fetchone()["n"]
        n_adv = c.execute("SELECT COUNT(*) n FROM advice_record").fetchone()["n"]
        n_user = c.execute("SELECT COUNT(*) n FROM app_user").fetchone()["n"]
        n_kb = c.execute("SELECT COUNT(*) n FROM kb_entry").fetchone()["n"]
        recent = [dict(r) for r in c.execute(
            "SELECT DATE(created_at) d, COUNT(*) n FROM diagnosis_record "
            "GROUP BY DATE(created_at) ORDER BY d DESC LIMIT 7")]
    return {"ok": True, "diagnoses": n_diag, "advices": n_adv,
            "users": n_user, "kb_entries": n_kb, "recent_days": recent}


@router.get("/api/e2/health")
def health():
    # 现行识别链：53 类统一模型（主）+ 作物判别器与四个分作物模型（稻/榴仲裁加分）
    ok = ((ROOT / "models_v9" / "unified_v2" / "model.pt").exists()
          and (ROOT / "models_v9" / "crop_clf" / "model.pt").exists())
    try:
        fc = risk_model.health()
    except Exception as e:      # noqa: BLE001
        fc = {"ok": False, "mode": risk_model.MODE, "error": type(e).__name__}
    spark_master = os.environ.get("CG_SPARK_MASTER", "local[4]")
    java = shutil.which("java")
    return {"ok": True, "model_exported": ok, "forecast": fc, "db": schema.DB.exists(),
            "case_pipeline": _case_on(),
            "axis_version": forecast_warning.AXIS_VERSION,
            "pid": os.getpid(),
            "uptime_s": int(time.time() - _STARTED_TS),
            "spark": {"mode": "local" if str(spark_master).startswith("local") else "remote",
                      "master": spark_master, "java": bool(java),
                      "note": "Spark batch on demand; local[*] is a local virtual cluster"}}


@router.get("/api/e2/packs")
def packs(admin: dict = Depends(auth.require_admin)):
    schema.init()
    with schema.connect() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM data_pack ORDER BY created_at")]
    return {"items": rows}


def _spark_json(name: str, default):
    p = ROOT / "data_v9" / "spark" / name
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def _py(v):
    """numpy 标量转原生；NaN 转 None，避免前端 JSON.parse 拿到 NaN。"""
    if v is None:
        return None
    try:
        if isinstance(v, float) and math.isnan(v):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def _spark_table(name: str, limit: int | None = None, sort_by: str | None = None):
    """只读接口直接读 Spark 三张快照表（data_v9/spark/<name>.parquet）。

    表缺失时回退同名 json（兼容旧批次产物）；两者都不存在则返回空列表。
    """
    d = ROOT / "data_v9" / "spark" / f"{name}.parquet"
    if d.exists():
        try:
            import pandas as pd
            df = pd.read_parquet(d)
            if sort_by and sort_by in df.columns:
                df = df.sort_values(sort_by, ascending=False)
            if limit:
                df = df.head(limit)
            return [{k: _py(v) for k, v in rec.items()} for rec in df.to_dict("records")]
        except Exception:
            pass
    rows = _spark_json(f"{name}.json", [])
    return rows[:limit] if limit else rows


def _batch_info():
    rows = _spark_table("batch_meta", sort_by="started_at")
    return rows[0] if rows else None


@router.get("/api/e2/batches")
def batches(limit: int = Query(20, ge=1, le=200),
            admin: dict = Depends(auth.require_admin)):
    return {"items": _spark_table("batch_meta", limit=limit, sort_by="started_at"),
            "data_until": (_batch_info() or {}).get("finished_at")}


@router.get("/api/e2/risk/regions")
def risk_regions(admin: dict = Depends(auth.require_admin)):
    rows = _spark_table("region_risk_snapshot", sort_by="risk")
    batch = _batch_info() or {}
    return {"items": rows, "total": len(rows), "batch": batch,
            "updated_at": batch.get("finished_at")}


@router.get("/api/e2/risk/objects")
def risk_objects(limit: int = Query(500, ge=1, le=5000),
                 admin: dict = Depends(auth.require_admin)):
    allrows = _spark_table("object_risk", sort_by="p_event")
    # 分档计数来自同一张对象表，只做汇总，不引入新指标
    counts = {"high": 0, "medium": 0, "low": 0}
    for r in allrows:
        b = r.get("band")
        if b in counts:
            counts[b] += 1
    batch = _batch_info() or {}
    return {"items": allrows[:limit], "total": len(allrows), "band_counts": counts,
            "batch": batch, "updated_at": batch.get("finished_at")}

# ---------------------------------------------------------------- 认证
class LoginIn(BaseModel):
    username: str
    password: str


@router.post("/api/e2/auth/login")
def login(body: LoginIn, response: Response):
    u = auth.verify(body.username, body.password)
    if not u:
        raise HTTPException(401, "用户名或密码错误")
    token = auth.new_session(u["id"])
    csrf = secrets.token_urlsafe(24)
    response.set_cookie("cg_token", token, httponly=True, samesite="lax",
                        max_age=auth.SESSION_DAYS * 86400)
    # 双提交 Cookie：前端从 cookie 读 token 写入 X-CSRF-Token，服务端中间件比对
    response.set_cookie("cg_csrf", csrf, httponly=False, samesite="lax",
                        max_age=auth.SESSION_DAYS * 86400)
    return {"ok": True, "user": u, "csrf": csrf}


@router.post("/api/e2/auth/logout")
def logout(response: Response, cg_token: str | None = Cookie(default=None)):
    if cg_token:
        auth.drop_session(cg_token)
    response.delete_cookie("cg_token")
    response.delete_cookie("cg_csrf")
    return {"ok": True}


@router.get("/api/e2/auth/me")
def me(user: dict | None = Depends(auth.current_user)):
    return {"ok": True, "user": user}


# ---------------------------------------------------------------- 用户管理
class UserIn(BaseModel):
    username: str = ""
    password: str | None = None
    role: str = "user"
    display_name: str = ""


class UserPatch(BaseModel):
    """局部更新：未提供的字段不覆盖（尤其 role，避免误降级管理员）。"""
    password: str | None = None
    role: str | None = None
    display_name: str = ""


@router.get("/api/e2/admin/users")
def list_users(admin: dict = Depends(auth.require_admin)):
    with schema.connect() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id,username,role,display_name,status,created_at,last_login "
            "FROM app_user ORDER BY id")]
    return {"ok": True, "items": rows}


@router.post("/api/e2/admin/users")
def add_user(body: UserIn, admin: dict = Depends(auth.require_admin)):
    if not body.username.strip():
        raise HTTPException(400, "用户名不能为空")
    if not body.password or len(body.password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    if body.role not in ("admin", "user"):
        raise HTTPException(400, "角色非法")
    uid = auth.create_user(body.username, body.password, body.role, body.display_name)
    with schema.connect() as c:
        _trace(c, admin["id"], "app_user", uid, "create",
               {"username": body.username, "role": body.role})
    return {"ok": True, "id": uid}


@router.patch("/api/e2/admin/users/{uid}")
def update_user(uid: int, body: UserPatch, admin: dict = Depends(auth.require_admin)):
    with schema.connect() as c:
        u = c.execute("SELECT * FROM app_user WHERE id=?", (uid,)).fetchone()
        if not u:
            raise HTTPException(404, "用户不存在")
        if body.role is not None:
            if body.role not in ("admin", "user"):
                raise HTTPException(400, "角色非法")
            c.execute("UPDATE app_user SET role=? WHERE id=?", (body.role, uid))
        if body.display_name:
            c.execute("UPDATE app_user SET display_name=? WHERE id=?",
                      (body.display_name, uid))
        if body.password:
            import secrets as _s
            salt = _s.token_hex(8)
            c.execute("UPDATE app_user SET password_hash=?,salt=? WHERE id=?",
                      (auth.hash_pw(body.password, salt), salt, uid))
        _trace(c, admin["id"], "app_user", uid, "update",
               {"role": body.role, "display_name": body.display_name,
                "password_changed": bool(body.password)})
    return {"ok": True}


@router.delete("/api/e2/admin/users/{uid}")
def delete_user(uid: int, admin: dict = Depends(auth.require_admin)):
    if uid == admin["id"]:
        raise HTTPException(400, "不能删除当前登录账号")
    with schema.connect() as c:
        c.execute("DELETE FROM session_token WHERE user_id=?", (uid,))
        c.execute("DELETE FROM app_user WHERE id=?", (uid,))
        _trace(c, admin["id"], "app_user", uid, "delete", {})
    return {"ok": True}


# ---------------------------------------------------------------- 智能分析
class AdviceIn(BaseModel):
    diagnosis_id: int


class AnalyzeIn(BaseModel):
    diagnosis_id: int
    question: str = ""


@router.post("/api/e2/analyze")
def analyze_record(body: AnalyzeIn, user: dict = Depends(auth.require_user)):
    """多步分析：记录 → 气象 → 预测 → 知识库 → 文献 → 综合。

    只读已有诊断快照，不重算、不改写风险；文献失败只标记该步失败。
    """
    try:
        return analysis.analyze(body.diagnosis_id, user, (body.question or "").strip() or None)
    except analysis.AnalysisNotFound as e:
        raise HTTPException(404, str(e))


@router.post("/api/e2/analyze/stream")
def analyze_stream(body: AnalyzeIn, user: dict = Depends(auth.require_user)):
    """智能预警流式输出（SSE）：逐段推送判断 + 动作 + 升级信号。"""
    from fastapi.responses import StreamingResponse
    from . import warning_stream
    try:
        gen = warning_stream.stream(body.diagnosis_id, user,
                                    (body.question or "").strip() or None)
    except analysis.AnalysisNotFound as e:
        raise HTTPException(404, str(e))
    return StreamingResponse(gen, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@router.post("/api/e2/advice")
def advice(body: AdviceIn, user: dict = Depends(auth.require_user)):
    """按识别结果 + 两维状态组装 7 段防治建议（只引用真实知识库与建议表）。

    有 CG_LLM_API_KEY 时保留大模型入口；当前实现为规则组装（fallback_used=True）。
    每次生成都写 advice_record（含 sections_json 与 review_days），不改诊断记录。
    """
    schema.init()
    with schema.connect() as c:
        d = c.execute("SELECT * FROM diagnosis_record WHERE id=?",
                      (body.diagnosis_id,)).fetchone()
        if not d:
            raise HTTPException(404, "诊断不存在")
        d = dict(d)
        # 归属校验：匿名记录不可生成建议；普通用户只能操作自己的记录
        if d.get("user_id") is None:
            raise HTTPException(404, "诊断不存在")
        if user.get("role") != "admin" and d.get("user_id") != user["id"]:
            raise HTTPException(404, "诊断不存在")
        old = c.execute("SELECT * FROM advice_record WHERE diagnosis_id=? "
                        "ORDER BY id DESC LIMIT 1", (body.diagnosis_id,)).fetchone()
        if old and old["sections_json"]:
            o = dict(old)
            o["cached"] = True
            try:
                o["citations"] = json.loads(o.pop("citations_json", "[]") or "[]")
            except Exception:  # noqa: BLE001
                o["citations"] = []
            try:
                o["sections"] = json.loads(o.pop("sections_json") or "null")
            except Exception:  # noqa: BLE001
                o["sections"] = None
            return o
        # 旧建议没有分段（sections_json 为 NULL）：向下重建一次并落库，保留历史行
        kb = [dict(r) for r in c.execute(
            "SELECT id,crop,class_code,symptom,prevention,source_ref FROM kb_entry "
            "WHERE class_code=? LIMIT 3", (d["disease_class"],))]
        dc = c.execute("SELECT disease_name FROM disease_class WHERE class_code=?",
                       (d["disease_class"],)).fetchone()
        review_cfg = _review_config(c)

    name = (dc["disease_name"] if dc else "") or d.get("disease_class") or "未判定病种"
    bands = _bands(d)
    risk = _risk_of(d) or {}
    level = risk.get("level") or ""
    base_advice = ""
    if level:      # 无法评估时不给"低等级"建议，避免把不确定说成轻微
        with schema.connect() as c:
            row = c.execute("SELECT advice FROM disease_advice WHERE disease=? AND level=?",
                            (d.get("disease_class"), level)).fetchone()
        base_advice = row["advice"] if row else ""
    source_refs = [k["source_ref"] for k in kb if k.get("source_ref")]
    params_src = ""
    try:
        params, _ = progression._load()
        if d.get("disease_class") in params.index:
            params_src = str(params.loc[d["disease_class"]].get("source") or "")
    except Exception:  # noqa: BLE001
        params_src = ""
    if params_src:
        source_refs.append(params_src)

    state_cn = {"healthy": "健康", "mild": "轻度", "moderate": "中度", "severe": "重度",
                "unknown": "无法判断"}.get(bands["state_band"], "无法判断")
    risk_cn = {"low": "低风险", "attention": "需关注", "high": "较高风险",
               "unassessable": "无法评估"}.get(bands["risk_band"], "无法评估")
    symptom = (kb[0]["symptom"] if kb else "").strip()
    prevention = (kb[0]["prevention"] if kb else "").strip()

    weather = risk.get("weather") or {}
    win = weather.get("window_days")
    risk_line = f"未来 {win} 天风险：{risk_cn}。" if win else f"未来风险：{risk_cn}。"
    if bands["risk_band"] == "unassessable":
        risk_line += "原因：" + REASON_CN.get(bands["risk_reason"] or "", "依据不足") + "。"
    elif bands["risk_state_only"]:
        risk_line += "仅基于当前病害状态，未纳入未来天气。"
    else:
        risk_line += (f"依据：未来 {win} 天平均气温 {weather.get('t_mean')}℃、"
                      f"降雨累计 {weather.get('rain_sum')} 毫米。")

    sections = [
        {"key": "disease", "title": "当前病害解释",
         "body": f"识别结果：{name}。{('典型症状：' + symptom) if symptom else '暂无经核实的症状描述。'}"},
        {"key": "risk", "title": "风险判断说明",
         "body": f"当前病害状态：{state_cn}。{risk_line}"},
        {"key": "now", "title": "现在做",
         "body": base_advice or "暂无经核实的处置建议。"},
        {"key": "next3", "title": "3 天内",
         "body": "暂无分阶段处置资料。"},
        {"key": "day7", "title": "7 天后",
         "body": "暂无分阶段处置资料。"},
        {"key": "caution", "title": "注意事项与升级条件",
         "body": ("按当地登记药剂与安全间隔期使用，施药人员做好防护；"
                  "出现大面积快速扩散、成片枯死或无法判断时，联系当地植保部门复核。" +
                  ((" " + prevention) if prevention else ""))},
        {"key": "sources", "title": "引用来源",
         "body": "；".join(dict.fromkeys([s for s in source_refs if s])) or "暂无经核实的来源。"},
    ]
    content = "\n".join(f"{s['title']}：{s['body']}" for s in sections)
    review_days = None
    if risk.get("ok") and level in REVIEW_KEYS:
        try:
            review_days = int(float(review_cfg.get(REVIEW_KEYS[level])))
        except (TypeError, ValueError):
            review_days = None
    with schema.connect() as c:
        cur = c.execute(
            "INSERT INTO advice_record(diagnosis_id,content,citations_json,"
            "fallback_used,created_by,created_at,sections_json,review_days) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (body.diagnosis_id, content,
             json.dumps([k["id"] for k in kb], ensure_ascii=False), 1,
             user["id"], _now(),
             json.dumps(sections, ensure_ascii=False), review_days))
        aid = cur.lastrowid
    return {"id": aid, "diagnosis_id": body.diagnosis_id, "content": content,
            "sections": sections, "citations": kb, "review_days": review_days,
            "review_due": _review_due(_now(), review_days),
            "fallback_used": True, "cached": False}


# ---------------------------------------------------------------- 知识库
class KbIn(BaseModel):
    crop: str
    class_code: str
    symptom: str = ""
    prevention: str = ""
    source_ref: str = ""


@router.get("/api/e2/kb")
def kb_list(q: str | None = None, admin: dict = Depends(auth.require_admin)):
    schema.init()
    where = ""
    args: list = []
    if q:
        where = " WHERE symptom LIKE ? OR prevention LIKE ? OR class_code LIKE ?"
        args = [f"%{q}%"] * 3
    with schema.connect() as c:
        total = c.execute("SELECT COUNT(*) n FROM kb_entry" + where, args).fetchone()["n"]
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM kb_entry" + where + " ORDER BY id DESC LIMIT 200", args)]
        names = {r["class_code"]: r["disease_name"] for r in c.execute(
            "SELECT class_code,disease_name FROM disease_class")}
    for r in rows:
        # 病种中文名按 class_code 关联；查不到就返回 null，由前端标注"待补"，不猜不译
        r["disease_name"] = names.get(r["class_code"])
    return {"ok": True, "items": rows, "total": total}


@router.post("/api/e2/kb")
def kb_add(body: KbIn, admin: dict = Depends(auth.require_admin)):
    schema.init()
    with schema.connect() as c:
        cur = c.execute(
            "INSERT INTO kb_entry(crop,class_code,symptom,prevention,source_ref,"
            "version,updated_at) VALUES(?,?,?,?,?,?,?)",
            (body.crop, body.class_code, body.symptom, body.prevention,
             body.source_ref, "kb-v1", _now()))
        _trace(c, admin["id"], "kb_entry", cur.lastrowid, "create",
               {"class_code": body.class_code})
    return {"ok": True, "id": cur.lastrowid}


@router.delete("/api/e2/kb/{kid}")
def kb_del(kid: int, admin: dict = Depends(auth.require_admin)):
    with schema.connect() as c:
        c.execute("DELETE FROM kb_entry WHERE id=?", (kid,))
        _trace(c, admin["id"], "kb_entry", kid, "delete", {})
    return {"ok": True}


# ---------------------------------------------------------------- 采集状态
@router.get("/api/e2/collect/status")
def collect_status(admin: dict = Depends(auth.require_admin)):
    runs = []
    p = ROOT / "data_v9" / "spark" / "pipeline_run.json"
    if p.exists():
        try:
            runs = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            runs = []
    ingest = next((r for r in reversed(runs) if r.get("job") == "s1_ingest"), None)
    return {"ok": True,
            "sources": [
                # 批处理源：状态/时间取最近一次 s1_ingest 运行，不写死 idle
                {"key": "public_dataset", "name": "公开数据集接入", "type": "batch",
                 "status": (ingest or {}).get("status") or "not_connected",
                 "last_run": (ingest or {}).get("updated_at")},
                # 气象源为按需调用（诊断时抓取），没有常驻采集器
                {"key": "weather_now", "name": "气象数据按需获取", "type": "on_demand",
                 "status": "on_demand", "last_run": None},
            ],
            "runs": runs}
