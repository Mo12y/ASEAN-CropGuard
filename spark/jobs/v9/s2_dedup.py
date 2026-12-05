# -*- coding: utf-8 -*-
"""S2 dedup：完全重复（sha256）+ dHash 近重复分组（8×8bit 分带，汉明≤4）。

实现说明（记录在 meta 里）：
  - 完全重复用 Spark window（sha256 分区内 row_number），分布式完成；
  - 近重复用 Spark 取 distinct dhash64（4.8 万行，KB 级），
    在 driver 用 numpy 做 8 带桶 + popcount 复核 + 并查集，再 broadcast 回 executor。
    这样做是因为并查集本身不易并行，而 10 万量级的 hash 在 driver 只需 3 秒；
    分带候选筛选仍按 LSH 定义（8 个 8bit 带覆盖 ≤7bit 差异）。

产出：data_v9/spark/dwd_image/、reports/v9/s2_dedup_meta.json
运行：python spark/jobs/v9/s2_dedup.py --partitions 4
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import SPARK_OUT, build_spark, write_meta  # noqa: E402


class UF:
    def __init__(self, n: int) -> None:
        self.p = list(range(n))

    def find(self, x: int) -> int:
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def popcount64(a: np.ndarray) -> np.ndarray:
    a = a - ((a >> np.uint64(1)) & np.uint64(0x5555555555555555))
    a = (a & np.uint64(0x3333333333333333)) + ((a >> np.uint64(2)) & np.uint64(0x3333333333333333))
    a = (a + (a >> np.uint64(4))) & np.uint64(0x0F0F0F0F0F0F0F0F)
    return (a * np.uint64(0x0101010101010101)) >> np.uint64(56)


def group_hashes(hashes: list[int], thr: int = 4) -> list[int]:
    uf = UF(len(hashes))
    h = np.array(hashes, dtype=np.uint64)
    for b in range(8):
        key = (h >> np.uint64(b * 8)) & np.uint64(0xFF)
        order = np.argsort(key, kind="stable")
        ks = key[order]
        s = 0
        for i in range(1, len(h) + 1):
            if i == len(h) or ks[i] != ks[s]:
                if i - s > 1:
                    ids = order[s:i]
                    hv = h[ids]
                    d = popcount64(hv[:, None] ^ hv[None, :])
                    ii, jj = np.nonzero(d <= thr)
                    for a, c in zip(ii.tolist(), jj.tolist()):
                        if a < c:
                            uf.union(int(ids[a]), int(ids[c]))
                s = i
    return [uf.find(i) for i in range(len(hashes))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--partitions", type=int, default=4)
    ap.add_argument("--out", default=str(SPARK_OUT), help="产出目录（本地或 hdfs:// URI）")
    args = ap.parse_args()
    out = args.out.rstrip("/")

    from pyspark.sql import Window
    from pyspark.sql import functions as F

    t0 = time.time()
    spark = build_spark("cropguard-v9-s2-dedup", partitions=args.partitions)
    raw = spark.read.parquet(f"{out}/dwd_image_raw")
    n_raw = raw.count()

    w = Window.partitionBy("sha256").orderBy("image_id")
    dedup = raw.withColumn("rn", F.row_number().over(w)).filter(F.col("rn") == 1).drop("rn")
    n_dedup = dedup.count()

    # 键 = (dhash, class)：只在同类之间合并，避免跨类链把组撑大
    # （pack 的 00_manifest.py 用的是同一约束，两边组数才能对齐）
    keys = [(r["dhash64"], r["class"]) for r in
            dedup.select("dhash64", "class").distinct().collect()]
    # 按类分组后各自跑连通分量：相同 dHash 但不同类不能合并
    # （group_hashes 只认 64bit 值，跨类同 hash 会被并掉，必须先在类内隔离）
    from collections import defaultdict as _dd
    by_cls = _dd(list)
    for h, c in keys:
        by_cls[c].append((h, c))
    roots_map = {}
    for c, items in by_cls.items():
        r = group_hashes([int(h, 16) for h, _ in items], thr=4)
        for (h, _c), ri in zip(items, r):
            roots_map[(h, c)] = f"g{abs(hash((c, ri))) % 10**7:07d}"
    pairs = [(h, c, g) for (h, c), g in roots_map.items()]
    gmap = spark.createDataFrame(pairs, "dhash64 string, class string, group_id_spark string")
    dwd = dedup.join(gmap, on=["dhash64", "class"], how="left").cache()
    dwd.write.mode("overwrite").parquet(f"{out}/dwd_image")

    # 与 pack 分组的一致性：比较“组数/最大组/每图所在组大小”三项
    sizes_pack = {r["group_id"]: r["n"] for r in
                  dwd.groupBy("group_id").count().withColumnRenamed("count", "n").collect()}
    sizes_spark = {r["group_id_spark"]: r["n"] for r in
                   dwd.groupBy("group_id_spark").count().withColumnRenamed("count", "n").collect()}
    pack_sig = Counter(sizes_pack.values())
    spark_sig = Counter(sizes_spark.values())
    same_sig = pack_sig == spark_sig

    meta = {
        "input_rows": n_raw,
        "exact_duplicates_dropped": n_raw - n_dedup,
        "rows_after_dedup": n_dedup,
        "distinct_keys": len(keys),
        "groups_pack": len(sizes_pack),
        "groups_spark": len(sizes_spark),
        "largest_group_pack": max(sizes_pack.values()) if sizes_pack else 0,
        "largest_group_spark": max(sizes_spark.values()) if sizes_spark else 0,
        "group_size_histogram_identical": bool(same_sig),
        "partitions": args.partitions,
        "elapsed_s": round(time.time() - t0, 1),
        "output": f"{out}/dwd_image",
        "note": "并查集在 driver 完成（distinct dhash 仅 4.8 万行）；分带筛选按 8×8bit LSH",
    }
    write_meta("s2_dedup", meta)
    print(json.dumps(meta, ensure_ascii=False))
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
