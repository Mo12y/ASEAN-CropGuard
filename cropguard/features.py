# -*- coding: utf-8 -*-
"""风险模型的特征定义（训练与在线推理共用一套，避免训练/服务两套口径）。"""
from __future__ import annotations

import json
import math

import pandas as pd

NUM_COLS = [
    "rate", "rate_l1", "rate_l2", "rate_l3", "rate_l4", "roll4", "trend",
    "det_conf", "sev_l1", "npos_l1", "nobs_l1",
    "tmean", "tmax", "tmin", "rh", "rain", "rain_days", "rain_4w",
    "rain_l1", "rain_l2", "tmean_l1", "tmean_l2",
    "week_sin", "week_cos", "crop_id",
]
CAT_COLS = ["region", "disease"]


def add_features(df: pd.DataFrame, regions: list[str], diseases: list[str]) -> pd.DataFrame:
    out = df.copy()
    # 识图置信度：训练用"上周阳性样本平均置信度"作代理，在线用本次上传图的置信度
    out["det_conf"] = out.get("conf_l1", pd.Series([0.5] * len(out))).fillna(0.5)
    week = pd.to_datetime(out["week"])
    out["week_sin"] = week.dt.isocalendar().week.astype(float).map(lambda w: math.sin(2 * math.pi * w / 52.0))
    out["week_cos"] = week.dt.isocalendar().week.astype(float).map(lambda w: math.cos(2 * math.pi * w / 52.0))
    for c in NUM_COLS:
        if c not in out:
            out[c] = 0.0
        out[c] = pd.to_numeric(out[c], errors="coerce").fillna(0.0)
    for r in regions:
        out[f"region__{r}"] = (out["region"] == r).astype(float)
    for d in diseases:
        out[f"disease__{d}"] = (out["disease"] == d).astype(float)
    return out


def feature_names(regions: list[str], diseases: list[str]) -> list[str]:
    return NUM_COLS + [f"region__{r}" for r in regions] + [f"disease__{d}" for d in diseases]


def matrix(df: pd.DataFrame, regions: list[str], diseases: list[str]) -> pd.DataFrame:
    f = add_features(df, regions, diseases)
    return f[feature_names(regions, diseases)]
