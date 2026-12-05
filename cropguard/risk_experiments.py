# -*- coding: utf-8 -*-
"""阶段一 S1-5 / S1-6：风险模型对照、跨区域留出、概率校准与阈值重定。

对照（同一特征矩阵、同一标签）：
  - 基线：多数类、persistence（下周=本周等级）、climatology（区域×病害训练期均值）
  - 模型：LogisticRegression、RandomForest（sklearn，与 Spark RF 同超参量级）、HistGradientBoosting（GBDT 对照）
  - 主链 Spark RF 的 test 概率从 models_v2/risk/rf_trees.json 读出，单独列一行

评估：
  A. 时间外推：train → test（现有切分）
  B. 跨区域留出：水稻 6 区域逐区留出（训练其它区域 → 测该区域）；榴莲只有 2 区域，报告不可行
  C. 概率校准：Brier、p(high) 可靠性分箱、阈值重定（val 上最大化 high-F1）

产物：models_v3/risk_experiments/metrics.json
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
from .features import matrix
from .spark_rf import predict_proba

OUT = config.ROOT / "models_v3" / "risk_experiments"
CLASSES = ["low", "medium", "high"]


def load():
    meta = json.loads((config.DATA / "panel" / "panel_meta.json").read_text(encoding="utf-8"))
    panel = pd.read_csv(config.DATA / "panel" / "panel.csv")
    panel = panel[panel.risk.notna()].reset_index(drop=True)
    X = matrix(panel, meta["regions"], meta["diseases"]).to_numpy(float)
    y = panel.risk.map({c: i for i, c in enumerate(CLASSES)}).to_numpy(int)
    return panel, X, y, meta


def score(y, p):
    pred = p.argmax(1)
    onehot = np.zeros_like(p); onehot[np.arange(len(y)), y] = 1
    conf = p.max(1)
    return {
        "n": int(len(y)),
        "acc": round(float((pred == y).mean()), 4),
        "macro_f1": round(float(f1_score(y, pred, average="macro")), 4),
        "brier": round(float(np.mean(np.sum((p - onehot) ** 2, 1))), 4),
        "logloss": round(float(-np.mean(np.log(np.clip(p[np.arange(len(y)), y], 1e-12, 1)))), 4),
        "high_f1": round(float(f1_score(y == 2, pred == 2, zero_division=0)), 4),
    }


def reliability(p_high, y_high, bins=5):
    edges = np.linspace(0, 1, bins + 1)
    rows = []
    for i in range(bins):
        m = (p_high >= edges[i]) & (p_high < edges[i + 1]) if i < bins - 1 else (p_high >= edges[i])
        if m.sum():
            rows.append({"bin": f"{edges[i]:.1f}-{edges[i+1]:.1f}", "n": int(m.sum()),
                         "mean_p": round(float(p_high[m].mean()), 3),
                         "observed": round(float(y_high[m].mean()), 3)})
    return rows


def baselines(panel, y, tr, te):
    out = {}
    out["majority"] = np.full((te.sum(), 3), 1 / 3)
    out["majority"][:, int(np.bincount(y[tr]).argmax())] = 1.0
    # persistence：本周发生率 → 等级
    th = np.array([0.0294, 0.0684])

    def bucket(r):
        return 2 if r >= th[1] else (1 if r >= th[0] else 0)

    pers = panel.loc[te, "rate"].map(bucket).to_numpy(int)
    p = np.full((te.sum(), 3), 0.05); p[np.arange(len(pers)), pers] = 0.9
    out["persistence"] = p
    # climatology：区域×病害训练期 next_rate 均值
    trp = panel[tr].groupby(["region", "disease"]).next_rate.mean()
    glob = panel[tr].next_rate.mean()
    cl = [bucket(trp.get((r, d), glob)) for r, d in zip(panel.loc[te, "region"], panel.loc[te, "disease"])]
    p2 = np.full((te.sum(), 3), 0.05); p2[np.arange(len(cl)), np.array(cl)] = 0.9
    out["climatology"] = p2
    return out


def fit_models(Xtr, ytr):
    return {
        "logreg": make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000)),
        "rf": RandomForestClassifier(n_estimators=300, max_depth=8, min_samples_leaf=3,
                                     class_weight="balanced", random_state=42, n_jobs=-1),
        "gbdt": HistGradientBoostingClassifier(max_depth=4, learning_rate=0.08, max_iter=200,
                                               random_state=42),
    }


def run():
    panel, X, y, meta = load()
    tr = (panel.period == "train").to_numpy()
    va = (panel.period == "val").to_numpy()
    te = (panel.period == "test").to_numpy()
    res = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "n": {"train": int(tr.sum()), "val": int(va.sum()), "test": int(te.sum())},
           "time_split": {}, "by_region": {}, "calibration": {}}

    # A. 时间外推
    for name, bl in baselines(panel, y, tr, te).items():
        res["time_split"][name] = score(y[te], bl)
    for name, m in fit_models(X[tr], y[tr]).items():
        m.fit(X[tr], y[tr])
        res["time_split"][name] = score(y[te], m.predict_proba(X[te]))

    # Spark RF 主链（读取已导出树）
    rf = json.loads((config.MODELS / "risk" / "rf_trees.json").read_text(encoding="utf-8"))
    p_spark = predict_proba(rf, X[te])
    res["time_split"]["spark_rf"] = score(y[te], p_spark)

    # B. 跨区域留出（水稻 6 区域）
    rice = panel[panel.crop == "rice"].reset_index(drop=True)
    Xr = matrix(rice, meta["regions"], meta["diseases"]).to_numpy(float)
    yr = rice.risk.map({c: i for i, c in enumerate(CLASSES)}).to_numpy(int)
    for reg in sorted(rice.region.unique()):
        te_m = (rice.region == reg).to_numpy()
        tr_m = ~te_m
        row = {}
        for name, m in fit_models(Xr[tr_m], yr[tr_m]).items():
            m.fit(Xr[tr_m], yr[tr_m])
            row[name] = score(yr[te_m], m.predict_proba(Xr[te_m]))
        row["majority"] = score(yr[te_m], np.tile(np.eye(3)[int(np.bincount(yr[tr_m]).argmax())], (te_m.sum(), 1)))
        res["by_region"][reg] = row

    # C. 概率校准与阈值（用一个 sklearn RF 作为可重训代表；Spark 概率单独看）
    rf_sk = RandomForestClassifier(n_estimators=300, max_depth=8, min_samples_leaf=3,
                                   class_weight="balanced", random_state=42, n_jobs=-1).fit(X[tr], y[tr])
    pv = rf_sk.predict_proba(X[va]); pt = rf_sk.predict_proba(X[te])
    pv_spark = predict_proba(rf, X[va]); pt_spark = predict_proba(rf, X[te])

    def best_threshold(p, yy):
        grid = np.linspace(0.2, 0.9, 71)
        best = max(grid, key=lambda t: f1_score(yy == 2, p[:, 2] >= t, zero_division=0))
        return round(float(best), 3), round(float(f1_score(yy == 2, p[:, 2] >= best, zero_division=0)), 4)

    th_sk, f1_sk = best_threshold(pv, y[va])
    th_sp, f1_sp = best_threshold(pv_spark, y[va])
    res["calibration"] = {
        "sklearn_rf": {
            "reliability_test": reliability(pt[:, 2], y[te] == 2),
            "brier_test": score(y[te], pt)["brier"],
            "threshold_from_val": th_sk, "val_high_f1": f1_sk,
            "test_high_f1_at_threshold": round(float(f1_score(y[te] == 2, pt[:, 2] >= th_sk, zero_division=0)), 4),
        },
        "spark_rf": {
            "reliability_test": reliability(pt_spark[:, 2], y[te] == 2),
            "brier_test": score(y[te], pt_spark)["brier"],
            "threshold_from_val": th_sp, "val_high_f1": f1_sp,
            "test_high_f1_at_threshold": round(float(f1_score(y[te] == 2, pt_spark[:, 2] >= th_sp, zero_division=0)), 4),
            "current_threshold": 0.5,
        },
        "note": "阈值在 val 上最大化 high 类 F1；当前系统用 0.5，未做校准。",
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "metrics.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res["time_split"], ensure_ascii=False, indent=1))
    print("by_region rice:")
    for k, v in res["by_region"].items():
        print(" ", k, {m: v[m]["macro_f1"] for m in ("logreg", "rf", "gbdt", "majority")})
    print("calibration:", json.dumps(res["calibration"], ensure_ascii=False)[:600])
    return res


if __name__ == "__main__":
    run()
