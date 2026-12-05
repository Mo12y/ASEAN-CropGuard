# -*- coding: utf-8 -*-
"""第 1 步：采集数据 → 统一清单。

做四件事，全部可复现：
  1) 读各来源清单/目录，标签翻译到统一体系；
  2) 补算 sha256 与 dHash（已有哈希直接复用，不重复读图）；
  3) 去重：同作物内 sha256 精确去重 + dHash 汉明≤2 近重复聚类；
  4) 按"去重组"切 train/val/test（同组不跨切分），输出清单与统计。

用法：
  python -m cropguard.collect                       # 全量
  python -m cropguard.collect --limit 2000 --out data_v2_smoke
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import config
from .sources import Record, collect_all

FIELDS = ["image_id", "crop", "label", "label_raw", "source", "path", "sha256", "dhash64",
          "width", "height", "group", "split", "split_hint", "license"]


# ------------------------------------------------------------------ 哈希
def _hash_one(args):
    idx, path = args
    try:
        from PIL import Image
        with open(path, "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        with Image.open(path) as im:
            w, h = im.size
            g = im.convert("L").resize((9, 8), Image.BILINEAR)
            px = list(g.getdata())
            # 16×16 缩略灰度：近重复候选的像素级复核闸门（dHash 命中≠像素副本）
            thumb = im.convert("L").resize((16, 16), Image.BILINEAR).tobytes()
        bits = 0
        for r in range(8):
            for c in range(8):
                bits = (bits << 1) | (1 if px[r * 9 + c] > px[r * 9 + c + 1] else 0)
        return idx, sha, f"{bits:016x}", w, h, thumb, ""
    except Exception as e:  # 坏图不静默丢，交回主进程登记
        return idx, sha if 'sha' in dir() else "", "", 0, 0, b"", f"{type(e).__name__}: {e}"


def fill_hashes(records: list[Record], workers: int = 8) -> tuple[int, list[str]]:
    """为所有记录补齐 sha256 / dHash / 16×16 缩略图（已有哈希仍复用，缩略图必算）。"""
    todo = [(i, r.path) for i, r in enumerate(records)]
    if not todo:
        return 0, []
    t0 = time.time()
    errors = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for k, (idx, sha, dh, w, h, thumb, err) in enumerate(ex.map(_hash_one, todo, chunksize=64), 1):
            r = records[idx]
            if err:
                errors.append(f"{r.path} :: {err}")
                continue
            r.sha256 = r.sha256 or sha
            r.dhash64 = r.dhash64 or dh
            r.__dict__["_w"], r.__dict__["_h"] = w, h
            r.__dict__["_thumb"] = thumb
            if k % 5000 == 0:
                print(f"[hash] {k}/{len(todo)}  {time.time()-t0:.0f}s")
    return len(todo), errors


# ------------------------------------------------------------------ 去重
class UF:
    def __init__(self, n: int):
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


def _hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def _pixel_same(ta: bytes, tb: bytes, tol: float = 8.0) -> bool:
    """16×16 灰度平均绝对差闸门：dHash 只说明结构像，像素差才决定是否同一张。"""
    if not ta or not tb or len(ta) != len(tb):
        return False
    import numpy as np
    a = np.frombuffer(ta, dtype=np.uint8).astype(np.int16)
    b = np.frombuffer(tb, dtype=np.uint8).astype(np.int16)
    return float(np.abs(a - b).mean()) <= tol


def dedup(records: list[Record]):
    """返回 (keep_mask, stats)。同作物内：sha256 精确 + dHash≤2 近重复。"""
    n = len(records)
    uf = UF(n)

    # 1) 清单自带的分组（水稻 dup_group、榴莲 dhash 前缀）
    by_hint = defaultdict(list)
    for i, r in enumerate(records):
        if r.group_hint:
            by_hint[(r.crop, r.group_hint)].append(i)
    for idxs in by_hint.values():
        for j in idxs[1:]:
            uf.union(idxs[0], j)

    # 2) sha256 精确
    by_sha = defaultdict(list)
    for i, r in enumerate(records):
        if r.sha256:
            by_sha[(r.crop, r.sha256)].append(i)
    exact_dups = 0
    for idxs in by_sha.values():
        for j in idxs[1:]:
            uf.union(idxs[0], j)
            exact_dups += 1

    # 3) dHash 近重复：4 段 16bit 分桶 + 汉明校验
    by_band = defaultdict(list)
    for i, r in enumerate(records):
        if r.dhash64:
            v = int(r.dhash64, 16)
            for b in range(4):
                by_band[(r.crop, b, (v >> (16 * b)) & 0xFFFF)].append(i)
    near = 0
    dhash_hits = 0
    seen_pairs = set()
    for idxs in by_band.values():
        if len(idxs) < 2 or len(idxs) > 400:      # 超大桶多为同源连拍，跳过避免 O(n²)
            continue
        for a in range(len(idxs)):
            for b in range(a + 1, len(idxs)):
                i, j = idxs[a], idxs[b]
                key = (i, j) if i < j else (j, i)
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                if uf.find(i) == uf.find(j):
                    continue
                if _hamming(records[i].dhash64, records[j].dhash64) <= 2:
                    dhash_hits += 1
                    if _pixel_same(records[i].__dict__.get("_thumb", b""),
                                   records[j].__dict__.get("_thumb", b"")):
                        uf.union(i, j)
                        near += 1

    # 4) 每组保留一张代表图（优先已有官方 test 划分的、其次路径短的）
    groups = defaultdict(list)
    for i in range(n):
        groups[uf.find(i)].append(i)
    keep = []
    conflicts = 0
    for root, idxs in groups.items():
        labels = Counter(records[i].label for i in idxs)
        if len(labels) > 1:
            conflicts += 1
        main = labels.most_common(1)[0][0]
        cand = [i for i in idxs if records[i].label == main]
        cand.sort(key=lambda i: (records[i].split_hint != "test", len(records[i].path)))
        keep.append((root, cand[0], len(idxs)))

    stats = {
        "records": n,
        "exact_duplicates": exact_dups,
        "dhash_hits_le2": dhash_hits,
        "pixel_confirmed_near_dup": near,
        "groups": len(groups),
        "label_conflict_groups": conflicts,
        "kept_after_dedup": len(keep),
    }
    return keep, stats


# ------------------------------------------------------------------ 切分
def split_groups(keep, records, seed: int = 42):
    rng = random.Random(seed)
    by_cls = defaultdict(list)
    for root, rep, size in keep:
        by_cls[(records[rep].crop, records[rep].label)].append((root, rep, size))
    assign = {}
    for key, items in by_cls.items():
        rng.shuffle(items)
        total = sum(s for _, _, s in items)
        c1 = c2 = 0
        for root, rep, size in items:
            if c1 < total * 0.70:
                sp = "train"; c1 += size
            elif c2 < total * 0.15:
                sp = "val"; c2 += size
            else:
                sp = "test"
            assign[root] = sp
    return assign


# ------------------------------------------------------------------ 规模对齐
def trim_to_target(rows: list[dict], target: int) -> tuple[list[dict], int]:
    """超过目标规模时，只裁补量来源，且从"类内样本最多、train 切分"开始裁。"""
    if len(rows) <= target:
        return rows, 0
    surplus = len(rows) - target
    cnt = Counter(r["label"] for r in rows)
    cand = [i for i, r in enumerate(rows) if r["source"] == "padi_57k_topup"]
    cand.sort(key=lambda i: (rows[i]["split"] != "train", -cnt[rows[i]["label"]], rows[i]["image_id"]))
    drop = set(cand[:surplus])
    if len(drop) < surplus:          # 补量不够裁，退化为按类最大裁剪
        rest = [i for i in range(len(rows)) if i not in drop]
        rest.sort(key=lambda i: (-cnt[rows[i]["label"]], rows[i]["image_id"]))
        drop.update(rest[:surplus - len(drop)])
    return [r for i, r in enumerate(rows) if i not in drop], len(drop)


# ------------------------------------------------------------------ 主流程
def run(out_dir: Path, limit: int | None, workers: int, sources: list[str], seed: int = 42,
        topup_per_class: int = 700):
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    records = collect_all(sources, topup_per_class=topup_per_class)
    if limit:
        records = records[:limit]
    print(f"[collect] 读入 {len(records)} 条")

    missing = [r for r in records if not Path(r.path).exists()]
    if missing:
        print(f"[collect] ⚠ 路径缺失 {len(missing)} 条，例：{missing[0].path}")
        records = [r for r in records if Path(r.path).exists()]

    n_hash, errors = fill_hashes(records, workers)
    print(f"[collect] 补算哈希 {n_hash} 条，坏图 {len(errors)}")

    keep, dstats = dedup(records)
    print(f"[collect] 去重 {dstats}")

    assign = split_groups(keep, records, seed)
    rows = []
    for root, rep, size in sorted(keep, key=lambda x: (records[x[1]].crop, records[x[1]].label, x[1])):
        r = records[rep]
        rows.append({
            "image_id": f"{r.crop[:2]}-{rep:06d}",
            "crop": r.crop, "label": r.label, "label_raw": r.label_raw, "source": r.source,
            "path": r.path, "sha256": r.sha256, "dhash64": r.dhash64,
            "width": r.__dict__.get("_w", ""), "height": r.__dict__.get("_h", ""),
            "group": f"g{root:06d}", "split": assign.get(root, "train"),
            "split_hint": r.split_hint, "license": r.license,
        })

    rows, trimmed = trim_to_target(rows, config.TARGET_IMAGES)
    if trimmed:
        print(f"[collect] 规模对齐：裁掉补量 {trimmed} 张，总量 {len(rows)}")

    man = out_dir / "manifest.csv"
    with open(man, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)

    by_crop = Counter(r["crop"] for r in rows)
    by_split = Counter((r["crop"], r["split"]) for r in rows)
    by_source = Counter((r["source"], r["crop"]) for r in rows)
    by_label = Counter((r["crop"], r["label"]) for r in rows)
    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "target_images": config.TARGET_IMAGES,
        "total_images": len(rows),
        "gap_to_target": max(0, config.TARGET_IMAGES - len(rows)),
        "by_crop": dict(by_crop),
        "by_source": {f"{s}|{c}": n for (s, c), n in sorted(by_source.items())},
        "by_split": {f"{c}|{s}": n for (c, s), n in sorted(by_split.items())},
        "by_label": {f"{c}|{l}": n for (c, l), n in sorted(by_label.items())},
        "dedup": dstats,
        "trimmed_to_target": trimmed,
        "missing_paths": len(missing),
        "bad_images": len(errors),
        "elapsed_s": round(time.time() - t0, 1),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if errors:
        (out_dir / "bad_images.txt").write_text("\n".join(errors), encoding="utf-8")

    print(f"[collect] 写出 {man}  共 {len(rows)} 张；"
          f"距目标 {summary['gap_to_target']}；耗时 {summary['elapsed_s']}s")
    for k, v in sorted(by_crop.items()):
        print(f"  {k}: {v}")
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(config.DATA))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--topup-per-class", type=int, default=700)
    ap.add_argument("--sources", default="frozen,vinhlong,aleaf,rice,padi_topup")
    a = ap.parse_args()
    run(Path(a.out), a.limit or None, a.workers, [s.strip() for s in a.sources.split(",") if s.strip()],
        a.seed, a.topup_per_class)


if __name__ == "__main__":
    main()
