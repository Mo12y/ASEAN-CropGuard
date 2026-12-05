# -*- coding: utf-8 -*-
"""Spark 作业 3：训练 GBTRegressor 严重度预测模型。

特征：crop_code、disease_code、current_severity、forecast_days
标签：future_severity（由 02 作业构造，synthetic）
输出：models_v5/forecast/gbt_pipeline + metrics.json + feature_schema.json

用法：
  spark-submit --master local[2] spark/jobs/03_train_gbt.py
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "spark"))

from common.session import get_spark, spark_meta, write_json  # noqa: E402

FEATURES = ["crop", "disease_code", "current_severity", "forecast_days"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(ROOT / "data_v5" / "prediction" / "severity_training.parquet"))
    ap.add_argument("--model", default=str(ROOT / "models_v5" / "forecast" / "gbt_pipeline"))
    ap.add_argument("--out", default=str(ROOT / "models_v5" / "forecast"))
    ap.add_argument("--reports", default=str(ROOT / "data_v5" / "reports"))
    args = ap.parse_args()
    t0 = time.time()
    spark = get_spark("cropguard-ew-gbt")
    from pyspark.ml import Pipeline
    from pyspark.ml.evaluation import RegressionEvaluator
    from pyspark.ml.feature import OneHotEncoder, StringIndexer, VectorAssembler
    from pyspark.ml.regression import GBTRegressor
    from pyspark.sql import functions as F

    df = spark.read.parquet(args.input)
    train, val, test = (df.filter(F.col("split") == s).cache() for s in ("train", "val", "test"))
    print(f"[gbt] train={train.count()} val={val.count()} test={test.count()}", flush=True)

    idx_crop = StringIndexer(inputCol="crop", outputCol="crop_idx", handleInvalid="keep")
    idx_dis = StringIndexer(inputCol="disease_code", outputCol="disease_idx", handleInvalid="keep")
    ohe = OneHotEncoder(inputCols=["crop_idx", "disease_idx"],
                        outputCols=["crop_ohe", "disease_ohe"], handleInvalid="keep")
    va = VectorAssembler(inputCols=["crop_ohe", "disease_ohe", "current_severity", "forecast_days"],
                         outputCol="features")
    gbt = GBTRegressor(featuresCol="features", labelCol="future_severity",
                       maxIter=50, maxDepth=5, stepSize=0.1, seed=20261119)
    pipe = Pipeline(stages=[idx_crop, idx_dis, ohe, va, gbt])
    model = pipe.fit(train)
    pred = model.transform(test)

    metrics = {}
    for name, frame in (("val", model.transform(val)), ("test", pred)):
        metrics[name] = {}
        for metric in ("mae", "rmse", "r2"):
            ev = RegressionEvaluator(predictionCol="prediction", labelCol="future_severity", metricName=metric)
            metrics[name][metric] = round(float(ev.evaluate(frame)), 4)

    # 趋势方向准确率（同一基础样本 7 天相对当前的变化方向）
    p = pred.select("base_sample_id", "crop", "disease_code", "current_severity",
                    "forecast_days", "future_severity", "prediction").toPandas()
    p7 = p[p["forecast_days"] == 7].copy()
    p7["actual_dir"] = (p7["future_severity"] - p7["current_severity"]).map(lambda x: 1 if x >= 0.5 else (0 if x > -0.5 else -1))
    p7["pred_dir"] = (p7["prediction"] - p7["current_severity"]).map(lambda x: 1 if x >= 0.5 else (0 if x > -0.5 else -1))
    metrics["test"]["trend_direction_accuracy"] = round(float((p7["actual_dir"] == p7["pred_dir"]).mean()), 4)
    metrics["test"]["clip_range"] = "prediction clipped to [0,3] at inference"

    by_dis = {}
    for code, g in p.groupby("disease_code"):
        by_dis[code] = {
            "n": int(len(g)),
            "mae": round(float((g["prediction"] - g["future_severity"]).abs().mean()), 4),
        }
    by_day = {}
    for d, g in p.groupby("forecast_days"):
        by_day[str(int(d))] = {
            "n": int(len(g)),
            "mae": round(float((g["prediction"] - g["future_severity"]).abs().mean()), 4),
        }
    metrics["test"]["by_disease"] = by_dis
    metrics["test"]["by_forecast_days"] = by_day
    metrics["synthetic"] = True
    metrics["note"] = ("标签由规则构造，指标只代表对构造规则的拟合；"
                       "不代表真实田间预测准确率。")
    metrics["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    metrics["spark"] = spark_meta(spark, t0)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    model.write().overwrite().save(args.model)
    write_json(out / "metrics.json", metrics)
    schema = {
        "model_type": "GBTRegressor",
        "pipeline": ["StringIndexer(crop)", "StringIndexer(disease_code)",
                     "OneHotEncoder(crop_idx,disease_idx)", "VectorAssembler", "GBTRegressor"],
        "input_columns": FEATURES,
        "label_column": "future_severity",
        "output_column": "prediction",
        "clip": [0.0, 3.0],
        "forecast_days": [3, 5, 7],
        "model_version": "gbt-severity-ew1",
        "pipeline_path": str(args.model),
        "synthetic_training": True,
    }
    write_json(out / "feature_schema.json", schema)
    write_json(Path(args.reports) / "spark_job3_meta.json", spark_meta(spark, t0))
    print(json.dumps(metrics["test"], ensure_ascii=False, indent=2)[:1200])
    print(f"[gbt] model -> {args.model}")
    spark.stop()


if __name__ == "__main__":
    main()
