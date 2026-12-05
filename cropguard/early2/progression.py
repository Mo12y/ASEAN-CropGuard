# -*- coding: utf-8 -*-
"""13.2 生长推进：s(t+1)=s(t)+r_d·f(t)·s(t)·(1−s(t)/K)，逐日算 f。

f 的定义与离线 scripts/labels/build_constructed_events_v3.py 的 f_series 完全一致：
  ft  = 温度梯形（t_min / t_opt / t_max）
  frh = clip(rh2m / rh_min, 0, 1)
  fwet= 1（不依赖湿润）或 wet_day（依赖湿润）
  frain = clip(rain/10, 0, 1)
  f   = clip((ft+frh+fwet+frain)/4, 0, 1)

online 与 offline 的一致性由 tests 里的一条对拍用例保证（同一天 weather+params 结果相同）。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
LABELS = ROOT / "data_v9" / "labels"

_PARAMS = None
_THETA = None
_LEVELS = None
_S0_VALIDATION = None


def validate() -> dict:
    """读取 active rule_bundle 版本的等级阈值。

    等级分界只从 warning_thresholds 读取，代码中不允许出现字面量比较；
    缺键或非法即抛错，服务启动时调用以便尽早失败。
    """
    global _LEVELS
    if _LEVELS is not None:
        return _LEVELS
    from .schema import connect, init
    init()
    with connect() as c:
        rb = c.execute("SELECT version FROM rule_bundle WHERE status='active' LIMIT 1").fetchone()
        if not rb:
            raise RuntimeError("等级阈值缺失：rule_bundle 没有 active 版本")
        rows = c.execute("SELECT key,value FROM warning_thresholds WHERE version=?",
                         (rb["version"],)).fetchall()
        m = {r["key"]: float(r["value"]) for r in rows}
    for k in ("level_high_ratio", "level_medium_ratio", "env_f_high"):
        if k not in m:
            raise RuntimeError(f"等级阈值缺失：warning_thresholds 无 {k}（版本 {rb['version']}）")
    if m["level_high_ratio"] <= m["level_medium_ratio"]:
        raise RuntimeError("等级阈值非法：level_high_ratio 必须大于 level_medium_ratio")
    _LEVELS = m
    return m


def _load():
    global _PARAMS, _THETA
    if _PARAMS is None:
        _PARAMS = pd.read_csv(LABELS / "disease_params.csv").set_index("class")
        _THETA = pd.read_csv(LABELS / "theta_by_class.csv").set_index("class")
    return _PARAMS, _THETA


def _s0_evidence(class_name: str) -> str:
    """读取严重度头的证据等级；用于诚实标注 θ 的依据，不参与阈值判定。"""
    global _S0_VALIDATION
    if _S0_VALIDATION is None:
        import json
        path = LABELS / "severity_s0_validation.json"
        try:
            _S0_VALIDATION = json.loads(path.read_text(encoding="utf-8")).get("per_class") or {}
        except Exception:  # noqa: BLE001
            _S0_VALIDATION = {}
    return str((_S0_VALIDATION.get(class_name) or {}).get("evidence") or "")


def f_day(row: dict, params: pd.Series, wet: bool) -> float:
    """单日适宜度，定义与离线 f_series 一致。"""
    t = row.get("t2m")
    rh = row.get("rh2m")
    rain = row.get("rain")
    tmin, topt, tmax = float(params["t_min"]), float(params["t_opt"]), float(params["t_max"])
    if t is None or not np.isfinite(t):
        ft = 0.0
    elif t <= tmin or t >= tmax:
        ft = 0.0
    elif t <= topt:
        ft = (t - tmin) / max(topt - tmin, 1e-6)
    else:
        ft = (tmax - t) / max(tmax - topt, 1e-6)
    ft = float(np.clip(ft, 0, 1))
    frh = float(np.clip((rh or 0.0) / max(float(params["rh_min"]), 1e-6), 0, 1))
    fwet = 1.0 if not bool(params["wet_required"]) else (1.0 if wet else 0.0)
    frain = float(np.clip((rain or 0.0) / 10.0, 0, 1))
    return float(np.clip((ft + frh + fwet + frain) / 4.0, 0, 1))


def simulate(s0: float, theta: float, k: float, r_d: float,
             f_list: list[float]) -> dict:
    """逐日推进，返回 s_curve / crossed / day。"""
    s = float(np.clip(s0, 0, 1))
    curve = [round(s, 6)]
    first = None
    for i, fv in enumerate(f_list, 1):
        s = s + r_d * fv * s * (1 - s / max(k, 1e-6))
        s = float(np.clip(s, 0, 1))
        curve.append(round(s, 6))
        if first is None and s >= theta:
            first = i
    return {"s_curve": curve, "crossed": first is not None, "day": first,
            "s_end": round(s, 6)}


# ---------------------------------------------------------------- 两维档位（V4 §3.1）
# 只做"真实值 → 档位"的翻译，不产生新证据：θ 来自 theta_by_class，s0 来自严重度头。
STATE_BAND = ("healthy", "mild", "moderate", "severe", "unknown")
RISK_BAND = ("low", "attention", "high", "unassessable")


def is_healthy_class(class_name: str | None) -> bool:
    """健康类判定：模型类别里以 _healthy 结尾（含 banana_healthy_leaf）。"""
    return bool(class_name) and ("_healthy" in str(class_name))


def state_band(class_name: str | None, s0: float | None, theta: float | None,
               triage: str = "auto", *, reason: str | None = None) -> dict:
    """当前病害状态档（与未来风险无关）。

    判定顺序：reject/无 s0 → 无法判断；健康类 → 健康；r=s0/θ 分三档；无 θ → 无法判断。
    返回 {"band","reason","r"}；reason 只在 band=unknown 时有值。
    """
    if triage == "reject":
        return {"band": "unknown", "reason": reason or "low_confidence", "r": None}
    if s0 is None:
        return {"band": "unknown", "reason": reason or "no_params", "r": None}
    if is_healthy_class(class_name):
        return {"band": "healthy", "reason": None, "r": 0.0}
    try:
        th = float(theta) if theta is not None else None
    except (TypeError, ValueError):
        th = None
    if th is None or th <= 0:
        return {"band": "unknown", "reason": "no_threshold", "r": None}
    r = float(s0) / th
    if r >= 1.0:
        band = "severe"
    elif r >= 0.5:
        band = "moderate"
    else:
        band = "mild"
    return {"band": band, "reason": None, "r": round(r, 4)}


def risk_band(risk: dict | None) -> dict:
    """未来风险档。risk.ok=False → 无法评估；level 映射三档。

    level_basis=state_only 时附加限定语，不把状态外推说成完整未来评估。
    """
    if not risk or not risk.get("ok"):
        return {"band": "unassessable", "level": None,
                "reason": (risk or {}).get("reason") or "weather_unavailable",
                "state_only": False}
    level = risk.get("level")
    band = {"low": "low", "medium": "attention", "high": "high"}.get(level, "unassessable")
    return {"band": band, "level": level, "reason": None,
            "state_only": risk.get("level_basis") == "state_only"}


def confidence_band(triage: str | None) -> str:
    """识别可信度档：auto→high、review→medium、reject→unknown。"""
    return {"auto": "high", "review": "medium"}.get(str(triage or ""), "unknown")


def _status_level(r_state: float | None, lv: dict) -> str:
    if r_state is None:
        return "low"
    if r_state >= lv["level_high_ratio"]:
        return "high"
    if r_state >= lv["level_medium_ratio"]:
        return "medium"
    return "low"


def _combined_level(r_state: float | None, f_mean: float | None, lv: dict) -> str:
    """§3.3.1 决策表：状态轴为主，环境轴只在中间带抬升。"""
    if f_mean is None:
        return _status_level(r_state, lv)
    if r_state is not None and r_state >= lv["level_high_ratio"]:
        return "high"
    if r_state is not None and r_state >= lv["level_medium_ratio"]:
        return "high" if f_mean >= lv["env_f_high"] else "medium"
    return "medium" if f_mean >= lv["env_f_high"] else "low"


def project(class_name: str, s0: float, weather_days: list[dict] | None = None,
            *, triage: str = "auto", weather_reason: str | None = None,
            theta_rule: dict | None = None) -> dict:
    """给定类别与当前 s0，输出等级、依据与趋势。

    §3.3.1 非补偿决策表 + §3.4 weak 封顶。无法评估时 level=None 并给出 reason：
    low_confidence / unknown_class / no_params / weather_unavailable / stale_weather。

    `theta_rule`（W2）：来自 `thresholds.resolve()` 的国家/区域规则时，用它的 θ 替换
    训练分位数，并在结果里改写 theta_basis，使"这次判定依据哪条规则"可追溯；
    不传则完全保持原行为（P75），保证旧测试与历史结论不变。
    """
    lv = validate()
    if triage == "reject":
        return {"ok": False, "reason": "low_confidence", "level": None,
                "note": "置信度不足，暂不评估"}
    if not class_name or class_name == "unknown":
        return {"ok": False, "reason": "unknown_class", "level": None,
                "note": "病种未能判定"}
    params, theta = _load()
    if class_name not in theta.index:
        return {"ok": False, "reason": "unknown_class", "level": None,
                "note": "病种不在可预警类别内"}
    if class_name not in params.index:
        return {"ok": False, "reason": "no_params", "level": None,
                "note": "该病种缺少环境参数"}
    p = params.loc[class_name]
    th = float(theta.loc[class_name, "theta"])
    k = float(theta.loc[class_name, "K"])
    basis = "train_s0_p75"
    if theta_rule and float(theta_rule.get("theta") or 0) > 0:
        th = float(theta_rule["theta"])
        basis = f"{theta_rule.get('scope', 'rule')}:{theta_rule.get('version', '')}"
    r_state = (float(s0) / th) if th > 0 else None

    base = {"class": class_name, "theta": round(th, 4), "K": round(k, 4),
            "r_d": round(float(p["r_d"]), 4),
            "r_state": round(r_state, 4) if r_state is not None else None,
            "evidence": str(p.get("evidence") or ""),
            # θ 来自训练 s0 的 P75 时如实标注；来自国家/区域规则时标规则版本。
            "theta_basis": basis,
            "s0_evidence": _s0_evidence(class_name)}

    # 天气不可用 / 过期 → 只做状态评估（环境轴置空）
    stale = False
    from . import weather_now
    if weather_days:
        stale = weather_now.observed_stale(weather_days)
    if not weather_days or weather_reason or stale:
        reason = weather_reason or ("stale_weather" if stale else "weather_unavailable")
        lvl = _status_level(r_state, lv)
        weak = base["evidence"] == "weak"
        if weak and lvl == "high":
            lvl = "medium"
        return {"ok": True, "level": lvl, "level_basis": "state_only", "reason": reason,
                "f_mean": None, "f_series": [], "r_state": base["r_state"],
                "theta": base["theta"], "K": base["K"], "r_d": base["r_d"],
                "theta_basis": base["theta_basis"], "s0_evidence": base["s0_evidence"],
                "evidence": base["evidence"], "capped": bool(weak and lvl == "medium"),
                "note": ("参数证据较弱，建议人工复核" if weak else ""),
                "s_curve": None, "crossed": None, "day": None, "s_end": None}

    f_list = [f_day(d, p, weather_now.wet_day(d)) for d in weather_days]
    f_mean = float(np.mean(f_list)) if f_list else None
    if f_mean is None:
        return {"ok": False, "reason": "weather_unavailable", "level": None,
                "note": "未来天气序列为空"}
    sim = simulate(float(s0), th, k, float(p["r_d"]), f_list)
    lvl = _combined_level(r_state, f_mean, lv)
    weak = base["evidence"] == "weak"
    if weak and lvl == "high":
        lvl = "medium"
    return {
        "ok": True, "class": class_name, "theta": round(th, 4), "K": round(k, 4),
        "r_d": round(float(p["r_d"]), 4),
        "f_mean": round(f_mean, 4), "f_series": [round(x, 4) for x in f_list],
        **sim,
        "level": lvl, "level_basis": "state+env", "reason": None,
        "r_state": base["r_state"], "evidence": base["evidence"],
        "theta_basis": base["theta_basis"], "s0_evidence": base["s0_evidence"],
        "capped": bool(weak), "note": ("参数证据较弱，建议人工复核" if weak else ""),
    }
