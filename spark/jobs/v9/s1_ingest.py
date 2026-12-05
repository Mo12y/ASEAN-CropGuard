# -*- coding: utf-8 -*-
"""S1 ingest：Spark 读 pack 清单 → 解码、sha256、dHash、尺寸、格式、坏图。

产出：
  data_v9/spark/ods_inventory/        每源计数/坏图/字节
  data_v9/spark/dwd_image_raw/        全量逐图记录
  reports/v9/s1_ingest_meta.json      参数/耗时/对拍结果

对拍：与 `data_v9/packs/A/images.csv` 的 sha256/dhash64 逐条比对，要求 100%。

运行：
  python spark/jobs/v9/s1_ingest.py --partitions 4
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (PACK, SPARK_OUT, build_spark, hash_bytes, hash_image,  # noqa: E402
                    write_meta)

RAW_SCHEMA = ("image_id string, path string, source string, country string, crop string, "
              "class string, organ string, group_id string, split string, role string, "
              "label_conflict int, license string, license_status string")


def _app_id(spark) -> str:
    """本作业的 Spark application id。

    为什么不用 statusTracker 的 executor 列表：Spark 3.5.9 的
    `StatusTracker.getExecutorInfos()` 在 3.5 上不存在（4.0 才有），
    而 `getExecutorMemoryStatus()` 的 Java 集合经 py4j 取 keys 会抛 Py4JError。
    与其写一段"取不到就返回空列表"的假证据，不如记录 app id，
    再用 Master 日志（`Launching executor app-<id>/N on worker ...`）证明哪些节点真的跑了任务。
    """
    try:
        return str(spark.sparkContext.applicationId)
    except Exception:      # noqa: BLE001
        return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--partitions", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    # 集群模式：清单与产出都可指向 HDFS；图像可以走 binaryFile 从 HDFS 直读
    ap.add_argument("--pack", default=str(PACK), help="pack 目录（本地路径或 hdfs:// URI）")
    ap.add_argument("--out", default=str(SPARK_OUT), help="产出目录（本地或 hdfs:// URI）")
    ap.add_argument("--master", default=None, help="如 spark://master:7077")
    ap.add_argument("--images-from", choices=("local", "dfs"), default="local",
                    help="local：按 csv 的 path 读本地图；dfs：从 HDFS binaryFile 读")
    ap.add_argument("--images-uri", default="", help="dfs 模式的图像目录，如 hdfs:///x/images")
    args = ap.parse_args()

    t0 = time.time()
    spark = build_spark("cropguard-v9-s1-ingest", master=args.master,
                        partitions=args.partitions)
    pack_dir = args.pack.rstrip("/")
    out_dir = args.out.rstrip("/")

    # 清单：pack 的 images.csv（Spark 直接读，不经过 pandas）
    pack_df = (spark.read.option("header", True).option("inferSchema", False)
               .option("multiLine", False).option("escape", '"')
               .csv(f"{pack_dir}/images.csv"))
    cols = ["image_id", "path", "source", "country", "crop", "class", "organ", "group_id",
            "split", "role", "label_conflict", "license", "license_status"]
    pack_df = pack_df.select(*cols)
    if args.limit:
        pack_df = pack_df.limit(args.limit)
    n_in = pack_df.count()

    # 逐分区解码 + 哈希
    schema = RAW_SCHEMA + (", sha256 string, dhash64 string, width int, height int, bytes long, "
                           "format string, mode string, bad string")

    COLS = ["image_id", "path", "source", "country", "crop", "class", "organ", "group_id",
            "split", "role", "label_conflict", "license", "license_status", "sha256",
            "dhash64", "width", "height", "bytes", "format", "mode", "bad"]

    def batch_work(itr):
        """Arrow 批量：每批 1000 行只跨一次 JVM-Python 边界（文献：普通 UDF 逐行最慢）。"""
        import pandas as pd
        for pdf in itr:
            out = []
            for r in pdf.to_dict("records"):
                h = hash_image(r["path"])
                out.append((r["image_id"], r["path"], r["source"], r["country"], r["crop"],
                            r["class"], r["organ"], r["group_id"], r["split"], r["role"],
                            int(r["label_conflict"] or 0), r["license"], r["license_status"],
                            h["sha256"], h["dhash64"], h["width"], h["height"], h["bytes"],
                            h["format"], h["mode"], h["bad"]))
            yield pd.DataFrame(out, columns=COLS)

    def batch_work_bytes(itr):
        """dfs 模式：图像由 Spark 从 HDFS 读成 bytes，哈希在 executor 上算。"""
        import pandas as pd
        for pdf in itr:
            out = []
            for r in pdf.to_dict("records"):
                body = r["content"]
                h = hash_bytes(body if isinstance(body, (bytes, bytearray)) else bytes(body))
                out.append((r["image_id"], r["path"], r["source"], r["country"], r["crop"],
                            r["class"], r["organ"], r["group_id"], r["split"], r["role"],
                            int(r["label_conflict"] or 0), r["license"], r["license_status"],
                            h["sha256"], h["dhash64"], h["width"], h["height"], h["bytes"],
                            h["format"], h["mode"], h["bad"]))
            yield pd.DataFrame(out, columns=COLS)

    if args.images_from == "dfs":
        from pyspark.sql import functions as F
        if not args.images_uri:
            raise SystemExit("--images-from dfs 需要 --images-uri")
        imgs = (spark.read.format("binaryFile").load(args.images_uri.rstrip("/") + "/*")
                .select(F.element_at(F.split(F.col("path"), "/"), -1).alias("file_name"),
                        F.col("content")))
        pack_df = (pack_df
                   .withColumn("file_name", F.element_at(F.split(F.col("path"), "/"), -1))
                   .join(F.broadcast(imgs), "file_name", "inner"))
        # inner join 会静默丢行：清单里有、HDFS 上没有的图必须显式报错，
        # 否则对拍只在"匹配上的子集"里做，parity 100% 却是假绿。
        n_join = pack_df.count()
        if n_join != n_in:
            raise SystemExit(
                f"dfs 模式：清单 {n_in} 行，匹配到图像 {n_join} 行，缺 {n_in - n_join} 行")
        mapper = batch_work_bytes
    else:
        mapper = batch_work

    rdd = pack_df.repartition(args.partitions)
    raw = rdd.mapInPandas(mapper, schema=schema)
    # 先落盘再读回：避免 cache() 把 9.7 万行字符串压在内存里（15 GB 机器会卡死在 Stage 5）
    raw.write.mode("overwrite").parquet(f"{out_dir}/dwd_image_raw")
    raw = spark.read.parquet(f"{out_dir}/dwd_image_raw")
    n_out = raw.count()
    bad = raw.filter(raw.bad != "").count()

    inv = (raw.groupBy("source")
           .agg({"image_id": "count", "bytes": "sum"})
           .withColumnRenamed("count(image_id)", "n_images")
           .withColumnRenamed("sum(bytes)", "n_bytes"))
    inv.write.mode("overwrite").parquet(f"{out_dir}/ods_inventory")
    inv_rows = [r.asDict() for r in inv.collect()]

    # 对拍：把 pack 的 sha/dhash 读成 map（10 万行，driver 侧没问题）
    pack_hash = (spark.read.option("header", True).csv(f"{pack_dir}/images.csv")
                 .select("image_id", "sha256", "dhash64").collect())
    truth = {r["image_id"]: (r["sha256"], r["dhash64"]) for r in pack_hash}
    got = raw.select("image_id", "sha256", "dhash64").collect()
    mismatch = [g["image_id"] for g in got
                if g["image_id"] in truth and truth[g["image_id"]] != (g["sha256"], g["dhash64"])]
    parity = 100.0 * (1 - len(mismatch) / max(len(got), 1))

    meta = {
        "input_rows": n_in, "output_rows": n_out, "bad_images": bad,
        "partitions": args.partitions, "elapsed_s": round(time.time() - t0, 1),
        "parity_vs_pack_pct": round(parity, 4), "parity_mismatch": len(mismatch),
        "parity_sample": mismatch[:10],
        "inventory": inv_rows,
        "outputs": [f"{out_dir}/dwd_image_raw", f"{out_dir}/ods_inventory"],
        "pack": pack_dir, "images_from": args.images_from,
        # 分布式证据：参与本次作业的 executor 主机列表（driver 侧 JVM 查询，不靠日志猜）
        "application_id": _app_id(spark),
        "spark_version": spark.version,
        "master": spark.sparkContext.master,
    }
    write_meta("s1_ingest", meta)
    print(json.dumps(meta, ensure_ascii=False)[:1500])
    spark.stop()
    return 0 if parity == 100.0 else 2


if __name__ == "__main__":
    sys.exit(main())
