# -*- coding: utf-8 -*-
"""KB 检索（BM25，纯标准库）。

语料：`data/risk/risk_kb.json` 的 hazard/loss 条目（17 条：榴莲 5 + 水稻 12）。
分词：英文/数字按词，中文按 2-gram；够用于 17 条小语料，不引入依赖。
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter

from . import config
from .taxonomy import label_zh

_KB = None
_DOCS: list[dict] = []
_DF: Counter = Counter()
_AVG = 0.0


def _tokens(s: str) -> list[str]:
    s = (s or "").lower().replace("_", " ")
    words = re.findall(r"[a-z0-9_]+", s)
    zh = re.findall(r"[\u4e00-\u9fff]", s)
    grams = ["".join(zh[i:i + 2]) for i in range(len(zh) - 1)]
    return words + grams


def _load():
    global _KB, _DOCS, _DF, _AVG
    if _KB is not None:
        return
    p = config.ROOT / "data_v3" / "risk_kb_extended.json"
    if not p.exists():
        p = config.ROOT / "data" / "risk" / "risk_kb.json"
    _KB = json.loads(p.read_text(encoding="utf-8"))
    docs = []
    for crop in ("durian", "rice"):
        hz = _KB.get("hazard", {}).get(crop, {}) or {}
        ls = _KB.get("loss", {}).get(crop, {}) or {}
        for dis, h in hz.items():
            l = ls.get(dis, {}) or {}
            text = " ".join(str(x) for x in [
                dis, label_zh(crop, dis), crop, h.get("level", ""), h.get("basis", ""),
                l.get("pct_range", ""), l.get("qualitative", ""),
            ] if x)
            docs.append({"crop": crop, "disease": dis, "text": text,
                         "level": h.get("level"), "basis": h.get("basis"),
                         "loss": l.get("pct_range"), "qualitative": l.get("qualitative"),
                         "status": h.get("status", "curated")})
    for d in docs:
        d["tf"] = Counter(_tokens(d["text"]))
        _DF.update(set(d["tf"]))
    _AVG = sum(sum(d["tf"].values()) for d in docs) / max(len(docs), 1)
    _DOCS = docs


def search(q: str, k: int = 5) -> dict:
    _load()
    qt = _tokens(q)
    n = len(_DOCS)
    scored = []
    for d in _DOCS:
        dl = sum(d["tf"].values()) or 1
        s = 0.0
        for t in qt:
            if t not in d["tf"]:
                continue
            df = _DF.get(t, 0)
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            tf = d["tf"][t]
            s += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * dl / _AVG))
        if s > 0:
            scored.append({**{k2: d[k2] for k2 in ("crop", "disease", "level", "basis", "loss", "qualitative")},
                           "score": round(s, 4), "status": d.get("status", "curated")})
    scored.sort(key=lambda x: -x["score"])
    return {"query": q, "total_docs": n, "items": scored[:k],
            "note": "BM25 over extended KB; status=not_curated 表示仅有占位条目，无可靠来源。"}
