# -*- coding: utf-8 -*-
"""场景模拟引擎：造一套相互关联的农业世界输入，而不是造预警。

五个子引擎（基线 §3.2）：
  spatial    国家/区域/田块/作物/种植批次/生育期
  weather    连续逐日天气、极端事件、季节
  disease    未发生/潜伏/发生/发展/严重/恢复（真值，业务不可读）
  observe    采样时间/频率/漏检/延迟/图像关联
  business   巡查/处置/复查由 Warning 生命周期产生，本模块不预生成

隔离：
  - 所有行带 execution_scope='scenario' + run_id；
  - scenario_truth 只允许评估/测试读取（`read_truth(for_evaluation=True)`）；
  - 引擎不写 warnings/assessments。
"""
from __future__ import annotations

import hashlib
import json
import math
import uuid
from datetime import date, datetime, timedelta

from .. import config, packs, store

ENGINE_VERSION = "scenario-engine-v1"
TRUTH_VERSION = "truth-v1"
SCOPE = "scenario"
STATES = ("none", "latent", "onset", "developing", "severe", "recovery")


# ---------------------------------------------------------------- 确定性随机
def _unit(*parts) -> float:
    """sha256 → [0,1) 的确定性随机；同参数跨进程一致。"""
    raw = "|".join(str(p) for p in parts).encode("utf-8")
    return int(hashlib.sha256(raw).hexdigest()[:12], 16) / float(16 ** 12)


def _jitter(base: float, seed_key: str, span: float) -> float:
    return round(base + (_unit(seed_key) - 0.5) * 2 * span, 5)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _d(v) -> date:
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _daterange(a: date, b: date):
    cur = a
    while cur <= b:
        yield cur
        cur += timedelta(days=1)


# ---------------------------------------------------------------- 场景定义
WEATHER_REGIMES = ("hot_humid", "continuous_rain", "normal", "dry_spell", "cool_wet")

REGIME_PARAMS = {
    "hot_humid": {"tmean": 27.5, "amp": 4.0, "rh": 88.0, "rain_p": 0.35, "rain_mm": 3.0},
    "continuous_rain": {"tmean": 25.5, "amp": 2.5, "rh": 94.0, "rain_p": 0.85, "rain_mm": 8.0},
    "normal": {"tmean": 28.5, "amp": 5.0, "rh": 78.0, "rain_p": 0.20, "rain_mm": 2.0},
    "dry_spell": {"tmean": 31.0, "amp": 6.0, "rh": 62.0, "rain_p": 0.03, "rain_mm": 0.5},
    "cool_wet": {"tmean": 22.0, "amp": 3.0, "rh": 92.0, "rain_p": 0.60, "rain_mm": 4.0},
}


def create_definition(d: dict, actor: str = "system") -> dict:
    """登记一个场景定义（不生成数据）。scenario_id 以 SCN- 开头，与 v4 气象场景区分。"""
    sid = (d.get("scenario_id") or "").strip() or (
        "SCN-" + datetime.now().strftime("%Y%m%d%H%M%S"))
    if not sid.startswith("SCN-"):
        sid = "SCN-" + sid
    province = d.get("province") or "long_an_vn"
    if province not in config.REGIONS:
        raise ValueError(f"未知区域：{province}")
    regime = d.get("weather_regime") or "hot_humid"
    if regime not in WEATHER_REGIMES:
        raise ValueError(f"未知天气情景：{regime}")
    start = _d(d.get("start_date") or (date.today() - timedelta(days=59)))
    end = _d(d.get("end_date") or (date.today() - timedelta(days=2)))
    if end < start:
        raise ValueError("结束日期不能早于开始日期")
    if (end - start).days > 180:
        raise ValueError("场景窗口上限 180 天")
    crop = d.get("crop") or "rice"
    pest = d.get("pest_id") or ("blast" if crop == "rice" else "anthracnose")
    n_fields = int(d.get("n_fields") or 6)
    if not 1 <= n_fields <= 50:
        raise ValueError("n_fields 必须在 1-50")
    row = {
        "scenario_id": sid,
        "scenario_name": d.get("name") or f"{config.REGIONS[province]['name']}·{crop} 场景",
        "crop": crop, "disease": pest,
        "location_country": config.REGIONS[province].get("country"),
        "location_province": province,
        "county": d.get("county"),
        "latitude": config.REGIONS[province].get("lat"),
        "longitude": config.REGIONS[province].get("lng"),
        "assumed_start_date": start.isoformat(),
        "assumed_end_date": end.isoformat(),
        "dataset_id": d.get("dataset_id"),
        "scenario_assumption": d.get("assumption") or (
            "地块、天气、病害过程与观测均由场景引擎按 seed 生成；用于验证完整链路，不代表真实田间发生"),
        "weather_regime": regime,
        "label_mode": "engine",
        "qualification": "simulation",
        "created_ts": _now(), "created_by": actor,
        "run_id": None, "pack_id": d.get("pack_id"),
        "execution_scope": SCOPE,
    }
    meta = {
        "seed": int(d.get("seed") or 20261119),
        "n_fields": n_fields,
        "sample_every_days": int(d.get("sample_every_days") or 7),
        "miss_rate": float(d.get("miss_rate") if d.get("miss_rate") is not None else 0.15),
        "delay_days": int(d.get("delay_days") if d.get("delay_days") is not None else 2),
        "engine_version": ENGINE_VERSION,
        "county": d.get("county"),
        "pack_id": d.get("pack_id"),
    }
    with store.conn() as c:
        c.execute("""INSERT INTO scenarios(scenario_id,scenario_name,crop,disease,
                     location_country,location_province,county,latitude,longitude,
                     assumed_start_date,assumed_end_date,dataset_id,scenario_assumption,
                     weather_regime,label_mode,qualification,created_ts,created_by,
                     run_id,pack_id,execution_scope)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(scenario_id) DO UPDATE SET
                     scenario_name=excluded.scenario_name, crop=excluded.crop,
                     disease=excluded.disease, location_province=excluded.location_province,
                     county=excluded.county, assumed_start_date=excluded.assumed_start_date,
                     assumed_end_date=excluded.assumed_end_date,
                     weather_regime=excluded.weather_regime,
                     scenario_assumption=excluded.scenario_assumption,
                     pack_id=excluded.pack_id, execution_scope=excluded.execution_scope""",
                  tuple(row[k] for k in (
                      "scenario_id", "scenario_name", "crop", "disease", "location_country",
                      "location_province", "county", "latitude", "longitude",
                      "assumed_start_date", "assumed_end_date", "dataset_id",
                      "scenario_assumption", "weather_regime", "label_mode", "qualification",
                      "created_ts", "created_by", "run_id", "pack_id", "execution_scope")))
    _save_meta(sid, meta)
    return get_scenario(sid) or {}


def _save_meta(sid: str, meta: dict) -> None:
    with store.conn() as c:
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                  (f"scenario_meta:{sid}", json.dumps(meta, ensure_ascii=False)))


def get_meta(sid: str) -> dict:
    with store.conn() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (f"scenario_meta:{sid}",)).fetchone()
    try:
        return json.loads(r[0]) if r else {}
    except Exception:
        return {}


def get_scenario(sid: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM scenarios WHERE scenario_id=?", (sid,)).fetchone()
    if not r:
        return None
    out = dict(r)
    out["meta"] = get_meta(sid)
    return out


def list_scenarios(limit: int = 50) -> list[dict]:
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT * FROM scenarios WHERE scenario_id LIKE 'SCN-%'
               ORDER BY created_ts DESC LIMIT ?""", (limit,))]
        fields = {r[0]: r[1] for r in c.execute(
            "SELECT pack_id,COUNT(*) FROM fields WHERE execution_scope='scenario' GROUP BY pack_id")}
        truth = {r[0]: r[1] for r in c.execute(
            "SELECT scenario_id,COUNT(*) FROM scenario_truth GROUP BY scenario_id")}
        obs = {r[0]: r[1] for r in c.execute(
            "SELECT note,COUNT(*) FROM observations WHERE execution_scope='scenario' GROUP BY note")}
    for r in rows:
        r["meta"] = get_meta(r["scenario_id"])
        r["n_truth"] = int(truth.get(r["scenario_id"], 0))
        r["n_fields"] = int(r["meta"].get("n_fields") or 0)
        r["generated"] = bool(r["n_truth"])
        r["n_observations"] = int(obs.get(r["scenario_id"], 0))
    return rows


# ---------------------------------------------------------------- 生成
def generate(scenario_id: str, run_id: str | None = None, actor: str = "system",
             force: bool = False) -> dict:
    """生成整套场景。幂等：同 scenario_id + seed 重复执行为 UPSERT，行数不变。"""
    sc = get_scenario(scenario_id)
    if not sc:
        raise ValueError("场景不存在")
    meta = sc.get("meta") or {}
    seed = int(meta.get("seed") or 20261119)
    n_fields = int(meta.get("n_fields") or 6)
    if run_id:
        with store.conn() as c:
            r = c.execute("SELECT execution_scope FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if not r:
            raise ValueError("run 不存在")
        if r[0] != SCOPE:
            raise ValueError("场景生成必须使用 execution_scope=scenario 的 run")
    start = _d(sc["assumed_start_date"])
    end = _d(sc["assumed_end_date"])
    province = sc["location_province"] or "long_an_vn"
    county = sc.get("county") or (config.COUNTIES.get(province) or [{}])[0].get("key")
    fields = _gen_fields(sc, meta, province, county, n_fields, seed)
    weather = _gen_weather(sc, fields, start, end, seed)
    truths = _gen_truth(sc, fields, weather, start, end, seed)
    observations = _gen_observations(sc, fields, truths, meta, start, end, seed)
    with store.conn() as c:
        for f in fields:
            c.execute("""INSERT INTO fields(field_id,country,province,county,name,crop,lat,lng,
                         area_ha,owner,created_ts,data_version,run_id,pack_id,execution_scope,
                         planting_date,growth_stage)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                         ON CONFLICT(field_id) DO UPDATE SET
                         run_id=excluded.run_id, pack_id=excluded.pack_id,
                         execution_scope=excluded.execution_scope, lat=excluded.lat,
                         lng=excluded.lng, area_ha=excluded.area_ha,
                         planting_date=excluded.planting_date,
                         growth_stage=excluded.growth_stage""",
                      (f["field_id"], f["country"], f["province"], f["county"], f["name"],
                       f["crop"], f["lat"], f["lng"], f["area_ha"], None, _now(),
                       ENGINE_VERSION, run_id, sc.get("pack_id"), SCOPE,
                       f["planting_date"], f["growth_stage"]))
            c.execute("""INSERT OR REPLACE INTO planting_cycles(cycle_id,field_id,crop,
                         planted_at,harvest_at,growth_stage,run_id,pack_id,created_at)
                         VALUES(?,?,?,?,?,?,?,?,?)""",
                      (f"{f['field_id']}:cycle", f["field_id"], f["crop"],
                       f["planting_date"], None, f["growth_stage"], run_id,
                       sc.get("pack_id"), _now()))
        for w in weather:
            c.execute("""INSERT OR REPLACE INTO scenario_weather(weather_id,run_id,pack_id,
                         scenario_id,field_id,event_time,valid_time,issued_at,temp_c,rh_pct,
                         rain_mm,wind_ms,source,data_status,created_at)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (w["weather_id"], run_id, sc.get("pack_id"), scenario_id,
                       w["field_id"], w["event_time"], w.get("valid_time"), w.get("issued_at"),
                       w["temp_c"], w["rh_pct"], w["rain_mm"], w["wind_ms"],
                       "scenario_engine", w["data_status"], _now()))
        for t in truths:
            c.execute("""INSERT OR REPLACE INTO scenario_truth(truth_id,run_id,scenario_id,
                         field_id,crop,pest_id,state,onset_date,severity_timeline_json,
                         spread_json,truth_version,created_at)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (t["truth_id"], run_id, scenario_id, t["field_id"], t["crop"],
                       t["pest_id"], t["state"], t["onset_date"],
                       json.dumps(t["timeline"], ensure_ascii=False),
                       json.dumps(t["spread"], ensure_ascii=False), TRUTH_VERSION, _now()))
        for o in observations:
            c.execute("""INSERT OR REPLACE INTO observations(id,ts,record_id,region,crop,
                         disease,disease_zh,week,source,note,actor,created_ts,field_id,county,
                         confidence,triage,warning_id,assessment_id,qualification,run_id,
                         pack_id,execution_scope,severity,observed_at)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (o["id"], o["observed_at"], None, province, o["crop"], sc["disease"],
                       None, o["observed_at"][:10], "scenario_field", scenario_id,
                       actor, _now(), o["field_id"], county, None, None, None, None,
                       "simulation", run_id, sc.get("pack_id"), SCOPE,
                       o["severity"], o["observed_at"]))
        if run_id:
            c.execute("UPDATE scenarios SET run_id=? WHERE scenario_id=?", (run_id, scenario_id))
    # 观测的 note 用于统计归属；这里同时把 scenario_id 写入 lineage 便于追溯
    return {"scenario_id": scenario_id, "run_id": run_id, "seed": seed,
            "fields": len(fields), "weather": len(weather),
            "truth": len(truths), "observations": len(observations),
            "onset_fields": sum(1 for t in truths if t["onset_date"]),
            "window": [start.isoformat(), end.isoformat()]}


def _gen_fields(sc: dict, meta: dict, province: str, county: str,
                n_fields: int, seed: int) -> list[dict]:
    nodes = config.COUNTIES.get(province) or [{"key": county, "lat": sc["latitude"],
                                               "lng": sc["longitude"]}]
    node = next((x for x in nodes if x.get("key") == county), nodes[0])
    base_lat, base_lng = float(node.get("lat") or 0), float(node.get("lng") or 0)
    crop = sc["crop"]
    start = _d(sc["assumed_start_date"])
    out = []
    for i in range(n_fields):
        fid = f"{sc['scenario_id']}-F{i + 1:02d}"
        slot = f"slot{i + 1:02d}"   # 随机键用稳定槽位，保证同 seed/参数可复现
        planted = start - timedelta(days=25 + int(_unit(seed, slot, "plant") * 40))
        days = (start - planted).days
        stage = ("seedling" if days < 20 else "tillering" if days < 45
                 else "booting" if days < 70 else "heading" if days < 90 else "ripening")
        out.append({
            "field_id": fid, "country": config.REGIONS.get(province, {}).get("country"),
            "province": province, "county": county, "slot": slot,
            "name": f"{sc['scenario_id']} 地块 {i + 1}",
            "crop": crop,
            "lat": _jitter(base_lat, slot + "lat", 0.035),
            "lng": _jitter(base_lng, slot + "lng", 0.04),
            "area_ha": round(0.6 + _unit(seed, slot, "area") * 2.4, 2),
            "planting_date": planted.isoformat(), "growth_stage": stage,
        })
    return out


def _gen_weather(sc: dict, fields: list[dict], start: date, end: date,
                 seed: int) -> list[dict]:
    p = REGIME_PARAMS[sc["weather_regime"]]
    out = []
    for f in fields:
        slot = f.get("slot") or f["field_id"]
        for d in _daterange(start, end):
            key = (seed, slot, d.isoformat())
            t = p["tmean"] + p["amp"] * math.sin(2 * math.pi * (_unit(*key, "h") - 0.5)) \
                + (_unit(*key, "t") - 0.5) * 1.6
            rh = min(100.0, max(30.0, p["rh"] + (_unit(*key, "rh") - 0.5) * 8
                                - (t - p["tmean"]) * 1.5))
            rain = 0.0
            if _unit(*key, "rain") < p["rain_p"]:
                rain = round(p["rain_mm"] * (0.4 + _unit(*key, "mm")), 1)
            out.append({
                "weather_id": f"{sc['scenario_id']}:{f['field_id']}:{d.isoformat()}",
                "field_id": f["field_id"], "event_time": d.isoformat(),
                "valid_time": d.isoformat(),
                "issued_at": (d - timedelta(days=1)).isoformat(),
                "temp_c": round(t, 1), "rh_pct": round(rh, 1),
                "rain_mm": rain, "wind_ms": round(1.0 + _unit(*key, "w") * 4, 1),
                "data_status": "observed",
            })
    # 未来 7 天预报（供气象适宜性评估使用；仍是场景数据）
    for f in fields:
        slot = f.get("slot") or f["field_id"]
        for k in range(1, 8):
            d = end + timedelta(days=k)
            key = (seed, slot, d.isoformat(), "fc")
            t = p["tmean"] + p["amp"] * math.sin(2 * math.pi * (_unit(*key, "h") - 0.5))
            rain = round(p["rain_mm"] * 2 * _unit(*key, "mm"), 1) if _unit(*key, "rain") < p["rain_p"] else 0.0
            out.append({
                "weather_id": f"{sc['scenario_id']}:{f['field_id']}:{d.isoformat()}:fc",
                "field_id": f["field_id"], "event_time": d.isoformat(),
                "valid_time": d.isoformat(), "issued_at": end.isoformat(),
                "temp_c": round(t, 1),
                "rh_pct": round(min(100.0, p["rh"] + (_unit(*key, "rh") - 0.5) * 8), 1),
                "rain_mm": rain, "wind_ms": round(1.0 + _unit(*key, "w") * 4, 1),
                "data_status": "forecast",
            })
    return out


def _suitability(temp: float, rh: float, rain: float) -> float:
    """稻瘟病/炭疽病通用的侵染适宜度 0-1：20-28℃、RH≥90、有雨最有利。"""
    t_score = 1.0 if 20 <= temp <= 28 else max(0.0, 1 - abs(temp - 24) / 12)
    rh_score = min(1.0, max(0.0, (rh - 70) / 30))
    rain_score = 1.0 if rain > 0 else 0.0
    return round(min(1.0, 0.45 * t_score + 0.4 * rh_score + 0.15 * rain_score), 4)


def _gen_truth(sc: dict, fields: list[dict], weather: list[dict], start: date,
               end: date, seed: int) -> list[dict]:
    by_field: dict[str, dict[str, dict]] = {}
    for w in weather:
        if w["data_status"] != "observed":
            continue
        by_field.setdefault(w["field_id"], {})[w["event_time"]] = w
    out = []
    for idx, f in enumerate(fields):
        series = by_field.get(f["field_id"], {})
        # 菌源到达日与品种抗性：让不同地块在不同周次发病，避免整片田同一天爆发
        span = max(20, (end - start).days - 25)
        slot = f.get("slot") or f["field_id"]
        first_day = start + timedelta(days=int(10 + _unit(seed, slot, "inoc") * span))
        resist = 3.2 + _unit(seed, slot, "resist") * 2.6
        # 少数地块整季未发病（场景设计，不是随机噪声）
        skip = _unit(seed, slot, "skip") < 0.12
        cum = 0.0
        state, onset = "none", None
        sev = 0.0
        latent_days = 0
        timeline = []
        for d in _daterange(start, end):
            w = series.get(d.isoformat())
            s = _suitability(w["temp_c"], w["rh_pct"], w["rain_mm"]) if w else 0.0
            if d >= first_day:
                cum = max(0.0, cum * 0.93 + s)
            if skip and onset is None:
                state = "none"
            elif onset is None:
                if cum > resist and state == "none":
                    state, latent_days = "latent", 0
                if state == "latent":
                    latent_days += 1
                    if latent_days >= 2:
                        state, onset = "onset", d
                        sev = 0.12
            else:
                days = (d - _d(onset)).days
                if s < 0.35 and days > 5:
                    state = "recovery"
                    sev = max(0.0, sev - 0.012)
                elif days < 4:
                    state = "onset"
                elif sev < 0.55:
                    state, sev = "developing", min(0.55, sev + 0.02 + 0.03 * s)
                else:
                    state, sev = "severe", min(0.95, sev + 0.008 + 0.02 * s)
            timeline.append({"date": d.isoformat(), "state": state,
                             "severity": round(sev, 3), "suitability": s})
        spread = {"neighbors": [fields[j]["field_id"] for j in (idx - 1, idx + 1)
                                if 0 <= j < len(fields)],
                  "wind_direction_deg": int(_unit(seed, slot, "wind") * 360),
                  "contact_risk": round(_unit(seed, slot, "contact") * 0.6, 3)}
        out.append({"truth_id": f"{sc['scenario_id']}:{f['field_id']}",
                    "field_id": f["field_id"], "crop": sc["crop"], "pest_id": sc["disease"],
                    "state": state, "onset_date": onset.isoformat() if onset else None,
                    "timeline": timeline, "spread": spread})
    return out


def _gen_observations(sc: dict, fields: list[dict], truths: list[dict], meta: dict,
                      start: date, end: date, seed: int) -> list[dict]:
    every = max(1, int(meta.get("sample_every_days") or 7))
    miss = float(meta.get("miss_rate") or 0.0)
    delay_max = max(0, int(meta.get("delay_days") or 0))
    truth_by_field = {t["field_id"]: t for t in truths}
    out = []
    for f in fields:
        t = truth_by_field.get(f["field_id"]) or {}
        timeline = {x["date"]: x for x in t.get("timeline") or []}
        k = 0
        for d in _daterange(start, end):
            if (d - start).days % every != 0:
                continue
            k += 1
            cell = timeline.get(d.isoformat()) or {}
            sev = float(cell.get("severity") or 0)
            if cell.get("state") in (None, "none", "latent"):
                continue
            if _unit(seed, f.get("slot") or f["field_id"], d.isoformat(), "miss") < miss:
                continue  # 漏检：该次采样没有被记录
            delay = int(_unit(seed, f.get("slot") or f["field_id"], d.isoformat(),
                              "delay") * (delay_max + 1))
            observed = d + timedelta(days=delay)
            if observed > end + timedelta(days=delay_max):
                continue
            level = ("mild" if sev < 0.25 else "moderate" if sev < 0.55 else "severe")
            out.append({
                "id": f"{sc['scenario_id']}:{f['field_id']}:{d.isoformat()}",
                "field_id": f["field_id"], "crop": f["crop"],
                "observed_at": observed.isoformat() + "T09:00:00",
                "sample_date": d.isoformat(), "severity": level,
                "truth_severity": round(sev, 3), "delay_days": delay,
            })
    return out


# ---------------------------------------------------------------- 真值读取（仅评估）
def read_truth(scenario_id: str, field_id: str | None = None,
               for_evaluation: bool = False) -> list[dict]:
    """真值只允许评估/测试读取；业务服务调用会直接报错。"""
    if not for_evaluation:
        raise PermissionError("scenario_truth 只允许评估/测试读取（for_evaluation=True）")
    sql = "SELECT * FROM scenario_truth WHERE scenario_id=?"
    args: list = [scenario_id]
    if field_id:
        sql += " AND field_id=?"
        args.append(field_id)
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(sql, args)]
    for r in rows:
        r["timeline"] = json.loads(r.pop("severity_timeline_json") or "[]")
        r["spread"] = json.loads(r.pop("spread_json") or "{}")
    return rows


def truth_state_on(scenario_id: str, field_id: str, day: str) -> dict | None:
    """评估用：取某地块某日的真实状态（不进业务接口）。"""
    rows = read_truth(scenario_id, field_id, for_evaluation=True)
    if not rows:
        return None
    for cell in rows[0]["timeline"]:
        if cell["date"] == day[:10]:
            return cell
    return None


def summary(scenario_id: str) -> dict:
    sc = get_scenario(scenario_id)
    if not sc:
        raise ValueError("场景不存在")
    with store.conn() as c:
        n_fields = c.execute("SELECT COUNT(*) FROM fields WHERE field_id LIKE ?",
                             (f"{scenario_id}-F%",)).fetchone()[0]
        n_weather = c.execute("SELECT COUNT(*) FROM scenario_weather WHERE scenario_id=?",
                              (scenario_id,)).fetchone()[0]
        n_obs = c.execute("SELECT COUNT(*) FROM observations WHERE note=?",
                          (scenario_id,)).fetchone()[0]
        n_truth = c.execute("SELECT COUNT(*) FROM scenario_truth WHERE scenario_id=?",
                            (scenario_id,)).fetchone()[0]
        onset = c.execute("SELECT COUNT(*) FROM scenario_truth WHERE scenario_id=? "
                          "AND onset_date IS NOT NULL", (scenario_id,)).fetchone()[0]
    return {"scenario_id": scenario_id, "fields": int(n_fields),
            "weather_rows": int(n_weather), "observations": int(n_obs),
            "truth_fields": int(n_truth), "onset_fields": int(onset),
            "window": [sc["assumed_start_date"], sc["assumed_end_date"]],
            "seed": (sc.get("meta") or {}).get("seed")}


def delete_definition(scenario_id: str) -> dict:
    with store.conn() as c:
        c.execute("DELETE FROM scenario_weather WHERE scenario_id=?", (scenario_id,))
        c.execute("DELETE FROM scenario_truth WHERE scenario_id=?", (scenario_id,))
        c.execute("DELETE FROM observations WHERE note=?", (scenario_id,))
        c.execute("DELETE FROM planting_cycles WHERE field_id LIKE ?", (f"{scenario_id}-F%",))
        c.execute("DELETE FROM fields WHERE field_id LIKE ?", (f"{scenario_id}-F%",))
        c.execute("DELETE FROM scenarios WHERE scenario_id=?", (scenario_id,))
        c.execute("DELETE FROM settings WHERE key=?", (f"scenario_meta:{scenario_id}",))
    return {"deleted": scenario_id}
