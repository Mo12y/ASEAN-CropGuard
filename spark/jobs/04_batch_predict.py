# -*- coding: utf-8 -*-
"""Spark 作业 4：诊断记录批量预测（3/5/7 天）并落盘。

用法：
  spark-submit --master local[2] spark/jobs/04_batch_predict.py
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "spark"))

from common.session import get_spark, spark_meta, write_json  # noqa: E402
DAYS = [3, 5, 7]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "data_v4" / "app.db"))
    ap.add_argument("--model", default=str(ROOT / "models_v5" / "forecast" / "gbt_pipeline"))
    ap.add_argument("--output", default=str(ROOT / "data_v5" / "prediction" / "batch_forecast"))
    ap.add_argument("--reports", default=str(ROOT / "data_v5" / "reports"))
    args = ap.parse_args()
    t0 = time.time()
    spark = get_spark("cropguard-ew-batch-predict")
    from pyspark.ml import PipelineModel
    from pyspark.sql import functions as F

    with sqlite3.connect(args.db) as c:
        c.row_factory = sqlite3.Row
        rows = [dict(r) for r in c.execute("""SELECT id,crop_type,disease_class,current_severity,
                     diagnosis_status FROM diagnosis_record
                     WHERE diagnosis_status IN ('supported','healthy')""")]
    if not rows:
        print("[spark-04] 无诊断记录，跳过")
        write_json(Path(args.reports) / "batch_forecast_meta.json",
                   {"n_diagnosis": 0, "n_rows": 0, "skipped": "no diagnosis"})
        spark.stop()
        return
    base = spark.createDataFrame(rows)
    base = base.filter(F.col("diagnosis_status") == "supported")
    exploded = base.select(
        "id", F.col("crop_type").alias("crop"), F.col("disease_class").alias("disease_code"),
        "current_severity",
        F.explode(F.array(*[F.lit(d) for d in DAYS])).alias("forecast_days"))
    model = PipelineModel.load(args.model)
    pred = (model.transform(exploded)
            .withColumn("predicted_severity",
                        F.round(F.least(F.lit(3.0), F.greatest(F.lit(0.0), F.col("prediction"))), 4))
            .withColumn("prediction_model_version", F.lit("gbt-severity-ew1")))
    out = pred.select("id", "crop", "disease_code", "current_severity",
                      "forecast_days", "predicted_severity", "prediction_model_version")
    out.write.mode("overwrite").parquet(args.output)
    out.write.mode("overwrite").option("header", True).csv(str(Path(args.output).parent / "batch_forecast_csv"))
    n = out.count()
    meta = {"n_diagnosis": len(base.collect()), "n_rows": int(n), "days": DAYS,
            "model": args.model, "synthetic_training": True,
            "note": "批量预测只读诊断/预测输入，不写业务 warning 表。"}
    meta.update(spark_meta(spark, t0))
    write_json(Path(args.reports) / "batch_forecast_meta.json", meta)
    print(f"[spark-04] rows={n} -> {args.output}")
    spark.stop()


if __name__ == "__main__":
    main()
