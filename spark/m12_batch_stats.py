# -*- coding: utf-8 -*-
"""Batch scoring + statistics on the v2 label set (Spark 3.5.9, cluster).

Scope
  input : split_assignments.parquet, final_labels.parquet, ew_dataset.parquet
  output: hdfs:///user/hadoop/cropguard/batch_v2/*.parquet  (no report files)

Products
  class_split_counts   class x split image counts and share
  source_split_counts  source x split image counts
  group_leak_check     group -> number of distinct splits (must be all 1)
  label_checks         long table of row-count / null / severity consistency checks
  ew_predictions       30-day risk score for every event row (GBT, Spark MLlib)
  ew_summary           per split / per case_type / per case PR-AUC and event rate
  ew_pr_auc            single-row evaluator output

Boundary: this job is ordinary distributed Spark SQL + Spark MLlib; the driver
only collects the small summary tables and the fitted GBT model.  The dedup
job's driver-side union-find is NOT reused or re-claimed as distributed graph
processing here.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

FEATS = ["sev_now", "sev_slope", "n_obs", "gap_ratio", "horizon_days",
         "w_f_mean", "w_rain_sum", "w_rh_mean", "w_t_mean",
         "seq_sev_mean", "seq_sev_max", "seq_f_mean", "seq_rain_sum"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--labels", required=True, help="dir with split_assignments + final_labels")
    ap.add_argument("--ew", required=True, help="ew_dataset.parquet")
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-iter", type=int, default=60)
    ap.add_argument("--master", default=None)
    args = ap.parse_args()

    from pyspark.ml import Pipeline
    from pyspark.ml.classification import GBTClassifier
    from pyspark.ml.evaluation import BinaryClassificationEvaluator
    from pyspark.ml.feature import OneHotEncoder, StringIndexer, VectorAssembler
    from pyspark.ml.functions import vector_to_array
    from pyspark.sql import SparkSession
    from pyspark.sql import functions as F
    from pyspark.sql.types import DoubleType

    t0 = time.time()
    b = (SparkSession.builder.appName("cropguard-batch-v2")
         .config("spark.sql.shuffle.partitions", "8").config("spark.ui.enabled", "false"))
    if args.master:
        b = b.master(args.master)
    spark = b.getOrCreate()
    spark.sparkContext.setLogLevel("WARN")
    out = args.out.rstrip("/")

    assigns = spark.read.parquet(f"{args.labels}/split_assignments.parquet")
    final = spark.read.parquet(f"{args.labels}/final_labels.parquet")

    # ---------------- statistics ----------------
    n_split = assigns.count()
    n_final = final.count()
    n_dup_final = (final.groupBy("image_id").count().filter(F.col("count") > 1).count())

    cls = (final.groupBy("class", "split").count()
           .withColumnRenamed("count", "n_images"))
    tot = final.groupBy("class").agg(F.sum(F.lit(1)).alias("class_total"))
    class_split = (cls.join(tot, "class")
                   .withColumn("share", F.round(F.col("n_images") / F.col("class_total"), 4))
                   .orderBy("class", "split"))
    class_split.write.mode("overwrite").parquet(f"{out}/class_split_counts")

    src = (final.groupBy("source", "split").count()
           .withColumnRenamed("count", "n_images").orderBy("source", "split"))
    src.write.mode("overwrite").parquet(f"{out}/source_split_counts")

    leak = (assigns.groupBy("group_id")
            .agg(F.countDistinct("split").alias("n_splits"),
                 F.count("*").alias("n_images"),
                 F.max("n_images").alias("declared_group_size"))
            .withColumn("leak", (F.col("n_splits") > 1).cast("int")))
    leak.write.mode("overwrite").parquet(f"{out}/group_leak_check")
    leak_groups = leak.filter(F.col("leak") == 1).count()
    max_group = assigns.agg(F.max("n_images")).collect()[0][0]

    sev = (final.groupBy("severity_scale", "severity_status").count()
           .withColumnRenamed("count", "n_rows"))
    sev_rows = {(r["severity_scale"], r["severity_status"]): r["n_rows"] for r in sev.collect()}
    na_with_sev = final.filter((F.col("severity_status") == "not_assessable")
                               & F.col("severity").isNotNull()).count()
    null_split = final.filter(F.col("split").isNull()).count()

    checks = [
        ("final_labels_rows", float(n_final)),
        ("split_assignment_rows", float(n_split)),
        ("rows_equal", float(n_final == n_split)),
        ("duplicate_image_id", float(n_dup_final)),
        ("null_split_rows", float(null_split)),
        ("group_cross_split", float(leak_groups)),
        ("max_group_size", float(max_group or 0)),
        ("not_assessable_with_severity", float(na_with_sev)),
    ]
    for (scale, status), n in sorted(sev_rows.items(), key=lambda kv: str(kv[0])):
        checks.append((f"severity:{scale or 'null'}:{status}", float(n)))
    (spark.createDataFrame([(k, float(v)) for k, v in checks], "check string, value double")
     .write.mode("overwrite").parquet(f"{out}/label_checks"))

    # ---------------- 30-day risk scoring (Spark MLlib GBT) ----------------
    ew = spark.read.parquet(args.ew)
    for c in FEATS:
        ew = ew.withColumn(c, F.col(c).cast(DoubleType()))
    ew = ew.withColumn("label", F.col("event").cast(DoubleType()))

    idx = [StringIndexer(inputCol=c, outputCol=f"{c}_i", handleInvalid="keep")
           for c in ("crop", "class")]
    enc = OneHotEncoder(inputCols=[f"{c}_i" for c in ("crop", "class")],
                        outputCols=[f"{c}_o" for c in ("crop", "class")])
    asm = VectorAssembler(inputCols=FEATS + ["crop_o", "class_o"], outputCol="features",
                          handleInvalid="keep")
    gbt = GBTClassifier(featuresCol="features", labelCol="label", maxIter=args.max_iter,
                        maxDepth=5, stepSize=0.08, seed=20261122)
    pipe = Pipeline(stages=idx + [enc, asm, gbt])

    train = ew.filter(F.col("split") == "train")
    fit = pipe.fit(train)
    scored = fit.transform(ew).withColumn(
        "p_event", vector_to_array("probability")[1]).withColumn(
        "pred", (F.col("p_event") >= 0.5).cast("int"))
    keep = ["event_label_id", "case_type", "case_id", "object_id", "crop", "class",
            "split", "label_status", "param_set", "event", "time_to_event",
            "p_event", "pred"]
    scored.select(*keep).write.mode("overwrite").parquet(f"{out}/ew_predictions")

    ev = BinaryClassificationEvaluator(labelCol="label", rawPredictionCol="rawPrediction",
                                       metricName="areaUnderPR")
    test = scored.filter(F.col("split") == "test")
    pr_auc = float(ev.evaluate(test))
    spark.createDataFrame([("test_areaUnderPR", pr_auc)], "metric string, value double") \
        .write.mode("overwrite").parquet(f"{out}/ew_pr_auc")

    def summarise(df, keys):
        return (df.groupBy(*keys)
                .agg(F.count("*").alias("n"),
                     F.round(F.avg("label"), 4).alias("event_rate"),
                     F.round(F.avg("p_event"), 4).alias("mean_score"),
                     F.round(F.avg(F.when(F.col("label") == 1, F.col("time_to_event")))
                             , 2).alias("mean_lead_days"))
                .orderBy(*keys))

    by_split = summarise(scored, ["split"]).withColumn("scope", F.lit("split")) \
        .withColumn("key", F.col("split")).drop("split")
    by_type = summarise(scored, ["case_type"]).withColumn("scope", F.lit("case_type")) \
        .withColumn("key", F.col("case_type")).drop("case_type")
    by_case = summarise(scored, ["case_id"]).withColumn("scope", F.lit("case_id")) \
        .withColumn("key", F.col("case_id")).drop("case_id")
    summary = by_split.unionByName(by_type).unionByName(by_case)
    summary.write.mode("overwrite").parquet(f"{out}/ew_summary")

    print("BATCH " + json.dumps({
        "final_rows": n_final, "split_rows": n_split,
        "duplicate_image_id": int(n_dup_final), "null_split": int(null_split),
        "group_cross_split": int(leak_groups), "max_group": int(max_group or 0),
        "not_assessable_with_severity": int(na_with_sev),
        "ew_rows": scored.count(), "ew_train": train.count(),
        "test_pr_auc": round(pr_auc, 4),
        "test_rows": test.count(),
        "elapsed_s": round(time.time() - t0, 1),
        "master": spark.sparkContext.master, "spark": spark.version, "out": out,
    }, ensure_ascii=False), flush=True)
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
