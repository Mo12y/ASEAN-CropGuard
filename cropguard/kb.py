# -*- coding: utf-8 -*-
"""作物—病害知识库（危害/动作、覆盖矩阵共用）。

字段：
    crop, disease, disease_zh, disease_en, hazard, impact, actions[],
    favorable_context, evidence_level, applies_to_regions[], curated, partial

来源：
  - `data_v3/risk_kb_extended.json`：危害等级、损失范围、来源
  - `data_v3/asean_kb.json`：症状/环境/防治/证据级别（东盟本地条目）
  - `taxonomy.py`：模型类别与中文名

没有本地文献的类别标 partial=true，不编造危害等级与产量损失；
单图规则对 partial 类别只进入待确认（watch），不直接发布 warning。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import config
from .taxonomy import DURIAN_CLASSES, DURIAN_ORDER, RICE_CLASSES, RICE_ORDER

OUT = config.ROOT / "data_v4" / "kb" / "kb_entries.json"

DISEASE_EN = {
    # rice
    "bacterial_leaf_blight": "Bacterial leaf blight",
    "bacterial_leaf_streak": "Bacterial leaf streak",
    "bacterial_panicle_blight": "Bacterial panicle blight",
    "blast": "Rice blast",
    "brown_spot": "Brown spot",
    "healthy": "Healthy",
    "leaf_tip_blight": "Leaf tip blight",
    "narrow_brown_spot": "Narrow brown spot",
    "rice_hispa": "Rice hispa",
    "sheath_blight": "Sheath blight",
    "stem_borer": "Stem borer",
    "tungro": "Tungro",
    # durian
    "algal": "Algal leaf spot",
    "allocaridara": "Allocaridara psyllid",
    "anthracnose": "Anthracnose",
    "blight": "Leaf blight",
    "canker_disease": "Canker",
    "fruit_rot": "Fruit rot",
    "leaf_rot": "Leaf rot",
    "mealybug_infestation": "Mealybug",
    "phomopsis": "Phomopsis leaf spot",
    "pink_disease": "Pink disease",
    "rhizoctonia": "Rhizoctonia",
    "root_disease": "Root disease",
    "sooty_mold": "Sooty mold",
    "stem_blight": "Stem blight",
    "stem_cracking_gummosis": "Stem cracking and gummosis",
    "thrips_disease": "Thrips",
    "yellow_leaf": "Yellow leaf",
    # cassava (扩展作物，仅登记识别类与风险规则；当前无视觉模型)
    "cmd": "Cassava mosaic disease",
    "cbsd": "Cassava brown streak disease",
    "cbb": "Cassava bacterial blight",
    "cgm": "Cassava green mite",
}

CASSAVA_CLASSES = {
    "cmd": "木薯花叶病",
    "cbsd": "木薯褐条病",
    "cbb": "木薯细菌性枯萎病",
    "cgm": "木薯绿螨",
    "healthy": "健康",
}

# 无本地文献时的通用田间动作（不涉及药剂剂量）
GENERIC_ACTIONS = {
    "disease": ["田间核查病斑类型与扩展范围", "清除病残体并隔离病株", "按当地登记药剂与标签使用"],
    "pest": ["田间核查虫口密度与危害状", "设置诱虫/监测点", "必要时按当地登记药剂挑治"],
    "healthy": ["保持田间巡查与记录"],
}


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _region_ids(countries: list[str], crop: str) -> list[str]:
    return [k for k, r in config.REGIONS.items()
            if r["country"] in countries and crop in r.get("crops", [])]


def build() -> dict:
    risk = _load(config.ROOT / "data_v3" / "risk_kb_extended.json", {})
    asean = _load(config.ROOT / "data_v3" / "asean_kb.json", {})
    entries = []
    asean_by_label: dict[tuple[str, str], list[dict]] = {}
    for e in asean.get("entries", []):
        for label in e.get("model_labels") or []:
            asean_by_label.setdefault((e["crop"], label), []).append(e)

    for crop, order, classes in (
        ("rice", RICE_ORDER, RICE_CLASSES),
        ("durian", DURIAN_ORDER, DURIAN_CLASSES),
        ("cassava", list(CASSAVA_CLASSES), {k: {"zh": v, "type": "healthy" if k == "healthy" else ("pest" if k == "cgm" else "disease")} for k, v in CASSAVA_CLASSES.items()}),
    ):
        for label in order:
            info = classes[label]
            if label == "healthy":
                hazard = "none"
            else:
                hazard = ((risk.get("hazard") or {}).get(crop) or {}).get(label, {}).get("level") or "unknown"
            loss = ((risk.get("loss") or {}).get(crop) or {}).get(label, {}) or {}
            refs = asean_by_label.get((crop, label), [])
            local = [e for e in refs if crop == "rice" or e.get("country") in ("MY", "CN")]
            evidence = "A" if any(e.get("evidence_level") == "A" for e in refs) else (
                "B" if any(e.get("evidence_level") == "B" for e in refs) else ("C" if refs else "C"))
            actions = []
            context = []
            sources = []
            countries: list[str] = []
            for e in refs[:3]:
                actions += [a for a in e.get("control") or [] if a not in actions]
                context += [x for x in (e.get("environment") or []) if x not in context]
                if e.get("seasonality"):
                    context.append(e["seasonality"])
                countries += e.get("applicable_countries") or []
                src = e.get("source") or {}
                if src.get("url"):
                    sources.append({"title": src.get("title"), "url": src.get("url"),
                                    "year": src.get("year"), "type": e.get("source_type")})
            if not actions:
                kind = info.get("type", "disease")
                actions = list(GENERIC_ACTIONS.get(kind, GENERIC_ACTIONS["disease"]))
            # 来源国家 → 区域；无本地来源时按作物全部产区作参照
            apply_regions = _region_ids(sorted(set(countries)) or [], crop) if countries else []
            if not apply_regions:
                apply_regions = [k for k, r in config.REGIONS.items() if crop in r.get("crops", [])]
            curated = hazard not in ("unknown", "") and bool(refs or loss)
            entries.append({
                "id": f"KB-{crop.upper()}-{label.upper()}",
                "crop": crop,
                "disease": label,
                "disease_zh": info.get("zh", label),
                "disease_en": DISEASE_EN.get(label, label),
                "hazard": hazard,
                "impact": {
                    "loss_range": loss.get("pct_range"),
                    "qualitative": loss.get("qualitative") or "无本地产量损失估计",
                    "evidence": loss.get("evidence") or "weak",
                },
                "actions": actions[:4],
                "favorable_context": context[:3],
                "evidence_level": evidence,
                "applies_to_regions": apply_regions,
                "local_evidence": bool(local),
                "curated": bool(curated),
                "partial": not curated,
                "sources": sources[:2],
            })

    out = {
        "kb_version": "cropguard-kb-v1",
        "compiled_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "schema": ["crop", "disease", "disease_zh", "disease_en", "hazard", "impact",
                   "actions", "favorable_context", "evidence_level", "applies_to_regions",
                   "curated", "partial"],
        "counts": {
            "total": len(entries),
            "by_crop": {c: sum(1 for e in entries if e["crop"] == c) for c in ("rice", "durian", "cassava")},
            "by_hazard": {h: sum(1 for e in entries if e["hazard"] == h)
                          for h in ("high", "medium", "low", "none", "unknown")},
            "partial": sum(1 for e in entries if e["partial"]),
        },
        "entries": entries,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[kb] {len(entries)} 条 -> {OUT}")
    return out


_CACHE: dict | None = None


def load() -> dict:
    global _CACHE
    if _CACHE is None:
        if not OUT.exists():
            _CACHE = build()
        else:
            _CACHE = _load(OUT, {"entries": []})
    return _CACHE


def entries(crop: str | None = None) -> list[dict]:
    es = load().get("entries", [])
    return [e for e in es if not crop or e["crop"] == crop]


def get(crop: str, disease: str) -> dict:
    for e in entries(crop):
        if e["disease"] == disease:
            return e
    return {}


def hazard(crop: str, disease: str) -> str:
    return get(crop, disease).get("hazard", "unknown")


def for_region(region: str, crop: str) -> list[dict]:
    return [e for e in entries(crop) if region in e.get("applies_to_regions", [])]


def counts() -> dict:
    return load().get("counts", {})


if __name__ == "__main__":
    build()
