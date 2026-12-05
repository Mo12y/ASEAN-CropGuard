# -*- coding: utf-8 -*-
"""数据目录：回答“数据从哪来、覆盖到哪、为什么是这些、哪些不支持”。

目录只陈述事实与计数；生成结果落 data_catalog 表，同时可导出 JSON。
"""
from __future__ import annotations

import json
import time

from . import config, geo, kb, registry, repo, store

CATALOG_VERSION = "catalog-v1"


def _crop_supported(crop: str) -> bool:
    return crop in ("rice", "durian")


def _counts_by(table: str, key: str) -> dict:
    with store.conn() as c:
        return {r[0]: r[1] for r in c.execute(
            f"SELECT {key},COUNT(*) FROM {table} GROUP BY {key}")}


def build() -> dict:
    kb_entries = kb.load().get("entries", [])
    by_crop_disease = {(e["crop"], e["disease"]): e for e in kb_entries}
    countries = []
    for code in geo.codes():
        provinces = []
        for pkey, p in config.REGIONS.items():
            if p["country"] != code:
                continue
            with store.conn() as c:
                rec = c.execute("SELECT COUNT(*) FROM recognitions WHERE region=?", (pkey,)).fetchone()[0]
                obs = c.execute("SELECT COUNT(*) FROM observations WHERE region=?", (pkey,)).fetchone()[0]
                fields = c.execute("SELECT COUNT(*) FROM fields WHERE province=?", (pkey,)).fetchone()[0]
                batches = c.execute("SELECT COUNT(DISTINCT batch_id) FROM batch_files "
                                    "WHERE province=?", (pkey,)).fetchone()[0]
                tr = c.execute("SELECT MIN(ts),MAX(ts) FROM recognitions WHERE region=?", (pkey,)).fetchone()
                warns = c.execute("SELECT COUNT(*) FROM warnings WHERE province=? AND status!='closed'",
                                  (pkey,)).fetchone()[0]
            counties = [{"key": c0["key"], "name": c0["name"],
                         "name_en": c0.get("name_en", c0["name"]),
                         "lat": c0["lat"], "lng": c0["lng"]}
                        for c0 in config.COUNTIES.get(pkey, [])]
            provinces.append({
                "key": pkey, "name": p["name"], "name_en": p.get("name_en", p["name"]),
                "lat": p["lat"], "lng": p["lng"], "crops": p.get("crops", []),
                "counties": counties, "counts": {
                    "recognitions": rec, "observations": obs, "fields": fields,
                    "batches": batches, "open_warnings": warns},
                "time_range": {"from": tr[0], "to": tr[1]},
                "support": {crop: _crop_supported(crop) for crop in p.get("crops", [])},
            })
        countries.append({"code": code, "name": geo.name(code),
                          "name_en": geo.name(code, zh=False),
                          "provinces": provinces})
    items = []
    for e in kb_entries:
        items.append({
            "crop": e["crop"], "disease": e["disease"], "disease_zh": e["disease_zh"],
            "disease_en": e.get("disease_en"), "hazard": e.get("hazard"),
            "kb": True, "model": _crop_supported(e["crop"]),
            "evidence_level": e.get("evidence_level"), "partial": e.get("partial"),
            "regions": e.get("applies_to_regions") or [],
        })
    # 模型类别未覆盖的知识条目 / 不支持的作物，明确写“不支持”
    support = []
    for code in geo.codes():
        for crop in ("rice", "durian", "cassava"):
            regions = [k for k, r in config.REGIONS.items()
                       if r["country"] == code and crop in r.get("crops", [])]
            rec_ok = bool(regions) and _crop_supported(crop)
            kb_n = sum(1 for e in kb_entries if e["crop"] == crop)
            support.append({
                "country": code, "country_name": geo.name(code), "crop": crop,
                "regions": regions,
                "recognition": rec_ok,
                "diagnosis": rec_ok and kb_n > 0,
                "trend": _trend_available(regions),
                "knowledge_entries": kb_n,
                "status": ("supported" if rec_ok else
                           ("planned" if regions else "not_in_scope")),
                "reason": ("作物级模型可用" if rec_ok else
                           ("有产区但缺少识别模型" if regions else "当前范围外")),
            })
    batches = repo.list_batches(limit=200)
    catalog = {
        "catalog_version": CATALOG_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "versions": {
            "data": registry.DATA_VERSION,
            "vision": registry.VISION_VERSION,
            "kb": registry.KB_VERSION,
            "policy": "diag-policy-v1",
            "trend": registry.TREND_VERSION,
        },
        "countries": countries,
        "items": items,
        "support": support,
        "batches": {
            "total": batches["total"], "stats": batches["stats"],
            "recent": [{k: b.get(k) for k in ("batch_id", "ts", "username", "status",
                                              "crop", "province", "county", "field_id",
                                              "n_files", "n_ok", "n_fail", "n_dup")}
                       for b in batches["items"][:20]],
        },
        "sources": [
            {"name": "Durian leaf disease dataset", "scope": "榴莲 16 类",
             "license": "research use", "version": "v2"},
            {"name": "Rice multi-source leaf dataset", "scope": "水稻 12 类",
             "license": "CC-BY-4.0 / research use", "version": "v2"},
            {"name": "ASEAN administrative regions", "scope": "6 国 12 省 36 县",
             "license": "public data", "version": "v1"},
            {"name": "Regional disease knowledge entries", "scope": "东盟本地条目 + 区域参照",
             "license": "literature curated", "version": registry.KB_VERSION},
        ],
    }
    repo.save_catalog(catalog)
    return catalog


def _trend_available(regions: list[str]) -> bool:
    if not regions:
        return False
    with store.conn() as c:
        n = c.execute(
            "SELECT COUNT(*) FROM field_forecasts f JOIN fields fl ON fl.field_id=f.field_id "
            "WHERE fl.province IN (%s)" % ",".join("?" * len(regions)), regions).fetchone()[0]
    return n > 0


def load() -> dict:
    return repo.get_catalog() or build()


def render_markdown(cat: dict) -> str:
    """把数据目录渲染成可提交的 Markdown（与 API 同源）。"""
    lines = ["# 数据目录（自动生成）", "",
             "> 由 python -m cropguard.catalog --write docs/DATA_CATALOG.md 生成；"
             "与 /api/catalog 同源。", "",
             "## 版本", ""]
    for k, v in (cat.get("versions") or {}).items():
        if isinstance(v, dict):
            val = " · ".join(str(x) for x in v.values())
        else:
            val = v
        lines.append("- %s: %s" % (k, val))
    lines += ["", "## 国家 / 省州 / 县乡镇", "",
              "| 国家 | 省/州 | 县/乡镇 | 作物 | 识别记录 | 观测 | 地块 | 批次 | 未关闭预警 | 时间范围 |",
              "|:--|:--|:--|:--|--:|--:|--:|--:|--:|:--|"]
    for c in cat.get("countries", []):
        for p in c.get("provinces", []):
            counties = "、".join(x["name"] for x in (p.get("counties") or []))
            counts = p.get("counts") or {}
            tr = p.get("time_range") or {}
            lines.append("| %s | %s | %s | %s | %d | %d | %d | %d | %d | %s ~ %s |" % (
                c["name"], p["name"], counties or "—",
                "、".join(p.get("crops") or []),
                counts.get("recognitions", 0), counts.get("observations", 0),
                counts.get("fields", 0), counts.get("batches", 0),
                counts.get("open_warnings", 0), tr.get("from") or "—", tr.get("to") or "—"))
    lines += ["", "## 覆盖与支持状态", "",
              "| 国家 | 作物 | 状态 | 知识条目 | 理由 |",
              "|:--|:--|:--|--:|:--|"]
    for s in cat.get("support", []):
        lines.append("| %s | %s | %s | %d | %s |" % (
            s["country_name"], s["crop"], s["status"], s.get("knowledge_entries", 0),
            s.get("reason", "")))
    lines += ["", "## 作物与病害条目", "",
              "| 作物 | 病害 | 中文 | 危害 | 识别模型 | 证据级别 | 知识适用范围 |",
              "|:--|:--|:--|:--|:--|:--|--:|"]
    for x in cat.get("items", []):
        lines.append("| %s | %s | %s | %s | %s | %s | %d |" % (
            x["crop"], x["disease"], x.get("disease_zh") or "",
            x.get("hazard") or "—", "支持" if x.get("model") else "范围外",
            x.get("evidence_level") or "—", len(x.get("regions") or [])))
    lines += ["", "## 批次", "",
              "| 批次 | 时间 | 状态 | 作物 | 省/州 | 文件 | 成功 | 失败 | 重复 |",
              "|:--|:--|:--|:--|:--|--:|--:|--:|--:|"]
    for b in (cat.get("batches") or {}).get("recent", []):
        lines.append("| %s | %s | %s | %s | %s | %d | %d | %d | %d |" % (
            b["batch_id"], b.get("ts") or "", b.get("status") or "",
            b.get("crop") or "—", b.get("province") or "—",
            b.get("n_files") or 0, b.get("n_ok") or 0, b.get("n_fail") or 0,
            b.get("n_dup") or 0))
    lines += ["", "## 数据来源", ""]
    for s in cat.get("sources", []):
        lines.append("- **%s**：%s；许可 %s；版本 %s" % (
            s.get("name"), s.get("scope"), s.get("license"), s.get("version")))
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", default=None)
    args = ap.parse_args()
    cat = build()
    if args.write:
        Path(args.write).write_text(render_markdown(cat), encoding="utf-8")
        print("written", args.write)
    else:
        print(render_markdown(cat))

