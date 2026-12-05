# -*- coding: utf-8 -*-
"""S3 split：18 类校验 + 划分物化 + 组跨 split 校验。

划分定义：**沿用 pack 的 split（单一真相）**，S3 只做校验与物化，不重新随机划分。
理由：pack 已经按 group+source 分层做过 70/15/15，若 S3 再随机一次，会出现两套划分，
下游（特征、训练、评估）无法对齐；改用“pack 定 split，S3 验证并写 parquet”。

产出：
  data_v9/spark/train.parquet / val.parquet / test.parquet
  data_v9/spark/dws_source_class/
  reports/v9/s3_split_meta.json

运行：python spark/jobs/v9/s3_split.py --partitions 4
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import SPARK_OUT, build_spark, write_meta  # noqa: E402

CLASSES = [
    "rice_healthy", "rice_blast", "rice_brown_spot", "rice_narrow_brown_spot",
    "rice_bacterial_leaf_blight", "rice_bacterial_leaf_streak",
    "rice_bacterial_panicle_blight", "rice_sheath_blight", "rice_leaf_tip_blight",
    "rice_tungro", "rice_hispa", "rice_stem_borer",
    "durian_algal", "durian_blight", "durian_colletotrichum",
    "durian_healthy", "durian_phomopsis", "durian_rhizoctonia",
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--partitions", type=int, default=4)
    ap.add_argument("--out", default=str(SPARK_OUT), help="产出目录（本地或 hdfs:// URI）")
    args = ap.parse_args()
    out = args.out.rstrip("/")

    from pyspark.sql import functions as F

    t0 = time.time()
    spark = build_spark("cropguard-v9-s3-split", partitions=args.partitions)
    dwd = spark.read.parquet(f"{out}/dwd_image").cache()
    n = dwd.count()

    # 18 类校验
    in_scope = dwd.filter(F.col("role") != "cross_domain")
    got_classes = {r["class"] for r in in_scope.select("class").distinct().collect()}
    missing = [c for c in CLASSES if c not in got_classes]
    extra = sorted(c for c in got_classes if c not in CLASSES)

    # 组跨 split 校验
    leak = (dwd.groupBy("group_id").agg(F.countDistinct("split").alias("k"))
            .filter(F.col("k") > 1).count())

    for sp in ("train", "val", "test"):
        dwd.filter(F.col("split") == sp).write.mode("overwrite").parquet(
            f"{out}/{sp}.parquet")

    dws = (dwd.groupBy("source", "class", "split").count()
           .withColumnRenamed("count", "n"))
    dws.write.mode("overwrite").parquet(f"{out}/dws_source_class")

    split_counts = {r["split"]: r["n"] for r in
                    dwd.groupBy("split").count().withColumnRenamed("count", "n").collect()}
    cls_split = {}
    for r in dwd.groupBy("class", "split").count().collect():
        cls_split.setdefault(r["class"], {})[r["split"]] = r["count"]

    meta = {
        "rows": n,
        "in_scope_rows": in_scope.count(),
        "cross_domain_rows": n - in_scope.count(),
        "classes_expected": len(CLASSES),
        "classes_found": len(got_classes),
        "classes_missing": missing,
        "classes_unexpected": extra,
        "group_cross_split": leak,
        "split_counts": split_counts,
        "class_split": dict(sorted(cls_split.items())),
        "partitions": args.partitions,
        "elapsed_s": round(time.time() - t0, 1),
        "outputs": [f"{out}/{s}.parquet" for s in ("train", "val", "test")],
        "note": "划分沿用 pack（单一真相）；S3 只校验与物化",
    }
    write_meta("s3_split", meta)
    print(json.dumps({k: meta[k] for k in ("rows", "in_scope_rows", "classes_found",
                                           "classes_missing", "group_cross_split",
                                           "split_counts", "elapsed_s")}, ensure_ascii=False))
    spark.stop()
    return 0 if not missing and not extra and leak == 0 else 3


if __name__ == "__main__":
    sys.exit(main())
