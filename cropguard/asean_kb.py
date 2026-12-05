# -*- coding: utf-8 -*-
"""东盟农业知识库：加载、校验、按国家/区域/作物/病虫害检索。

设计要点：
  - 条目源文件 `data_v3/asean_kb_sources.json` 只写事实与来源；
  - `source_strength` / `evidence_level` 由本模块按 schema 规则计算，不允许人工填高低；
  - 跨区域资料保留 `in_region=False`，只能作参照，不能当作当地发生证据。
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from . import config, geo

SOURCES = config.ROOT / "data_v3" / "asean_kb_sources.json"
BUILT = config.ROOT / "data_v3" / "asean_kb.json"

REQUIRED = ("id", "country", "crop", "disease_or_pest", "symptoms", "environment",
            "seasonality", "control", "source", "source_type", "study_type",
            "published_at", "geographic_scope", "applicable_countries", "applicability")
CROPS = {"durian", "rice"}
SOURCE_TYPES = {"peer_reviewed", "review", "institutional_database",
                "official_bulletin", "extension_material"}
STUDY_TYPES = {"field_survey", "lab_pathogen_identification", "review",
               "fact_sheet", "single_study"}


def compute_level(e: dict) -> str:
    """按 schema 规则计算证据级别；规则与 data_v3/asean_kb_sources.json 一致。"""
    st, study = e.get("source_type"), e.get("study_type")
    if st == "peer_reviewed" and study == "field_survey" and e.get("geographic_scope"):
        return "A"
    if st in {"institutional_database", "official_bulletin", "extension_material"}:
        return "B"
    if st in {"review", "peer_reviewed"}:
        return "C"
    return "D"


STRENGTH = {"A": "primary", "B": "institutional", "C": "secondary", "D": "unverified"}


def validate(doc: dict) -> list[str]:
    problems: list[str] = []
    seen: set[str] = set()
    for i, e in enumerate(doc.get("entries") or []):
        tag = e.get("id") or f"#{i}"
        for k in REQUIRED:
            v = e.get(k)
            if v in (None, "", [], {}):
                problems.append(f"{tag}: 缺少字段 {k}")
        if e.get("id") in seen:
            problems.append(f"{tag}: id 重复")
        seen.add(e.get("id"))
        if e.get("crop") not in CROPS:
            problems.append(f"{tag}: crop 非法 {e.get('crop')}")
        if e.get("source_type") not in SOURCE_TYPES:
            problems.append(f"{tag}: source_type 非法 {e.get('source_type')}")
        if e.get("study_type") not in STUDY_TYPES:
            problems.append(f"{tag}: study_type 非法 {e.get('study_type')}")
        src = e.get("source") or {}
        if not src.get("title"):
            problems.append(f"{tag}: source.title 缺失")
        if not (src.get("url") or src.get("file")):
            problems.append(f"{tag}: source 无可核验地址")
        if not isinstance(e.get("applicable_countries"), list):
            problems.append(f"{tag}: applicable_countries 必须是数组")
        if compute_level(e) == "D":
            problems.append(f"{tag}: 证据级别 D（来源不可核验），不得写入")
    return problems


def build(sources: Path | None = None, out: Path | None = None) -> dict:
    src = Path(sources or SOURCES)
    doc = json.loads(src.read_text(encoding="utf-8"))
    problems = validate(doc)
    if problems:
        raise ValueError("知识库校验失败：\n" + "\n".join(problems[:20]))
    entries = []
    for e in doc["entries"]:
        item = dict(e)
        item["evidence_level"] = compute_level(e)
        item["source_strength"] = STRENGTH[item["evidence_level"]]
        entries.append(item)
    out_doc = {
        "kb_version": doc.get("kb_version"),
        "compiled_at": doc.get("compiled_at"),
        "schema": doc.get("schema"),
        "entries": entries,
        "counts": {
            "total": len(entries),
            "by_crop": {c: sum(1 for x in entries if x["crop"] == c) for c in sorted(CROPS)},
            "by_level": {lv: sum(1 for x in entries if x["evidence_level"] == lv)
                         for lv in ("A", "B", "C", "D")},
            "by_country": {c: sum(1 for x in entries if c in (x.get("applicable_countries") or []))
                           for c in geo.codes()},
        },
    }
    target = Path(out or BUILT)
    target.write_text(json.dumps(out_doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return out_doc


@lru_cache(maxsize=1)
def _doc() -> dict:
    p = BUILT if BUILT.exists() else SOURCES
    d = json.loads(Path(p).read_text(encoding="utf-8"))
    if "entries" in d and d["entries"] and "evidence_level" not in d["entries"][0]:
        d = build()
    return d


def reload() -> dict:
    _doc.cache_clear()
    return _doc()


def entries() -> list[dict]:
    return list(_doc().get("entries") or [])


def get(eid: str) -> dict | None:
    return next((e for e in entries() if e["id"] == eid), None)


def _text(e: dict) -> str:
    parts = [e.get("disease_or_pest", ""), e.get("geographic_scope", ""),
             " ".join(e.get("symptoms") or []), " ".join(e.get("control") or []),
             e.get("applicability", "")]
    return " ".join(parts).lower()


def _match_tokens(text: str, q: str) -> int:
    toks = [t for t in re.split(r"[\s,，、;；]+", q.lower()) if t]
    return sum(1 for t in toks if t in text)


def search(country: str | None = None, region: str | None = None, crop: str | None = None,
           disease: str | None = None, q: str | None = None, limit: int = 20,
           include_cross_region: bool = True) -> list[dict]:
    """按国家/区域/作物/病害检索；跨区域条目保留但标记 in_region=False。"""
    code = (country or "").strip().upper() or None
    out = []
    for e in entries():
        if crop and e.get("crop") != crop:
            continue
        if disease:
            labels = e.get("model_labels") or []
            if disease not in labels:
                continue
        if code:
            in_region = code in (e.get("applicable_countries") or [])
            if not in_region and not include_cross_region:
                continue
        else:
            in_region = None
        text = _text(e)
        hit = _match_tokens(text, q) if q else 0
        if q and hit == 0:
            continue
        item = dict(e)
        item["in_region"] = in_region
        item["cross_region"] = bool(code and in_region is False)
        item["_score"] = (3 if in_region else 0) + hit
        out.append(item)
    out.sort(key=lambda x: (-(x.get("_score") or 0), {"A": 0, "B": 1, "C": 2, "D": 3}[x["evidence_level"]]))
    for x in out:
        x.pop("_score", None)
    return out[:limit]


def for_disease(crop: str, labels: list[str], country: str | None) -> tuple[list[dict], list[dict]]:
    """返回 (本地适用条目, 跨区域参照条目)。"""
    local, cross = [], []
    for e in entries():
        if e.get("crop") != crop:
            continue
        if not set(labels or []) & set(e.get("model_labels") or []):
            continue
        code = (country or "").strip().upper() or None
        item = dict(e)
        if code and code in (item.get("applicable_countries") or []):
            item["in_region"] = True
            local.append(item)
        else:
            item["in_region"] = False
            cross.append(item)
    return local, cross


def counts() -> dict:
    entries_ = entries()
    return {
        "total": len(entries_),
        "by_crop": {c: sum(1 for e in entries_ if e["crop"] == c) for c in ("durian", "rice")},
        "by_level": {lv: sum(1 for e in entries_ if e["evidence_level"] == lv) for lv in ("A", "B", "C", "D")},
        "by_country": {c: sum(1 for e in entries_ if c in (e.get("applicable_countries") or []))
                       for c in geo.codes()},
        "model_labels_covered": {c: sorted({lb for e in entries_ if e["crop"] == c
                                            for lb in (e.get("model_labels") or [])})
                                 for c in ("durian", "rice")},
    }


if __name__ == "__main__":
    doc = build()
    print(json.dumps(doc["counts"], ensure_ascii=False, indent=1))
