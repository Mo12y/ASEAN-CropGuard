# -*- coding: utf-8 -*-
"""13.1 实时气象：单次 Open-Meteo 调用取“过去 30 天 + 未来 16 天”。

forward_window 默认 30 天；诊断产品当前传入 horizon=14，由同一函数构造 14 天序列。

为什么单次调用：实测 past_days=30&forecast_days=16 一次返回 46 天且含露点，
不需要再拼归档接口（那会在最近 5 天有延迟）。
"""
from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

CACHE: dict[str, dict] = {}
TTL_SECONDS = 6 * 3600
API = "https://api.open-meteo.com/v1/forecast"
VARS = [
    "temperature_2m_max", "temperature_2m_min", "temperature_2m_mean",
    "relative_humidity_2m_mean", "precipitation_sum", "dew_point_2m_mean",
    "wind_speed_10m_max", "shortwave_radiation_sum",
]


def fetch(lat: float, lon: float, past_days: int = 30, forecast_days: int = 16,
          timeout: float = 20.0) -> dict:
    """返回 {days: [...], fetched_at, source, lat, lon}；共 past_days+forecast_days 天。"""
    key = f"{round(lat, 3)},{round(lon, 3)}"
    now = time.time()
    hit = CACHE.get(key)
    if hit and now - hit["ts"] < TTL_SECONDS:
        return hit["data"]

    q = urllib.parse.urlencode({
        "latitude": round(lat, 4), "longitude": round(lon, 4),
        "daily": ",".join(VARS), "past_days": past_days,
        "forecast_days": forecast_days, "timezone": "auto",
    })
    last_err = None
    for attempt in range(2):          # 网络抖动重试一次即可，不做复杂退避
        try:
            req = urllib.request.Request(f"{API}?{q}",
                                         headers={"User-Agent": "cropguard/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                j = json.loads(r.read().decode("utf-8"))
            last_err = None
            break
        except Exception as e:        # noqa: BLE001
            last_err = e
            time.sleep(1.5)
    if last_err is not None:
        raise RuntimeError(f"open_meteo_failed: {type(last_err).__name__}") from last_err

    d = j.get("daily") or {}
    dates = d.get("time") or []

    def col(name):
        return d.get(name) or [None] * len(dates)

    cols = {
        "t2m_max": col("temperature_2m_max"), "t2m_min": col("temperature_2m_min"),
        "t2m": col("temperature_2m_mean"), "rh2m": col("relative_humidity_2m_mean"),
        "rain": col("precipitation_sum"), "t2mdew": col("dew_point_2m_mean"),
        "ws2m": col("wind_speed_10m_max"), "srad": col("shortwave_radiation_sum"),
    }
    days = []
    for i, dt in enumerate(dates):
        days.append({
            "date": dt,
            **{k: (v[i] if i < len(v) else None) for k, v in cols.items()},
        })
    data = {"days": days, "fetched_at": datetime.now().isoformat(timespec="seconds"),
            "source": "open_meteo", "lat": lat, "lon": lon,
            "timezone": j.get("timezone"), "elevation": j.get("elevation")}
    CACHE[key] = {"ts": now, "data": data}
    return data


def forward_window(days: list[dict], horizon: int = 30) -> list[dict]:
    """今天(含)之后的 horizon 天：预报日 + 用最后 9 天均值延拓。

    延拓日逐日标 extended=True，对外必须标注，不能伪装成预报。
    """
    today = datetime.now().date()
    fut = []
    for d in days:
        if not d.get("date"):
            continue
        if datetime.fromisoformat(d["date"]).date() >= today:
            fut.append(d)
    if not fut:
        return []
    if len(fut) >= horizon:
        return [{**d, "extended": False} for d in fut[:horizon]]
    tail = fut[-9:]

    def avg(k):
        vals = [x.get(k) for x in tail if x.get(k) is not None]
        return sum(vals) / len(vals) if vals else None

    keys = ("t2m", "t2m_max", "t2m_min", "rh2m", "rain", "t2mdew", "ws2m", "srad")
    mean = {k: avg(k) for k in keys}
    out = [{**d, "extended": False} for d in fut]
    last = datetime.fromisoformat(fut[-1]["date"]).date()
    for i in range(1, horizon - len(fut) + 1):
        out.append({"date": (last + timedelta(days=i)).isoformat(), **mean,
                    "extended": True})
    return out


def wet_day(row: dict, dew_gap_c: float = 2.0, rh_pct: float = 92.0,
            rain_mm: float = 0.2) -> bool:
    """与离线 build_weather_v2 同定义：露点差<2℃ 或 RH>=92 或 降雨>=0.2mm。"""
    t, td = row.get("t2m"), row.get("t2mdew")
    rh, rain = row.get("rh2m"), row.get("rain")
    if t is not None and td is not None and (t - td) < dew_gap_c:
        return True
    if rh is not None and rh >= rh_pct:
        return True
    if rain is not None and rain >= rain_mm:
        return True
    return False


# ---------------------------------------------------------------- 30 天气候态补齐
ROOT = Path(__file__).resolve().parents[2]
SITE_DAILY = ROOT / "data_v9" / "weather" / "site_daily.parquet"
SITE_REGISTRY = ROOT / "data_v9" / "weather" / "site_registry.csv"
_CLIM: dict = {"series": None, "coords": None, "countries": None}
CLIM_KEYS = ("t2m", "t2m_max", "t2m_min", "rh2m", "rain", "t2mdew", "ws2m", "srad")
# REGIONS 用 ISO-2，site_registry.csv 用全名；选站要按同一把尺子比国家
COUNTRY_NAME = {"VN": "Vietnam", "TH": "Thailand", "PH": "Philippines", "MY": "Malaysia",
                "ID": "Indonesia", "KH": "Cambodia", "LA": "Laos", "MM": "Myanmar",
                "BN": "Brunei", "SG": "Singapore", "IN": "India", "BD": "Bangladesh",
                "CO": "Colombia", "BR": "Brazil", "GU": "Guadeloupe"}


def _country_name(c: str | None) -> str | None:
    if not c:
        return None
    c = str(c).strip()
    return COUNTRY_NAME.get(c.upper(), c)


def _climatology() -> tuple[dict, dict, dict]:
    """(site, 月-日) → 5 年均值；site → (lat, lon)；site → country。只读一次。"""
    if _CLIM["series"] is None:
        series, coords, countries = {}, {}, {}
        try:
            import pandas as pd
            # 气候态文件只含 t2m/t2m_max/t2m_min/rh2m/rain/t2mdew 等列；
            # 缺 ws2m/srad 时按"没有就 None"处理，不能让整张气候态表加载失败。
            full = pd.read_parquet(SITE_DAILY)
            keys = [k for k in CLIM_KEYS if k in full.columns]
            df = full[["date", "site", *keys]].copy()
            df["date"] = pd.to_datetime(df["date"])
            df["md"] = df["date"].dt.strftime("%m-%d")
            g = df.groupby(["site", "md"])[keys].mean()
            series = {}
            for (site, md), row in g.iterrows():
                vals = {}
                for c in CLIM_KEYS:
                    if c not in keys:
                        vals[c] = None
                        continue
                    v = row[c]
                    vals[c] = None if v != v else round(float(v), 2)
                series.setdefault(site, {})[md] = vals
            try:
                reg = pd.read_csv(SITE_REGISTRY)
                coords = {str(r["site_id"]): (float(r["lat"]), float(r["lon"]))
                          for _, r in reg.iterrows()}
                countries = {str(r["site_id"]): str(r.get("country") or "")
                             for _, r in reg.iterrows()}
            except Exception:      # noqa: BLE001
                coords, countries = {}, {}
        except Exception:      # noqa: BLE001  气候态缺失时退化为 tail-mean 延拓
            series, coords, countries = {}, {}, {}
        _CLIM["series"], _CLIM["coords"] = series, coords
        _CLIM["countries"] = countries
    return _CLIM["series"], _CLIM["coords"], _CLIM["countries"]


# 同国优先的护栏：同国站比跨国最近站远出这个倍数，就承认"同国但气候不可比"，改用最近站
SAME_COUNTRY_MAX_RATIO = 1.5


def _site_for(site_key: str | None, lat: float | None, lon: float | None,
              country: str | None = None
              ) -> tuple[str | None, float | None, bool, str | None]:
    """选气候态站点：同站点 → **同国最近** → 跨国最近（距离一并返回）。

    返回 (site, 距离km, 是否同国, 护栏码)。没有经纬度也没有站点序列时返回 (None, None, False, None)。
    为什么要同国优先：国界不是气候界线，但"给越南地块套泰国站"在答辩上说不通；
    为什么还要护栏：马来西亚只有东马一个站，西马同国站会远到 1950 km（是跨国最近站的 2.6 倍），
    这时"同国"反而更不可比，就退回最近站，并把 site/km/是否同国写进响应，让用户知道这是近似。
    """
    series, coords, countries = _climatology()
    if not series:
        return None, None, False, None
    if site_key and site_key in series:
        return site_key, 0.0, (not country or _country_name(countries.get(site_key)) ==
                               _country_name(country)), None
    if lat is None or lon is None:
        return None, None, False, None
    cand: list[tuple[float, str]] = []
    for site, (slat, slon) in coords.items():
        if site not in series:
            continue
        dy = (float(slat) - float(lat)) * 111.0
        dx = (float(slon) - float(lon)) * 111.0 * math.cos(math.radians(float(lat)))
        cand.append(((dx * dx + dy * dy) ** 0.5, site))
    if not cand:
        return None, None, False, None
    cand.sort()
    want = _country_name(country)
    if want:
        same = [(km, s) for km, s in cand if _country_name(countries.get(s)) == want]
        if same:
            if same[0][0] <= cand[0][0] * SAME_COUNTRY_MAX_RATIO:
                return same[0][1], round(same[0][0], 1), True, None
            # 同国站远出护栏：同国不等于同气候，承认并退回最近站
            return cand[0][1], round(cand[0][0], 1), False, "same_country_too_far"
    return cand[0][1], round(cand[0][0], 1), False, None


def pad_to_30(days: list[dict], site_key: str | None = None,
              lat: float | None = None, lon: float | None = None,
              horizon: int = 30, country: str | None = None) -> tuple[list[dict], str, dict]:
    """今天(含)起 horizon 天：预报段 + 17–30 天用同国最近站点气候态补齐。

    返回 (逐日序列, weather_basis, climate)；climate = {site, km, basis, same_country}，
    site/km 必须写进响应，让"用了哪个站的气候态"可追溯。补齐日一律 extended=True。
    只有连预报段都取不到（days 为空）才返回 ([], "no_forecast", {})，由调用方给 NO_WEATHER。
    """
    fut = forward_window(days, horizon=horizon)
    if not fut:
        return [], "no_forecast", {}
    real = [d for d in fut if not d.get("extended")]
    if len(real) >= horizon:
        return ([{**d, "extended": False, "basis": "forecast"} for d in real[:horizon]],
                "forecast_only", {"site": None, "km": None, "basis": "forecast_only"})
    site, km, same_country, guard = _site_for(site_key, lat, lon, country=country)
    series, _, _ = _climatology()
    if not site or not series:
        # 没有气候态就没法补到 30 天：不拿尾均值冒充 30 天天气（§5.4 → NO_WEATHER）
        return [], "no_climatology", {}
    last = datetime.fromisoformat(real[-1]["date"]).date() if real else datetime.now().date()
    out = [{**d, "extended": False, "basis": "forecast"} for d in real]
    for i in range(1, horizon - len(real) + 1):
        day = last + timedelta(days=i)
        md = day.strftime("%m-%d")
        clim = (series.get(site) or {}).get(md)
        if not clim:
            return [], "no_climatology", {}
        out.append({"date": day.isoformat(), **{k: clim.get(k) for k in CLIM_KEYS},
                    "extended": True, "basis": "climatology"})
    return out, "16d_forecast+14d_climatology", {"site": site, "km": km,
                                                 "basis": "climatology",
                                                 "same_country": bool(same_country),
                                                 "guard": guard}


def observed_stale(days: list[dict], max_age_days: int = 7) -> bool:
    """观测段最后一天距今天 > 7 天即过期；延伸段不算观测。"""
    today = datetime.now().date()
    obs = []
    for d in days or []:
        if d.get("extended") or not d.get("date"):
            continue
        dt = datetime.fromisoformat(d["date"]).date()
        if dt <= today:
            obs.append(dt)
    if not obs:
        return True
    return (today - max(obs)).days > max_age_days


def summarize(days: list[dict], horizon: int = 30) -> dict:
    """按与预测相同的 horizon 汇总，避免前端看到的气象窗口比预测窗口更长。"""
    fut = forward_window(days, horizon=horizon)
    if not fut:
        return {"ok": False, "reason": "no_forward_days"}
    extended = sum(1 for d in fut if d.get("extended"))
    tt = [d.get("t2m") for d in fut if d.get("t2m") is not None]
    return {
        "ok": True,
        "window_days": len(fut),
        "forecast_days": len(fut) - extended,
        "extended_days": extended,
        "start": fut[0]["date"], "end": fut[-1]["date"],
        "wet_days": sum(1 for d in fut if wet_day(d)),
        "rain_sum": round(sum((d.get("rain") or 0) for d in fut), 1),
        "t_mean": round(sum(tt) / len(tt), 1) if tt else None,
    }
