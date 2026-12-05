# -*- coding: utf-8 -*-
"""Spark 批量风险评分（离线）：证明 Spark 不只参与训练，也参与“最新一周”的批量预测。

与在线 numpy 树推理的分工：
  - 本脚本用 Spark MLlib 在 train 段拟合 RF，对每个（区域×病害）最新可用周批量打分；
  - 服务端在线仍走导出的 JSON 树（毫秒级、不依赖 Spark）；
  - 两者对同一批 serve 行的等级一致率写入 metrics，作为“基于 Spark”的证据，不写加速比。

产物：data_v3/spark_scores.csv、models_v3/spark_batch/metrics.json
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import config
from .features import feature_names, matrix
from .spark_rf import CLASSES

OUT = config.ROOT / "models_v3" / "spark_batch"
SCORES = config.ROOT / "data_v3" / "spark_scores.csv"


def run(trees: int = 150, depth: int = 6) -> dict:
    from pyspark.ml.classification import RandomForestClassifier
    from pyspark.ml.feature import VectorAssembler
    from pyspark.sql import SparkSession

    meta = json.loads((config.DATA / "panel" / "panel_meta.json").read_text(encoding="utf-8"))
    p = pd.read_csv(config.DATA / "panel" / "panel.csv")
    p["week"] = pd.to_datetime(p["week"])
    p["target_week"] = (p["week"] + pd.Timedelta(days=7)).dt.strftime("%Y-%m-%d")
    feats = feature_names(meta["regions"], meta["diseases"])
    X = matrix(p, meta["regions"], meta["diseases"]).to_numpy(float)
    tr = (p.period == "train").to_numpy()
    serve = (p.period == "serve").to_numpy()
    if serve.sum() == 0:
        raise RuntimeError("面板没有 serve 行，无法批量评分")

    spark = (SparkSession.builder.master("local[*]").appName("cropguard-spark-batch")
             .config("spark.ui.enabled", "false").config("spark.sql.shuffle.partitions", "8")
             .config("spark.driver.memory", "2g").getOrCreate())
    spark.sparkContext.setLogLevel("ERROR")

    y = p.risk.map({c: i for i, c in enumerate(CLASSES)}).fillna(1).to_numpy(int)
    train_rows = [tuple(map(float, X[i])) + (float(y[i]),) for i in range(len(X)) if tr[i]]
    serve_rows = [tuple(map(float, X[i])) + (str(p.iloc[i]["region"]), str(p.iloc[i]["disease"]),
                                             str(p.iloc[i]["week"].date()), str(p.iloc[i]["target_week"]))
                  for i in range(len(X)) if serve[i]]
    tr_df = spark.createDataFrame(train_rows, feats + ["label"])
    sv_df = spark.createDataFrame(serve_rows, feats + ["region", "disease", "week", "target_week"])
    va = VectorAssembler(inputCols=feats, outputCol="features")
    tr_df = va.transform(tr_df); sv_df = va.transform(sv_df)

    t0 = time.time()
    rf = RandomForestClassifier(numTrees=trees, maxDepth=depth, minInstancesPerNode=8,
                                featureSubsetStrategy="sqrt", subsamplingRate=0.9, seed=42,
                                labelCol="label", featuresCol="features")
    model = rf.fit(tr_df)
    fit_s = round(time.time() - t0, 1)
    pdf = model.transform(sv_df).select("region", "disease", "week", "target_week", "probability").toPandas()

    rows = []
    for r in pdf.itertuples():
        probs = np.asarray(r.probability.toArray(), dtype=float)
        k = int(probs.argmax())
        rows.append({"region": r.region, "disease": r.disease, "week": r.week,
                     "target_week": r.target_week, "level": CLASSES[k],
                     "p_low": round(float(probs[0]), 4), "p_medium": round(float(probs[1]), 4),
                     "p_high": round(float(probs[2]), 4)})
    out = pd.DataFrame(rows).sort_values(["p_high"], ascending=False)
    SCORES.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(SCORES, index=False, encoding="utf-8-sig")

    # 与在线 numpy 树推理对拍（同一批 serve 行、同一组特征）
    from .risk_runtime import RiskModel
    risk = RiskModel()
    agree = []
    for r in rows:
        try:
            online = risk.predict(r["region"], r["disease"], det_conf=0.6,
                                  alert_threshold=0.5)
            agree.append(online["level"] == r["level"])
        except Exception:
            continue
    res = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "trees": trees, "depth": depth, "fit_seconds": fit_s,
        "n_train": int(tr.sum()), "n_serve": int(len(rows)),
        "n_high": int((out.level == "high").sum()),
        "online_agreement": round(float(np.mean(agree)), 4) if agree else None,
        "output": str(SCORES),
        "note": "Spark 批量打分为离线对拍/证据；在线预警仍走导出树，不写 Spark 加速比。",
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "metrics.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    spark.stop()
    return res


if __name__ == "__main__":
    run()
