# -*- coding: utf-8 -*-
"""单图当前风险：识别类别 + 分诊 + 置信度 + 知识库危害 → 诊断预警等级。

原则少而可解释：
  reject                   → 不发布，只记录拒识原因
  review                   → 待确认（watch），不直接对外
  auto + 高危害 + 高置信度 → warning/urgent
  auto + 中危害            → watch
  低危害/健康              → info 或不预警
知识库 partial 类别只进入 watch，不直接发布 warning。
"""
from __future__ import annotations

from . import kb

HAZARD_ZH = {"high": "高", "medium": "中", "low": "低", "none": "无", "unknown": "未分级"}


def describe() -> dict:
    """模型页展示用的真实规则（与 evaluate 一一对应，不是示意公式）。"""
    return {
        "policy_version": "diag-policy-v2",
        "inputs": ["危害等级 hazard", "校准置信度 confidence", "分诊 triage", "知识库完整性 partial"],
        "rules": [
            {"when": "triage=reject", "level": None, "publish": False,
             "note": "不发布，只记录拒识原因"},
            {"when": "triage=review", "level": "watch", "publish": False,
             "note": "待人工确认；不进入 Warning 队列"},
            {"when": "hazard=high 且 confidence≥0.85 且 triage=auto",
             "level": "warning（confidence≥0.97 且证据等级 A/B 时 urgent）",
             "publish": True, "note": "正式预警"},
            {"when": "hazard=medium 或 危害未分级(partial)", "level": "watch",
             "publish": False, "note": "观察，不发布"},
            {"when": "hazard=low", "level": "info", "publish": False,
             "note": "提示，不发布"},
            {"when": "healthy 或 hazard=none", "level": None, "publish": False,
             "note": "健康/无危害"},
        ],
        "level_thresholds": {"urgent": 0.78, "warning": 0.50, "watch": 0.30},
        "note": "实际实现是分支规则，不是相乘公式；不做跨模型置信度比较。",
        "trend": {
            "level": "urgent≥max(0.75, threshold+0.20)；warning≥max(0.55, threshold)；"
                     "watch≥0.35；否则 info",
            "source": "field_trend.forecast_field",
        },
    }


def evaluate(crop: str, label: str, conf: float, triage: str) -> dict:
    entry = kb.get(crop, label)
    hazard = entry.get("hazard", "unknown")
    partial = bool(entry.get("partial"))
    loss = (entry.get("impact") or {}).get("loss_range")
    actions = entry.get("actions") or ["田间核查病斑与扩展范围"]
    base = {
        "crop": crop, "disease": label,
        "disease_zh": entry.get("disease_zh") or label,
        "hazard": hazard, "hazard_zh": HAZARD_ZH.get(hazard, hazard),
        "hazard_partial": partial, "confidence": round(float(conf), 4),
        "triage": triage, "kb_curated": bool(entry.get("curated")),
        "impact": {"loss_range": loss,
                   "qualitative": (entry.get("impact") or {}).get("qualitative")},
        "actions": actions,
        "evidence_level": entry.get("evidence_level", "C"),
    }
    if label == "healthy":
        return {**base, "publish": False, "level": None, "decision": "no_warning",
                "why": "识别为健康", "reason": "健康类别不生成当前风险预警"}
    if triage == "reject":
        return {**base, "publish": False, "level": None, "decision": "rejected",
                "why": "拒识", "reason": "图像质量或作物不符，已记录但不参与预警"}
    if triage == "review":
        return {**base, "publish": False, "level": "watch", "decision": "watch",
                "why": "待人工确认", "reason": "置信度未达自动阈值，先列为待确认"}
    if hazard in ("high", "medium") and partial:
        return {**base, "publish": False, "level": "watch", "decision": "watch",
                "why": "危害未分级", "reason": "该类缺少本地危害分级，先列为待确认"}
    if hazard == "high" and conf >= 0.85:
        urgent = conf >= 0.97 and entry.get("evidence_level") in ("A", "B")
        return {**base, "publish": True, "level": "urgent" if urgent else "warning",
                "decision": "warning", "why": "高危害 + 高置信度",
                "reason": f"自动分诊且置信度 {conf:.2f}；危害高，建议现场核查"}
    if hazard == "medium":
        return {**base, "publish": False, "level": "watch", "decision": "watch",
                "why": "中危害", "reason": "自动分诊但危害中等，列为观察"}
    if hazard == "low":
        return {**base, "publish": False, "level": "info", "decision": "info",
                "why": "低危害", "reason": "低危害类别，不发布预警"}
    if hazard == "none":
        return {**base, "publish": False, "level": None, "decision": "no_warning",
                "why": "无危害", "reason": "无病害类别，不生成预警"}
    return {**base, "publish": False, "level": "watch", "decision": "watch",
            "why": "危害未分级", "reason": "缺少危害分级，先列为待确认"}
