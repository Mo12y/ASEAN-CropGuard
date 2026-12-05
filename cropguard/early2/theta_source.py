# -*- coding: utf-8 -*-
"""§3.0 theta_source：训练口径（class_p75）与服务口径（country_rule）的解析。

规则（设计文档 §3.0 / §3 L2 规则 5）：
- 训练表一律用 theta_by_class 的 P75，标 theta_source=class_p75；
- 服务侧先查国家级/区域级**正式**阈值规则（thresholds.resolve，enabled=1 且非 bootstrap）：
  * 命中且 metric='lad_ratio' → 用规则值重算（特征 s_over_theta、越线判据都换），
    theta_source='country_rule'、country_rule=1、applied=True；
  * 命中但 metric 不是 lad_ratio（例如泰国稻瘟病 5% 是**病叶率**，不是 0–1 严重度比）
    → **不做单位换算**，只作为指标展示，theta 仍用 class_p75，
    theta_source='class_p75'、country_rule=1（表示该对象所在国存在国家级指标）、applied=False；
  * 未命中 → class_p75、country_rule=0。
- 返回值里始终带 rule 的来源凭证，便于前端与论文注明出处。
"""
from __future__ import annotations

from . import thresholds

LAD_METRIC = "lad_ratio"
# 可以无损折成 0–1 严重度比的指标：病斑面积占比、病情指数（都是百分数）
CONVERTIBLE = ("severity_pct", "disease_index_pct")
# 只在展示层用、不换算的指标（病叶率=incidence、每叶病斑数）
ADVISORY = ("incidence_pct", "lesions_per_leaf")

# 数据集与国家库实际出现的英文名（geo.COUNTRIES 只有东盟六国，不够用）
_NAME2CODE = {
    "thailand": "TH", "philippines": "PH", "vietnam": "VN", "viet nam": "VN",
    "indonesia": "ID", "malaysia": "MY", "cambodia": "KH", "laos": "LA",
    "myanmar": "MM", "india": "IN", "bangladesh": "BD", "colombia": "CO",
    "brazil": "BR", "sri lanka": "LK", "china": "CN",
}


def country_code(country: str | None) -> str | None:
    """全名/中文名/ISO 码统一成两位代码：阈值规则表用代码（TH/PH/…）存。"""
    if not country:
        return None
    s = str(country).strip()
    # 两位字母一律当 ISO 代码（数据集里有 India/Bangladesh/Brazil，不在东盟六国内）
    if len(s) == 2 and s.isalpha():
        return s.upper()
    low = s.lower()
    if low in _NAME2CODE:
        return _NAME2CODE[low]
    from .. import geo

    for code, item in geo.COUNTRIES.items():
        if low == str(item.get("name_en", "")).lower() or s == str(item.get("name_zh", "")):
            return code
    return None


def resolve(country: str | None, crop: str | None, disease: str | None,
            class_theta: float | None, *, stage: str | None = None) -> dict:
    """返回服务侧实际使用的 theta 及其来源标记。"""
    base = {
        "theta": class_theta,
        "theta_source": "class_p75",
        "country_rule": 0,
        "theta_applied": False,
        "theta_country": None,
        "theta_country_metric": None,
        "theta_rule_ref": None,
        "theta_rule_version": None,
        "theta_note": None,
        "country_code": country_code(country),
    }
    country = base["country_code"]
    if not (country and crop):
        return base

    # ① 同尺度或可无损换算的国家/区域规则：用于决策层
    for metric in (LAD_METRIC,) + CONVERTIBLE:
        try:
            rule = thresholds.resolve(country, crop, disease, stage,
                                      allow_bootstrap=False, metric=metric)
        except Exception:      # noqa: BLE001
            rule = None
        if not thresholds.is_formal(rule):
            continue
        raw = float(rule["theta"])
        ratio = raw if metric == LAD_METRIC else raw / 100.0
        return {**base, "theta": ratio, "theta_source": "country_rule",
                "country_rule": 1, "theta_applied": True,
                "theta_country": raw, "theta_country_metric": metric,
                "theta_rule_ref": rule.get("source_ref"),
                "theta_rule_version": rule.get("version"),
                "theta_note": ("同尺度阈值，直接替换越线判据" if metric == LAD_METRIC else
                               f"{metric} 按 /100 折成 0–1 严重度比（{raw:g}% → {ratio:.4g}）")}

    # ② 不同尺度的国家指标（病叶率、每叶病斑数）：只展示，不换算
    for metric in ADVISORY:
        try:
            ind = thresholds.resolve(country, crop, disease, stage,
                                     allow_bootstrap=False, metric=metric)
        except Exception:      # noqa: BLE001
            ind = None
        if thresholds.is_formal(ind):
            return {**base, "country_rule": 1,
                    "theta_country": float(ind["theta"]),
                    "theta_country_metric": ind["metric"],
                    "theta_rule_ref": ind.get("source_ref"),
                    "theta_rule_version": ind.get("version"),
                    "theta_note": ("该指标与模型内部 0–1 严重度比不同尺度（病叶率/虫量），"
                                   "不做换算：theta 仍用 class_p75，指标单独展示")}
    return base
