# -*- coding: utf-8 -*-
"""集群 s1 与单进程参考实现的对拍（设计基准 §7.4 第 6 条）。

对拍的不是"作业跑通了"，而是五件事：
  1. 行数一致；
  2. 主键集合一致（image_id 无缺、无多）；
  3. 关键字段一致（sha256 / dhash64 / bytes / width / height）；
  4. 聚合统计一致（按 source 的图片数与字节和）；
  5. 结果校验摘要一致（按 image_id 排序后 "id:sha256:dhash" 的 md5）。

参考侧是 pack 的 images.csv（sha256/dhash 由 `scripts/v9/00_manifest.py::hash_one`
单进程算），被测侧是 HDFS 上 Spark 写出的 parquet。两边代码路径不同，对拍才有意义。

用法：
  spark-submit parity_cluster.py --pack hdfs:///cropguard/raw/pack_cluster_small \
      --out hdfs:///cropguard/staging/s1_cluster/dwd_image_raw
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import build_spark  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--master", default=None)
    args = ap.parse_args()

    spark = build_spark("cropguard-v9-s1-parity", master=args.master, partitions=4)
    ref = (spark.read.option("header", True).option("inferSchema", "false")
           .csv(f"{args.pack.rstrip('/')}/images.csv")
           .selectExpr("image_id", "sha256", "dhash64", "cast(bytes as long) as bytes",
                       "cast(width as int) as width", "cast(height as int) as height",
                       "source"))
    got = (spark.read.parquet(args.out)
           .select("image_id", "sha256", "dhash64", "bytes", "width", "height", "source"))

    def digest(df):
        rows = [f"{r.image_id}:{r.sha256}:{r.dhash64}" for r in df.collect()]
        return hashlib.md5("\n".join(sorted(rows)).encode()).hexdigest()

    ref_rows, got_rows = ref.count(), got.count()
    ref_ids = {r.image_id for r in ref.select("image_id").collect()}
    got_ids = {r.image_id for r in got.select("image_id").collect()}

    from pyspark.sql import functions as F
    cols = ("sha256", "dhash64", "bytes", "width", "height")
    ref_a = ref.select("image_id", *[F.col(c).alias(f"r_{c}") for c in cols])
    got_a = got.select("image_id", *[F.col(c).alias(f"g_{c}") for c in cols])
    cond = " OR ".join(f"r_{c} <> g_{c}" for c in cols)
    field_diff = ref_a.join(got_a, "image_id", "inner").filter(cond).count()
    agg_ref = {r["source"]: (r["n"], r["b"]) for r in
               ref.groupBy("source").count().withColumnRenamed("count", "n")
               .join(ref.groupBy("source").sum("bytes").withColumnRenamed("sum(bytes)", "b"),
                     "source").collect()}
    agg_got = {r["source"]: (r["n"], r["b"]) for r in
               got.groupBy("source").count().withColumnRenamed("count", "n")
               .join(got.groupBy("source").sum("bytes").withColumnRenamed("sum(bytes)", "b"),
                     "source").collect()}

    report = {
        "pack": args.pack, "out": args.out,
        "rows": {"reference": ref_rows, "cluster": got_rows,
                 "equal": ref_rows == got_rows},
        "ids": {"missing": sorted(ref_ids - got_ids)[:5],
                "extra": sorted(got_ids - ref_ids)[:5],
                "equal": ref_ids == got_ids},
        "field_mismatch_rows": field_diff,
        "aggregates_equal": agg_ref == agg_got,
        "digest": {"reference": digest(ref), "cluster": digest(got)},
        "verdict": "PASS" if (ref_rows == got_rows and ref_ids == got_ids
                              and field_diff == 0 and agg_ref == agg_got) else "FAIL",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    spark.stop()
    return 0 if report["verdict"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
