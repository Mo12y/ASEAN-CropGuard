# -*- coding: utf-8 -*-
"""S1-5b：把 climatology 加进特征后重训 Spark RF，检验能否超过 climatology 基线。

特征 = 原 44 维 + `clim_rate`（past-only 区域×病害滚动均值）。
对照 = 上一轮同切分的 majority / persistence / climatology / 原 RF（数值直接引用
       models_v3/risk_experiments/metrics.json，保证同一批 test 行）。

产物：models_v3/risk_clim/{rf_trees.json, metrics.json}
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import config
from .features import matrix
from .spark_rf import CLASSES, export_model, predict_proba

OUT = config.ROOT / "models_v3" / "risk_clim"


def build_xy():
    meta = json.loads((config.ROOT / "data_v3" / "panel_meta.json").read_text(encoding="utf-8"))
    p = pd.read_csv(config.ROOT / "data_v3" / "panel.csv")
    p = p[p.risk.notna()].reset_index(drop=True)
    base = matrix(p, meta["regions"], meta["diseases"])
    base["clim_rate"] = p["clim_rate"].to_numpy(float)
    feats = list(base.columns)
    y = p.risk.map({c: i for i, c in enumerate(CLASSES)}).to_numpy(int)
    return p, base.to_numpy(float), y, feats, meta


def f1_macro(y, pred):
    from sklearn.metrics import f1_score
    return float(f1_score(y, pred, average="macro"))


def high_f1(y, p, thr):
    from sklearn.metrics import f1_score
    return float(f1_score(y == 2, p[:, 2] >= thr, zero_division=0))


def run(trees: int = 150, depth: int = 6):
    from pyspark.ml.classification import RandomForestClassifier
    from pyspark.ml.feature import VectorAssembler
    from pyspark.sql import SparkSession

    p, X, y, feats, meta = build_xy()
    tr = (p.period == "train").to_numpy(); va = (p.period == "val").to_numpy(); te = (p.period == "test").to_numpy()
    spark = (SparkSession.builder.master("local[*]").appName("cropguard-risk-clim")
             .config("spark.ui.enabled", "false").config("spark.sql.shuffle.partitions", "8")
             .config("spark.driver.memory", "2g").getOrCreate())
    spark.sparkContext.setLogLevel("ERROR")
    rows = [tuple(map(float, X[i])) + (float(y[i]), str(p.period[i])) for i in range(len(X))]
    df = spark.createDataFrame(rows, feats + ["label", "period"])
    df = VectorAssembler(inputCols=feats, outputCol="features").transform(df)
    rf = RandomForestClassifier(numTrees=trees, maxDepth=depth, minInstancesPerNode=8,
                                featureSubsetStrategy="sqrt", subsamplingRate=0.9, seed=42,
                                labelCol="label", featuresCol="features")
    model = rf.fit(df.filter(df.period == "train"))

    export_model_cache = export_model(model, feats, X[tr], y[tr])

    def probs(mask):
        pdf = model.transform(df.filter(df.period == mask)).select("features").toPandas()
        Xm = np.vstack(pdf["features"].map(lambda v: np.array(v.toArray())).values)
        return predict_proba(export_model_cache, Xm)
    pv, pt = probs("val"), probs("test")
    pred_t = pt.argmax(1)

    # 阈值在 val 上选（high F1 最大）
    grid = np.linspace(0.2, 0.9, 71)
    th = float(max(grid, key=lambda t: high_f1(y[va], pv, t)))
    base = json.loads((config.ROOT / "models_v3" / "risk_experiments" / "metrics.json").read_text(encoding="utf-8"))

    res = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "n_features": len(feats), "features": feats,
        "n": {"train": int(tr.sum()), "val": int(va.sum()), "test": int(te.sum())},
        "new_rf_clim": {
            "acc": round(float((pred_t == y[te]).mean()), 4),
            "macro_f1": round(f1_macro(y[te], pred_t), 4),
            "brier": round(float(np.mean(np.sum((pt - np.eye(3)[y[te]]) ** 2, 1))), 4),
            "high_f1_at_val_threshold": round(high_f1(y[te], pt, th), 4),
            "threshold": round(th, 3),
            "val_high_f1": round(high_f1(y[va], pv, th), 4),
        },
        "reference": {
            "spark_rf_old": base["time_split"]["spark_rf"],
            "climatology": base["time_split"]["climatology"],
            "persistence": base["time_split"]["persistence"],
            "majority": base["time_split"]["majority"],
        },
    }
    res["delta_vs_climatology"] = {
        "acc": round(res["new_rf_clim"]["acc"] - res["reference"]["climatology"]["acc"], 4),
        "macro_f1": round(res["new_rf_clim"]["macro_f1"] - res["reference"]["climatology"]["macro_f1"], 4),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "rf_trees.json").write_text(json.dumps(export_model_cache, ensure_ascii=False), encoding="utf-8")
    (OUT / "metrics.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    spark.stop()
    return res


if __name__ == "__main__":
    run()
