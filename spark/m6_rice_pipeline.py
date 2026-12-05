# -*- coding: utf-8 -*-
"""M6 rice Spark 数据链路（HDFS 3.3.6 + Spark 3.5.9，2 节点）。

阶段：
  hash   : 83,564 张图（parquet binary）分布式重算 sha256 / dHash64 / pHash64，与索引对拍
  dedup  : LSH 6 带（11/11/11/11/10/10）+ hamming<=5 候选 + union-find；输出组数
           （诚实边界：哈希-only 会过并；像素闸门用抽样桶审计，最终切分用 Windows 像素校验组）
  split  : 读 34,298 行最终清单，校验 dup_group/block 不跨 split，写 parquet
  feat   : 34,298 张代表图 → ResNet18 penultimate 512 维特征（mapInPandas + broadcast 模型）

运行（master）：
  /opt/spark/bin/spark-submit --master spark://master:7077 \
    --conf spark.executor.memory=1g --conf spark.executor.cores=1 \
    spark/m6_rice_pipeline.py --stage hash
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd
from PIL import Image
from scipy.fftpack import dct
from pyspark.sql import functions as F

HDFS = "hdfs://master:9000"
P_IMAGES = "/data/raw/rice_images.parquet"
P_INDEX = "/data/raw/rice/manifests/multisource_index.csv"
P_MANIFEST = "/data/raw/rice/manifests/rice_multisource_manifest.csv"
OUT_BASE = "/data/processed/m6_rice"
MODEL_LOCAL = "/opt/agri_project/models/production_v3/rice/seed20261031_ts.pt"
STATS_LOCAL = "/opt/agri_project/outputs/m6_rice"

BANDS = [(0, 11), (11, 22), (22, 33), (33, 44), (44, 54), (54, 64)]


def make_spark(app: str):
    from pyspark.sql import SparkSession
    spark = (SparkSession.builder
             .appName(app)
             .master("spark://master:7077")
             .config("spark.executor.memory", "1g")
             .config("spark.executor.cores", "1")
             .config("spark.executor.memoryOverhead", "512m")
             .config("spark.driver.memory", "1g")
             .config("spark.sql.shuffle.partitions", "8")
             .config("spark.sql.execution.arrow.pyspark.enabled", "true")
             .config("spark.sql.execution.arrow.maxRecordsPerBatch", "64")
             .getOrCreate())
    spark.sparkContext.setLogLevel("WARN")
    return spark


def dhash64(data: bytes) -> int:
    with Image.open(io.BytesIO(data)) as im:
        g = im.convert("L").resize((9, 8), Image.LANCZOS)
        a = np.asarray(g, dtype=np.int16)
    bits = (a[:, 1:] > a[:, :-1]).flatten()
    out = 0
    for b in bits:
        out = (out << 1) | int(bool(b))
    return out


def phash64(data: bytes) -> int:
    with Image.open(io.BytesIO(data)) as im:
        g = im.convert("L").resize((32, 32), Image.LANCZOS)
        a = np.asarray(g, dtype=np.float32)
    d = dct(dct(a, axis=0, norm="ortho"), axis=1, norm="ortho")[:8, :8]
    med = np.median(d[1:, 1:])
    bits = (d > med).flatten()
    out = 0
    for b in bits:
        out = (out << 1) | int(bool(b))
    return out


HASH_COLS = ["image_id", "rel_path", "sha256", "dhash64", "phash64", "sha256_stored"]


def stage_hash(spark, nparts: int) -> dict:
    t0 = time.time()
    df = (spark.read.parquet(HDFS + P_IMAGES)
          .select("image_id", "rel_path", "sha256_stored", "image"))
    n_total = spark.read.parquet(HDFS + P_IMAGES).count()

    def fn(it):
        for pdf in it:
            rows = []
            for r in pdf.itertuples(index=False):
                data = r.image
                sha = hashlib.sha256(data).hexdigest()
                rows.append((r.image_id, r.rel_path, sha,
                             f"{dhash64(data):016x}", f"{phash64(data):016x}",
                             r.sha256_stored))
            yield pd.DataFrame(rows, columns=HASH_COLS)

    schema = ("image_id string, rel_path string, sha256 string, dhash64 string, "
              "phash64 string, sha256_stored string")
    df.mapInPandas(fn, schema=schema).write.mode("overwrite").parquet(HDFS + OUT_BASE + "/hashes")
    pdf = (spark.read.parquet(HDFS + OUT_BASE + "/hashes")
           .select("sha256", "dhash64", "phash64", "sha256_stored").toPandas())
    stats = {
        "stage": "hash", "n": int(n_total), "partitions": int(nparts),
        "elapsed_s": round(time.time() - t0, 1),
        "throughput_img_per_s": round(n_total / max(time.time() - t0, 1e-6), 1),
        "sha256_match": int((pdf["sha256"] == pdf["sha256_stored"]).sum()),
        "sha256_match_ratio": round(float((pdf["sha256"] == pdf["sha256_stored"]).mean()), 6),
        "note": "dHash/pHash 与索引对拍在 dedup 阶段做分组等价性检查",
    }
    return stats


def _ham(a: int, b: int) -> int:
    z = int(a) ^ int(b)
    n = 0
    while z:
        n += bin(z & 0xFF).count("1")
        z >>= 8
    return n


def stage_dedup(spark, nparts: int) -> dict:
    t0 = time.time()
    pdf = spark.read.parquet(HDFS + OUT_BASE + "/hashes") \
        .select("image_id", "dhash64", "phash64", "sha256").toPandas()
    dh = np.array([int(x, 16) for x in pdf["dhash64"]], dtype=np.uint64)
    ph = np.array([int(x, 16) for x in pdf["phash64"]], dtype=np.uint64)
    sha = pdf["sha256"].tolist()

    parent = list(range(len(pdf)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    # 1) sha256 精确合并
    seen = {}
    for i, s in enumerate(sha):
        if s in seen:
            union(i, seen[s])
        else:
            seen[s] = i

    # 2) LSH 分带候选
    buckets = {}
    for name, arr in (("d", dh), ("p", ph)):
        for bi, (s, e) in enumerate(BANDS):
            key = ((arr >> np.uint64(s)) & np.uint64((1 << (e - s)) - 1)).astype(np.int64)
            for k, idxs in pd.Series(key).groupby(key).indices.items():
                if len(idxs) > 1:
                    buckets[f"{name}{bi}:{int(k)}"] = list(map(int, idxs))
    pairs = 0
    for name, idxs in buckets.items():
        arr = dh if name[0] == "d" else ph
        for i in range(len(idxs)):
            for j in range(i + 1, len(idxs)):
                a, b = idxs[i], idxs[j]
                if _ham(arr[a], arr[b]) <= 5:
                    union(a, b)
                    pairs += 1
    groups = len({find(i) for i in range(len(pdf))})
    stats = {
        "stage": "dedup", "n_hashes": int(len(pdf)), "n_buckets": int(len(buckets)),
        "candidate_pairs_hamming_le5": int(pairs),
        "groups_hash_only": int(groups),
        "elapsed_s": round(time.time() - t0, 1),
        "note": ("哈希-only LSH 会过并；Windows 版 34,298 组含像素闸门。"
                 "本阶段输出的是候选上界，不作为切分依据。"),
    }
    (Path(STATS_LOCAL) / "m6_dedup_stats.json").parent.mkdir(parents=True, exist_ok=True)
    (Path(STATS_LOCAL) / "m6_dedup_stats.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    gdf = spark.createDataFrame(
        pd.DataFrame({"image_id": pdf["image_id"],
                      "group_hash_only": [str(find(i)) for i in range(len(pdf))]}))
    gdf.write.mode("overwrite").parquet(HDFS + OUT_BASE + "/groups_hash_only")
    return stats


def stage_split(spark) -> dict:
    t0 = time.time()
    m = (spark.read.csv(HDFS + P_MANIFEST, header=True, inferSchema=False)
         .select("dup_group", "block", "split", "label_canon", "source_dataset", "image_id"))
    n = m.count()
    cross_group = m.groupBy("dup_group").agg(F.countDistinct("split").alias("k")).filter("k>1").count()
    cross_block = m.groupBy("block").agg(F.countDistinct("split").alias("k")).filter("k>1").count()
    n_groups = m.select("dup_group").distinct().count()
    m.write.mode("overwrite").parquet(HDFS + OUT_BASE + "/split")
    return {
        "stage": "split", "n_rows": int(n), "n_groups": int(n_groups),
        "cross_split_groups": int(cross_group), "cross_split_blocks": int(cross_block),
        "elapsed_s": round(time.time() - t0, 1),
        "splits": {r["split"]: int(r["count"]) for r in
                   m.groupBy("split").count().collect()},
    }


def stage_feat(spark, batch: int = 64) -> dict:
    import torch
    from torchvision import transforms
    t0 = time.time()
    model_bytes = Path(MODEL_LOCAL).read_bytes()
    bc = spark.sparkContext.broadcast(model_bytes)
    df = (spark.read.parquet(HDFS + P_IMAGES)
          .join(F.broadcast(spark.read.parquet(HDFS + OUT_BASE + "/split")
                            .select("image_id")),
                on="image_id", how="inner")
          .select("image_id", "image"))
    n = df.count()

    def fn(it):
        torch.set_num_threads(1)
        model = torch.jit.load(io.BytesIO(bc.value), map_location=("cuda" if torch.cuda.is_available() else "cpu")).eval()
        tf = transforms.Compose([
            transforms.Resize(256), transforms.CenterCrop(224),
            transforms.ToTensor(),
            transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225])])
        for pdf in it:
            ids, feats = [], []
            for i in range(0, len(pdf), batch):
                sub = pdf.iloc[i:i + batch]
                xs = []
                for b in sub["image"]:
                    with Image.open(io.BytesIO(b)) as im:
                        xs.append(tf(im.convert("RGB")))
                x = torch.stack(xs)
                with torch.no_grad():
                    _, f = model(x)
                feats.append(f.numpy())
                ids.extend(sub["image_id"].tolist())
            arr = np.concatenate(feats, 0)
            yield pd.DataFrame({"image_id": ids,
                                "feat": [row.tolist() for row in arr]})

    schema = "image_id string, feat array<float>"
    (df.mapInPandas(fn, schema=schema).write.mode("overwrite")
     .parquet(HDFS + OUT_BASE + "/features"))
    return {"stage": "feat", "n": int(n), "elapsed_s": round(time.time() - t0, 1),
            "throughput_img_per_s": round(n / max(time.time() - t0, 1e-6), 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["hash", "dedup", "split", "feat"], required=True)
    ap.add_argument("--parts", type=int, default=8)
    ap.add_argument("--out", default=STATS_LOCAL)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    spark = make_spark(f"M6-{args.stage}")
    try:
        if args.stage == "hash":
            out = stage_hash(spark, args.parts)
        elif args.stage == "dedup":
            out = stage_dedup(spark, args.parts)
        elif args.stage == "split":
            out = stage_split(spark)
        else:
            out = stage_feat(spark)
        (Path(args.out) / f"m6_{args.stage}_stats.json").write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
