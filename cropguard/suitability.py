# -*- coding: utf-8 -*-
"""气象适宜性（weather suitability）：未来数日环境是否有利于稻瘟病感染。

定位
----
回答：未来 N 天，该地块的气象条件是否有利于稻瘟病感染/发展？
不回答：未来一定发病、发病率多少、疫情范围。

红线（不可越）
--------------
1. 输出只是**环境适宜性**，不是发病概率，不参与正式病害预警队列；
2. 规则是试点简化版，不是 BLASTAM/EPIRICE 复刻，也没有田间病害标签可验证；
3. 数据状态必须如实：live（实时抓取）/ cached（缓存日值，近似）/ stale（过期）
   / unavailable（不可用）。取不到就报错，不得用旧数据冒充实时；
4. 结论恒为 advisory：qualification=rule_based、operational_status=advisory、formal=0。

两种模式
--------
live     Open-Meteo 逐小时温度/相对湿度/降水 → 小时级判据（primary）
         适宜小时：20°C ≤ T ≤ 28°C 且 RH ≥ 90%
         日 wet  ：rain > 0 或 适宜小时 ≥ 12
         high    ：适宜小时 ≥ 12 且 rain > 0
         medium  ：适宜小时 6–11，或连续 2 天 wet
         low     ：其余
cached   data/weather/cache.json 的日值 → 日值代理判据（approximate）
         Tmean = (tmax + tmin) / 2；湿润代理 = rain ≥ 1mm 或 sun_h ≤ 3h
         high    ：连续 2 天 20–28°C 且湿润代理成立
         medium  ：1 天满足
         low     ：其余
         缓存日值是**实况**，不是当时发布的预报；窗口会如实标成实况窗口。
"""
from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

from . import config

RULE_VERSION = "blast-suit-v1.0"
RULE_BASIS = "试点简化规则（叶面湿润代理的气象阈值），非 BLASTAM/EPIRICE 实现"
RULE_SOURCES = [
    "IRRI 稻瘟病叶面湿润时长与感染适温区间（20–28°C）文献区间",
    "BLASTAM（Koshimizu 等）叶面湿润小时数思路的简化借用，未复刻其完整判据",
]
CLAIM = "环境适宜性，不是发病概率；未经田间验证"
ACTION_TEXT = {
    "high": "未来数日环境利于感染：加密田间巡查，重点看病斑是否扩展；按当地植保指导决定是否预防用药",
    "medium": "环境条件部分满足：保持常规巡查频次，雨后重点检查下部叶片",
    "low": "环境条件不利于感染：按常规管理即可，无需额外处置",
    "unavailable": "气象数据不可用：不下结论，请检查网络或稍后重试",
}

T_MIN_C, T_MAX_C, RH_MIN_PCT = 20.0, 28.0, 90.0
SUIT_HOURS_HIGH = 12
SUIT_HOURS_MEDIUM = 6
WET_SUN_H = 3.0
WET_RAIN_MM = 1.0

API_BASE = "https://api.open-meteo.com/v1/forecast"
HTTP_TIMEOUT_S = 3.0
LIVE_TTL_S = 600.0            # 同地块 10 分钟内不重复抓取
STALE_AFTER_H = 30.0          # 缓存超过 30h 未更新即标 stale

# 进程内 TTL 缓存：(field_id, days) -> (expire_ts, payload)
_MEMO: dict[tuple, tuple[float, dict]] = {}

REQUIRED_FIELDS = {
    "available": bool, "suitability": str, "window_start": str,
    "window_end": str, "conditions_met": list, "conditions_missed": list,
    "data_status": str, "rule_version": str, "fetched_at": str,
    "action": str, "claim": str,
}


# ---------------------------------------------------------------- 小工具
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _today() -> date:
    return date.today()


def _f(v, default=None):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return x if math.isfinite(x) else default


def _cache_path() -> Path:
    return Path(config.ROOT) / "data" / "weather" / "cache.json"


def load_cache() -> dict:
    p = _cache_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def nearest_cache_entry(cache: dict, lat: float, lng: float) -> tuple[str | None, dict | None, float | None]:
    """按坐标取最近的缓存条目（缓存按产区中心落盘，不是逐地块）。

    返回 (cache_key, entry, distance_km)；缓存为空时全 None。
    """
    best_key, best, best_d = None, None, None
    for key, entry in (cache.get("fields") or {}).items():
        params = entry.get("params") or {}
        elat, elng = _f(params.get("latitude")), _f(params.get("longitude"))
        if elat is None or elng is None:
            continue
        d = haversine_km(lat, lng, elat, elng)
        if best_d is None or d < best_d:
            best_key, best, best_d = key, entry, d
    return best_key, best, (round(best_d, 1) if best_d is not None else None)


# ---------------------------------------------------------------- 实时抓取
def fetch_live(lat: float, lng: float, days: int,
               timeout: float = HTTP_TIMEOUT_S) -> dict:
    """Open-Meteo 逐小时预报。失败抛异常，由调用方降级；绝不返回伪造数据。"""
    params = {
        "latitude": round(float(lat), 3), "longitude": round(float(lng), 3),
        "hourly": "temperature_2m,relative_humidity_2m,precipitation",
        "forecast_days": max(1, min(7, int(days))),
        "timezone": "auto",
    }
    url = API_BASE + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "CropGuard/1.0 (research)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310（固定 https 端点）
        raw = json.loads(resp.read().decode("utf-8"))
    if not (raw.get("hourly") or {}).get("time"):
        raise ValueError("Open-Meteo 返回缺少 hourly.time")
    return raw


def _hourly_by_day(raw: dict, days: int) -> list[dict]:
    """把逐小时序列按日期分组，只保留**当前时刻之后**的小时。

    今天的部分小时已经过去，用它们判断"未来适宜性"是错的，因此按剩余小时数
    如实记录 hours_considered；剩余不足 6 小时的天不参与判定（标 skipped）。
    """
    h = raw.get("hourly") or {}
    times = h.get("time") or []
    temps = h.get("temperature_2m") or []
    rhs = h.get("relative_humidity_2m") or []
    rains = h.get("precipitation") or []
    now = datetime.now()
    cutoff = now.replace(minute=0, second=0, microsecond=0)
    buckets: dict[str, dict] = {}
    for i, ts in enumerate(times):
        try:
            dt = datetime.fromisoformat(str(ts))
        except ValueError:
            continue
        if dt < cutoff:
            continue
        key = dt.date().isoformat()
        b = buckets.setdefault(key, {"date": key, "hours": 0, "suitable": 0,
                                     "rain_mm": 0.0, "temps": [], "rhs": []})
        t = _f(temps[i] if i < len(temps) else None)
        rh = _f(rhs[i] if i < len(rhs) else None)
        rain = _f(rains[i] if i < len(rains) else None, 0.0)
        b["hours"] += 1
        b["rain_mm"] += rain
        if t is not None and rh is not None:
            b["temps"].append(t)
            b["rhs"].append(rh)
            if T_MIN_C <= t <= T_MAX_C and rh >= RH_MIN_PCT:
                b["suitable"] += 1
    out = []
    for key in sorted(buckets)[:max(1, int(days))]:
        b = buckets[key]
        n = b["hours"]
        rain = round(b["rain_mm"], 1)
        suitable = b["suitable"]
        skipped = n < 6
        wet = (rain > 0) or (suitable >= SUIT_HOURS_HIGH)
        if skipped:
            level = None
        elif suitable >= SUIT_HOURS_HIGH and rain > 0:
            level = "high"
        elif SUIT_HOURS_MEDIUM <= suitable < SUIT_HOURS_HIGH:
            level = "medium"
        elif wet:
            level = "wet"
        else:
            level = "low"
        met, missed = [], []
        (met if suitable >= SUIT_HOURS_HIGH else missed).append(
            f"适宜小时 ≥ {SUIT_HOURS_HIGH}（实际 {suitable}h）")
        (met if rain > 0 else missed).append(f"当日有降水（实际 {rain}mm）")
        out.append({
            "date": key, "hours_considered": n, "suitable_hours": suitable,
            "rain_mm": rain, "wet": wet, "partial": n < 24,
            "skipped": skipped, "provisional": level,
            "tmean_c": round(sum(b["temps"]) / len(b["temps"]), 1) if b["temps"] else None,
            "rh_mean": round(sum(b["rhs"]) / len(b["rhs"]), 0) if b["rhs"] else None,
            "conditions_met": met, "conditions_missed": missed,
        })
    return out


def _resolve_hourly_levels(days_rows: list[dict]) -> list[dict]:
    """按整体规则给每天定级：high 优先；medium=适宜小时 6–11 或连续 2 天 wet。"""
    usable = [d for d in days_rows if not d["skipped"]]
    wet_run = 0
    for d in days_rows:
        if d["skipped"]:
            d["suitability"] = None
            d["conditions_missed"] = ["当日可用小时不足 6 小时，未判定"]
            wet_run = 0
            continue
        if d["provisional"] == "high":
            d["suitability"] = "high"
            wet_run = 0
        elif d["provisional"] == "medium":
            d["suitability"] = "medium"
            wet_run = 0
        elif d["wet"]:
            wet_run += 1
            d["suitability"] = "medium" if wet_run >= 2 else "low"
            if d["suitability"] == "medium":
                d["conditions_met"].append("连续 2 天达到 wet 条件")
        else:
            wet_run = 0
            d["suitability"] = "low"
        d.pop("provisional", None)
    levels = [d["suitability"] for d in usable if d.get("suitability")]
    if not usable:
        return days_rows
    if "high" in levels:
        overall = "high"
    elif "medium" in levels:
        overall = "medium"
    else:
        overall = "low"
    for d in days_rows:
        d["overall_hint"] = overall
    return days_rows


def _daily_proxy(daily: list[dict], days: int) -> list[dict]:
    """缓存日值模式：只有 tmax/tmin/rain/sun，判据是近似代理。"""
    rows = []
    for d in daily[-max(1, int(days)):]:
        tmax, tmin = _f(d.get("tmax_c")), _f(d.get("tmin_c"))
        rain, sun = _f(d.get("rain_mm"), 0.0), _f(d.get("sun_h"), 0.0)
        tmean = round((tmax + tmin) / 2, 1) if tmax is not None and tmin is not None else None
        temp_ok = tmean is not None and T_MIN_C <= tmean <= T_MAX_C
        humid = (rain >= WET_RAIN_MM) or (sun <= WET_SUN_H)
        met, missed = [], []
        (met if temp_ok else missed).append(
            f"日均温在 {int(T_MIN_C)}–{int(T_MAX_C)}°C（实际 {tmean}°C）")
        (met if humid else missed).append(
            f"湿润代理成立：降水 ≥ {WET_RAIN_MM}mm 或日照 ≤ {WET_SUN_H}h"
            f"（实际 {rain}mm / {sun}h）")
        rows.append({
            "date": d.get("date"), "tmean_c": tmean, "rain_mm": rain, "sun_h": sun,
            "temp_ok": temp_ok, "humid_proxy": humid,
            "conditions_met": met, "conditions_missed": missed,
            "proxy_candidate": bool(temp_ok and humid),
        })
    # high：连续 2 天满足；medium：1 天满足；low：都不满足
    run, overall = 0, "low"
    best_run = 0
    for r in rows:
        run = run + 1 if r["proxy_candidate"] else 0
        best_run = max(best_run, run)
    hit = sum(1 for r in rows if r["proxy_candidate"])
    if best_run >= 2:
        overall = "high"
    elif hit >= 1:
        overall = "medium"
    for r in rows:
        if best_run >= 2:
            r["suitability"] = "high" if r["proxy_candidate"] else "low"
        elif hit >= 1:
            r["suitability"] = "medium" if r["proxy_candidate"] else "low"
        else:
            r["suitability"] = "low"
        r.pop("proxy_candidate", None)
    return rows


# ---------------------------------------------------------------- 汇总
def _payload(field: dict, days: int) -> dict:
    base = {
        "crop": field.get("crop"), "disease": "blast",
        "days": days, "rule_version": RULE_VERSION, "rule_basis_text": RULE_BASIS,
        "rule_sources": RULE_SOURCES, "claim": CLAIM,
        "qualification": "rule_based", "operational_status": "advisory",
        "formal": 0, "risk_time_basis": "forecast",
        "source_type": "weather_forecast", "processing_stage": "rule_decision",
        "field": {"field_id": field.get("field_id"), "name": field.get("name"),
                  "crop": field.get("crop"), "province": field.get("province"),
                  "province_name": field.get("province_name"),
                  "county": field.get("county"), "lat": field.get("lat"),
                  "lng": field.get("lng")},
        "caveats": [
            "规则为试点简化，非 BLASTAM/EPIRICE 正式实现",
            "无田间病害标签，不能据此计算预警准确率",
            "结论是环境适宜性，不是发病概率",
        ],
    }
    return base


def _unavailable(field: dict, days: int, reason: str, data_status: str = "unavailable") -> dict:
    out = _payload(field, days)
    out.update({
        "available": False, "suitability": "unavailable",
        "window_start": None, "window_end": None, "days_detail": [],
        "conditions_met": [], "conditions_missed": [reason],
        "data_status": data_status, "fetched_at": None, "source": "open-meteo",
        "source_license": "CC-BY 4.0", "error": reason,
        "action": ACTION_TEXT["unavailable"],
    })
    return out


def assess(field: dict, days: int = 3, allow_live: bool = True,
           use_memo: bool = True) -> dict:
    """对一块地给出气象适宜性结论。

    field 需要 field_id/lat/lng（其余字段仅用于展示）。取不到任何数据时
    返回 available=False + 明确原因，不返回"看起来正常"的结果。
    """
    days = max(1, min(7, int(days or 3)))
    lat, lng = _f(field.get("lat")), _f(field.get("lng"))
    if lat is None or lng is None:
        return _unavailable(field, days, "地块缺少坐标，无法获取气象数据")

    memo_key = (field.get("field_id") or f"{lat},{lng}", days, bool(allow_live))
    if use_memo:
        hit = _MEMO.get(memo_key)
        if hit and hit[0] > time.time():
            return hit[1]

    payload = None
    if allow_live:
        try:
            # 多取一天：今天往往只剩几个小时，剔除后仍要凑满 days 个可用日
            raw = fetch_live(lat, lng, days + 1)
            rows = _resolve_hourly_levels(_hourly_by_day(raw, days + 1))
            usable = [r for r in rows if not r["skipped"]][:days]
            if not usable:
                raise ValueError("未来窗口内可用小时不足，无法判定")
            levels = [r["suitability"] for r in usable]
            overall = ("high" if "high" in levels
                       else ("medium" if "medium" in levels else "low"))
            payload = _payload(field, days)
            payload.update({
                "available": True, "suitability": overall,
                "window_start": usable[0]["date"], "window_end": usable[-1]["date"],
                "days_detail": rows,
                "conditions_met": [f"{r['date']}：{x}" for r in usable
                                   for x in r["conditions_met"]][:8],
                "conditions_missed": [f"{r['date']}：{x}" for r in usable
                                      for x in r["conditions_missed"]][:8],
                "data_status": "live", "fetched_at": _now(),
                "source": "open-meteo", "source_license": "CC-BY 4.0",
                "rule_basis": "hourly", "error": None,
                "action": ACTION_TEXT.get(overall, ACTION_TEXT["low"]),
                "location": {"lat": lat, "lng": lng},
                "window_kind": "forecast",
                "days_used": len(usable),
            })
        except Exception as exc:  # 网络/解析失败 → 降级到缓存，但不伪装成 live
            payload = None
            live_error = str(exc)[:160]
    else:
        live_error = "未尝试实时抓取"

    if payload is None:
        cache = load_cache()
        key, entry, dist = nearest_cache_entry(cache, lat, lng)
        if not entry or not entry.get("available") or not entry.get("daily"):
            return _unavailable(
                field, days,
                f"实时气象不可用（{live_error}），且无可用缓存日值")
        daily = entry["daily"]
        last = str((daily[-1] or {}).get("date") or "")
        fetched = entry.get("fetched_at") or cache.get("fetched_at")
        stale = False
        try:
            age_h = (datetime.now() - datetime.fromisoformat(str(fetched))).total_seconds() / 3600
            stale = age_h > STALE_AFTER_H
        except Exception:
            stale = True
        try:
            stale = stale or date.fromisoformat(last) < (_today() - timedelta(days=1))
        except Exception:
            stale = True
        rows = _daily_proxy(daily, days)
        usable = rows
        levels = [r["suitability"] for r in usable]
        overall = "high" if "high" in levels else ("medium" if "medium" in levels else "low")
        payload = _payload(field, days)
        payload.update({
            "available": True, "suitability": overall,
            "window_start": usable[0]["date"] if usable else None,
            "window_end": usable[-1]["date"] if usable else None,
            "days_detail": rows,
            "conditions_met": [f"{r['date']}：{x}" for r in usable
                               for x in r["conditions_met"]][:8],
            "conditions_missed": [f"{r['date']}：{x}" for r in usable
                                  for x in r["conditions_missed"]][:8],
            "data_status": "stale" if stale else "cached",
            "fetched_at": fetched, "source": "open-meteo (cache)",
            "source_license": "CC-BY 4.0",
            "rule_basis": "daily_proxy", "error": None,
            "live_error": live_error,
            "action": ACTION_TEXT.get(overall, ACTION_TEXT["low"]),
            "location": {"lat": lat, "lng": lng},
            "cache_key": key, "cache_distance_km": dist,
            "window_kind": "observed",  # 缓存日值是实况窗口，不是预报窗口
            "claim": CLAIM + "；当前为缓存日值实况窗口，不是预报窗口",
            "risk_time_basis": "current",
        })
        payload["caveats"] = payload["caveats"] + [
            "缓存只有日值，湿度用日照/降水代理，属于近似判据",
            f"缓存日值窗口为 {payload['window_start']}–{payload['window_end']}（实况）",
        ]
        if stale:
            payload["caveats"].append("缓存已过期：不能作为当前或未来的环境判断")

    if use_memo:
        _MEMO[memo_key] = (time.time() + LIVE_TTL_S, payload)
    return payload


def advisory_warning_fields(result: dict) -> dict:
    """如果要落成 advisory 记录，用这套字段（资格恒定，不会被提升为正式）。"""
    return {
        "type": "weather_suitability",
        "risk_time_basis": result.get("risk_time_basis") or "forecast",
        "source_type": "weather_forecast",
        "processing_stage": "rule_decision",
        "qualification": "rule_based",
        "operational_status": "advisory",
        "formal": 0,
        "data_status": result.get("data_status"),
    }


def clear_memo() -> None:
    _MEMO.clear()
