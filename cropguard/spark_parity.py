# -*- coding: utf-8 -*-
"""S1-4（补）：Spark 复跑一致性 + 导出树对拍。

v3 Prompt §6 要求“Spark 报对拍与复跑，不写加速比”，本脚本只回答两件事：
  1. 同参数、同 seed 连跑两次，预测是否逐条一致；
  2. 导出的 JSON 树（服务端 numpy 推理）与 Spark 预测的一致率。

产物：models_v3/spark_parity/metrics.json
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

OUT = config.ROOT / "models_v3" / "spark_parity"


def run(trees: int = 150, depth: int = 6):
    from pyspark.ml.classification import RandomForestClassifier
    from pyspark.ml.feature import VectorAssembler
    from pyspark.sql import SparkSession

    meta = json.loads((config.DATA / "panel" / "panel_meta.json").read_text(encoding="utf-8"))
    p = pd.read_csv(config.DATA / "panel" / "panel.csv")
    p = p[p.risk.notna()].reset_index(drop=True)
    X = matrix(p, meta["regions"], meta["diseases"]).to_numpy(float)
    y = p.risk.map({c: i for i, c in enumerate(CLASSES)}).to_numpy(int)
    feats = list(matrix(p.iloc[:1], meta["regions"], meta["diseases"]).columns)
    tr = (p.period == "train").to_numpy(); te = (p.period == "test").to_numpy()

    spark = (SparkSession.builder.master("local[*]").appName("cropguard-parity")
             .config("spark.ui.enabled", "false").config("spark.sql.shuffle.partitions", "8")
             .config("spark.driver.memory", "2g").getOrCreate())
    spark.sparkContext.setLogLevel("ERROR")
    rows = [tuple(map(float, X[i])) + (float(y[i]), str(p.period[i])) for i in range(len(X))]
    df = spark.createDataFrame(rows, feats + ["label", "period"])
    df = VectorAssembler(inputCols=feats, outputCol="features").transform(df)

    def fit():
        rf = RandomForestClassifier(numTrees=trees, maxDepth=depth, minInstancesPerNode=8,
                                    featureSubsetStrategy="sqrt", subsamplingRate=0.9, seed=42,
                                    labelCol="label", featuresCol="features")
        return rf.fit(df.filter(df.period == "train"))

    t0 = time.time(); m1 = fit(); t1 = time.time(); m2 = fit(); t2 = time.time()
    pdf = m1.transform(df.filter(df.period == "test")).select("features").toPandas()
    Xte = np.vstack(pdf["features"].map(lambda v: np.array(v.toArray())).values)
    pred1 = m1.transform(df.filter(df.period == "test")).select("prediction").toPandas()["prediction"].to_numpy()
    pred2 = m2.transform(df.filter(df.period == "test")).select("prediction").toPandas()["prediction"].to_numpy()

    exported = export_model(m1, feats, X[tr], y[tr])
    p_tree = predict_proba(exported, Xte).argmax(1)

    res = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "trees": trees, "depth": depth,
        "fit_seconds": [round(t1 - t0, 1), round(t2 - t1, 1)],
        "rerun_agreement": round(float((pred1 == pred2).mean()), 4),
        "export_vs_spark_agreement": round(float((p_tree == pred1).mean()), 4),
        "n_test": int(len(pred1)),
        "note": "同 seed 两次拟合；一致率 <1 说明 Spark RF 在该版本下仍有非确定性（并行子采样顺序）。",
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "metrics.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    spark.stop()
    return res


if __name__ == "__main__":
    run()
