# -*- coding: utf-8 -*-
"""在线风险推理：不依赖 Spark / pyspark。

模型是 spark_rf.py 导出的 JSON 树（结构 + 叶子类别分布），这里用 numpy 走树，
与 Spark 的预测一致率见 models_v2/risk/metrics.json 的 export_agreement（测试段 ≈0.98）。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import config
from .features import matrix

LEVEL_ZH = {"low": "低", "medium": "中", "high": "高"}


class RiskModel:
    def __init__(self, model_dir: Path | None = None):
        d = model_dir or (config.MODELS / "risk")
        self.rf = json.loads((d / "rf_trees.json").read_text(encoding="utf-8"))
        self.meta = json.loads((config.DATA / "panel" / "panel_meta.json").read_text(encoding="utf-8"))
        self.panel = pd.read_csv(config.DATA / "panel" / "panel.csv", parse_dates=["week"])
        self.features = self.rf["features"]
        self.classes = self.rf["classes"]
        self.regions = self.meta["regions"]
        self.diseases = self.meta["diseases"]

    # ---------------------------------------------------------------- 预测
    def _row(self, region: str, disease: str, det_conf: float, at_week=None) -> pd.DataFrame:
        sub = self.panel[(self.panel.region == region) & (self.panel.disease == disease)]
        if at_week is not None:
            sub = sub[sub.week <= pd.Timestamp(at_week)]
        if sub.empty:
            raise KeyError(f"面板里没有 {region}/{disease} 的历史记录")
        r = sub.sort_values("week").iloc[-1:].copy()
        # 训练特征 det_conf 的口径是“上周阳性样本平均置信度”（conf_l1）。
        # 本次上传图的置信度只作证据展示，不直接写入模型特征，避免训练/服务口径漂移。
        return r

    def predict(self, region: str, disease: str, det_conf: float = 0.6,
                suppress_alert: bool = False, at_week=None,
                alert_threshold: float = 0.5) -> dict:
        row = self._row(region, disease, det_conf, at_week)
        X = matrix(row, self.regions, self.diseases).to_numpy(dtype=float)
        probs = np.zeros((1, len(self.classes)))
        votes = np.zeros(len(self.classes))
        for tree in self.rf["trees"]:
            nodes = tree["nodes"]
            i = 0
            while nodes[i]["f"] >= 0:
                i = nodes[i]["l"] if X[0][nodes[i]["f"]] <= nodes[i]["t"] else nodes[i]["r"]
            d = tree["leaf_dist"].get(str(i))
            if d:
                v = np.asarray(d, dtype=float)
                probs[0] += v / v.sum()
                votes[int(np.argmax(v))] += 1
        probs /= max(len(self.rf["trees"]), 1)
        k = int(np.argmax(probs[0]))
        level = self.classes[k]
        rr = row.iloc[0]
        base_week = pd.Timestamp(rr["week"])
        return {
            "region": region,
            "disease": disease,
            "week": str(base_week.date()),
            "target_week": str((base_week + pd.Timedelta(days=7)).date()),
            "level": level,
            "level_zh": LEVEL_ZH[level],
            "probs": {c: round(float(p), 4) for c, p in zip(self.classes, probs[0])},
            "thresholds": self.meta["thresholds"],
            "decision_threshold": round(float(alert_threshold), 4),
            "evidence": {
                "本周发生率": round(float(rr["rate"]), 4),
                "近4周均值": round(float(rr["roll4"]), 4),
                "上周发生率": round(float(rr["rate_l1"]), 4) if pd.notna(rr["rate_l1"]) else None,
                "上周阳性数": int(rr["n_pos"]) if pd.notna(rr["n_pos"]) else None,
                "上周观测数": int(rr["n_obs"]) if pd.notna(rr["n_obs"]) else None,
                "近4周降雨(mm)": round(float(rr["rain_4w"]), 1),
                "周均温(℃)": round(float(rr["tmean"]), 1),
                "周均相对湿度(%)": round(float(rr["rh"]), 1),
                "上周阳性均置信度(入模)": round(float(rr["conf_l1"]), 4) if pd.notna(rr["conf_l1"]) else None,
                "本次识图置信度(仅证据)": round(float(det_conf), 4),
            },
            "alert": bool(level == "high" and probs[0][k] >= alert_threshold and not suppress_alert),
            "suppressed": bool(suppress_alert),
        }

    # ---------------------------------------------------------------- 辅助
    def has_series(self, region: str, disease: str) -> bool:
        sub = self.panel[(self.panel.region == region) & (self.panel.disease == disease)]
        return not sub.empty

    def top_disease(self, region: str, crop: str | None = None) -> str:
        sub = self.panel[self.panel.region == region]
        if crop:
            sub = sub[sub.crop == crop]
        return sub.groupby("disease")["n_pos"].sum().idxmax()

    def diseases_of(self, crop: str) -> list[str]:
        return [d for d in self.diseases if ((self.panel.disease == d) & (self.panel.crop == crop)).any()]
