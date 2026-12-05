# -*- coding: utf-8 -*-
"""§4.2 特征清单的 v10 实现（离线训练与在线推理的唯一实现）。

与 v9 的 cropguard/early2/risk_features.py 的区别（这是 §4.1 规则 1 的要求）：
v9 把 K / r_d / w_f_mean 当特征，这三项是生成器内部量，会把"生成器动力学"直接喂给模型。
v10 一律剔除，只保留：当前状态与滞后、实测气象窗口、预报气象窗口、物候、病种常数。

FEATURE_COLS 是训练与在线必须一致的唯一顺序；feature_schema.json 由它生成。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

OBS_WINDOWS = (7, 14, 30)
FC_WINDOWS = (3, 7, 14)

STATE_COLS = ["s_t", "s_lag1", "s_lag3", "s_lag7", "ds", "s_over_theta",
              "days_since_first"]
WEATHER_STATS = ["t2m_mean", "t2m_max", "t2m_min", "rh_mean", "rh_min",
                 "rain_sum", "wet_days", "opt_days"]
DISEASE_COLS = ["t_min", "t_opt", "t_max", "rh_min", "incubation_days"]
CATEGORICAL = ["crop", "disease", "country"]
# 输出保留的键与标签列（其余输入列一律不带出，避免 seed / generator_version 之类的生成器痕迹流进训练表）
KEY_COLS = ["object_id", "t", "crop", "disease", "country", "stage", "theta"]
LABEL_COLS = ["event_3", "event_7", "event_14", "event_30",
              "time_to_event", "censor"]

# §4.1 规则 1：这三类生成器内部量绝不允许作为特征
# §14.1 追加：初侵染率 beta / beta_d 同样属于生成器内部量
FORBIDDEN = frozenset({"K", "r_d", "p_event", "w_f_mean", "inoculum",
                       "management", "seed", "eps", "sigma",
                       "beta", "beta_d", "initial_infection"})


def stage_columns(stages) -> list[str]:
    """物候 one-hot 列名；stage 词表来自 crop_calendar 的窗口名 + off_season。"""
    return [f"stage_{s}" for s in sorted(set(stages) | {"off_season"})]


def feature_cols(stages) -> list[str]:
    cols = list(STATE_COLS)
    for w in OBS_WINDOWS:
        cols += [f"obs_{s}_{w}" for s in WEATHER_STATS]
    for w in FC_WINDOWS:
        cols += [f"fc_{s}_{w}" for s in WEATHER_STATS]
    cols += stage_columns(stages)
    cols += ["days_from_sowing"]
    cols += DISEASE_COLS
    return cols


def _windows(pos: np.ndarray, width: int, future: bool) -> np.ndarray:
    """行 × width 的索引矩阵；越界处为 -1。"""
    if future:
        idx = pos[:, None] + np.arange(1, width + 1)[None, :]
    else:
        idx = pos[:, None] - np.arange(width - 1, -1, -1)[None, :]
    return idx


def _take(arr: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """按索引取窗口；越界（<0 或超尾）一律置 nan，不夹到边界值冒充观测。"""
    bad = (idx < 0) | (idx >= len(arr))
    safe = np.where(bad, 0, idx)
    out = arr[safe].astype(float)
    out[bad] = np.nan
    return out


def _stats(block: np.ndarray) -> dict:
    """block: 行 × 窗口。nan 安全；全 nan 的窗口返回 nan（不编造）。"""
    import warnings
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        finite = np.isfinite(block)
        any_ok = finite.any(axis=1)
        mean = np.where(any_ok, np.nanmean(np.where(finite, block, np.nan), axis=1), np.nan)
        mx = np.where(any_ok, np.nanmax(np.where(finite, block, np.nan), axis=1), np.nan)
        mn = np.where(any_ok, np.nanmin(np.where(finite, block, np.nan), axis=1), np.nan)
    return {"mean": mean, "max": mx, "min": mn}


def _sowing_dates(cal_windows: list[tuple[str, int, int]]) -> tuple[int, int] | None:
    """该 (作物, 国家) 的播种窗口；没有播种窗口时退到该组合最早的窗口并记录。"""
    for name, s, e in cal_windows:
        if name == "sowing":
            return s, e
    if cal_windows:
        first = min(cal_windows, key=lambda w: w[1])
        return first[1], first[2]
    return None


def days_from_sowing(dates: pd.DatetimeIndex, sowing: int) -> np.ndarray:
    """距最近一次播种窗口起点的天数；播种起点用 mmdd 近似到该年。"""
    mm = sowing // 100
    dd = sowing % 100
    out = np.empty(len(dates), dtype=float)
    for i, d in enumerate(dates):
        try:
            start = pd.Timestamp(year=d.year, month=int(mm), day=int(dd))
        except ValueError:      # 2-29 之类
            start = pd.Timestamp(year=d.year, month=int(mm), day=1)
        if d < start:
            try:
                start = pd.Timestamp(year=d.year - 1, month=int(mm), day=int(dd))
            except ValueError:
                start = pd.Timestamp(year=d.year - 1, month=int(mm), day=1)
        out[i] = (d - start).days
    return out


def build_features(samples: pd.DataFrame, weather: pd.DataFrame,
                   disease_const: dict, cal_windows: dict, stages_all) -> pd.DataFrame:
    """samples 需含 object_id/t/s_t/theta/crop/disease/country/stage 与四个事件标签；
    weather 索引为 DatetimeIndex，含 t2m/rh2m/rain/wet_day。"""
    cols = feature_cols(stages_all)
    if samples.empty:
        out = samples.copy()
        for c in cols:
            out[c] = np.nan
        return out

    smp = samples.copy()
    smp["t"] = pd.to_datetime(smp["t"])
    smp = smp.sort_values(["object_id", "t"]).reset_index(drop=True)

    # 状态滞后（按 object 内序列位移；episode 前 7 天为空，属预期）
    g = smp.groupby("object_id", sort=False)["s_t"]
    smp["s_lag1"] = g.shift(1)
    smp["s_lag3"] = g.shift(3)
    smp["s_lag7"] = g.shift(7)
    smp["ds"] = smp["s_t"] - smp["s_lag1"]
    smp["s_over_theta"] = smp["s_t"] / smp["theta"]
    smp["days_since_first"] = g.cumcount().astype(float)

    w = weather.sort_index()
    widx = w.index
    t_arr = pd.to_numeric(w["t2m"], errors="coerce").to_numpy(float)
    rh_arr = pd.to_numeric(w["rh2m"], errors="coerce").to_numpy(float)
    rain_arr = np.nan_to_num(pd.to_numeric(w["rain"], errors="coerce").to_numpy(float), nan=0.0)
    wet_arr = (pd.array(w["wet_day"], dtype="boolean").fillna(False).to_numpy(dtype=bool)
               if "wet_day" in w else rain_arr >= 1.0).astype(float)

    for c in cols:
        if c not in smp:
            smp[c] = np.nan

    for disease, grp in smp.groupby("disease", sort=False):
        if disease not in disease_const:
            continue
        const = disease_const[disease]
        pos = widx.get_indexer(pd.DatetimeIndex(grp["t"]))
        ok = pos >= 0
        opt = ((t_arr >= const["t_min"]) & (t_arr <= const["t_max"])).astype(float)

        for future, wins in ((False, OBS_WINDOWS), (True, FC_WINDOWS)):
            for width in wins:
                idx = _windows(pos, width, future)
                idx[~ok] = -1
                prefix = "fc" if future else "obs"
                st = _stats(_take(t_arr, idx))
                smp.loc[grp.index, f"{prefix}_t2m_mean_{width}"] = st["mean"]
                smp.loc[grp.index, f"{prefix}_t2m_max_{width}"] = st["max"]
                smp.loc[grp.index, f"{prefix}_t2m_min_{width}"] = st["min"]
                st_rh = _stats(_take(rh_arr, idx))
                smp.loc[grp.index, f"{prefix}_rh_mean_{width}"] = st_rh["mean"]
                smp.loc[grp.index, f"{prefix}_rh_min_{width}"] = st_rh["min"]
                smp.loc[grp.index, f"{prefix}_rain_sum_{width}"] = np.where(
                    ok, np.nansum(_take(rain_arr, idx), axis=1), np.nan)
                smp.loc[grp.index, f"{prefix}_wet_days_{width}"] = np.where(
                    ok, np.nansum(_take(wet_arr, idx), axis=1), np.nan)
                smp.loc[grp.index, f"{prefix}_opt_days_{width}"] = np.where(
                    ok, np.nansum(_take(opt, idx), axis=1), np.nan)

    # 物候 one-hot
    for c in stage_columns(stages_all):
        smp[c] = (smp["stage"] == c.replace("stage_", "")).astype(float)

    # 距播种天数
    smp["days_from_sowing"] = np.nan
    for (crop, country), grp in smp.groupby(["crop", "country"], sort=False):
        sowing = _sowing_dates(cal_windows.get((crop, country), []))
        if not sowing:
            continue
        smp.loc[grp.index, "days_from_sowing"] = days_from_sowing(
            pd.DatetimeIndex(grp["t"]), sowing[0])

    # 病种常数
    for c in DISEASE_COLS:
        smp[c] = smp["disease"].map(lambda d: disease_const.get(d, {}).get(c, np.nan))

    # 只带出键、标签与特征；生成器内部列（seed / generator_version 等）不参与训练表
    keep = [c for c in KEY_COLS + LABEL_COLS if c in smp.columns]
    return smp[keep + cols].reset_index(drop=True)


def build_live_row(*, s0: float, theta: float, disease: str, crop: str, country: str,
                   stage: str, weather_days: list[dict], disease_const: dict,
                   cal_windows: dict, stages_all, today=None,
                   sat_lags: tuple[float | None, ...] = (None, None, None)) -> dict:
    """在线单条特征：用与训练完全相同的窗口代码算，避免"在线另写一份"。

    weather_days 为 weather_now 的逐日 dict（含 date/t2m/rh2m/rain）。
    sat_lags 依次是 1/3/7 天前的严重度（来自同一地块历史诊断），缺则为 None，
    由服务端按训练中位数填补并在响应里标注。
    """
    from . import weather_now

    rows = []
    for d in weather_days or []:
        if not d.get("date"):
            continue
        day = dict(d)
        day["wet_day"] = weather_now.wet_day(d)
        rows.append(day)
    if not rows:
        raise ValueError("weather_days 为空，无法组特征")

    wdf = pd.DataFrame(rows)
    wdf["date"] = pd.to_datetime(wdf["date"])
    wdf = wdf.drop_duplicates("date").set_index("date").sort_index()
    for c in ("t2m", "rh2m", "rain"):
        if c not in wdf:
            wdf[c] = np.nan

    t = pd.Timestamp(today) if today is not None else wdf.index.max()
    one = pd.DataFrame([{
        "object_id": f"live|{disease}", "t": t, "s_t": float(s0), "theta": float(theta),
        "crop": crop, "disease": disease, "country": country,
        "stage": stage or "off_season",
        "event_3": 0, "event_7": 0, "event_14": 0, "event_30": 0,
        "time_to_event": None, "censor": 1,
    }])
    feat = build_features(one, wdf, disease_const, cal_windows, stages_all)

    for lag, val in zip(("s_lag1", "s_lag3", "s_lag7"), sat_lags):
        if val is not None:
            feat.loc[0, lag] = float(val)
    if sat_lags[0] is not None:
        feat.loc[0, "ds"] = float(s0) - float(sat_lags[0])

    row = feat.iloc[0]
    return {c: (None if pd.isna(row[c]) else float(row[c]))
            for c in feature_cols(stages_all)}
