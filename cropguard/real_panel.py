# -*- coding: utf-8 -*-
"""阶段三：真实周度观测面板 + 单作物—害虫组合连续性验证。

数据源：Zenodo 21972083（DA-PhilRice Midsayap 试验站，366 周，2018-01—2024-12，
灯诱 White stemborer / Rice black bug 计数 + NASA POWER 气象），CC 开放数据。
这不是模拟数据；用于验证“真实周度序列 → t+1 风险分级”链路，并做连续性检查。

产物：data_v3/real_panel.csv、data_v3/real_panel_meta.json、models_v3/real_panel/metrics.json
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from . import config

SRC = config.ROOT / "data_v3" / "external" / "zenodo" / "weekly_lot_a_with_moon_dataset.csv"
OUT = config.ROOT / "models_v3" / "real_panel"


def load():
    d = pd.read_csv(SRC)
    d["date"] = pd.to_datetime(d["Date"], format="%m/%d/%Y")
    d["week"] = d["date"].dt.to_period("W-SUN").dt.start_time
    num = d.select_dtypes(include=[np.number]).columns.tolist()
    d = d.groupby("week", as_index=False)[num].mean()       # 重复周取均值
    d = d.sort_values("week").reset_index(drop=True)
    return d


def continuity(d):
    gaps = d.week.diff().dt.days.dropna()
    return {
        "weeks": int(len(d)),
        "date_start": str(d.week.min().date()), "date_end": str(d.week.max().date()),
        "expected_weeks": int((d.week.max() - d.week.min()).days / 7 + 1),
        "max_gap_days": int(gaps.max()), "weeks_with_gap_gt_7d": int((gaps > 7).sum()),
        "duplicate_raw_dates": int(pd.read_csv(SRC).duplicated(subset=["Date"]).sum()),
        "missing_cells": int(d.isna().sum().sum()),
        "longest_consecutive_weeks": int((gaps <= 7).groupby((gaps > 7).cumsum()).sum().max()),
    }


def build():
    d = load()
    c = continuity(d)
    target = "WSB"
    d["next"] = d[target].shift(-1)
    train_end = int(len(d) * 0.6)
    val_end = int(len(d) * 0.8)
    q1, q2 = d["next"].iloc[:train_end].quantile([0.5, 0.8]).tolist()

    def bucket(x):
        return 2 if x >= q2 else (1 if x >= q1 else 0)

    d["risk"] = d["next"].map(bucket)
    for lag in (1, 2, 3, 4):
        d[f"y_l{lag}"] = d[target].shift(lag)
    d["roll4"] = d[target].rolling(4, min_periods=1).mean()
    for col in ("T2M", "RH2M", "PRECTOTCORR", "WS2M"):
        d[f"{col}_l1"] = d[col].shift(1)
    d["rain4"] = d["PRECTOTCORR"].rolling(4, min_periods=1).sum()
    d["month_sin"] = np.sin(2 * np.pi * d.week.dt.month / 12)
    d["month_cos"] = np.cos(2 * np.pi * d.week.dt.month / 12)
    feats = [f"y_l{i}" for i in (1, 2, 3, 4)] + ["roll4", "T2M", "RH2M", "PRECTOTCORR",
             "WS2M", "rain4", "month_sin", "month_cos"] + [f"{c}_l1" for c in
             ("T2M", "RH2M", "PRECTOTCORR", "WS2M")]
    d = d.dropna(subset=feats + ["risk"]).reset_index(drop=True)
    d["period"] = np.where(np.arange(len(d)) < train_end * 0.95, "train",
                           np.where(np.arange(len(d)) < val_end * 0.95, "val", "test"))
    d["region"] = "midsayap_ph"
    d["crop"] = "rice"
    d["disease"] = "stem_borer"
    d.to_csv(config.ROOT / "data_v3" / "real_panel.csv", index=False, encoding="utf-8-sig")

    X = d[feats].to_numpy(float)
    y = d.risk.to_numpy(int)
    tr = (d.period == "train").to_numpy(); va = (d.period == "val").to_numpy(); te = (d.period == "test").to_numpy()

    def score(name, p):
        pred = p.argmax(1) if p.ndim > 1 else p
        probs = p if p.ndim > 1 else np.eye(3)[pred]
        return {"acc": round(float((pred == y[te]).mean()), 4),
                "macro_f1": round(float(f1_score(y[te], pred, average="macro")), 4),
                "brier": round(float(np.mean(np.sum((probs - np.eye(3)[y[te]]) ** 2, 1))), 4)}

    res = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "source": "Zenodo 21972083 (DA-PhilRice Midsayap weekly surveillance + NASA POWER)",
           "target": "White stemborer (WSB) light-trap count, t+1 level low/medium/high",
           "continuity": c, "thresholds": {"low_lt": round(q1, 2), "high_ge": round(q2, 2)},
           "n": {"train": int(tr.sum()), "val": int(va.sum()), "test": int(te.sum())},
           "features": feats, "time_split": {}}
    p = np.full((te.sum(), 3), 1 / 3)
    p[:, int(np.bincount(y[tr]).argmax())] = 1.0
    res["time_split"]["majority"] = score("majority", p)
    # persistence / climatology
    pers = np.array([bucket(v) for v in d.loc[te, "y_l1"]])
    p = np.full((te.sum(), 3), 0.05); p[np.arange(len(pers)), pers] = 0.9
    res["time_split"]["persistence"] = score("persistence", p)
    clim = bucket(float(d.loc[tr, "next"].mean()))
    p = np.full((te.sum(), 3), 0.05); p[:, clim] = 0.9
    res["time_split"]["climatology"] = score("climatology", p)
    models = {
        "logreg": make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000)),
        "rf": RandomForestClassifier(n_estimators=300, max_depth=6, min_samples_leaf=3,
                                     class_weight="balanced", random_state=42, n_jobs=-1),
        "gbdt": HistGradientBoostingClassifier(max_iter=200, max_depth=4, learning_rate=0.08,
                                               random_state=42),
    }
    for k, m in models.items():
        m.fit(X[tr], y[tr])
        res["time_split"][k] = score(k, m.predict_proba(X[te]))
    (config.ROOT / "data_v3" / "real_panel_meta.json").write_text(
        json.dumps({"continuity": c, "thresholds": res["thresholds"], "rows": int(len(d))},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "metrics.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return res


if __name__ == "__main__":
    build()
