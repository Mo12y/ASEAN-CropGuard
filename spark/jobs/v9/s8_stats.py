# -*- coding: utf-8 -*-
"""S8 统计/ADS：DWS 聚合 + ADS 看板表（纯 SQL，无流式）。

输入：dwd_image、dwd_inference.parquet、dwd_progression_v2.parquet
产出：data_v9/spark/{dws_source_class,dws_country_class,dws_disease_severity,
      dws_source_error,ads_dashboard,ads_eval,ads_benchmark}
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ROOT, SPARK_OUT, build_spark, write_meta  # noqa: E402

PROG = ROOT / "data_v9" / "prediction" / "dwd_progression_v2.parquet"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--partitions", type=int, default=4)
    ap.add_argument("--out", default=str(SPARK_OUT), help="产出目录（本地或 hdfs:// URI）")
    args = ap.parse_args()
    out = args.out.rstrip("/")

    from pyspark.sql import functions as F

    t0 = time.time()
    spark = build_spark("cropguard-v9-s8-stats", partitions=args.partitions)
    dwd = spark.read.parquet(f"{out}/dwd_image")
    inf = spark.read.parquet(f"{out}/dwd_inference.parquet")

    # DWS 1：来源 × 类别
    (dwd.groupBy("source", "class", "split").count().withColumnRenamed("count", "n")
     .write.mode("overwrite").parquet(f"{out}/dws_source_class"))

    # DWS 2：国家 × 类别
    (dwd.groupBy("country", "class").count().withColumnRenamed("count", "n")
     .write.mode("overwrite").parquet(f"{out}/dws_country_class"))

    # DWS 3：类别 × 严重度来源
    (dwd.withColumn("severity_source",
                    F.when(F.col("class").endswith("_healthy"), "rule_healthy")
                    .otherwise(F.lit("unknown")))
     .groupBy("class", "severity_source").count().withColumnRenamed("count", "n")
     .write.mode("overwrite").parquet(f"{out}/dws_disease_severity"))

    # DWS 4：逐来源识别错误
    joined = dwd.join(inf, on="image_id", how="inner")
    import json as _json
    # 类序必须与产出 dwd_inference 的 18 类统一模型一致：该产物已归档到 _legacy_unified
    classes = _json.loads((ROOT / "models_v9" / "_legacy_unified" / "classes.json")
                          .read_text(encoding="utf-8"))["class_order"]
    bc = spark.sparkContext.broadcast({i: c for i, c in enumerate(classes)})

    @F.udf("string")
    def idx2cls(i):
        return bc.value.get(int(i), "")

    err = (joined.withColumn("pred_class", idx2cls(F.col("pred")))
           .withColumn("ok", F.when(F.col("pred_class") == F.col("class"), 1).otherwise(0))
           .groupBy("source").agg(F.count("*").alias("n"), F.sum("ok").alias("correct")))
    (err.withColumn("acc", F.round(F.col("correct") / F.col("n"), 4))
     .write.mode("overwrite").parquet(f"{out}/dws_source_error"))

    # ADS：看板
    tot = dwd.count()
    dist = {r["split"]: r["n"] for r in dwd.groupBy("split").count()
            .withColumnRenamed("count", "n").collect()}
    cls_n = {r["class"]: r["n"] for r in dwd.groupBy("class").count()
             .withColumnRenamed("count", "n").collect()}
    acc_rows = [r.asDict() for r in err.collect()]
    acc_by_src = {r["source"]: round(r["correct"] / r["n"], 4) for r in acc_rows}
    dashboard = {"total_images": tot, "split": dist, "n_classes": len(cls_n),
                 "class_counts": cls_n, "acc_by_source": acc_by_src}
    (spark.createDataFrame([(json.dumps(dashboard, ensure_ascii=False),)],
                           "payload string")
     .write.mode("overwrite").parquet(f"{out}/ads_dashboard"))

    # ADS：评估（逐来源 acc 已算，额外给推理分布）
    pred_dist = {r["pred"]: r["n"] for r in
                 spark.read.parquet(f"{out}/ads_inference_summary.parquet").collect()}
    (spark.createDataFrame(
        [(classes[int(k)] if int(k) < len(classes) else str(k), int(v)) for k, v in pred_dist.items()],
        "pred_class string, n long")
     .write.mode("overwrite").parquet(f"{out}/ads_eval"))

    # ADS：基准（若 bench 文件存在）
    bench_path = ROOT.parent / "AI_DOCS" / "reports" / "v9" / "bench_v9.json"
    if bench_path.exists():
        b = json.loads(bench_path.read_text(encoding="utf-8"))
        rows = [(str(k), float(v.get("elapsed_s", 0)), float(v.get("throughput", 0)))
                for k, v in b.get("s1", {}).items()]
        if rows:
            (spark.createDataFrame(rows, "partitions string, elapsed_s double, throughput double")
             .write.mode("overwrite").parquet(f"{out}/ads_benchmark"))
    else:
        (spark.createDataFrame([("no_bench", 0.0, 0.0)],
                               "partitions string, elapsed_s double, throughput double")
         .write.mode("overwrite").parquet(f"{out}/ads_benchmark"))

    # 预测行数（若有轨迹）
    n_prog = spark.read.parquet(str(PROG)).count() if PROG.exists() else 0

    meta = {
        "inputs": {"dwd_image": tot, "inference": inf.count(), "progression": n_prog},
        "outputs": ["dws_source_class", "dws_country_class", "dws_disease_severity",
                    "dws_source_error", "ads_dashboard", "ads_eval", "ads_benchmark"],
        "split": dist, "class_counts": cls_n, "acc_by_source": acc_by_src,
        "elapsed_s": round(time.time() - t0, 1), "partitions": args.partitions,
    }
    write_meta("s8_stats", meta)
    print(json.dumps({"total": tot, "split": dist, "acc_by_source": acc_by_src,
                      "elapsed_s": meta["elapsed_s"]}, ensure_ascii=False))
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
