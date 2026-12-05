# -*- coding: utf-8 -*-
"""§7 预警决策：把模型概率翻成"什么时候做什么"。

纯函数，不碰数据库、不读模型文件。**单轴口径 v2**（2026-12 修正）：

    p3..p30   = 3/7/14/30 天内至少越线一次的概率（累计量，本模块先做单调化 cummax）
    p30       = 唯一的"未来 30 天越线概率"，页面与风险指数都用它
    p_star    = p30 的别名（保留旧字段名，语义不再漂移）
    risk_index= round(100 · p30)
    level     = severe / high / medium / low（只看 p30 与 ratio）
    cross_day = 首个 p_h ≥ 0.5 的 h；没有则 None（不再默认 14）
    lead_days = cross_day；已经越线（s0 ≥ θ）时置 None——已发生的事不叫提前期
    spray_window = [t0 + lead - 2, t0 + lead + 1]，只在 lead 存在时给

    crossed   = s0 ≥ θ（当前已越线，直接证据，不随模型不确定降级）
    timing    = immediate / window / observe

没有四个概率时返回 error_code=NO_P_STAR，不给等级。drivers 由调用方算好后传入，
本模块只排序取前三。
"""
from __future__ import annotations

from datetime import date, timedelta

AXIS_VERSION = "p30_v2"
LEVELS = ("low", "medium", "high", "severe")
HORIZONS = (3, 7, 14, 30)
LEAD_THRESHOLD = 0.5
# 判级只看 p30 与 ratio（ratio = s0/θ）。旧的三套 p14/p30/p7 阈值已删除。
P30_SEVERE = 0.7
P30_HIGH = 0.5
P30_MEDIUM = 0.3
SEVERE_RATIO = 0.4
MEDIUM_RATIO = 0.25


def downgrade(level: str, steps: int = 1) -> str:
    """等级降级（§14.4 低置信时用），到底为止。"""
    if level not in LEVELS:
        return level
    i = LEVELS.index(level)
    return LEVELS[max(i - steps, 0)]


def monotone(probs: dict) -> dict:
    """累计概率必须随 horizon 单调不减；模型三个头各自输出，直接画会逆序。"""
    out, prev = {}, 0.0
    for h in HORIZONS:
        v = probs.get(f"p{h}")
        v = 0.0 if v is None else float(v)
        prev = max(prev, v)
        out[f"p{h}"] = round(prev, 4)
    return out


def decide(p: dict, s0: float | None, theta: float | None, *,
           today: date | None = None, drivers: list[dict] | None = None,
           uncertain: bool = False) -> dict:
    """单轴决策：p30 定风险，cross_day 定时间，crossed 定"已经发生"。"""
    base = today or date.today()
    top = sorted(drivers or [], key=lambda d: -float(d.get("contribution") or 0))[:3]
    probs = monotone(p or {})
    if all(float((p or {}).get(f"p{h}") or 0.0) == 0.0 for h in HORIZONS) and not any(
            (p or {}).get(f"p{h}") is not None for h in HORIZONS):
        return {
            "axis_version": AXIS_VERSION, "error_code": "NO_P_STAR",
            "risk_index": None, "level": None, "p30": None, "p_star": None,
            "cross_day": None, "p_star_horizon": None, "lead_days": None,
            "spray_window": None, "timing": "observe", "curve": [],
            "drivers": top, "uncertain": bool(uncertain), "crossed": None,
            "axis_basis": {"p30": None, "ratio": None, "cross_day": None},
        }

    p30 = probs["p30"]
    ratio = (float(s0) / float(theta)) if (s0 is not None and theta) else None
    crossed = (ratio >= 1.0) if ratio is not None else None
    cross_day = next((h for h in HORIZONS if probs[f"p{h}"] >= LEAD_THRESHOLD), None)
    index = int(round(100 * p30))

    if p30 >= P30_SEVERE and (ratio or 0.0) >= SEVERE_RATIO:
        level = "severe"
    elif p30 >= P30_HIGH:
        level = "high"
    elif p30 >= P30_MEDIUM and (ratio or 0.0) >= MEDIUM_RATIO:
        level = "medium"
    else:
        level = "low"
    if crossed and level in ("low", "medium"):
        level = "high"

    lead = None if crossed else cross_day
    window = None
    if lead is not None:
        window = [(base + timedelta(days=lead - 2)).isoformat(),
                  (base + timedelta(days=lead + 1)).isoformat()]
    timing = ("immediate" if (crossed or (lead is not None and lead <= 3))
              else ("window" if lead is not None else "observe"))

    # 低置信降级只作用于模型预测；已经越线是直接观测，不降级、不推迟。
    if uncertain and not crossed:
        level = downgrade(level, 1)
        if timing == "immediate":
            timing = "window"

    return {
        "axis_version": AXIS_VERSION,
        "risk_index": index,
        "level": level,
        "p30": round(p30, 4),
        "p_star": round(p30, 4),
        "cross_day": cross_day,
        "p_star_horizon": cross_day,
        "lead_days": lead,
        "spray_window": window,
        "timing": timing,
        "curve": [{"day": h, "prob": probs[f"p{h}"]} for h in HORIZONS],
        "drivers": top,
        "uncertain": bool(uncertain),
        "crossed": crossed,
        "axis_basis": {"p30": round(p30, 4),
                       "ratio": round(ratio, 4) if ratio is not None else None,
                       "cross_day": cross_day},
    }


def is_fallback(result: dict | None) -> bool:
    """预测服务不可用、由 rules.py 兜底时，结果必须带上这个标记。"""
    return bool((result or {}).get("fallback"))


def merge_probabilities(p3: float, p7: float, p14: float, p30: float) -> dict:
    """四概率打包，统一键名，避免各处手写 p3/p7/p14/p30 拼错。"""
    return {"p3": float(p3), "p7": float(p7), "p14": float(p14), "p30": float(p30)}
