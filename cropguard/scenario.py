# -*- coding: utf-8 -*-
"""场景化气象链路：场景配置 → 模拟气象采集 → 样本关联 → 气象特征。

为什么要场景
------------
公开病虫害数据集（RiceLeafDiseaseBD、榴莲叶片、火龙果）只有图片和类别标签，
没有可靠的拍摄时间与田间坐标。硬说"这就是东盟某地块某天的实况"是伪造。

因此这里的做法是**显式配置假设**：
  scenario = 地点（模拟）+ 时间窗（模拟）+ 数据集（真实公开）+ 天气情景（模拟）
所有模拟字段带 `scenario_assumption` 与 `source='synthetic'`，前端和报告里
必须显示为"模拟场景"，不得当成真实田间发生事实。

与运行时气象链路（cropguard/suitability.py）的区别
------------------------------------------------
  本模块：历史/场景窗口 → 训练与演示数据（source=synthetic, qualification=simulation）
  运行时：试点地块未来 3 天 → 环境适宜性 advisory（真实 Open-Meteo 或缓存）

两条链路共用"温湿雨"字段语义，但时间语义不同：这里都是已发生的假设窗口，
不是当时真实发布的预报，也不进入正式病害预警队列。

幂等
----
气象记录主键 = scenario_id + 小时时间戳；重复采集是 UPSERT，不会产生重复行。
随机数由 sha256(scenario|date|hour|seed) 得到，跨进程可复现。
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import config, store

RULE_VERSION = "wxsim-v1.0"
FEATURE_VERSION = "wxfeat-v1.0"
SOURCE = "synthetic"
DATA_STATUS = "simulated"
DEFAULT_WINDOWS = (3, 7, 14)

# ---------------------------------------------------------------- 真实公开数据集
# 只登记本机确实存在、且带原始类别标签的公开数据集；路径不存在时按不可用处理。
DATASETS = {
    "riceleafbd": {
        "name": "RiceLeafDiseaseBD（孟加拉水稻叶片 6 类）",
        "manifest": "data/external/samples/riceleafbd_manifest.json",
        "crop": "rice", "disease": "blast",
        "positive_classes": ("Blast",),
        "label_map": {"Blast": ("blast", 1), "Brown spot": ("brown_spot", 1),
                      "Leaf smut": ("leaf_smut", 1), "Rice Tungro": ("tungro", 1),
                      "Sheath blight": ("sheath_blight", 1), "Healthy": ("healthy", 0)},
        "source_note": "来源：RiceLeafDiseaseBD（孟加拉采集）",
        "license": "公开研究数据集（引用原始发布）",
    },
    "durian_v5": {
        "name": "Durian Leaf（榴莲叶片 6 类）",
        "manifest": "data/external/samples/durian_v5_manifest.json",
        "crop": "durian", "disease": "anthracnose",
        "positive_classes": ("Leaf_Colletotrichum",),
        "label_map": {"Leaf_Algal": ("algal_leaf_spot", 1),
                      "Leaf_Blight": ("leaf_blight", 1),
                      "Leaf_Colletotrichum": ("anthracnose", 1),
                      "Leaf_Healthy": ("healthy", 0),
                      "Leaf_Phomopsis": ("phomopsis", 1),
                      "Leaf_Rhizoctonia": ("rhizoctonia", 1)},
        "source_note": "来源：公开叶片病害数据集",
        "license": "公开研究数据集（引用原始发布）",
    },
    "dragonfruit": {
        "name": "Dragon Fruit（火龙果叶/果 4 类）",
        "manifest": "data/external/samples/dragonfruit_manifest.json",
        "crop": "dragonfruit", "disease": "fruit_rot",
        "positive_classes": ("Bad fruit", "Bad leaf"),
        "label_map": {"Bad fruit": ("fruit_rot", 1), "Bad leaf": ("leaf_spot", 1),
                      "Good fruit": ("healthy", 0), "Good leaf": ("healthy", 0)},
        "source_note": "来源：公开叶片病害数据集",
        "license": "公开研究数据集（引用原始发布）",
    },
}

# ---------------------------------------------------------------- 天气情景
# 参数是"情景设定"，不是拟合结果；用于生成可复现的模拟序列。
REGIMES = {
    "hot_humid": {
        "label": "高温高湿（利于稻瘟病）",
        "tmean": 27.5, "amp": 4.0, "rh_base": 88.0, "rh_swing": 8.0,
        "rain_prob": 0.35, "rain_mm": 3.0, "wind": 2.0,
    },
    "continuous_rain": {
        "label": "连续降雨（叶面长期湿润）",
        "tmean": 25.5, "amp": 2.5, "rh_base": 94.0, "rh_swing": 5.0,
        "rain_prob": 0.85, "rain_mm": 8.0, "wind": 3.0,
    },
    "normal": {
        "label": "常年同期（对照）",
        "tmean": 28.5, "amp": 5.0, "rh_base": 78.0, "rh_swing": 12.0,
        "rain_prob": 0.20, "rain_mm": 2.0, "wind": 2.5,
    },
    "dry_spell": {
        "label": "少雨低湿（不利）",
        "tmean": 31.0, "amp": 6.0, "rh_base": 62.0, "rh_swing": 14.0,
        "rain_prob": 0.03, "rain_mm": 0.5, "wind": 4.0,
    },
    "cool_wet": {
        "label": "低温湿润",
        "tmean": 22.0, "amp": 3.0, "rh_base": 92.0, "rh_swing": 6.0,
        "rain_prob": 0.60, "rain_mm": 4.0, "wind": 2.0,
    },
}

# 病害专属特征窗口（稻瘟病：侵染前 3/7/14 天）
TEMP_LO, TEMP_HI, RH_HI = 20.0, 28.0, 90.0
HIGH_HUMID_HOURS_DAY = 12
# 样本假设发生日的确定性种子：分配与关联必须用同一个，否则标签与特征对不上
SAMPLE_SEED = 42
# 模拟发生标签的生成窗口（天）：标签只在固定窗口生成一次，其他窗口只换特征视图
LABEL_WINDOW = 7


# ---------------------------------------------------------------- 工具
def _u(*parts) -> float:
    """确定性均匀分布 [0,1)：同参数跨进程同结果，保证重复采集幂等。"""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    return int.from_bytes(h[:8], "big") / float(1 << 64)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _parse(d) -> date:
    if isinstance(d, date):
        return d
    return date.fromisoformat(str(d)[:10])


def _daterange(start: date, end: date):
    cur = start
    while cur <= end:
        yield cur
        cur += timedelta(days=1)


# ---------------------------------------------------------------- 数据集读取
def dataset_samples(dataset_id: str) -> list[dict]:
    """读取公开数据集的样本清单（真实图片 + 原始类别标签）。

    返回统一结构；标签只做"病害/健康"的二元映射，同时保留原始类别名。
    """
    meta = DATASETS.get(dataset_id)
    if not meta:
        raise ValueError(f"未知数据集 {dataset_id}")
    path = Path(config.ROOT) / meta["manifest"]
    if not path.exists():
        raise FileNotFoundError(f"数据集清单不存在：{meta['manifest']}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    files = raw.get("files") or []
    out = []
    for f in files:
        rel = str(f.get("name") or "")
        parts = Path(rel).parts
        cls = parts[-2] if len(parts) >= 2 else Path(rel).stem
        mapped = meta["label_map"].get(cls)
        if not mapped:
            continue
        disease_key, label = mapped
        img = Path(config.ROOT) / str(f.get("path") or "")
        out.append({
            "sample_id": f"{dataset_id}:{rel}",
            "dataset_id": dataset_id,
            "image_path": str(img),
            "image_rel": rel,
            "image_label": cls,
            "label_key": disease_key,
            "label": int(label),
            "crop": meta["crop"],
            "bytes": f.get("bytes"),
        })
    return out


def dataset_summary(dataset_id: str) -> dict:
    meta = DATASETS.get(dataset_id) or {}
    path = Path(config.ROOT) / (meta.get("manifest") or "")
    n, by_class, available = 0, {}, False
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            by_class = raw.get("by_class") or {}
            n = int(raw.get("n") or 0)
            available = True
        except Exception:
            available = False
    return {"dataset_id": dataset_id, "name": meta.get("name"),
            "crop": meta.get("crop"), "disease": meta.get("disease"),
            "manifest": meta.get("manifest"), "available": available,
            "n_images": n, "by_class": by_class,
            "source_note": meta.get("source_note"), "license": meta.get("license")}


def list_datasets() -> list[dict]:
    return [dataset_summary(k) for k in DATASETS]


# ---------------------------------------------------------------- 场景 CRUD
def create_scenario(d: dict) -> dict:
    sid = (d.get("scenario_id") or "").strip() or (
        "SC-" + datetime.now().strftime("%Y%m%d%H%M%S"))
    crop = (d.get("crop") or "rice").strip()
    disease = (d.get("disease") or ("blast" if crop == "rice" else "anthracnose")).strip()
    regime = (d.get("weather_regime") or "normal").strip()
    if regime not in REGIMES:
        raise ValueError(f"未知天气情景：{regime}")
    start = _parse(d.get("assumed_start_date") or (date.today() - timedelta(days=30)))
    end = _parse(d.get("assumed_end_date") or (date.today() - timedelta(days=1)))
    if end < start:
        raise ValueError("结束日期不能早于开始日期")
    if (end - start).days > 400:
        raise ValueError("场景时间跨度上限 400 天")
    row = {
        "scenario_id": sid,
        "scenario_name": (d.get("scenario_name") or sid).strip(),
        "crop": crop, "disease": disease,
        "location_country": d.get("location_country") or "VN",
        "location_province": d.get("location_province") or "long_an_vn",
        "county": d.get("county"),
        "latitude": float(d.get("latitude") if d.get("latitude") is not None else 10.53),
        "longitude": float(d.get("longitude") if d.get("longitude") is not None else 106.41),
        "assumed_start_date": start.isoformat(),
        "assumed_end_date": end.isoformat(),
        "dataset_id": d.get("dataset_id") or "riceleafbd",
        "scenario_assumption": d.get("scenario_assumption") or (
            "地点与时间为配置假设；图片来自公开数据集，不代表该地块真实发生"),
        "weather_regime": regime,
        "label_mode": d.get("label_mode") or "simulated_label",
        "qualification": "simulation",
        "created_ts": _now(), "created_by": d.get("created_by") or "system",
    }
    with store.conn() as c:
        c.execute("""INSERT INTO scenarios(scenario_id,scenario_name,crop,disease,
                     location_country,location_province,county,latitude,longitude,
                     assumed_start_date,assumed_end_date,dataset_id,scenario_assumption,
                     weather_regime,label_mode,qualification,created_ts,created_by)
                     VALUES(:scenario_id,:scenario_name,:crop,:disease,:location_country,
                     :location_province,:county,:latitude,:longitude,:assumed_start_date,
                     :assumed_end_date,:dataset_id,:scenario_assumption,:weather_regime,
                     :label_mode,:qualification,:created_ts,:created_by)
                     ON CONFLICT(scenario_id) DO UPDATE SET
                     scenario_name=excluded.scenario_name, crop=excluded.crop,
                     disease=excluded.disease, location_country=excluded.location_country,
                     location_province=excluded.location_province, county=excluded.county,
                     latitude=excluded.latitude, longitude=excluded.longitude,
                     assumed_start_date=excluded.assumed_start_date,
                     assumed_end_date=excluded.assumed_end_date,
                     dataset_id=excluded.dataset_id,
                     scenario_assumption=excluded.scenario_assumption,
                     weather_regime=excluded.weather_regime,
                     label_mode=excluded.label_mode""", row)
    return get_scenario(sid)


def get_scenario(sid: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM scenarios WHERE scenario_id=?", (sid,)).fetchone()
    return dict(r) if r else None


def list_scenarios() -> list[dict]:
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM scenarios ORDER BY created_ts DESC, scenario_id")]
        counts = {r["scenario_id"]: int(r["n"]) for r in c.execute(
            "SELECT scenario_id,COUNT(*) n FROM weather_records GROUP BY scenario_id")}
        samples = {r["scenario_id"]: int(r["n"]) for r in c.execute(
            "SELECT scenario_id,COUNT(*) n FROM scenario_samples GROUP BY scenario_id")}
        feat = {r["scenario_id"]: int(r["n"]) for r in c.execute(
            "SELECT scenario_id,COUNT(*) n FROM weather_features GROUP BY scenario_id")}
    for r in rows:
        r["n_weather"] = counts.get(r["scenario_id"], 0)
        r["n_samples"] = samples.get(r["scenario_id"], 0)
        r["n_features"] = feat.get(r["scenario_id"], 0)
        r["regime_label"] = (REGIMES.get(r.get("weather_regime") or "") or {}).get("label")
    return rows


def scenario_delete(sid: str) -> None:
    with store.conn() as c:
        for t in ("weather_records", "weather_features", "sample_weather",
                  "scenario_samples", "scenarios"):
            c.execute(f"DELETE FROM {t} WHERE scenario_id=?", (sid,))


def init_defaults() -> dict:
    """首次启动建一个 V1 默认场景：水稻稻瘟病 + 越南 Long An + 近 30 天假设窗口。

    只在 scenarios 为空时插入，不覆盖已有配置。
    """
    with store.conn() as c:
        n = c.execute("SELECT COUNT(*) FROM scenarios").fetchone()[0]
    if n:
        return {"created": False, "n_scenarios": n}
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=29)
    sc = create_scenario({
        "scenario_id": "SC-RICE-BLAST-LA",
        "scenario_name": "水稻稻瘟病 · 隆安试点",
        "crop": "rice", "disease": "blast",
        "location_country": "VN", "location_province": "long_an_vn",
        "county": "tan_an", "latitude": 10.53, "longitude": 106.41,
        "assumed_start_date": start.isoformat(), "assumed_end_date": end.isoformat(),
        "dataset_id": "riceleafbd", "weather_regime": "hot_humid",
        "scenario_assumption": ("地点与时间均为配置假设；图片来自 RiceLeafDiseaseBD "
                               "公开数据集（采集国孟加拉），不代表隆安田间真实发生"),
        "created_by": "system",
    })
    return {"created": True, "scenario_id": sc["scenario_id"]}


# ---------------------------------------------------------------- 气象生成
def generate_hourly(scenario: dict, regime: str | None = None,
                    seed: int = 42) -> list[dict]:
    """按情景参数生成逐小时气象（确定性）。

    温度：日均值 + 日振幅的正弦（峰值 14 时）；湿度与温度反相；
    降水：按小时命中概率 + 强度，同日湿润日再叠加（模拟连续性）。
    """
    regime = regime or scenario.get("weather_regime") or "normal"
    p = REGIMES.get(regime)
    if not p:
        raise ValueError(f"未知天气情景：{regime}")
    sid = scenario["scenario_id"]
    start = _parse(scenario["assumed_start_date"])
    end = _parse(scenario["assumed_end_date"])
    rows: list[dict] = []
    for day in _daterange(start, end):
        # 日尺度扰动：让每个场景的序列不相同，但同参数可复现
        d_u = _u(sid, regime, day.isoformat(), seed, "day")
        t_shift = (d_u - 0.5) * 2.4                    # ±1.2°C
        wet_day = _u(sid, regime, day.isoformat(), seed, "wet") < p["rain_prob"]
        for h in range(24):
            ts = f"{day.isoformat()}T{h:02d}:00"
            u_t = _u(sid, regime, day.isoformat(), h, seed, "temp")
            u_r = _u(sid, regime, day.isoformat(), h, seed, "rh")
            u_p = _u(sid, regime, day.isoformat(), h, seed, "rain")
            amp = p["amp"] * (0.85 + 0.3 * u_t)
            temp = p["tmean"] + t_shift + amp * math.sin(math.pi * (h - 9) / 12.0)
            rh = p["rh_base"] - 0.9 * (temp - p["tmean"]) + (u_r - 0.5) * p["rh_swing"]
            rain = 0.0
            if wet_day and u_p < 0.55:
                rain = round(p["rain_mm"] * (0.4 + 1.2 * u_p), 1)
            wind = round(p["wind"] * (0.6 + 0.9 * _u(sid, day.isoformat(), h, seed, "wind")), 1)
            rows.append({
                "id": f"WX-{sid}-{ts}",
                "scenario_id": sid, "ts": ts, "date": day.isoformat(), "hour": h,
                "temp_c": round(max(-5.0, min(45.0, temp)), 1),
                "rh_pct": round(max(20.0, min(100.0, rh)), 0),
                "rain_mm": rain, "wind_ms": wind,
                "regime": regime, "rule_version": RULE_VERSION,
                "source": SOURCE, "data_status": DATA_STATUS,
            })
    return rows


def collect(scenario_ids: list[str] | None = None, regime: str | None = None,
            seed: int = 42, actor: str = "system") -> dict:
    """采集（生成）场景气象并入库：一次一个 run 记录，重复执行幂等。

    "采集"在这里是**模拟生成**：source=synthetic、data_status=simulated，
    任何界面都不得显示成真实抓取成功。
    """
    run_id = "WXR-" + datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid8()
    scen = [get_scenario(s) for s in (scenario_ids or [])]
    if not scenario_ids:
        scen = list_scenarios()
    scen = [s for s in scen if s]
    if not scen:
        raise ValueError("没有可采集的场景")
    n_rec = n_scen = 0
    starts, ends = [], []
    error = None
    quality = {"missing_hours": 0, "out_of_range": 0, "duplicates": 0}
    try:
        with store.conn() as c:
            for s in scen:
                rows = generate_hourly(s, regime=regime, seed=seed)
                c.executemany(
                    """INSERT INTO weather_records(id,scenario_id,ts,date,hour,temp_c,
                       rh_pct,rain_mm,wind_ms,regime,rule_version,run_id,source,
                       data_status,created_ts)
                       VALUES(:id,:scenario_id,:ts,:date,:hour,:temp_c,:rh_pct,:rain_mm,
                       :wind_ms,:regime,:rule_version,:run_id,:source,:data_status,:created_ts)
                       ON CONFLICT(id) DO UPDATE SET
                       temp_c=excluded.temp_c, rh_pct=excluded.rh_pct,
                       rain_mm=excluded.rain_mm, wind_ms=excluded.wind_ms,
                       regime=excluded.regime, rule_version=excluded.rule_version,
                       run_id=excluded.run_id, data_status=excluded.data_status""",
                    [{**r, "run_id": run_id, "created_ts": _now()} for r in rows])
                n_rec += len(rows)
                n_scen += 1
                starts.append(s["assumed_start_date"])
                ends.append(s["assumed_end_date"])
                quality["out_of_range"] += sum(
                    1 for r in rows
                    if not (-5 <= r["temp_c"] <= 45) or not (20 <= r["rh_pct"] <= 100))
            expected = sum(
                (len(list(_daterange(_parse(s["assumed_start_date"]),
                                    _parse(s["assumed_end_date"])))) * 24)
                for s in scen)
        quality["missing_hours"] = max(0, expected - n_rec)
    except Exception as exc:
        error = str(exc)[:200]
    run = {
        "run_id": run_id, "ts": _now(),
        "scenario_ids_json": json.dumps([s["scenario_id"] for s in scen]),
        "start_date": min(starts) if starts else None,
        "end_date": max(ends) if ends else None,
        "regime": regime or "per_scenario",
        "rule_version": RULE_VERSION, "seed": seed,
        "n_records": n_rec, "n_hours": n_rec,
        "n_days": sum((_parse(e) - _parse(s)).days + 1 for s, e in zip(starts, ends)),
        "n_scenarios": n_scen,
        "status": "failed" if error else "done", "error": error,
        "coverage_json": json.dumps({"start": min(starts) if starts else None,
                                     "end": max(ends) if ends else None,
                                     "scenarios": n_scen}, ensure_ascii=False),
        "quality_json": json.dumps(quality, ensure_ascii=False),
        "source": SOURCE, "created_by": actor,
    }
    with store.conn() as c:
        c.execute("""INSERT INTO weather_runs(run_id,ts,scenario_ids_json,start_date,
                     end_date,regime,rule_version,seed,n_records,n_hours,n_days,
                     n_scenarios,status,error,coverage_json,quality_json,source,created_by)
                     VALUES(:run_id,:ts,:scenario_ids_json,:start_date,:end_date,:regime,
                     :rule_version,:seed,:n_records,:n_hours,:n_days,:n_scenarios,:status,
                     :error,:coverage_json,:quality_json,:source,:created_by)""", run)
    run["quality"] = quality
    return run


def uuid8() -> str:
    return hashlib.sha256(f"{time.time_ns()}".encode()).hexdigest()[:8]


def list_runs(limit: int = 20) -> list[dict]:
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM weather_runs ORDER BY ts DESC LIMIT ?", (limit,))]
    for r in rows:
        for k in ("coverage_json", "quality_json"):
            try:
                r[k.replace("_json", "")] = json.loads(r.get(k) or "{}")
            except Exception:
                r[k.replace("_json", "")] = {}
    return rows


def weather_stats(sid: str | None = None) -> dict:
    where, args = ("WHERE scenario_id=?", [sid]) if sid else ("", [])
    with store.conn() as c:
        n = c.execute(f"SELECT COUNT(*) FROM weather_records {where}", args).fetchone()[0]
        rng = c.execute(f"SELECT MIN(ts),MAX(ts) FROM weather_records {where}",
                        args).fetchone()
        by_regime = {r["regime"]: r["n"] for r in c.execute(
            f"SELECT regime,COUNT(*) n FROM weather_records {where} GROUP BY regime", args)}
        by_status = {r["data_status"]: r["n"] for r in c.execute(
            f"SELECT data_status,COUNT(*) n FROM weather_records {where} "
            f"GROUP BY data_status", args)}
    return {"n_records": int(n or 0), "ts_min": rng[0], "ts_max": rng[1],
            "by_regime": by_regime, "by_data_status": by_status}


# ---------------------------------------------------------------- 样本分配
def assign_samples(scenario_ids: list[str], dataset_id: str | None = None,
                   seed: int = 42) -> dict:
    """把真实公开图片按**互斥**方式分配到场景。

    互斥是硬要求：同一张图只能属于一个场景，否则按场景分组划分训练/测试时
    同一张图会同时出现在两侧，指标会虚高。
    """
    scenarios = [get_scenario(s) for s in scenario_ids]
    scenarios = [s for s in scenarios if s]
    if not scenarios:
        raise ValueError("没有可用场景")
    ds = dataset_id or scenarios[0].get("dataset_id") or "riceleafbd"
    samples = dataset_samples(ds)
    if not samples:
        raise ValueError(f"数据集 {ds} 没有可用样本")
    # 只保留"目标病害 + 健康"两类：其余病害混进来会让二元标签语义模糊
    target = (scenarios[0].get("disease") or "").strip()
    if target:
        keep = [x for x in samples if x["label"] == 0 or x["label_key"] == target]
        if keep:
            samples = keep
    # 按 (label, scenario) 轮转分配，保证每个场景都有正负样本
    order = sorted(samples, key=lambda x: (-int(x["label"]), x["sample_id"]))
    assigned: dict[str, list[dict]] = {s["scenario_id"]: [] for s in scenarios}
    for i, s in enumerate(order):
        assigned[scenarios[i % len(scenarios)]["scenario_id"]].append(s)
    n = 0
    with store.conn() as c:
        c.execute("DELETE FROM scenario_samples WHERE dataset_id=?", (ds,))
        for sid, items in assigned.items():
            scen = next(x for x in scenarios if x["scenario_id"] == sid)
            span = max(1, (_parse(scen["assumed_end_date"]) -
                           _parse(scen["assumed_start_date"])).days)
            for idx, item in enumerate(items):
                # 假设发生日：在场景窗口内错开，避免所有样本共用同一天。
                # 下限取最长特征窗口，保证关联窗口完整落在气象覆盖范围内。
                min_off = max(DEFAULT_WINDOWS)
                offset = min_off + int(_u(sid, item["sample_id"], SAMPLE_SEED) *
                                       max(1, span - min_off))
                event_day = _parse(scen["assumed_start_date"]) + timedelta(days=offset)
                c.execute(
                    """INSERT INTO scenario_samples(sample_id,dataset_id,scenario_id,
                       crop,disease,image_label,image_path,batch_id,recognition_id,
                       label,label_source,sim_label,sim_label_source,data_version,assigned_ts)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(sample_id) DO UPDATE SET
                       scenario_id=excluded.scenario_id, label=excluded.label,
                       assigned_ts=excluded.assigned_ts""",
                    (item["sample_id"], ds, sid, item["crop"], item["label_key"],
                     item["image_label"], item["image_path"], None, None,
                     int(item["label"]), "observed_label",
                     None, "pending_association", FEATURE_VERSION, _now()))
                n += 1
    return {"dataset_id": ds, "n_samples": n,
            "per_scenario": {k: len(v) for k, v in assigned.items()},
            "positive": sum(1 for x in order if x["label"]),
            "negative": sum(1 for x in order if not x["label"])}


def simulated_occurrence(sample_id: str, sf: dict, window_days: int,
                         seed: int = 42) -> tuple[int, str]:
    """模拟发生标签：由**该样本自己的窗口气象特征** + 噪声生成。

    机制（明确写进标签来源，可审计）：
        risk_index = 0.5×高湿小时占比 + 0.3×有雨天数占比 + 0.2×温度接近 24°C 的程度
        p = sigmoid(4 × (risk_index − 0.55))，label ~ Bernoulli(p)（确定性哈希抽样）

    这是**模拟出来的发生机制**，用于验证"特征 → 模型 → 风险评分"这条管线能跑通，
    不是田间真实发生记录，也不能用它的指标宣称预测准确率。
    机制由样本级特征驱动、不由场景编号驱动，因此按场景分组评估时不会泄漏。
    """
    wd = max(1, int(window_days))
    humid_share = min(1.0, (sf.get("high_humidity_hours") or 0) / float(wd * 24))
    rain_share = min(1.0, (sf.get("rain_days") or 0) / float(wd))
    tmean = sf.get("tmean_c")
    temp_fit = 0.0 if tmean is None else max(0.0, 1.0 - abs(float(tmean) - 24.0) / 10.0)
    risk_index = 0.5 * humid_share + 0.3 * rain_share + 0.2 * temp_fit
    # 斜率 7 是"模拟机制"的参数：让标签与特征的关系足够明确，便于验证管线；
    # 它不是拟合出来的真实关系，也不代表田间规律。
    p = 1.0 / (1.0 + math.exp(-7.0 * (risk_index - 0.5)))
    u = _u("simlabel", sample_id, window_days, seed)
    return (1 if u < p else 0), "simulated_window_features+noise"


# ---------------------------------------------------------------- 关联与特征
def _window_rows(records: list[dict], start: date, end: date) -> list[dict]:
    lo, hi = start.isoformat(), end.isoformat()
    return [r for r in records if lo <= r["date"] <= hi]


def features_from_records(records: list[dict], window_days: int) -> dict:
    """单窗口的气象特征聚合（与 Spark DWS 同一口径）。

    窗口定义：事件前 window_days 天，含首尾，共 window_days×24 小时。
    """
    n = len(records)
    expected = window_days * 24
    if not records:
        return {"tmean_c": None, "tmax_c": None, "tmin_c": None, "rh_mean": None,
                "high_humidity_hours": 0, "high_humidity_days": 0,
                "rain_sum_mm": 0.0, "rain_days": 0, "consecutive_rain_days": 0,
                "th_combo_hours": 0, "missing_rate": 1.0, "n_hours": 0,
                "n_days": 0, "window_start": None, "window_end": None}
    temps = [r["temp_c"] for r in records]
    rhs = [r["rh_pct"] for r in records]
    daily: dict[str, dict] = {}
    for r in records:
        d = daily.setdefault(r["date"], {"rain": 0.0, "humid_hours": 0})
        d["rain"] += r["rain_mm"]
        if r["rh_pct"] >= RH_HI:
            d["humid_hours"] += 1
    rain_run = best_run = 0
    for d in sorted(daily):
        if daily[d]["rain"] > 0:
            rain_run += 1
            best_run = max(best_run, rain_run)
        else:
            rain_run = 0
    return {
        "tmean_c": round(sum(temps) / len(temps), 2),
        "tmax_c": round(max(temps), 1),
        "tmin_c": round(min(temps), 1),
        "rh_mean": round(sum(rhs) / len(rhs), 1),
        "high_humidity_hours": sum(1 for r in records if r["rh_pct"] >= RH_HI),
        "high_humidity_days": sum(1 for d in daily.values()
                                  if d["humid_hours"] >= HIGH_HUMID_HOURS_DAY),
        "rain_sum_mm": round(sum(r["rain_mm"] for r in records), 1),
        "rain_days": sum(1 for d in daily.values() if d["rain"] > 0),
        "consecutive_rain_days": best_run,
        "th_combo_hours": sum(1 for r in records
                              if TEMP_LO <= r["temp_c"] <= TEMP_HI and r["rh_pct"] >= RH_HI),
        "missing_rate": round(max(0.0, 1.0 - n / float(expected)), 4),
        "n_hours": n, "n_days": len(daily),
        "window_start": records[0]["date"], "window_end": records[-1]["date"],
    }


def associate(scenario_ids: list[str] | None = None,
              windows: tuple[int, ...] = DEFAULT_WINDOWS) -> dict:
    """样本 → 场景 → 气象窗口 → 特征。写入 sample_weather 与 weather_features。"""
    scen_ids = scenario_ids or [s["scenario_id"] for s in list_scenarios()]
    n_assoc = n_feat = 0
    with store.conn() as c:
        for sid in scen_ids:
            scen = get_scenario(sid)
            if not scen:
                continue
            recs = [dict(r) for r in c.execute(
                """SELECT ts,date,hour,temp_c,rh_pct,rain_mm,wind_ms FROM weather_records
                   WHERE scenario_id=? ORDER BY ts""", (sid,))]
            if not recs:
                continue
            samples = [dict(r) for r in c.execute(
                "SELECT * FROM scenario_samples WHERE scenario_id=?", (sid,))]
            span = max(1, (_parse(scen["assumed_end_date"]) -
                           _parse(scen["assumed_start_date"])).days)
            c.execute("DELETE FROM weather_features WHERE scenario_id=?", (sid,))
            c.execute("DELETE FROM sample_weather WHERE scenario_id=?", (sid,))
            for wd in windows:
                # 场景级特征：以窗口末尾为参照，便于前端总览展示
                ref_end = _parse(scen["assumed_end_date"])
                w_start, w_end = ref_end - timedelta(days=wd - 1), ref_end
                win = _window_rows(recs, w_start, w_end)
                f = features_from_records(win, wd)
                fid = f"WF-{sid}-{wd}"
                c.execute(
                    """INSERT INTO weather_features(id,scenario_id,window_days,window_start,
                       window_end,tmean_c,tmax_c,tmin_c,rh_mean,high_humidity_hours,
                       high_humidity_days,rain_sum_mm,rain_days,consecutive_rain_days,
                       th_combo_hours,missing_rate,n_hours,n_days,feature_version,
                       rule_version,source,created_ts)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (fid, sid, wd, f["window_start"], f["window_end"], f["tmean_c"],
                     f["tmax_c"], f["tmin_c"], f["rh_mean"], f["high_humidity_hours"],
                     f["high_humidity_days"], f["rain_sum_mm"], f["rain_days"],
                     f["consecutive_rain_days"], f["th_combo_hours"], f["missing_rate"],
                     f["n_hours"], f["n_days"], FEATURE_VERSION, RULE_VERSION,
                     SOURCE, _now()))
                n_feat += 1
                for s in samples:
                    # 每个样本的假设发生日 = 场景起点 + 确定性偏移。
                    # 偏移下限取最长特征窗口，保证窗口完整落在气象覆盖范围内。
                    min_off = max(DEFAULT_WINDOWS)
                    span_off = max(1, span - min_off)
                    offset = min_off + int(_u(sid, s["sample_id"], SAMPLE_SEED) * span_off)
                    event_day = _parse(scen["assumed_start_date"]) + timedelta(days=offset)
                    ws = event_day - timedelta(days=wd)
                    we = event_day - timedelta(days=1)
                    win_s = _window_rows(recs, ws, we)
                    sf = features_from_records(win_s, wd)
                    sfid = f"WF-{sid}-{s['sample_id'].split(':')[-1]}-{wd}"
                    # 模拟发生标签固定在 LABEL_WINDOW 窗口生成：
                    # 标签描述"这次事件是否发生"，窗口只是特征视图，因此不能每换
                    # 一个窗口就换一个标签，否则同一行样本自相矛盾。
                    if wd == LABEL_WINDOW:
                        sim_label, sim_src = simulated_occurrence(
                            f"{sid}|{s['sample_id']}", sf, wd, SAMPLE_SEED)
                        c.execute(
                            "UPDATE scenario_samples SET sim_label=?, sim_label_source=? "
                            "WHERE sample_id=?",
                            (sim_label, sim_src, s["sample_id"]))
                    c.execute(
                        """INSERT INTO weather_features(id,scenario_id,window_days,
                           window_start,window_end,tmean_c,tmax_c,tmin_c,rh_mean,
                           high_humidity_hours,high_humidity_days,rain_sum_mm,rain_days,
                           consecutive_rain_days,th_combo_hours,missing_rate,n_hours,
                           n_days,feature_version,rule_version,source,created_ts)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(id) DO UPDATE SET
                           tmean_c=excluded.tmean_c, rh_mean=excluded.rh_mean,
                           rain_sum_mm=excluded.rain_sum_mm,
                           th_combo_hours=excluded.th_combo_hours""",
                        (sfid, sid, wd, sf["window_start"], sf["window_end"],
                         sf["tmean_c"], sf["tmax_c"], sf["tmin_c"], sf["rh_mean"],
                         sf["high_humidity_hours"], sf["high_humidity_days"],
                         sf["rain_sum_mm"], sf["rain_days"],
                         sf["consecutive_rain_days"], sf["th_combo_hours"],
                         sf["missing_rate"], sf["n_hours"], sf["n_days"],
                         FEATURE_VERSION, RULE_VERSION, SOURCE, _now()))
                    n_feat += 1
                    c.execute(
                        """INSERT INTO sample_weather(id,sample_id,dataset_id,scenario_id,
                           crop,disease,image_label,assumed_event_start,assumed_event_end,
                           window_days,weather_window_start,weather_window_end,feature_ref,
                           association_method,feature_version,created_ts)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(id) DO UPDATE SET
                           weather_window_start=excluded.weather_window_start,
                           weather_window_end=excluded.weather_window_end,
                           feature_ref=excluded.feature_ref""",
                        (f"SW-{sid}-{s['sample_id'].split(':')[-1]}-{wd}",
                         s["sample_id"], s["dataset_id"], sid, s["crop"], s["disease"],
                         s["image_label"], event_day.isoformat(),
                         (event_day + timedelta(days=1)).isoformat(), wd,
                         sf["window_start"], sf["window_end"], sfid,
                         "scenario_window_before_event", FEATURE_VERSION, _now()))
                    n_assoc += 1
    return {"n_associations": n_assoc, "n_features": n_feat,
            "windows": list(windows), "feature_version": FEATURE_VERSION}


def export_raw(dirpath: Path | None = None) -> dict:
    """把场景/样本/气象/关联导出成 RAW 层 CSV，供 Spark 作业读取。"""
    base = Path(dirpath or (Path(config.ROOT) / "data_v4" / "raw" / "scenario_weather"))
    base.mkdir(parents=True, exist_ok=True)
    with store.conn() as c:
        scen = [dict(r) for r in c.execute("SELECT * FROM scenarios")]
        samples = [dict(r) for r in c.execute("SELECT * FROM scenario_samples")]
        weather = [dict(r) for r in c.execute(
            "SELECT id,scenario_id,ts,date,hour,temp_c,rh_pct,rain_mm,wind_ms,"
            "regime,rule_version,source,data_status FROM weather_records ORDER BY scenario_id,ts")]
        assoc = [dict(r) for r in c.execute("SELECT * FROM sample_weather")]
    out = {}
    for name, rows in (("scenarios", scen), ("samples", samples),
                       ("weather", weather), ("assoc", assoc)):
        p = base / f"{name}.csv"
        cols = list(rows[0].keys()) if rows else []
        with p.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols)
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k) for k in cols})
        out[name] = {"path": str(p), "rows": len(rows)}
    return {"dir": str(base), "files": out}


def emit_risk_warning(sid: str, actor: str = "system",
                      window_days: int = 7) -> dict:
    """把场景气象模型的风险评分落成一条**模拟预警**（formal=0，只读）。

    为什么不是待核查线索：线索的语义是"真实证据、待人工核实"，
    而这里的输入（地点/时间/气象）全是模拟配置，把它标成 unvalidated
    等于把模拟说成真实。因此资格恒为 simulation + simulation，
    只在"仿真"队列里展示，不能 ack/dispose/close。

    幂等：同一场景、同一窗口、同一周只保留一条未关闭记录。
    """
    from . import domain, qualification, repo, wxmodel

    scen = get_scenario(sid)
    if not scen:
        raise ValueError(f"场景不存在：{sid}")
    score = wxmodel.score_scenario(sid, window_days=window_days)
    level = {"high": "warning", "medium": "watch", "low": "info"}.get(
        score["risk_level"], "info")
    ts = _now()
    week = scen["assumed_end_date"][:10]
    object_key = f"{sid}:w{window_days}"
    existing = repo.find_open_warning("scenario_risk", "region", object_key,
                                      scen["crop"], scen["disease"], week)
    if existing and (existing.get("qualification") or "") == qualification.QUAL_SIMULATION:
        return {"ok": True, "created": False, "warning_id": existing["id"],
                "qualification": qualification.QUAL_SIMULATION,
                "operational_status": qualification.OP_SIMULATION,
                "formal": 0, "risk_level": score["risk_level"],
                "risk_score": score["risk_score"],
                "note": "同场景同窗口已有未关闭的模拟预警，未重复创建"}
    entry = {"actions": ["按模拟情景演练田间巡查与记录",
                         "核对场景假设与气象窗口是否合理",
                         "若需正式处置，请走真实识别 + 现场核查链路"]}
    action = {
        "actions": entry["actions"], "role": "analyst",
        "deadline_ts": domain.deadline("watch", ts), "deadline_hint": "演练用，无真实时限",
        "level": level,
    }
    evidence = {
        "why": f"场景气象模型评分 {score['risk_score']}（{score['risk_level']}）",
        "scenario_id": sid, "scenario_name": scen["scenario_name"],
        "dataset_id": scen["dataset_id"], "regime": scen["weather_regime"],
        "assumed_window": [scen["assumed_start_date"], scen["assumed_end_date"]],
        "risk_score": score["risk_score"], "risk_level": score["risk_level"],
        "model_version": score["model_version"],
        "feature_version": score.get("feature_version"),
        "feature_means": score.get("feature_means"),
        "coefficients": score.get("coefficients"),
        "n_samples": score["n_samples"], "window_days": window_days,
        "claim": score["claim"], "caveat": score["caveat"],
        "assumption": scen["scenario_assumption"],
    }
    drivers = [{"key": k, "label": k, "value": v}
               for k, v in list((score.get("feature_means") or {}).items())[:5]]
    wid = repo.add_warning({
        "ts": ts, "type": "scenario_risk", "scope": "region", "level": level,
        "source": "scenario_model",
        "crop": scen["crop"], "province": scen["location_province"],
        "county": scen.get("county"), "field_id": None, "batch_id": None,
        "disease": scen["disease"], "object_key": object_key, "window_key": week,
        "probability": score["risk_score"], "confidence": None,
        "model_version": score["model_version"],
        "data_version": score.get("feature_version"),
        "evidence": evidence, "drivers": drivers, "action": action,
        "deadline_ts": action["deadline_ts"], "deadline_hint": action["deadline_hint"],
        "actor": actor, "scenario_id": sid,
        "evidence_refs": {"scenario_id": sid, "model_version": score["model_version"],
                          "feature_version": score.get("feature_version"),
                          "window_days": window_days},
        "qualification": qualification.QUAL_SIMULATION,
        "operational_status": qualification.OP_SIMULATION,
        "operational_status_reason": "场景地点/时间/气象均为模拟配置，仅用于演练与功能验证",
        "risk_time_basis": qualification.RISK_CURRENT,
        "source_type": qualification.SRC_SCENARIO,
        "processing_stage": qualification.STAGE_SIM,
    })
    return {"ok": True, "created": True, "warning_id": wid,
            "qualification": qualification.QUAL_SIMULATION,
            "operational_status": qualification.OP_SIMULATION,
            "formal": 0, "risk_level": score["risk_level"],
            "risk_score": score["risk_score"], "level": level}


def weather_daily(sid: str, limit_days: int = 60) -> dict:
    """小时级 → 日级聚合（最低/最高/平均温度、平均湿度、降雨、风速）。"""
    scen = get_scenario(sid)
    if not scen:
        raise ValueError(f"场景不存在：{sid}")
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT date,MIN(temp_c) tmin,MAX(temp_c) tmax,AVG(temp_c) tmean,
                      AVG(rh_pct) rh_mean,SUM(rain_mm) rain_mm,MAX(wind_ms) wind_max,
                      COUNT(*) n_hours
               FROM weather_records WHERE scenario_id=? GROUP BY date
               ORDER BY date DESC LIMIT ?""", (sid, int(limit_days)))]
    for r in rows:
        for k in ("tmin", "tmax", "tmean", "rh_mean", "rain_mm", "wind_max"):
            if r.get(k) is not None:
                r[k] = round(r[k], 1)
    rows.reverse()
    return {"scenario_id": sid, "days": rows, "n_days": len(rows),
            "source": SOURCE, "data_status": DATA_STATUS,
            "rule_version": RULE_VERSION,
            "note": "日值由小时序列聚合；与其他模块共用同一份模拟气象"}


def scenario_samples_detail(sid: str, window_days: int = 7,
                            limit: int = 40) -> dict:
    """样本 → 场景 → 气象窗口 → 特征，逐条可查（前端关联结果表用）。"""
    scen = get_scenario(sid)
    if not scen:
        raise ValueError(f"场景不存在：{sid}")
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT sw.sample_id, sw.image_label, sw.assumed_event_start,
                      sw.weather_window_start, sw.weather_window_end,
                      sw.window_days, sw.association_method, sw.feature_version,
                      ss.label AS observed_label, ss.sim_label, ss.sim_label_source,
                      wf.tmean_c, wf.rh_mean, wf.rain_sum_mm, wf.rain_days,
                      wf.high_humidity_hours, wf.consecutive_rain_days,
                      wf.th_combo_hours, wf.missing_rate
               FROM sample_weather sw
               LEFT JOIN scenario_samples ss
                 ON ss.sample_id = sw.sample_id AND ss.scenario_id = sw.scenario_id
               LEFT JOIN weather_features wf ON wf.id = sw.feature_ref
               WHERE sw.scenario_id=? AND sw.window_days=?
               ORDER BY sw.sample_id LIMIT ?""", (sid, int(window_days), int(limit)))]
        total = c.execute(
            """SELECT COUNT(*) FROM sample_weather WHERE scenario_id=?
               AND window_days=?""", (sid, int(window_days))).fetchone()[0]
    return {"scenario_id": sid, "window_days": int(window_days),
            "items": rows, "total": int(total), "returned": len(rows),
            "feature_version": FEATURE_VERSION,
            "note": "时间为场景假设，不是图片拍摄时间；label 为图片原始类别标签"}


def public_sample(row: dict) -> dict:
    """样本行对外：显式标注模拟字段，避免把假设时间当成拍摄时间。"""
    out = dict(row)
    out["time_is_assumed"] = True
    out["source_note"] = "图片来自公开数据集；时间/地点为场景假设"
    return out
