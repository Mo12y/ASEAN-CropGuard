# -*- coding: utf-8 -*-
"""Spark 作业 2：生成未来 3/5/7 天严重度训练数据（synthetic）。

规则（显式标注为构造数据，不冒充田间观测）：
  future_severity = clip(current_severity + progression_rate * forecast_days + noise, 0, 3)
  noise 由 (seed, base_sample_id, forecast_days) 哈希决定，落在 [-0.2, 0.2]。
  progression_rate 只用于生成标签，不作为线上特征。

用法：
  spark-submit --master local[2] spark/jobs/02_generate_prediction.py
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "spark"))

from common.session import get_spark, spark_meta, write_json  # noqa: E402

SEED = 20261119
DAYS = [3, 5, 7]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--train-parquet", default=str(ROOT / "data_v5" / "processed" / "train.parquet"))
    ap.add_argument("--classes", default=str(ROOT / "data_v5" / "labels" / "disease_classes.csv"))
    ap.add_argument("--output", default=str(ROOT / "data_v5" / "prediction" / "severity_training.parquet"))
    ap.add_argument("--reports", default=str(ROOT / "data_v5" / "reports"))
    args = ap.parse_args()
    t0 = time.time()
    spark = get_spark("cropguard-ew-prediction-data")
    from pyspark.sql import functions as F

    train = spark.read.parquet(args.train_parquet)
    base = (train
            .filter(F.col("severity_label").isNotNull())
            .filter(~F.col("unified_label").endswith("_healthy"))
            .select(F.col("image_id").alias("base_sample_id"),
                    F.col("crop"), F.col("disease"), F.col("unified_label").alias("disease_code"),
                    F.col("severity_label").cast("int").alias("current_severity"),
                    F.col("split")))
    n_base = base.count()

    cfg = (spark.read.option("header", True).option("inferSchema", True).csv(args.classes)
           .select(F.col("class_code").alias("cfg_code"),
                   F.col("progression_rate").cast("double").alias("progression_rate")))
    joined = base.join(cfg, base["disease_code"] == cfg["cfg_code"], "left")
    # 预测数据独立按 base_sample_id 分组划分（同一基础样本的 3/5/7 天不跨 split）
    hsplit = F.pmod(F.hash(F.lit(SEED), F.col("base_sample_id")), F.lit(100))
    joined = joined.withColumn(
        "split",
        F.when(hsplit < 70, "train").when(hsplit < 85, "val").otherwise("test"))
    rows = []
    for d in DAYS:
        h = F.pmod(F.hash(F.lit(SEED), F.col("base_sample_id"), F.lit(d)), F.lit(2001))
        noise = ((h - F.lit(1000)).cast("double") / F.lit(1000.0)) * F.lit(0.2)
        future = F.least(F.lit(3.0), F.greatest(F.lit(0.0),
                         F.col("current_severity").cast("double")
                         + F.coalesce(F.col("progression_rate"), F.lit(0.05)) * F.lit(float(d))
                         + noise))
        rows.append(joined.select(
            "base_sample_id", "crop", "disease_code", "current_severity", "split",
            F.lit(d).alias("forecast_days"),
            F.round(future, 4).alias("future_severity"),
            F.lit(True).alias("synthetic")))
    df = rows[0]
    for r in rows[1:]:
        df = df.unionByName(r)
    df = df.drop("cfg_code")
    n_rows = df.count()
    out = Path(args.output)
    df.write.mode("overwrite").parquet(str(out))
    # 供 Spark 训练读回的扁平 CSV（同一份数据，便于审计）
    df.write.mode("overwrite").option("header", True).csv(str(out.parent / "severity_training_csv"))

    dist = {f"{r['crop']}|{int(r['current_severity'])}|{int(r['forecast_days'])}":
            [round(float(r["mean_future"]), 4), int(r["n"])] for r in
            df.groupBy("crop", "current_severity", "forecast_days")
            .agg(F.round(F.avg("future_severity"), 4).alias("mean_future"), F.count("*").alias("n"))
            .collect()}
    quality = {
        "synthetic": True,
        "rule": "future = clip(current + progression_rate * days + noise, 0, 3)",
        "seed": SEED, "days": DAYS, "n_base_samples": int(n_base), "n_rows": int(n_rows),
        "split_rule": "按 base_sample_id 哈希独立划分 70/15/15；同一基础样本的 3/5/7 天不跨 split",
        "split_counts": {f"{r['split']}|{int(r['forecast_days'])}": int(r["count"]) for r in
                         df.groupBy("split", "forecast_days").count().collect()},
        "mean_future_by_group": dist,
        "note": "构造标签；指标只代表对规则拟合，不是真实田间预测准确率。",
    }
    write_json(Path(args.reports) / "prediction_data_quality.json", quality)
    write_json(Path(args.reports) / "spark_job2_meta.json", spark_meta(spark, t0))
    print(f"[spark-02] base={n_base} rows={n_rows} -> {out}")
    spark.stop()


if __name__ == "__main__":
    main()
