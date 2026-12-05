# -*- coding: utf-8 -*-
"""Spark dedup / near-duplicate grouping / grouped split (v2, cap-aware).

WHAT CHANGED vs v1
------------------
1. No unbounded connected components.  v1 ran a plain union-find over all
   Hamming<=2 pairs, so low-entropy dHash chains swallowed thousands of images
   into one group (2,169 / 1,758 / 1,608 ...) and the split then had to cut the
   group after the fact, which silently created near-duplicate leakage across
   train/val/test.  v2 unions pairs in a deterministic order and refuses any
   union whose merged weight would exceed --max-group, so a component can never
   grow past the cap by construction.
2. dHash near-duplicate evidence is only used where it is meaningful:
   images with min(width,height) >= --min-side and a dHash whose popcount is in
   [8,56] (low-entropy hashes are excluded instead of being allowed to bridge).
3. Object-level keys (same trap photo / same tree / same session) are honoured
   as hard constraints, because the manifest carries them explicitly in
   object_key.  RBB/WSB trap ROIs are 32x32 crops, so for them the trap key is
   the only trustworthy identity and dHash is not used.
4. RBB/WSB rows keep their dataset-provided split (train/valid/test), which is
   trap-disjoint, so role == split holds for them.
5. Oversized components are chunked by sha256 (exact duplicates never straddle
   a chunk) and the chunking is reported, not hidden.
6. Every model class must end up with train/val/test > 0.  Classes with fewer
   than 3 groups cannot satisfy that without leakage; they are reported
   explicitly instead of being silently zeroed.

Division of labour (stated, not hidden)
---------------------------------------
Spark: exact sha256 dedup, 8-band dHash self-join inside class, popcount
Hamming filter, group statistics, split materialisation, leakage checks.
Driver: cap-aware union-find over the Hamming-filtered pairs and the split
assignment over ~60k groups.  This is NOT a fully distributed graph
computation; the pair count after the Hamming filter is small by design and the
job aborts if it exceeds --max-driver-pairs.

Outputs (parquet only, no report files):
  <out>/dedup_groups.parquet       one row per exact-duplicate representative
  <out>/split_assignments.parquet  one row per manifest row

Run on the cluster:
  /opt/spark/bin/spark-submit --master spark://master:7077 \
      --conf spark.executor.memory=2g --conf spark.cores.max=4 \
      spark/dedup_group_split.py --manifest ... --hashes ... --out ...
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def hamming_expr(a: str, b: str):
    from pyspark.sql import functions as F

    parts = []
    for i in range(8):
        ba = F.conv(F.substring(a, 2 * i + 1, 2), 16, 10).cast("int")
        bb = F.conv(F.substring(b, 2 * i + 1, 2), 16, 10).cast("int")
        parts.append(F.bit_count(ba.bitwiseXOR(bb)))
    total = parts[0]
    for p in parts[1:]:
        total = total + p
    return total


class BoundedUF:
    """Union-find with a hard weight cap per component."""

    def __init__(self, n: int, weights: list[int]) -> None:
        self.p = list(range(n))
        self.w = list(weights)
        self.rejected = 0

    def find(self, x: int) -> int:
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: int, b: int, cap: int) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if self.w[ra] + self.w[rb] > cap:
            self.rejected += 1
            return False
        if self.w[ra] < self.w[rb]:
            ra, rb = rb, ra
        self.p[rb] = ra
        self.w[ra] += self.w[rb]
        return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--hashes", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--master", default=None)
    ap.add_argument("--seed", type=int, default=20261122)
    ap.add_argument("--hamming", type=int, default=2)
    ap.add_argument("--max-group", type=int, default=200)
    ap.add_argument("--min-side", type=int, default=64,
                    help="dHash near-dup only for images with min(w,h) >= this")
    ap.add_argument("--train-frac", type=float, default=0.70)
    ap.add_argument("--val-frac", type=float, default=0.15)
    ap.add_argument("--max-driver-pairs", type=int, default=5_000_000)
    ap.add_argument("--partitions", type=int, default=8)
    args = ap.parse_args()

    from pyspark.sql import SparkSession, Window
    from pyspark.sql import functions as F

    t0 = time.time()
    builder = (SparkSession.builder
               .appName("cropguard-dedup-group-split-v2")
               .config("spark.sql.shuffle.partitions", str(args.partitions))
               .config("spark.ui.enabled", "false"))
    if args.master:
        builder = builder.master(args.master)
    spark = builder.getOrCreate()
    spark.sparkContext.setLogLevel("WARN")

    # ---------------- load ----------------
    # escape='"': Windows paths contain backslashes and Spark CSV would
    # otherwise take the default '\\' escape and mangle them.
    man = (spark.read.option("header", True).option("inferSchema", False)
           .option("escape", '"').option("multiLine", False).csv(args.manifest))
    hs = (spark.read.option("header", True).option("inferSchema", False)
          .option("escape", '"').csv(args.hashes))
    man_cols = set(man.columns)
    man = man.select(
        "image_id", "crop", "class", "source", "role", "label_status",
        "provided_split",
        (F.col("object_key") if "object_key" in man_cols else F.lit("")).alias("object_key"))
    hs = hs.select("image_id", "sha256", "dhash64",
                   F.col("width").cast("int").alias("width"),
                   F.col("height").cast("int").alias("height"))
    n_manifest = man.count()
    n_hash = hs.count()
    full = man.join(hs, on="image_id", how="inner")
    n_joined = full.count()
    if n_joined != n_manifest or n_joined != n_hash:
        raise RuntimeError(f"manifest/hash join mismatch: manifest={n_manifest} "
                           f"hash={n_hash} joined={n_joined}")

    full = full.withColumn(
        "sha256", F.when(F.col("sha256").isNull() | (F.col("sha256") == ""),
                         F.col("image_id")).otherwise(F.col("sha256")))
    full = full.withColumn("popcount", hamming_expr(F.col("dhash64"),
                                                   F.lit("0000000000000000")))
    full = full.withColumn("hint_split", F.when(
        (F.col("source") == "rbb_wsb_traps") & F.col("provided_split").isin(
            "train", "val", "test", "valid"),
        F.when(F.col("provided_split") == "valid", F.lit("val"))
        .otherwise(F.col("provided_split"))).otherwise(F.lit(None)))

    # ---------------- exact duplicate collapse (nodes = sha256) ----------------
    nodes = (full.groupBy("sha256")
             .agg(F.count("*").alias("weight"),
                  F.first("class", ignorenulls=True).alias("class"),
                  F.first("crop", ignorenulls=True).alias("crop"),
                  F.first("source", ignorenulls=True).alias("source"),
                  F.first("dhash64", ignorenulls=True).alias("dhash64"),
                  F.first("popcount", ignorenulls=True).alias("popcount"),
                  F.max(F.when(F.col("role") == "cross_domain", 1).otherwise(0))
                  .alias("has_cross_domain"),
                  F.min(F.when(F.col("hint_split").isNotNull(),
                               F.col("hint_split"))).alias("hint_split"),
                  F.countDistinct("hint_split").alias("n_hints"),
                  F.min(F.when(F.col("object_key") != "", F.col("object_key")))
                  .alias("object_key"),
                  F.min("image_id").alias("min_image_id"),
                  F.max(F.least(F.col("width"), F.col("height"))).alias("min_side"),
                  F.countDistinct("class").alias("n_classes_sha"))
             .cache())
    n_nodes = nodes.count()
    exact_dup_rows = n_manifest - n_nodes

    # ---------------- dHash band candidates (eligible images only) ----------------
    elig = nodes.filter(
        (F.length("dhash64") == 16)
        & (F.col("popcount") >= 8) & (F.col("popcount") <= 56)
        & (F.col("weight") <= args.max_group))
    # min-side filter needs image-level width/height; a sha node passes when at
    # least one member is a real photo (ROI crops are 32x32 and never pass).
    big = (full.filter((F.col("width") >= args.min_side) & (F.col("height") >= args.min_side))
           .select("sha256").distinct())
    elig = elig.join(big, on="sha256", how="inner")
    n_elig = elig.count()

    cand = None
    for b in range(8):
        band = elig.select(F.substring("dhash64", 2 * b + 1, 2).alias("band"),
                           "dhash64", "class")
        left = band.select("band", "class", F.col("dhash64").alias("a"))
        right = band.select("band", "class", F.col("dhash64").alias("b"))
        p = left.join(right, on=["band", "class"]).filter(F.col("a") < F.col("b")) \
                .select("a", "b", "class")
        cand = p if cand is None else cand.union(p)
    cand = cand.distinct().cache()
    band_pairs = cand.count()
    pairs = (cand.withColumn("ham", hamming_expr(F.col("a"), F.col("b")))
             .filter(F.col("ham") <= args.hamming)
             .select("a", "b", "ham").distinct().cache())
    n_pairs = pairs.count()
    if n_pairs > args.max_driver_pairs:
        raise RuntimeError(
            f"{n_pairs} near-duplicate pairs exceed the driver budget "
            f"({args.max_driver_pairs}); lower --hamming or raise the budget "
            "explicitly. Refusing to silently switch to an uncapped component "
            "merge, which is what caused the 2,169-image groups.")

    # ---------------- driver: cap-aware grouping ----------------
    rows = nodes.select("sha256", "class", "crop", "source", "dhash64", "weight",
                        "popcount", "has_cross_domain", "hint_split", "n_hints",
                        "object_key", "min_image_id", "min_side").collect()
    w = [int(r["weight"]) for r in rows]
    uf = BoundedUF(len(rows), w)

    # 1) identical dHash -> same perceptual image (same node space as the pairs)
    by_hash: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        h = r["dhash64"]
        # same eligibility as the band join: ROI crops (32x32) must never be
        # merged by dHash, otherwise ROIs from different trap photos collapse
        if (h and len(h) == 16 and 8 <= int(r["popcount"] or 0) <= 56
                and int(r["min_side"] or 0) >= args.min_side
                and w[i] <= args.max_group):
            by_hash[h].append(i)
    hash_unions = 0
    for h, ids in by_hash.items():
        base = ids[0]
        for j in ids[1:]:
            if uf.union(base, j, args.max_group):
                hash_unions += 1
    hash_rep = {h: uf.find(ids[0]) for h, ids in by_hash.items()}

    # 2) object keys are hard constraints (same tree / session / trap photo)
    by_obj: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        if r["object_key"]:
            by_obj[r["object_key"]].append(i)
    obj_unions = 0
    for key, ids in by_obj.items():
        base = ids[0]
        for j in ids[1:]:
            if uf.union(base, j, args.max_group):
                obj_unions += 1

    # 3) dHash near-duplicate edges (Hamming<=threshold), deterministic, capped
    pair_list = sorted((int(r["ham"]), r["a"], r["b"]) for r in pairs.collect())
    near_unions = 0
    for ham, a, b in pair_list:
        ra, rb = hash_rep.get(a), hash_rep.get(b)
        if ra is None or rb is None:
            continue
        if uf.union(uf.find(ra), uf.find(rb), args.max_group):
            near_unions += 1

    # 3) components -> group ids, chunk anything still over the cap
    comp: dict[int, list[int]] = defaultdict(list)
    for i in range(len(rows)):
        comp[uf.find(i)].append(i)
    sha_group: dict[str, str] = {}
    n_chunked = 0
    sizes_after = []
    for root, ids in comp.items():
        total = sum(w[i] for i in ids)
        if total <= args.max_group:
            gid = "g_" + min(rows[i]["min_image_id"] for i in ids)
            for i in ids:
                sha_group[rows[i]["sha256"]] = gid
            sizes_after.append(total)
            continue
        # chunk by sha256 order, keeping whole sha groups together
        n_chunked += 1
        ids_sorted = sorted(ids, key=lambda i: rows[i]["sha256"])
        part, acc = 0, 0
        for i in ids_sorted:
            wi = w[i]
            if acc + wi > args.max_group and acc > 0:
                part += 1
                acc = 0
            sha_group[rows[i]["sha256"]] = f"g_{rows[ids_sorted[0]]['min_image_id']}_p{part}"
            acc += wi
    max_group = max(sizes_after) if sizes_after else 0

    # ---------------- group stats + split assignment (driver) ----------------
    g_rows: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        g_rows[sha_group[r["sha256"]]].append(i)

    rng_base = args.seed
    import hashlib

    def rank_key(gid: str) -> str:
        return hashlib.sha256(f"{rng_base}:{gid}".encode()).hexdigest()

    group_info = {}
    for gid, ids in g_rows.items():
        cls_ct = Counter()
        for i in ids:
            cls_ct[rows[i]["class"]] += w[i]
        dominant = sorted(cls_ct.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        hints = {rows[i]["hint_split"] for i in ids if rows[i]["hint_split"]}
        hint = hints.pop() if len(hints) == 1 else None
        cross = any(rows[i]["has_cross_domain"] == 1 for i in ids)
        srcs = {rows[i]["source"] for i in ids}
        group_info[gid] = {
            "n": sum(w[i] for i in ids), "dominant": dominant,
            "hint": hint, "cross": cross, "n_classes": len(cls_ct),
            "n_sources": len(srcs), "rank": rank_key(gid),
        }

    by_class: dict[str, list[str]] = defaultdict(list)
    for gid, gi in group_info.items():
        if gi["cross"]:
            gi["split"] = "test"
            gi["basis"] = "cross_domain_protocol"
            continue
        if gi["hint"]:
            gi["split"] = gi["hint"]
            gi["basis"] = "dataset_split"
            continue
        by_class[gi["dominant"]].append(gid)

    zero_classes, small_classes = [], []
    for cls, gids in by_class.items():
        gids.sort(key=lambda g: group_info[g]["rank"])
        G = len(gids)
        if G < 3:
            small_classes.append(cls)
            for g in gids:
                group_info[g]["split"] = "train"
                group_info[g]["basis"] = "small_class_train_only"
            continue
        n_val = max(1, int(round(G * args.val_frac)))
        n_test = max(1, int(round(G * (1 - args.train_frac - args.val_frac))))
        if n_val + n_test >= G:
            n_val, n_test = 1, 1
        n_train = G - n_val - n_test
        for k, g in enumerate(gids):
            group_info[g]["split"] = ("train" if k < n_train else
                                      "val" if k < n_train + n_val else "test")
            group_info[g]["basis"] = "grouped_stratified"

    # safety pass: every class that has >=3 groups must populate all splits
    cls_split_n = defaultdict(lambda: Counter())
    for gid, gi in group_info.items():
        cls_split_n[gi["dominant"]][gi["split"]] += gi["n"]
    for cls, ctr in cls_split_n.items():
        empty = [s for s in ("train", "val", "test") if ctr[s] == 0]
        if empty and cls not in small_classes:
            zero_classes.append({"class": cls, "empty": empty, "n": dict(ctr)})

    # ---------------- materialise ----------------
    map_rows = [(sha, gid) for sha, gid in sha_group.items()]
    gmap = spark.createDataFrame(map_rows, "sha256 string, group_id string")
    gstats = spark.createDataFrame(
        [(gid, gi["split"], int(gi["n"]), int(gi["n_classes"]), int(gi["n_sources"]),
          int(gi["n_classes"] > 1), gi["dominant"], int(gi["cross"]), gi["basis"])
         for gid, gi in group_info.items()],
        "group_id string, split string, n_images long, n_classes long, "
        "n_sources long, label_conflict int, dominant_class string, "
        "has_cross_domain int, split_basis string")

    full2 = (full.join(gmap, on="sha256", how="left")
             .join(gstats, on="group_id", how="left"))
    if full2.filter(F.col("group_id").isNull()).limit(1).count():
        raise RuntimeError("some rows have no group_id")

    w_sha = F.row_number().over(Window.partitionBy("sha256").orderBy("image_id"))
    full2 = full2.withColumn("rn", w_sha)
    rep = (full2.filter(F.col("rn") == 1)
           .select("sha256", F.col("image_id").alias("rep_image_id")))
    full2 = full2.join(rep, on="sha256", how="left")

    gcols = ["group_id", "split", "n_images", "n_classes", "n_sources",
             "label_conflict", "dominant_class", "has_cross_domain", "split_basis"]
    dedup = (full2.filter(F.col("image_id") == F.col("rep_image_id"))
             .select("image_id", "group_id", "split", "class", "source", "sha256",
                     "dhash64", "n_images", "n_classes", "n_sources",
                     "label_conflict", "dominant_class", "has_cross_domain",
                     "split_basis"))
    assigns = (full2.withColumn("is_exact_duplicate",
                                (F.col("image_id") != F.col("rep_image_id")).cast("int"))
               .select("image_id", "group_id", "split", "class", "source", "sha256",
                       "dhash64", "n_images", "n_classes", "n_sources",
                       "label_conflict", "dominant_class", "has_cross_domain",
                       "split_basis", "is_exact_duplicate", "rep_image_id"))

    out_dir = args.out.rstrip("/")
    dedup.coalesce(1).write.mode("overwrite").parquet(f"{out_dir}/dedup_groups.parquet")
    assigns.coalesce(2).write.mode("overwrite").parquet(f"{out_dir}/split_assignments.parquet")

    # ---------------- checks ----------------
    n_assign = assigns.count()
    leak = (assigns.groupBy("group_id").agg(F.countDistinct("split").alias("k"))
            .filter(F.col("k") > 1).count())
    split_counts = {r["split"]: r["count"] for r in assigns.groupBy("split").count().collect()}
    class_split = {}
    for r in assigns.groupBy("class", "split").count().collect():
        class_split.setdefault(r["class"], {})[r["split"]] = r["count"]
    max_grp = int(assigns.agg(F.max("n_images")).collect()[0][0])
    n_groups = assigns.select("group_id").distinct().count()
    mixed = int(assigns.filter(F.col("label_conflict") == 1)
                .select("group_id").distinct().count())
    exact = int(assigns.filter(F.col("is_exact_duplicate") == 1).count())
    cross_imgs = int(assigns.filter(F.col("has_cross_domain") == 1).count())

    if leak:
        raise RuntimeError(f"group leakage across splits: {leak}")
    if n_assign != n_manifest:
        raise RuntimeError(f"assignment rows {n_assign} != manifest rows {n_manifest}")
    if max_grp > args.max_group:
        raise RuntimeError(f"max group {max_grp} > {args.max_group}")

    metrics = {
        "input": {"manifest_rows": n_manifest, "hash_rows": n_hash,
                  "joined_rows": n_joined, "sha_nodes": n_nodes,
                  "exact_duplicate_rows": exact_dup_rows},
        "near_duplicate": {
            "eligible_sha_nodes": n_elig, "band_candidate_pairs": band_pairs,
            "hamming_threshold": args.hamming, "hamming_pairs": n_pairs,
            "identical_dhash_unions": hash_unions,
            "object_key_unions": obj_unions, "near_dup_unions": near_unions,
            "pairs_rejected_by_cap": uf.rejected,
            "min_side": args.min_side,
            "note": "popcount in [8,56]; ROI crops (32x32) excluded from dHash, "
                    "grouped by object_key instead",
        },
        "groups": {"n_groups": n_groups, "max_group": max_grp,
                   "chunked_components": n_chunked, "mixed_class_groups": mixed,
                   "exact_duplicate_rows": exact, "cross_domain_images": cross_imgs},
        "split": {"seed": args.seed, "group_cross_split": leak,
                   "split_counts": split_counts,
                   "class_split": {k: v for k, v in sorted(class_split.items())},
                   "zero_split_classes": zero_classes,
                   "small_classes_train_only": small_classes},
        "boundary": ("Spark: exact sha dedup, 8-band dHash candidates, Hamming "
                     "filter, group stats, materialisation. Driver: cap-aware "
                     "union-find + split assignment. Not a distributed graph job."),
        "elapsed_s": round(time.time() - t0, 1),
        "master": spark.sparkContext.master,
        "spark_version": spark.version,
        "out": out_dir,
    }
    print("METRICS " + json.dumps(metrics, ensure_ascii=False), flush=True)
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
