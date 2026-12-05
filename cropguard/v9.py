# -*- coding: utf-8 -*-
"""v9 推理链：53 类识别 → 严重度（按尺度分头）→ 30 天风险 → 建议 → 落库。

和 v4 链路的区别
----------------
- 识别：`models_v9/unified_v2/model.pt`（53 类，2026-11-23 训练；Vinh Long 的
  10 个 `xd_*` 类不在 softmax 内，按跨域留出处理），带温度校准与 Mahalanobis 分诊。
- 严重度：`models_v9/severity_v2/<scale>/`，三套尺度各自独立，**不合并成一个序数**：
    rice_expert_0_1_3 / bracol_0_4 / rocole_rust_1_4
  香蕉、榴莲、水稻害虫没有已发表严重度尺度 → 返回 not_assessable，不猜。
- 风险：`models_v9/warning_v2/gbt.pkl`，30 天事件定义（未来 30 天内首次越过 theta）；
  单张上传没有历史序列，所以 n_obs=1、slope=0，序列位置用当日气象窗口补齐，
  这一点在返回值的 `risk_time_basis` 与 `inputs` 里写明，不假装有时序。
- 气象：`data_v9/weather/site_daily.parquet`（ERA5，逐行 source 可查）按国家/省份映射站点。

所有阈值与映射都是模块级常量或纯函数，便于单测；不做运行期猜测。
"""
from __future__ import annotations

import json
import math
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import config, store

ROOT = Path(config.ROOT)
V9 = Path(ROOT / "models_v9")
UNI = V9 / "unified_v2"
SEV = V9 / "severity_v2"
WARN = V9 / "warning_v2"
LABELS = ROOT / "data_v9" / "labels"
WEATHER = ROOT / "data_v9" / "weather" / "site_daily.parquet"

MODEL_VERSION = "v9.2-53cls"

# 严重度头与类别的对应（只有这些类有 L1 专家/数据集标签）
SEV_HEADS = {
    "rice_healthy": ["rice_expert_0_1_3"],
    "rice_blast": ["rice_expert_0_1_3"],
    "rice_bacterial_leaf_blight": ["rice_expert_0_1_3"],
    "rice_brown_spot": ["rice_expert_0_1_3"],
    "rice_tungro": ["rice_expert_0_1_3"],
    "coffee_healthy": ["bracol_0_4"],
    "coffee_phoma": ["bracol_0_4"],
    "coffee_cercospora": ["bracol_0_4"],
    "coffee_mixed_stress": ["bracol_0_4"],
    # rust 两套尺度并存：0-4 与 1-4 不可互换，两个都出，各带尺度名
    "coffee_rust": ["bracol_0_4", "rocole_rust_1_4"],
}
NO_SEVERITY_REASON = {
    "banana": "香蕉没有已发表的严重度尺度（仅病/健二分类）",
    "durian": "榴莲没有已发表的严重度尺度（仅病/健多分类）",
    "rice_pest": "水稻害虫是虫口/危害等级，不属于病斑严重度尺度",
    "coffee_pest": "咖啡虫害（潜叶蛾）不进入病斑严重度表",
    "unknown": "该类别没有对应的严重度头",
}
PEST_CLASSES = {"coffee_leaf_miner", "rice_bph", "rice_green_leafhopper",
                "rice_leaf_folder", "rice_rice_bug", "rice_stem_borer",
                "rice_whorl_maggot", "rbb_female", "rbb_male", "wsb_female", "wsb_male"}

# country/province → 气象站点（站点是情景，不是 GPS）
SITE_BY_COUNTRY = {
    "PH": "rice_ph_midsayap", "ID": "rice_id_java", "VN": "rice_vn_cantho",
    "BD": "rice_bd_gazipur", "IN": "rice_in_odisha", "MY": "durian_my_sabah",
    "TH": "durian_iot_th", "CO": "coffee_co_caldas", "BR": "coffee_br_minas",
}
DURIAN_SITE = {"VN": "durian_vn_tiengiang", "MY": "durian_my_sabah", "TH": "durian_iot_th"}
COFFEE_SITE = {"CO": "coffee_co_caldas", "BR": "coffee_br_minas"}
RISK_BANDS = [(0.20, "low"), (0.50, "medium"), (1.01, "high")]

_LOCK = threading.Lock()
_STATE: dict = {}


# ------------------------------------------------------------------ 纯函数
def risk_band(p: float) -> str:
    for edge, name in RISK_BANDS:
        if p < edge:
            return name
    return "high"


def favour(t: float, rh: float, rain: float) -> float:
    """与构造标签/训练集完全一致的日适宜度（0..1）。"""
    temp_suit = math.exp(-((t - 26.0) / 6.0) ** 2)
    wet = min(max((rh - 75.0) / 25.0, 0.0), 1.0)
    rain_b = min(max(rain / 10.0, 0.0), 1.0)
    return min(max(0.55 * temp_suit + 0.30 * wet + 0.15 * rain_b, 0.0), 1.0)


def window_features(site_df: pd.DataFrame, end: pd.Timestamp, days: int = 30) -> dict:
    d = site_df["date"].to_numpy()
    i = int(np.searchsorted(d, np.datetime64(end), side="right"))
    # 末尾 days 个日值（含 end 当天），与训练侧 window_feats 同一口径
    j = max(0, i - days)
    if i <= j:
        return {"f_mean": float("nan"), "rain_sum": 0.0, "rh_mean": float("nan"),
                "t_mean": float("nan"), "n_days": 0, "start": None, "end": str(end.date())}
    sl = site_df.iloc[j:i]
    return {"f_mean": float(sl["f"].mean()),
            "rain_sum": float(sl["rain"].fillna(0).sum()),
            "rh_mean": float(sl["rh2m"].mean()),
            "t_mean": float(sl["t2m"].mean()),
            "n_days": int(len(sl)),
            "start": str(pd.Timestamp(sl["date"].iloc[0]).date()),
            "end": str(pd.Timestamp(sl["date"].iloc[-1]).date())}


def advice_for(cls: str, band: str, sev_label: str | None) -> list[str]:
    base = {
        "high": ["3 天内巡田复核病株率与病斑扩展", "按当地登记药剂处置并记录用药",
                 "同地块周边 50 m 加设观察点"],
        "medium": ["7 天内复查一次，重点看新叶", "降低田间湿度：排水、通风、避免傍晚灌水",
                   "记录发病中心位置"],
        "low": ["按常规周巡继续观察", "保持记录，出现新病斑再上报"],
    }[band]
    if sev_label in ("level_3", "level_4"):
        base = ["当前表现已达重度：" + base[0]] + base[1:]
    return base[:3]


# ------------------------------------------------------------------ 模型
def _build_resnet18(n_cls: int):
    import torch.nn as nn
    from torchvision.models import resnet18
    m = resnet18(weights=None)
    m.fc = nn.Linear(m.fc.in_features, n_cls)
    return m


def _features(model, x):
    f = model.maxpool(model.relu(model.bn1(model.conv1(x))))
    f = model.layer4(model.layer3(model.layer2(model.layer1(f))))
    return model.avgpool(f).flatten(1)


def _load_unified():
    import torch
    ck = torch.load(UNI / "model.pt", map_location="cpu", weights_only=False)
    classes = ck["classes"]
    model = _build_resnet18(len(classes))
    model.load_state_dict(ck["state_dict"])
    model.eval()
    cal_path = UNI / "calibration.json"
    cal = (json.loads(cal_path.read_text(encoding="utf-8"))
           if cal_path.exists() else {})
    size = 192
    return {"model": model, "classes": classes, "T": float(cal.get("temperature", 1.0)),
            "tau": float(cal.get("ood_tau", 1e9)), "size": size,
            "arch": ck.get("arch", "resnet18")}


def _load_severity(scale: str):
    import torch
    d = SEV / scale
    if not (d / "model.pt").exists():
        return None
    ck = torch.load(d / "model.pt", map_location="cpu", weights_only=False)
    model = _build_resnet18(len(ck["classes"]))
    model.load_state_dict(ck["state_dict"])
    model.eval()
    cal_path = d / "calibration.json"
    cal = json.loads(cal_path.read_text(encoding="utf-8")) if cal_path.exists() else {}
    return {"model": model, "classes": ck["classes"], "levels": ck["levels"],
            "T": float(cal.get("temperature", 1.0)), "scale": scale,
            "size": int(ck.get("size", 160))}


def _load_warning():
    import pickle
    p = WARN / "gbt.pkl"
    if not p.exists():
        return None
    with p.open("rb") as f:
        blob = pickle.load(f)
    theta = {}
    ce = LABELS / "constructed_events.parquet"
    if ce.exists():
        d = pd.read_parquet(ce, columns=["class", "theta"])
        theta = d.groupby("class")["theta"].median().to_dict()
    return {"model": blob["model"], "spec": blob["spec"], "numeric": blob["numeric"],
            "theta": theta, "theta_default": float(np.median(list(theta.values())))
            if theta else 0.15}


def _weather():
    if not WEATHER.exists():
        return {}
    w = pd.read_parquet(WEATHER)
    out = {}
    for site, g in w.groupby("site"):
        g = g.sort_values("date").reset_index(drop=True)
        g["f"] = [favour(t, rh, r) for t, rh, r in
                  zip(g["t2m"].to_numpy(float), g["rh2m"].to_numpy(float),
                      g["rain"].fillna(0).to_numpy(float))]
        out[site] = g
    return out


def state() -> dict:
    with _LOCK:
        if _STATE:
            return _STATE
        if not (UNI / "model.pt").exists():
            raise RuntimeError(f"缺少识别模型：{UNI / 'model.pt'}")
        _STATE["uni"] = _load_unified()
        _STATE["sev"] = {s: m for s in ("rice_expert_0_1_3", "bracol_0_4", "rocole_rust_1_4")
                         if (m := _load_severity(s))}
        _STATE["warn"] = _load_warning()
        _STATE["weather"] = _weather()
        _STATE["ood"] = None
        ood_path = UNI / "ood.npz"
        if ood_path.exists():
            z = np.load(ood_path)
            _STATE["ood"] = {"mu": z["mu"], "inv": z["inv"]}
            _STATE["uni"]["tau"] = float(z["tau"]) if "tau" in z else _STATE["uni"]["tau"]
        return _STATE


def _label_rows() -> int | None:
    if "label_rows" in _STATE:
        return _STATE["label_rows"]
    n = None
    p = LABELS / "final_labels.parquet"
    if p.exists():
        n = int(pd.read_parquet(p, columns=["image_id"]).shape[0])
    _STATE["label_rows"] = n
    return n


def model_info() -> dict:
    try:
        st = state()
    except Exception as exc:  # noqa: BLE001
        return {"ready": False, "error": str(exc), "models_dir": str(V9)}
    return {
        "ready": True, "model_version": MODEL_VERSION,
        "classes": len(st["uni"]["classes"]),
        "class_order": st["uni"]["classes"],
        "temperature": st["uni"]["T"], "ood_tau": st["uni"]["tau"],
        "severity_scales": {s: {"levels": v["levels"], "classes": v["classes"]}
                            for s, v in st["sev"].items()},
        "warning": {"available": st["warn"] is not None,
                    "features": st["warn"]["numeric"] if st["warn"] else []},
        "weather_sites": sorted(st["weather"]),
        "label_rows": _label_rows(),
    }


# ------------------------------------------------------------------ 推理
def _tf(size: int):
    from torchvision import transforms
    return transforms.Compose([transforms.Resize(int(size * 256 / 224)),
                               transforms.CenterCrop(size), transforms.ToTensor(),
                               transforms.Normalize([0.485, 0.456, 0.406],
                                                    [0.229, 0.224, 0.225])])


def _prob(entry: dict, img) -> tuple[np.ndarray, np.ndarray]:
    """返回 (校准后概率, 倒数第二层特征向量)。"""
    import torch
    x = _tf(entry["size"])(img).unsqueeze(0)
    with torch.no_grad():
        logits = entry["model"](x)
        probs = torch.softmax(logits / max(entry["T"], 1e-3), 1)[0].numpy()
        feats = _features(entry["model"], x)[0].numpy()
    return probs, feats


def _ood_distance(feats: np.ndarray, probs: np.ndarray) -> float | None:
    """Mahalanobis 距离；协方差未落盘时返回 None（不拿范数冒充距离）。"""
    ood = _STATE.get("ood")
    if not ood:
        return None
    c = int(np.argmax(probs))
    r = feats - ood["mu"][c]
    return float(np.sqrt(max(r @ ood["inv"] @ r, 0.0)))


def recognise(img) -> dict:
    st = state()["uni"]
    probs, feats = _prob(st, img)
    order = np.argsort(-probs)[:5]
    top = [{"class": st["classes"][i], "p": round(float(probs[i]), 4)} for i in order]
    conf = float(probs[order[0]])
    dist = _ood_distance(feats, probs)
    tau = st["tau"]
    if dist is None:
        triage = "auto" if conf >= 0.80 else ("review" if conf >= 0.50 else "reject")
    elif conf >= 0.80 and dist <= tau:
        triage = "auto"
    elif conf >= 0.50:
        triage = "review"
    else:
        triage = "reject"
    return {"class": top[0]["class"], "conf": round(conf, 4), "top5": top,
            "triage": triage, "temperature": st["T"],
            "ood_distance": None if dist is None else round(dist, 3),
            "ood_tau": tau}


def severity_of(cls: str, crop: str, img) -> dict:
    scales = SEV_HEADS.get(cls)
    if not scales:
        reason_key = ("rice_pest" if cls in PEST_CLASSES and crop == "rice" else
                      "coffee_pest" if cls in PEST_CLASSES and crop == "coffee" else
                      crop if crop in ("banana", "durian") else "unknown")
        return {"status": "not_assessable", "reason": NO_SEVERITY_REASON[reason_key],
                "readouts": []}
    out = []
    for scale in scales:
        h = state()["sev"].get(scale)
        if not h:
            continue
        probs, _ = _prob(h, img)
        i = int(np.argmax(probs))
        out.append({"scale": scale, "level": h["levels"][i],
                    "level_label": h["classes"][i],
                    "p": round(float(probs[i]), 4),
                    "distribution": {c: round(float(p), 4) for c, p in zip(h["classes"], probs)}})
    return {"status": "assessed" if out else "not_assessable",
            "reason": None if out else NO_SEVERITY_REASON["unknown"], "readouts": out}


def _site_for(crop: str, country: str) -> str:
    c = (country or "").upper()
    if crop == "durian":
        return DURIAN_SITE.get(c, "durian_my_sabah")
    if crop == "coffee":
        return COFFEE_SITE.get(c, "coffee_co_caldas")
    return SITE_BY_COUNTRY.get(c, "rice_ph_midsayap")


def risk_of(cls: str, crop: str, severity: dict, country: str, today: str | None = None) -> dict:
    st = state()
    w = st["warn"]
    if w is None:
        return {"available": False, "reason": "预警模型未就绪"}
    site = _site_for(crop, country)
    series = st["weather"].get(site)
    if series is None:
        return {"available": False, "reason": f"没有站点气象：{site}"}
    end = pd.Timestamp(today) if today else pd.Timestamp(series["date"].iloc[-1])
    end = min(end, pd.Timestamp(series["date"].iloc[-1]))
    win = window_features(series, end)

    theta = float(w["theta"].get(cls, w["theta_default"]))
    readout = (severity.get("readouts") or [None])[0]
    if readout is None:
        # 无严重度头：用 0.3 的保守先验，并在 inputs 里标 sev_source
        sev_now, sev_source = 0.30, "prior_0.30(no_severity_head)"
    else:
        denom = {"rice_expert_0_1_3": 3.0, "bracol_0_4": 4.0,
                 "rocole_rust_1_4": 4.0}.get(readout["scale"], 4.0)
        sev_now = float(readout["level"]) / denom
        sev_source = f"{readout['scale']}:{readout['level_label']}"
    gap = max(theta - sev_now, 0.0)
    feats = {
        "sev_now": sev_now, "sev_slope": 0.0, "n_obs": 1.0,
        "gap_ratio": min(gap / max(theta, 1e-6), 1.0), "horizon_days": 30.0,
        "w_f_mean": win["f_mean"], "w_rain_sum": win["rain_sum"],
        "w_rh_mean": win["rh_mean"], "w_t_mean": win["t_mean"],
        "seq_sev_mean": sev_now, "seq_sev_max": sev_now,
        "seq_f_mean": win["f_mean"], "seq_rain_sum": win["rain_sum"],
    }
    X = [float(feats.get(name, 0.0) or 0.0) for name in w["numeric"]]
    for c in ("crop", "class"):
        for v in w["spec"][c]:
            X.append(1.0 if (crop if c == "crop" else cls) == v else 0.0)
    p = float(w["model"].predict_proba(np.asarray([X], dtype=float))[0, 1])
    band = risk_band(p)
    return {"available": True, "p_event_30d": round(p, 4), "band": band,
            "threshold_event": theta, "weather_site": site,
            "weather_window": win, "inputs": {**feats, "sev_source": sev_source},
            "risk_time_basis": "current_snapshot_no_history",
            "note": "单张上传没有历史序列，n_obs=1、slope=0；气象为当日向前 30 天站点窗口"}


def assess(img, declared_crop: str = "", country: str = "", province: str = "",
           today: str | None = None) -> dict:
    rec = recognise(img)
    cls = rec["class"]
    crop = cls.split("_")[0] if "_" in cls else (declared_crop or "unknown")
    if crop not in ("rice", "durian", "coffee", "banana"):
        crop = declared_crop or "unknown"
    sev = severity_of(cls, crop, img)
    risk = risk_of(cls, crop, sev, country, today)
    band = risk.get("band", "low") if risk.get("available") else "unknown"
    return {
        "model_version": MODEL_VERSION,
        "crop": crop, "class": cls, "confidence": rec["conf"],
        "triage": rec["triage"], "top5": rec["top5"],
        "severity": sev,
        "risk": risk,
        "advice": advice_for(cls, band if band != "unknown" else "low",
                             sev["readouts"][0]["level_label"] if sev["readouts"] else None),
        "evidence_level": ("L1 专家/数据集严重度" if sev["status"] == "assessed"
                           else "仅识别，无严重度标签"),
        "region": {"country": country.upper() if country else None,
                   "province": province or None},
    }


# ------------------------------------------------------------------ 落库
SCHEMA = """
CREATE TABLE IF NOT EXISTS v9_diagnoses(
  id TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  actor TEXT,
  crop TEXT, class TEXT, conf REAL, triage TEXT,
  severity_status TEXT, severity_scale TEXT, severity_level REAL,
  p_event REAL, risk_band TEXT,
  weather_site TEXT,
  image_path TEXT,
  advice_json TEXT,
  record_json TEXT,
  model_version TEXT
);
CREATE INDEX IF NOT EXISTS idx_v9_ts ON v9_diagnoses(ts DESC);
"""


def ensure_table() -> None:
    with store.conn() as c:
        c.executescript(SCHEMA)


def save(result: dict, actor: str | None, image_path: str | None) -> str:
    ensure_table()
    rid = "V9-" + datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:5]
    sev = result.get("severity") or {}
    r0 = (sev.get("readouts") or [{}])[0]
    risk = result.get("risk") or {}
    with store.conn() as c:
        c.execute(
            "INSERT INTO v9_diagnoses(id,ts,actor,crop,class,conf,triage,severity_status,"
            "severity_scale,severity_level,p_event,risk_band,weather_site,image_path,"
            "advice_json,record_json,model_version) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, datetime.now().isoformat(timespec="seconds"), actor,
             result.get("crop"), result.get("class"), result.get("confidence"),
             result.get("triage"), sev.get("status"), r0.get("scale"), r0.get("level"),
             risk.get("p_event_30d"), risk.get("band"), risk.get("weather_site"),
             image_path, json.dumps(result.get("advice") or [], ensure_ascii=False),
             json.dumps(result, ensure_ascii=False, default=str), MODEL_VERSION))
    return rid


def recent(limit: int = 20) -> list[dict]:
    ensure_table()
    with store.conn() as c:
        rows = c.execute(
            "SELECT id,ts,actor,crop,class,conf,triage,severity_status,severity_scale,"
            "severity_level,p_event,risk_band,weather_site,image_path FROM v9_diagnoses "
            "ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
