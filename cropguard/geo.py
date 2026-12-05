# -*- coding: utf-8 -*-
"""东盟国家—区域映射。

只做地理归属与查询翻译，不改变模型输入、风险等级或预警状态机。
区域与国家的对应关系以 `config.REGIONS[*]["country"]` 为唯一来源，避免两处漂移。
"""
from __future__ import annotations

from . import config

COUNTRY_META = {
    "VN": {"name_zh": "越南", "name_en": "Viet Nam"},
    "TH": {"name_zh": "泰国", "name_en": "Thailand"},
    "PH": {"name_zh": "菲律宾", "name_en": "Philippines"},
    "MY": {"name_zh": "马来西亚", "name_en": "Malaysia"},
    "ID": {"name_zh": "印度尼西亚", "name_en": "Indonesia"},
    "KH": {"name_zh": "柬埔寨", "name_en": "Cambodia"},
}


def _build() -> dict:
    out: dict[str, dict] = {}
    for key, region in config.REGIONS.items():
        code = region.get("country")
        if not code:
            continue
        out.setdefault(code, {"code": code, "regions": []})
        out[code]["regions"].append({"key": key, "name": region["name"]})
    for code, item in out.items():
        meta = COUNTRY_META.get(code, {"name_zh": code, "name_en": code})
        item.update(meta)
    # 按首次出现顺序（VN/TH/PH/MY），保持与面板区域顺序一致
    order = []
    for region in config.REGIONS.values():
        c = region.get("country")
        if c and c not in order:
            order.append(c)
    return {c: out[c] for c in order if c in out}


COUNTRIES = _build()


def codes() -> list[str]:
    return list(COUNTRIES)


def valid(code: str | None) -> bool:
    return bool(code) and code.upper() in COUNTRIES


def normalize(code: str | None) -> str | None:
    if not code:
        return None
    code = code.strip().upper()
    return code if code in COUNTRIES else None


def country_of(region: str | None) -> str | None:
    if not region:
        return None
    for code, item in COUNTRIES.items():
        if any(r["key"] == region for r in item["regions"]):
            return code
    return None


def regions_of(code: str | None) -> list[str]:
    code = normalize(code)
    if not code:
        return []
    return [r["key"] for r in COUNTRIES[code]["regions"]]


def name(code: str | None, zh: bool = True) -> str:
    code = normalize(code)
    if not code:
        return "—"
    return COUNTRIES[code]["name_zh" if zh else "name_en"]


def region_name(region: str | None) -> str:
    if not region:
        return "—"
    return config.REGIONS.get(region, {}).get("name", region)


def as_list() -> list[dict]:
    return [{"code": c, "name": v["name_zh"], "name_en": v["name_en"],
             "regions": [dict(r) for r in v["regions"]]} for c, v in COUNTRIES.items()]


# 地图底图包含 9 个东盟国家；只有 6 个有业务数据。无数据国家只显示纹理，不产生风险。
MAP_COUNTRIES = {
    "VN": {"name_zh": "越南", "name_en": "Viet Nam"},
    "TH": {"name_zh": "泰国", "name_en": "Thailand"},
    "PH": {"name_zh": "菲律宾", "name_en": "Philippines"},
    "MY": {"name_zh": "马来西亚", "name_en": "Malaysia"},
    "ID": {"name_zh": "印度尼西亚", "name_en": "Indonesia"},
    "KH": {"name_zh": "柬埔寨", "name_en": "Cambodia"},
    "LA": {"name_zh": "老挝", "name_en": "Lao PDR"},
    "MM": {"name_zh": "缅甸", "name_en": "Myanmar"},
    "BN": {"name_zh": "文莱", "name_en": "Brunei"},
}


def map_list() -> list[dict]:
    return [{"code": c, "name": v["name_zh"], "name_en": v["name_en"],
             "has_business_data": c in COUNTRIES}
            for c, v in MAP_COUNTRIES.items()]
