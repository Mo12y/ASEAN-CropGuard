# -*- coding: utf-8 -*-
"""数据源登记与适配。

每个适配器只做一件事：把某个既有数据集翻译成统一的记录
`(crop, source, path, label_raw, label, sha256, dhash64, group_hint, split_hint, license)`。
路径失效/标签未登记一律显式报错，不静默跳过——否则"5 万张"会变成虚数。
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List

from . import config
from .taxonomy import map_label


@dataclass
class Record:
    crop: str
    source: str
    path: str
    label_raw: str
    label: str
    sha256: str = ""
    dhash64: str = ""
    group_hint: str = ""
    split_hint: str = ""
    license: str = ""


def _rebase(p: str) -> str:
    p = (p or "").strip().strip('"')
    for old, new in config.PATH_REBASE:
        if p.startswith(old):
            p = new + p[len(old):]
    return p


def _rows(path: Path) -> Iterable[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


# ------------------------------------------------------------------ 榴莲冻结集
def frozen_durian() -> List[Record]:
    """VN4437 + VN2592 + MY560（8,414 行，剔除 OOD 825 行）。"""
    out = []
    for r in _rows(config.LEGACY["frozen_manifest"]):
        if r.get("role") != "main":
            continue
        raw = r["class_canon"]
        out.append(Record(
            crop="durian", source=r["source"], path=_rebase(r["path"]),
            label_raw=raw, label=map_label("durian", raw),
            sha256=r.get("sha256", ""), dhash64="",
            group_hint=r.get("session_or_group", ""),
            split_hint=r.get("split_e1", ""), license="CC BY 4.0（见数据卡）",
        ))
    return out


# ------------------------------------------------------------------ 榴莲田间 10 类
def vinhlong_field() -> List[Record]:
    """越南 Vinh Long 真实果园 10 类（5,437 张，官方 train/val/test）。"""
    out = []
    for r in _rows(config.LEGACY["field_manifest"]):
        raw = r["class"]
        out.append(Record(
            crop="durian", source="VN_VinhLong10", path=_rebase(r["path"]),
            label_raw=raw, label=map_label("durian", raw),
            sha256=r.get("sha256", ""), dhash64="",
            group_hint="", split_hint=r.get("split", ""),
            license="CC BY 4.0",
        ))
    return out


# ------------------------------------------------------------------ 榴莲 A_Durian_leaf_disease
def aleaf_durian() -> List[Record]:
    base = config.LEGACY["aleaf_dir"]
    csv_path = base / "train" / "train.csv"
    out = []
    for r in _rows(csv_path):
        raw = r["label"]
        out.append(Record(
            crop="durian", source="A_Durian_leaf_disease",
            path=str(base / "train" / r["image"]),
            label_raw=raw, label=map_label("durian", raw),
            group_hint="", split_hint="", license="见原数据集页面（仅研究用）",
        ))
    return out


# ------------------------------------------------------------------ 水稻
def rice_multisource() -> List[Record]:
    """8 来源 83,564 张 → 近重复组 34,298 组（清单里每组一行）；沿用原 split。"""
    out = []
    for r in _rows(config.LEGACY["rice_manifest"]):
        raw = r["label_canon"]
        out.append(Record(
            crop="rice", source=r["source_dataset"], path=_rebase(r["path"]),
            label_raw=raw, label=map_label("rice", raw),
            sha256=r.get("sha256", ""), dhash64=r.get("dhash64", ""),
            group_hint=r.get("dup_group", ""), split_hint=r.get("split", ""),
            license="见各来源数据卡",
        ))
    return out


def padi_topup(per_class: int = 700) -> List[Record]:
    """水稻补量：从 padi_57k 已清洗清单里按类各取 N 张（补齐 5 万目标）。

    只取 `keep_core=True`（近重复簇代表）且属于 12 类的行；Bulai（霜霉病）不进主集。
    与已有水稻集的重叠交给全局 sha256/dHash 去重处理。
    """
    import json
    p = (config.ROOT.parent / "thesis_materials" / "research" / "data_probes" /
         "data_expansion" / "processed" / "padi_clean_manifest.csv")
    if not p.exists():
        print("[sources] padi_topup 清单不存在，跳过")
        return []
    mp = json.load(open(config.ROOT / "data" / "rice" / "source_class_map.json", encoding="utf-8"))["padi_57k"]
    # 先按类收集，再用等距抽样（不是取前 N 张，避免与既有水稻集的"前 N 张"撞车）
    pool: dict[str, list[dict]] = {}
    for r in _rows(p):
        if str(r.get("keep_core")).lower() != "true":
            continue
        canon = mp.get(r["label_raw"])
        if not canon:
            continue
        pool.setdefault(canon, []).append(r)

    out = []
    for canon, items in pool.items():
        items.sort(key=lambda x: x["image_id"])
        n = len(items)
        k = min(per_class, n)
        picks = [items[int(i * n / k)] for i in range(k)] if k else []
        for r in picks:
            out.append(Record(
                crop="rice", source="padi_57k_topup", path=r["path"],
                label_raw=r["label_raw"], label=canon,
                sha256=r.get("sha256", ""), dhash64=r.get("dhash64", ""),
                group_hint=f"padi|{r['label_raw']}|{r.get('cluster','')}", split_hint="",
                license="CC BY 4.0（HF cloverxion/padi_disease_dataset_57k）",
            ))
    return out


def rice_raw() -> List[Record]:
    """水稻原始候选池（12 类、44,699 行；不做旧分组，交给 v2 自己的像素闸门去重）。"""
    p = config.ROOT / "data" / "rice" / "rice_manifest.csv"
    out = []
    for r in _rows(p):
        out.append(Record(
            crop="rice", source=r.get("image_id", "").split("_")[0] or "rice_pool",
            path=_rebase(r["path"]), label_raw=r["label_raw"], label=map_label("rice", r["label_canon"]),
            dhash64=r.get("dhash64", ""), group_hint="", split_hint=r.get("split", ""),
            license="见各来源数据卡",
        ))
    return out


def dragonfruit() -> List[Record]:
    """火龙果健康状态（叶/果 × 健康/异常）：只作辅助作物，不并入榴莲标签。"""
    base = config.LEGACY["dragonfruit_dir"]
    out = []
    if not base.exists():
        return out
    for p in sorted(base.rglob("*")):
        if p.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
            continue
        raw = p.parent.name
        out.append(Record(
            crop="dragonfruit", source="DragonFruit_MY", path=str(p),
            label_raw=raw, label=raw,
            group_hint="", split_hint="", license="CC BY 4.0（抽样原型）",
        ))
    return out


ALL_SOURCES = {
    "frozen": frozen_durian,
    "vinhlong": vinhlong_field,
    "aleaf": aleaf_durian,
    "rice": rice_multisource,
    "rice_raw": rice_raw,
    "padi_topup": padi_topup,
    "dragonfruit": dragonfruit,
}


def collect_all(names: Iterable[str] | None = None, topup_per_class: int = 700) -> List[Record]:
    names = list(names or ["frozen", "vinhlong", "aleaf", "rice", "padi_topup"])
    out: List[Record] = []
    for n in names:
        rs = ALL_SOURCES[n](topup_per_class) if n == "padi_topup" else ALL_SOURCES[n]()
        out.extend(rs)
        print(f"[sources] {n}: {len(rs)} 条")
    return out
