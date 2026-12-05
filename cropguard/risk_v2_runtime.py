# -*- coding: utf-8 -*-
"""S1-5b 实验模型的在线推理封装（已设为线上默认，原 RF 保留为对照）。

特征 = 原 44 维 + clim_rate（past-only），模型 = models_v3/risk_clim/rf_trees.json。
在修正“分母跨作物混算”后的面板上重训：test macro-F1 0.6934（原 RF 0.6767；
climatology 0.6895），Brier 0.4056（原 RF 0.4084；climatology 0.4848），
高风险阈值由 val 定为 0.35。默认模型可在 /api/settings 的 risk_model_default 切回 v1。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import config
from .features import matrix
from .risk_runtime import LEVEL_ZH, RiskModel
from .spark_rf import predict_proba


class RiskModelV2:
    def __init__(self, base: RiskModel | None = None):
        self.base = base or RiskModel()
        self.panel = pd.read_csv(config.ROOT / "data_v3" / "panel.csv", parse_dates=["week"])
        self.meta = json.loads((config.ROOT / "data_v3" / "panel_meta.json").read_text(encoding="utf-8"))
        self.rf = json.loads((config.ROOT / "models_v3" / "risk_clim" / "rf_trees.json").read_text(encoding="utf-8"))
        self.threshold = 0.35

    def predict(self, region: str, disease: str, det_conf: float = 0.6) -> dict:
        sub = self.panel[(self.panel.region == region) & (self.panel.disease == disease)]
        if sub.empty:
            raise KeyError(f"面板里没有 {region}/{disease} 的历史记录")
        row = sub.sort_values("week").iloc[-1:].copy()
        X = matrix(row, self.base.regions, self.base.diseases)
        X["clim_rate"] = row["clim_rate"].to_numpy(float)
        p = predict_proba(self.rf, X.to_numpy(float))[0]
        k = int(p.argmax())
        level = self.rf["classes"][k]
        rr = row.iloc[0]
        base_week = pd.Timestamp(rr["week"])
        return {
            "region": region, "disease": disease, "week": str(base_week.date()),
            "target_week": str((base_week + pd.Timedelta(days=7)).date()),
            "level": level, "level_zh": LEVEL_ZH[level],
            "probs": {c: round(float(v), 4) for c, v in zip(self.rf["classes"], p)},
            "thresholds": self.base.meta["thresholds"], "decision_threshold": self.threshold,
            "evidence": {"本周发生率": round(float(rr["rate"]), 4),
                         "近4周均值": round(float(rr["roll4"]), 4),
                         "clim_rate": round(float(rr["clim_rate"]), 4),
                         "近4周降雨(mm)": round(float(rr["rain_4w"]), 1),
                         "本次识图置信度(仅证据)": round(float(det_conf), 4)},
            "alert": bool(level == "high" and p[2] >= self.threshold),
            "model_version": "RF150_clim_v3_20261115",
            "note": "实验模型，需显式指定 model=v2；默认仍为 v1 基线模型。",
        }
