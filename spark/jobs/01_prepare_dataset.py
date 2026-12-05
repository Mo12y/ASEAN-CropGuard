# -*- coding: utf-8 -*-
"""Spark 作业 1：数据接入、校验、去重、标签/严重度合并、分组划分、Parquet 输出。

用法：
  spark-submit --master local[2] spark/jobs/01_prepare_dataset.py
  spark-submit --master local[2] spark/jobs/01_prepare_dataset.py \
      --labels data_v5/labels/unified_labels.csv --output data_v5/processed

说明：图像哈希/尺寸由 scripts/verify_dataset.py 预计算（避免 Spark 端重复解码 1.2 万张图）；
本作业在 Spark 侧完成存在性/格式/范围校验、SHA256 去重、标签一致性、组泄漏检查与分区落盘。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "spark"))

from common.session import get_spark, spark_meta, write_json  # noqa: E402

REQUIRED = ["image_id", "image_path", "sha256", "crop", "original_label", "unified_label",
            "disease", "disease_type", "severity_label", "severity_source", "group_id",
            "split", "width", "height", "format"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--labels", default=str(ROOT / "data_v5" / "labels" / "unified_labels.csv"))
    ap.add_argument("--classes", default=str(ROOT / "data_v5" / "labels" / "disease_classes.csv"))
    ap.add_argument("--output", default=str(ROOT / "data_v5" / "processed"))
    ap.add_argument("--reports", default=str(ROOT / "data_v5" / "reports"))
    args = ap.parse_args()
    t0 = time.time()
    spark = get_spark("cropguard-ew-prepare")

    from pyspark.sql import Window, functions as F

    df = spark.read.option("header", True).option("inferSchema", True).csv(args.labels)
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        raise SystemExit(f"缺少列：{missing}")
    n_raw = df.count()
    df = (df
          .filter(F.col("image_path").isNotNull() & F.col("sha256").isNotNull())
          # MPO 是相机双帧 JPEG，PIL 可正常读取，不按坏图丢弃
          .filter(F.upper(F.col("format")).isin("JPEG", "JPG", "PNG", "BMP", "WEBP", "MPO"))
          .filter(F.col("crop").isin("rice", "durian"))
          .filter(F.col("split").isin("train", "val", "test")))
    n_valid = df.count()

    # SHA256 完全重复：保留路径字典序最小的一条
    dedup = (df.withColumn("_rn", F.row_number().over(
        Window.partitionBy("sha256").orderBy("image_path")))
        .filter(F.col("_rn") == 1).drop("_rn"))
    n_dedup = dedup.count()

    # 标签与严重度范围
    classes = [r["class_code"] for r in
               spark.read.option("header", True).csv(args.classes).select("class_code").collect()]
    bad_labels = [r["unified_label"] for r in
                  dedup.select("unified_label").distinct().collect()
                  if r["unified_label"] not in classes]
    if bad_labels:
        raise SystemExit(f"存在未登记统一标签：{bad_labels}")
    bad_sev = dedup.filter(
        F.col("severity_label").isNotNull() &
        (~F.col("severity_label").cast("int").isin(0, 1, 2, 3))).count()
    if bad_sev:
        raise SystemExit(f"严重度越界 {bad_sev} 行")

    # 组泄漏：同一 group_id 不得跨 split
    leaks = (dedup.groupBy("group_id").agg(F.countDistinct("split").alias("k"))
             .filter(F.col("k") > 1).count())
    if leaks:
        raise SystemExit(f"存在 {leaks} 个组跨 split，拒绝落盘")

    # 类别/严重度分布
    by_class = {f"{r['crop']}|{r['unified_label']}|{r['split']}": int(r["n"]) for r in
                dedup.groupBy("crop", "unified_label", "split").count()
                .withColumnRenamed("count", "n").collect()}
    sev_dist = {f"{r['crop']}|{r['severity_label']}": int(r["n"]) for r in
                dedup.groupBy("crop", "severity_label").count()
                .withColumnRenamed("count", "n").collect()}

    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    dedup.cache()
    dedup.write.mode("overwrite").parquet(str(out / "metadata.parquet"))
    for split in ("train", "val", "test"):
        (dedup.filter(F.col("split") == split)
         .write.mode("overwrite").parquet(str(out / f"{split}.parquet")))

    quality = {
        "n_raw": int(n_raw), "n_valid": int(n_valid), "n_dedup": int(n_dedup),
        "removed_by_sha256": int(n_valid - n_dedup),
        "bad_severity_rows": int(bad_sev), "group_cross_split": int(leaks),
        "by_class_split": by_class, "severity_distribution": sev_dist,
        "label_note": "severity 为 HSV 弱标注；缺失值保留 null，训练时 mask=0。",
    }
    meta = spark_meta(spark, t0)
    write_json(Path(args.reports) / "data_quality.json", quality)
    write_json(Path(args.reports) / "spark_job_meta.json", meta)
    print(f"[spark] raw={n_raw} valid={n_valid} dedup={n_dedup} leaks={leaks}")
    print(f"[spark] -> {out}")
    spark.stop()


if __name__ == "__main__":
    main()
