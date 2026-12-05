# -*- coding: utf-8 -*-
"""30 天风险模型特征：离线训练与在线推理的唯一实现。

离线（scripts/v9/train_risk_model.py）与在线（cropguard/early2/risk_model.py）
都必须调用这里的 build_row / weather_days / to_matrix，禁止各自实现一份，
否则特征不同构会让在线概率不可信。
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

CATEGORICAL = ["crop", "class", "country"]
# 与 scripts/labels/build_constructed_events_v3.py 的 SLOW 保持一致（标签构造口径）
SLOW_CLASSES = frozenset({"durian_rhizoctonia", "durian_blight"})
NUMERIC = [
    "s0", "r_state", "theta", "K", "r_d", "w_f_mean", "weather_gap_days",
    "horizon_days", "slow_disease", "n_samples",
    "rain_sum", "wet_days", "mean_t", "mean_rh", "mean_f",
    "f_p10", "f_p90", "max_wet_run",
]
WEATHER_KEYS = ["rain_sum", "wet_days", "mean_t", "mean_rh", "mean_f",
                "f_p10", "f_p90", "max_wet_run"]


def _agg_weather(weather_days):
    if not weather_days:
        return {k: math.nan for k in WEATHER_KEYS}
    rain = [d.get("rain") or 0.0 for d in weather_days]
    rh = [d.get("rh2m") for d in weather_days]
    t = [d.get("t2m") for d in weather_days]
    f = [d.get("f") for d in weather_days if d.get("f") is not None]
    wet = [d.get("wet") for d in weather_days if d.get("wet") is not None]
    run = best = 0
    for w in wet:
        run = run + 1 if w else 0
        best = max(best, run)
    vals = [x for x in rh if x is not None]
    ts = [x for x in t if x is not None]
    return {
        "rain_sum": float(sum(rain)),
        "wet_days": float(sum(1 for w in wet if w)),
        "mean_t": float(np.mean(ts)) if ts else math.nan,
        "mean_rh": float(np.mean(vals)) if vals else math.nan,
        "mean_f": float(np.mean(f)) if f else math.nan,
        "f_p10": float(np.percentile(f, 10)) if f else math.nan,
        "f_p90": float(np.percentile(f, 90)) if f else math.nan,
        "max_wet_run": float(best),
    }


def slow_disease_of(class_name) -> int:
    """慢病标记，口径与标签构造一致。"""
    return int(class_name in SLOW_CLASSES)


def weather_days(rows, class_name):
    """逐日补 wet / f，供 build_row 聚合。rows 为逐日 dict 列表。

    与离线标签构造同定义：wet 用 weather_now.wet_day，f 用 progression.f_day。
    缺参数或缺字段时该日 f 为 NaN（不编造）。
    """
    from . import progression, weather_now

    params, _ = progression._load()
    if not class_name or class_name not in params.index:
        return []
    p = params.loc[class_name]
    out = []
    for d in rows or []:
        wet = weather_now.wet_day(d)
        try:
            fv = progression.f_day(d, p, wet)
        except Exception:  # noqa: BLE001
            fv = None
        out.append({
            "t2m": d.get("t2m"), "rh2m": d.get("rh2m"), "rain": d.get("rain"),
            "t2mdew": d.get("t2mdew"), "wet": wet,
            "f": fv if fv is not None and np.isfinite(fv) else None,
        })
    return out


def build_row(feats: dict) -> dict:
    """feats 至少含 s0, theta, K, r_d, w_f_mean, weather_gap_days, horizon_days,
    slow_disease, n_samples, crop, class, country；weather_days 为逐日 dict 列表。"""
    s0 = feats.get("s0")
    theta = feats.get("theta")
    r = (float(s0) / float(theta)) if (s0 is not None and theta) else math.nan
    out = {
        "s0": s0, "r_state": r, "theta": theta, "K": feats.get("K"),
        "r_d": feats.get("r_d"), "w_f_mean": feats.get("w_f_mean"),
        "weather_gap_days": feats.get("weather_gap_days"),
        "horizon_days": feats.get("horizon_days", 30),
        "slow_disease": int(bool(feats.get("slow_disease"))),
        "n_samples": feats.get("n_samples"),
    }
    out.update(_agg_weather(feats.get("weather_days") or []))
    out["crop"] = feats.get("crop")
    out["class"] = feats.get("class")
    out["country"] = feats.get("country")
    return out


def categories_of(rows) -> dict:
    """从训练行固定类别词表，写进 feature_schema.json，在线按同一词表编码。"""
    df = pd.DataFrame(rows)
    cats = {}
    for c in CATEGORICAL:
        vals = df[c].dropna().astype(str).unique().tolist() if c in df else []
        cats[c] = sorted(vals)
    return cats


def to_matrix(rows, categories: dict | None = None) -> pd.DataFrame:
    """数值列转 float，类别列按 categories（缺省用本批数据）固定 category 顺序。"""
    if isinstance(rows, pd.DataFrame):
        df = rows.copy()
    else:
        df = pd.DataFrame(rows)
    for c in NUMERIC:
        if c not in df:
            df[c] = math.nan
        df[c] = pd.to_numeric(df[c], errors="coerce")
    for c in CATEGORICAL:
        if c not in df:
            df[c] = None
        df[c] = df[c].where(df[c].notna(), None)
        if categories and categories.get(c):
            df[c] = pd.Categorical(df[c].astype(object), categories=categories[c])
        else:
            df[c] = df[c].astype("category")
    return df[NUMERIC + CATEGORICAL]
