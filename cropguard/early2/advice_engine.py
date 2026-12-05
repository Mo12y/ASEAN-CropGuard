# -*- coding: utf-8 -*-
"""建议引擎：让"什么时候做什么"由预测驱动，而不是按等级查表。

    recommend(pred, ctx) -> [{"action", "timing", "timing_zh", "trigger", "why", "source"}]

判据（§6 单轴）：
- timing 由 forecast_warning.decide 给出（p_star 与 lead 推出来的），本模块不再自算第二套；
  只有旧调用方没传 timing 时才按 p_star 兼容重算。
- action 由（timing 档 × 病种）从知识库取：优先 disease_advice，其次 rules.advice_for，
  最后用病种参数表兜底并标注来源。
- trigger 只写 p_star / ratio / 预警提前期 / 窗口，不暴露 p14、p7、incubation 调试串。
- 不生成药剂剂量，不写免责话术。
"""
from __future__ import annotations

from . import playbook, rules

LEVEL_OF_TIMING = {"immediate": "high", "window": "medium", "observe": "low"}
TIMING_ZH = {"immediate": "立即", "window": "窗口内", "observe": "观察"}


def _f(v, default=None):
    try:
        x = float(v)
        return x if x == x else default
    except (TypeError, ValueError):
        return default


def timing_of(pred: dict) -> tuple[str, dict]:
    """三档判定；已带 timing 就沿用（单轴），否则按 p_star 兼容重算。"""
    lead = _f(pred.get("lead_days"))
    p_star = _f(pred.get("p_star"))
    ratio = _f(pred.get("ratio"))
    basis = {"p_star": p_star, "lead": lead, "ratio": ratio,
             "timing": pred.get("timing")}
    fixed = pred.get("timing")
    if fixed in TIMING_ZH:
        return fixed, basis
    if p_star is None:
        return "observe", basis
    if p_star >= 0.6 or (lead is not None and lead <= 3 and p_star >= 0.4):
        return "immediate", basis
    if p_star >= 0.3 or (lead is not None and lead <= 14 and p_star >= 0.2):
        return "window", basis
    return "observe", basis


def _trigger(basis: dict, timing: str, window: list | None) -> str:
    parts = []
    if basis.get("p_star") is not None:
        parts.append(f"p_star={basis['p_star']:.2f}")
    if basis.get("ratio") is not None:
        parts.append(f"ratio={basis['ratio']:.2f}")
    if basis.get("lead") is not None:
        parts.append(f"预警提前期 {basis['lead']:.0f} 天")
    if window and len(window) == 2:
        parts.append(f"窗口 {window[0]} ~ {window[1]}")
    return "，".join(parts) if parts else f"timing={timing}"


def _why(timing: str, basis: dict, window: list | None, uncertain: bool) -> str:
    """给用户看的依据：只写人话概率/提前期/窗口，不写 p_star=/ratio= 调试串。"""
    head = {"immediate": "判定线在 3 天内达到，预警提前量不足一个潜育期",
            "window": "判定线将在提前期内达到，按窗口处置",
            "observe": "30 天内未达判定线，按复查间隔观察"}[timing]
    bits = []
    if basis.get("p_star") is not None:
        bits.append(f"越线概率 {basis['p_star'] * 100:.0f}%")
    if basis.get("lead") is not None:
        bits.append(f"预警提前期 {basis['lead']:.0f} 天")
    if window and len(window) == 2:
        bits.append(f"窗口 {window[0]} 至 {window[1]}")
    tail = ("（" + "，".join(bits) + "）") if bits else ""
    if uncertain:
        tail += "；该结果标记为不确定，建议补充复查"
    return head + tail


def _actions(disease: str, crop: str, timing: str, params: dict | None) -> tuple[list[str], str]:
    level = LEVEL_OF_TIMING[timing]
    acts = playbook._advice(crop, disease, level)
    if acts:
        return acts, "kb_entry:disease_advice"
    acts = [x for x in playbook._split(rules.advice_for(crop or "", disease, level)) if x]
    if acts:
        return acts, "rules:advice_for"
    if params and params.get("source"):
        return ([f"按 {disease} 的防治要点执行：{params['source']}"],
                "disease_params:fallback")
    return ([], "none")


def recommend(pred: dict, ctx: dict | None = None) -> list[dict]:
    """pred: p_star/p_star_horizon/timing/spray_window；ctx: disease/crop/theta/s0/stage。"""
    ctx = ctx or {}
    disease = str(ctx.get("disease") or "")
    crop = str(ctx.get("crop") or "")
    params = playbook.params_of(disease) if disease else None
    timing, basis = timing_of(pred)
    uncertain = bool(pred.get("uncertain"))
    window = pred.get("spray_window")
    trigger = _trigger(basis, timing, window)
    why = _why(timing, basis, window, uncertain)
    acts, source = _actions(disease, crop, timing, params)
    if not acts:
        acts, source = ["补齐近期清晰照片与拍摄地点，数据补齐后重新评估"], "none:data_gap"
    # 建议来源分档：specific=知识库/规则表/病种参数；generic=默认句；data_gap=数据缺口
    tier = {"kb_entry:disease_advice": "specific", "rules:advice_for": "generic",
            "disease_params:fallback": "specific", "none:data_gap": "data_gap"}.get(
                source, "specific")
    return [{
        "action": a,
        "timing": timing,
        "timing_zh": TIMING_ZH[timing],
        "trigger": trigger,
        "why": why,
        "source": source,
        "advice_source": tier,
    } for a in acts[:4]]
