# -*- coding: utf-8 -*-
"""T2 页面唯一数据源 warning_view（v2：一句结论 + 三张图 + 三桶动作）。

契约（2026-12 修正，替代 §5 六态）：
- 只读 case 表；不复制识别逻辑，不读模型；
- 五态：rejected / healthy / crossed / forecast / insufficient，页面只认 state；
- 量纲统一：p30 = 未来 30 天越线概率（累计、已单调化），cross_day = 首个 p_h≥0.5 的 h；
  已越线（crossed）只看当前严重度与未来 7 天走势，不再给"提前期/窗口"；
- 阈值必须可见：fact.threshold 给 s0 / θ / 比值，用户要能看到"离判定线多远"；
- 动作分三桶：control（现在处理）/ care（养护）/ watch（观察与复查）；
- headline 由服务端生成，前端不拼句子。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from . import cases, forecast_warning, playbook, rules, schema  # noqa: F401  schema 供旧调用兼容
from .. import kb
from ..config import REGIONS

CONTRACT = "warning_v2"
STATE_ZH = {"rejected": "识别未通过", "healthy": "健康", "crossed": "当前已越线",
            "forecast": "未来预测", "insufficient": "数据不足"}
MODE_OF = {"rejected": "rejected", "healthy": "healthy", "crossed": "management",
           "forecast": "prevention", "insufficient": "insufficient"}
LEVEL_ZH = {"severe": "高风险", "high": "较高风险", "medium": "中等风险",
            "low": "低风险", None: "未分级"}
BAND_ZH = {"mild": "轻度", "moderate": "中度", "severe": "重度",
           "crossed": "已越线", "healthy": "健康", "unknown": "无法判断"}
HORIZONS = (3, 7, 14, 30)
HEALTHY_SUFFIXES = ("_healthy", "_healthy_leaf", "_healthy_fruit")
REASON_ZH = {
    "NO_GEO": "没有地点，无法按当地气候预测",
    "NO_WEATHER": "气象取不到，暂不能预测",
    "NO_S0": "这张图算不出严重度",
    "NO_THETA": "该病还没有判定线",
    "NO_MODEL": "该病没有可用预测模型",
    "NO_P_STAR": "模型没有给出概率",
    "BAD_IMAGE": "图片无法解码或太小",
    "REJECT": "识别未通过",
    "LEGACY": "旧数据，未走新链路",
}


class WarningNotFound(LookupError):
    pass


def is_healthy_disease(disease: str | None) -> bool:
    """健康类：rice_healthy / banana_healthy_leaf / banana_healthy_fruit / durian_healthy。"""
    d = str(disease or "")
    return d.endswith(HEALTHY_SUFFIXES) or d == "healthy"


def band_of(s0, theta) -> str:
    if s0 is None or not theta:
        return "unknown"
    r = float(s0) / float(theta)
    if r >= 1.0:
        return "crossed"
    if r >= 0.8:
        return "severe"
    if r >= 0.5:
        return "moderate"
    return "mild"


def state_of(row: dict) -> str:
    """五态，必须按这个顺序：健康 → 拒识 → 数据不足(s0/θ/p30) → 已越线 → 未来预测。

    健康优先于拒识：健康叶即使只到 review，也不能说"识别未通过"（G15）。
    """
    if is_healthy_disease(row.get("disease")) or row.get("crop") == "healthy":
        return "healthy"
    if str(row.get("error_code") or "") == "REJECT":
        return "rejected"
    if row.get("s0") is None:
        return "insufficient"
    if _num(row.get("p30")) is None and _num(row.get("p_star")) is None:
        return "insufficient"
    # θ 缺失只影响"是否已越线/离判定线多远"，不能反过来否定模型已经给出的 p30：
    # 没有判定线时仍然可以给"未来 30 天越线概率"，只是不能判 crossed/band。
    theta = _num(row.get("theta_decision"))
    if theta is None:
        theta = _num(row.get("theta_class_p75"))
    if theta is not None and float(row["s0"]) >= float(theta):
        return "crossed"
    return "forecast"


def reason_of(row: dict, state: str) -> str | None:
    """没有预测时的原因码（insufficient 必须有；forecast/crossed/healthy 为 None）。"""
    if state == "healthy":
        return None
    if state in ("forecast", "crossed"):
        # 已经给出预测就不该再挂"没有预测"的原因码；θ 缺失只在 fact.threshold 里体现
        return None
    err = str(row.get("error_code") or "").upper()
    if err in REASON_ZH:
        return err
    if state == "rejected":
        return "REJECT"
    if row.get("s0") is None:
        return "NO_S0"
    theta = _num(row.get("theta_decision"))
    if theta is None and _num(row.get("theta_class_p75")) is None:
        return "NO_THETA"
    if _num(row.get("p30")) is None and _num(row.get("p_star")) is None:
        if all(row.get(f"p{h}") is None for h in HORIZONS):
            return "LEGACY"
        return "NO_P_STAR"
    return None


def evidence_of(row: dict, state: str, cross_day: int | None) -> str | None:
    """证据强度：机理推演 → mechanistic；3/7 天越线的学习预测 → weak；其余 → strong。"""
    if state not in ("forecast", "crossed"):
        return None
    if row.get("path") == "mechanistic_cold":
        return "mechanistic"
    if state == "crossed":
        return "strong"
    if cross_day in (3, 7):
        return "weak"
    return "strong"


def _num(v):
    try:
        n = float(v)
        return n if n == n else None
    except (TypeError, ValueError):
        return None


def _d_s0(v):
    """显示用严重度：先对齐 fact.severity_now（3 位）再格式化，避免同屏 0.56/0.57。"""
    return None if v is None else round(float(v), 3)


def _d_theta(v):
    """显示用判定线：先对齐 fact.threshold.theta（4 位）再格式化。"""
    return None if v is None else round(float(v), 4)


def _disease_zh(crop: str, disease: str) -> str:
    d = disease or ""
    cands = [d]
    for pre in (f"{crop}_", "rice_", "durian_", "coffee_", "banana_"):
        if pre and d.startswith(pre) and d[len(pre):] not in cands:
            cands.append(d[len(pre):])
    for key in cands:
        try:
            from ..taxonomy import label_zh
            zh = label_zh(crop or "", key)
        except Exception:      # noqa: BLE001
            zh = None
        if zh and zh != key:
            return zh
        e = kb.get(crop or "", key) or {}
        if e.get("disease_zh") and e["disease_zh"] != key:
            return e["disease_zh"]
    return d.replace("_", " ") if d else "未确认病害"


def _probs(row: dict) -> dict:
    return forecast_warning.monotone({f"p{h}": row.get(f"p{h}") for h in HORIZONS})


def _cross_day(probs: dict) -> int | None:
    return next((h for h in HORIZONS if probs[f"p{h}"] >= 0.5), None)


def _date_plus(t0: str, days: int) -> str | None:
    try:
        return (date.fromisoformat(t0) + timedelta(days=int(days))).isoformat()
    except (TypeError, ValueError):
        return None


def _levels(state: str, row: dict, p30: float | None, crossed: bool) -> str | None:
    if state in ("rejected", "healthy"):
        return None
    lv = row.get("level")
    if lv in LEVEL_ZH:
        return lv
    if p30 is None:
        return None
    if p30 >= 0.7:
        return "severe"
    if p30 >= 0.5:
        return "high"
    if p30 >= 0.3:
        return "medium"
    return "low"


def _headline(state: str, row: dict, *, p30: float | None, cross_day: int | None,
              level: str | None, crossed: bool,
              reason: str | None = None) -> tuple[str, str]:
    pct = None if p30 is None else int(round(float(p30) * 100))
    theta = _num(row.get("theta_decision"))
    s0 = _num(row.get("s0"))
    if state == "rejected":
        return ("识别未通过，请重拍清晰照片", "")
    if state == "healthy":
        return ("未检出目标病害，保持观察", "按常规巡查，出现新病斑时复拍")
    if state == "insufficient":
        return ("暂不能给出未来判断", "")
    if state == "crossed":
        # 与指标条同口径：先按落库精度取整再显示，避免同一屏出现 0.51 / 0.52
        s_disp = _d_s0(s0)
        t_disp = _d_theta(theta)
        ratio_txt = (f"（严重度 {s_disp:.2f} / 判定线 {t_disp:.2f}）"
                     if (s_disp is not None and t_disp) else "")
        head = f"当前已越过判定线{ratio_txt}，需要立即处理"
        sev = _severity(row)
        sub = ("未来 30 天仍将维持高位，处理后 3 天复查" if sev and sev.get("end", 0) >= (theta or 1)
               else "已越过判定线，处理后 3 天复查并复拍")
        return head, sub
    # forecast
    if cross_day is not None:
        head = (f"30 天内可能越线（越线概率 {pct}%）" if cross_day >= 30
                else f"未来 {cross_day} 天可能越线（30 天内越线概率 {pct}%）")
        if cross_day >= 30:
            # 30 天只是"15–30 天之间"，给具体日期是假精确
            sub = "预计在第 15–30 天之间越过判定线，建议提前一次预防"
            if level in ("high", "severe"):
                sub = "预计在第 15–30 天之间越过判定线，建议 3 天内完成第一次预防"
            return head, sub
        when = _date_plus(str(row.get("t0") or ""), cross_day) or ""
        sub = f"预计 {when} 前后越过判定线，建议提前一次预防"
        if level in ("high", "severe"):
            sub = f"预计 {when} 前后越过判定线，建议 3 天内完成第一次预防"
        return head, sub
    if level in ("high", "severe"):
        return (f"未来 30 天越线风险高（{pct}%），但预计不会在 30 天内越线",
                "风险主要来自气象条件，按 7 天间隔复查")
    if level == "medium":
        return (f"未来 30 天越线风险中等（{pct}%），先做预防",
                "未来 7 天是关键窗口，注意通风降湿")
    return (f"未来 30 天越线风险较低（{pct}%），按常规管理", "按常规管理，7 天后复查一次")


def _location_default(row: dict) -> bool:
    """这次是不是用了"默认河内"：只认 app.py 写进 features_json 的显式标记。"""
    raw = row.get("features_json")
    if not raw:
        return False
    try:
        d = json.loads(raw)
    except (TypeError, ValueError):
        return False
    return bool(d.get("_location_default"))


def _stage_basis(row: dict) -> str | None:
    """物候依据（app.py 写进 features_json），答"为什么是 off_season"时用。"""
    raw = row.get("features_json")
    if not raw:
        return None
    try:
        return json.loads(raw).get("_stage_basis")
    except (TypeError, ValueError):
        return None


def _climate(row: dict) -> dict:
    """本次 17–30 天用的是哪个站点的气候态（app.py 写进 features_json）。"""
    raw = row.get("features_json")
    if not raw:
        return {}
    try:
        d = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return {"weather_basis": d.get("_weather_basis"),
            "climate": d.get("_climate_site") or {}}


def _severity(row: dict) -> dict | None:
    """严重度 30 天趋势：机理推演路径，不是发生概率。"""
    raw = row.get("severity_json")
    if not raw:
        return None
    try:
        d = json.loads(raw)
    except (TypeError, ValueError):
        return None
    curve = d.get("s_curve") or []
    if len(curve) < 2:
        return None
    try:
        pts = [round(float(v), 4) for v in curve]
    except (TypeError, ValueError):
        return None
    theta = d.get("theta")
    if theta is None:
        theta = row.get("theta_decision")
    cross_day = d.get("day")
    return {
        "points": pts,
        "current": pts[0],
        "end": pts[-1],
        "peak": max(pts),
        "threshold": (None if theta is None else round(float(theta), 4)),
        "crossed": bool(d.get("crossed")),
        "cross_day": (None if cross_day is None else int(cross_day)),
        "start": str(d.get("projection_start") or row.get("t0") or "")[:10],
        "unit": "severity_0_1",
        "note": "不干预情景下的机理推演，不是发生概率",
    }


def _cycle(row: dict, cross_day: int | None, crossed: bool) -> dict:
    """发病周期条：潜育期（防治关键）→ 显症扩散期，标今天与预计越线日。

    已越线（crossed）说明病斑已经出现、已过潜育期，不能再把"今天"画在潜育期第 0 天；
    这时只画"显症—扩散期（当前）"，并在说明里保留潜育期参数作为背景。
    """
    p = playbook.params_of(row.get("disease")) or {}
    inc = p.get("incubation_days")
    stages = []
    if crossed:
        note = f"已显症，处于扩散期（潜育期约 {inc} 天）" if inc else "已显症，处于扩散期"
        stages.append({"key": "spread", "label": "显症—扩散期（当前）",
                       "start_day": 0, "end_day": 30, "note": note})
    elif inc:
        stages.append({"key": "latent", "label": "潜育期", "start_day": 0, "end_day": int(inc),
                       "note": f"已侵染未显症，约 {inc} 天"})
        stages.append({"key": "spread", "label": "显症—扩散期", "start_day": int(inc),
                       "end_day": 30, "note": "出现病斑后扩散"})
    else:
        stages.append({"key": "unknown", "label": "发病周期", "start_day": 0, "end_day": 30,
                       "note": ""})
    markers = [{"day": 0, "label": "今天"}]
    if crossed:
        markers.append({"day": 0, "label": "已显症并越线"})
    elif cross_day:
        markers.append({"day": int(cross_day), "label": "预计越线"})
    return {
        "incubation_days": inc,
        "stages": stages,
        "markers": markers,
        "horizon": 30,
        "note": "",
        # 原始来源（多为英文文献名）只放 JSON 追溯，不上屏：§3.1-10 不许出现英文病名
        "param_source": (p.get("source") if inc else None),
    }


def _review(row: dict, cross_day: int | None, crossed: bool) -> tuple[str | None, int]:
    t0 = str(row.get("t0") or "")[:10]
    if crossed:
        return (_date_plus(t0, 3), 3) if t0 else (None, 3)
    if cross_day:
        return _date_plus(t0, max(1, int(cross_day) - 1)), max(1, int(cross_day) - 1)
    end = row.get("spray_window_end")
    if end:
        try:
            return (date.fromisoformat(str(end)[:10]) + timedelta(days=3)).isoformat(), 3
        except ValueError:
            pass
    return (_date_plus(t0, 7), 7) if t0 else (None, 7)


def _buckets(row: dict, state: str, *, level: str | None, theta: float | None,
             crossed: bool, cross_day: int | None, t0: str, rev: str | None,
             s0: float | None = None) -> dict:
    """三桶动作：处理 / 养护 / 观察。文本复用 playbook 的确定性条目。"""
    disease = row.get("disease") or ""
    crop = row.get("crop") or ""
    if state == "rejected":
        return {"control": [_act("重新拍摄清晰照片", "", "现在", "now")],
                "care": [], "watch": [_act("重拍后重新识别", "", "重拍后", "later")]}
    if state == "healthy":
        return {"control": [],
                "care": [_act("保持常规水肥与通风", "", "持续", "ongoing")],
                "watch": [_act("7 天后巡查新病斑", "", "7 天内", "d7")]}
    if state == "insufficient":
        return {"control": [_act("重新拍摄清晰照片", "", "现在", "now")],
                "care": [],
                "watch": [_act("补拍后重新识别", "", "补拍后", "later")]}
    sev = _severity(row) or {}
    risk = {"level": level, "s0": _num(row.get("s0")), "theta": theta,
            "crossed": crossed, "day": (None if crossed else cross_day),
            "projection_start": t0, "s_curve": sev.get("points"),
            "risk_prob": _num(row.get("p30")) or _num(row.get("p_star")),
            "risk_band_model": level}
    record = {"disease_class": disease, "crop": crop,
              "review_due": rev, "review_days": None, "state_band": band_of(
                  row.get("s0"), theta)}
    pb = playbook.build(record, risk)
    when_key = "now" if (crossed or level in ("high", "severe")) else "d3"
    when = "今天" if when_key == "now" else "3 天内"
    control = [_act(t, "", when, when_key) for t in (pb.get("control") or [])][:4]
    if not control and not crossed:
        # playbook 没有该病种条目时，用规则建议兜底，绝不返回空 control
        level_key = "high" if level in ("high", "severe") else (level or "low")
        tip = rules.advice_for(crop, disease, level_key)
        if tip:
            control = [_act("按防治建议处理", tip, when, when_key)]
    care = [_act(t, "", "持续", "ongoing") for t in (pb.get("care") or [])][:4]
    watch = []
    for t in (pb.get("watch") or [])[:3]:
        watch.append(_act(t, "", "按复查日", "review"))
    if not crossed and level == "low":
        control = [_act("暂不需施药", "", "现在", "now")]
    if not care:
        care = [_act("保持田间通风与合理水肥", "", "持续", "ongoing")]
    return {"control": control, "care": care, "watch": watch}


def _act(title: str, detail: str, when: str, when_key: str) -> dict:
    return {"title": str(title)[:60], "detail": str(detail)[:120],
            "when": when, "when_key": when_key}


def build(case_id: str) -> dict:
    row = cases.get(case_id)
    if not row:
        raise WarningNotFound("case 不存在")
    state = state_of(row)
    probs = _probs(row)
    p30 = _num(row.get("p30"))
    if p30 is None:
        p30 = _num(row.get("p_star"))
    if p30 is None and state == "forecast":
        p30 = probs["p30"]
    if p30 is not None:
        # 累计口径：p30 不得小于 p14（库里历史行可能存的是未单调化的原值）
        p30 = max(float(p30), float(probs["p30"]))
    if state == "rejected":
        p30 = None                # 拒识不把候选类的预测概率当结论
    if state == "healthy":
        p30 = None                # 健康叶不谈"越线概率"（契约：healthy ⇒ p30 is None）
    cross_day = _cross_day(probs) if state == "forecast" else None
    theta = _num(row.get("theta_decision")) or _num(row.get("theta_class_p75"))
    s0 = _num(row.get("s0"))
    crossed = state == "crossed"
    level = _levels(state, row, p30, crossed)
    if crossed:
        level = "severe"          # 已越线就是当前高风险，不再沿用"未来等级"
    if state in ("rejected", "healthy"):
        level = None
    disease_zh = _disease_zh(row.get("crop") or "", row.get("disease") or "")
    if str(row.get("error_code") or "") == "LOW_CONF":
        disease_zh = f"{disease_zh}（待确认）"
    if state == "rejected":
        # 拒识就只说"未确认病害"，不列候选类（列出候选等于把猜测当事实）
        disease_zh = "未确认病害"
    reason = reason_of(row, state)
    site = REGIONS.get(row.get("site_key") or "") or {}
    loc = site.get("name") or (f"{row['lat']:.3f},{row['lon']:.3f}"
                               if row.get("lat") is not None else "")
    location_default = _location_default(row)
    if location_default:
        loc = "河内"
    t0 = str(row.get("t0") or "")[:10] or date.today().isoformat()
    head, sub = _headline(state, row, p30=p30, cross_day=cross_day,
                          level=level, crossed=crossed, reason=reason)
    rev, rev_days = _review(row, cross_day, crossed)
    if state in ("rejected", "insufficient"):
        # 拒识/数据不足没有可执行的复查：前者要重拍，后者要补信息。
        rev, rev_days = None, None
    win = ([row.get("spray_window_start"), row.get("spray_window_end")]
           if row.get("spray_window_start") and row.get("spray_window_end") else None)
    if crossed or state in ("rejected", "healthy", "insufficient"):
        win = None
    ratio_pct = (int(round(float(s0) / float(theta) * 100))
                 if (s0 is not None and theta) else None)
    band = band_of(s0, theta)
    if state == "rejected":
        # 病种没认准，就不展示"轻度/重度"和阈值——那是把候选类当事实
        band, s0, theta, ratio_pct = "unknown", None, None, None
    elif state == "healthy":
        # 健康叶不能同时挂"重度"和"当前严重度/判定线"：这不是风险结论，是识别结论。
        band, s0, theta, ratio_pct = "healthy", None, None, None
    kb_entry = kb.get(row.get("crop") or "", row.get("disease") or "") or {}
    n_kb = len(kb_entry.get("actions") or [])
    clim = _climate(row)
    actions = _buckets(row, state, level=level, theta=theta, crossed=crossed,
                       cross_day=cross_day, t0=t0, rev=rev, s0=s0)
    sev = _severity(row) if state in ("forecast", "crossed") else None
    # §3 口径：model_basis 只能是 learned / mechanistic；中文展示走 basis_label。
    # 只有真跑了预测（forecast/crossed）才挂"依据"，数据不足不许挂"气候特征模型"。
    _path = row.get("path")
    model_basis = ("mechanistic" if _path == "mechanistic_cold" else
                   "learned" if _path == "learned_warm" else None)
    note_src = {"mechanistic": "机理推演（冷启动）", "learned": "气候特征模型"}.get(model_basis)
    if state not in ("forecast", "crossed"):
        model_basis, note_src = None, None
    # 只有真跑预测的 forecast/crossed 才谈"用了气象"；健康/拒识/数据不足都不该挂气象依据。
    weather_used = (state in ("forecast", "crossed")
                    and row.get("path") in ("learned_warm", "mechanistic_cold"))
    weather_ev = "已取未来 30 天气象"
    if weather_used:
        c = clim.get("climate") or {}
        if c.get("site") and c.get("basis") == "climatology":
            km = c.get("km")
            same = c.get("same_country")
            guard = c.get("guard")
            if not km:
                weather_ev = f"已取未来 30 天气象；17–30 天用 {c['site']} 气候态（同站点）"
            elif same is True:
                weather_ev = (f"已取未来 30 天气象；17–30 天用 {c['site']} 气候态"
                              f"（同国最近站点，距 {float(km):.0f} km）")
            elif guard == "same_country_too_far":
                weather_ev = (f"已取未来 30 天气象；17–30 天用 {c['site']} 气候态"
                              f"（同国站点过远，改用最近站点，距 {float(km):.0f} km）")
            elif same is False:
                weather_ev = (f"已取未来 30 天气象；17–30 天用 {c['site']} 气候态"
                              f"（本国无站点，最近站点距 {float(km):.0f} km）")
            else:
                weather_ev = (f"已取未来 30 天气象；17–30 天用 {c['site']} 气候态"
                              f"（距 {float(km):.0f} km）")
    p14 = _num(row.get("p14"))
    cross_date = _date_plus(t0, cross_day) if cross_day else None
    cross_window = None
    if cross_day == 30 and (p14 is None or p14 < 0.5):
        # 30 天只是"第 15–30 天之间可能越线"，给具体日期是假精确
        cross_date, cross_window = None, "第 15–30 天"
    consistency, add_sub = None, ""
    if state == "forecast" and p30 is not None and theta:
        end = (sev or {}).get("end")
        if float(p30) >= 0.5 and end is not None and float(end) < float(theta):
            consistency = "prob_vs_mechanistic"
            add_sub = ("概率模型判为可能越线，机理推演第 30 天仍低于判定线；"
                       "以概率为准，按预防处理。")
        elif float(p30) < 0.5 and sev and sev.get("cross_day"):
            consistency = "mechanistic_earlier"
            add_sub = ("机理推演显示可能更早越线，但概率模型未达 50%；"
                       "以概率为准，提前观察。")
    # 解释性补充不再上屏：同一屏只留结论、三个数字和三张图。
    return {
        "case_id": case_id,
        "contract": CONTRACT,
        "stage": row.get("state"),
        "state": state,
        "state_zh": STATE_ZH.get(state, ""),
        "mode": MODE_OF.get(state, "insufficient"),
        "fact": {
            "disease": row.get("disease"), "disease_zh": disease_zh,
            "crop": row.get("crop"), "band": band, "band_zh": BAND_ZH.get(band, "无法判断"),
            "already_crossed": crossed,
            "severity_now": (None if s0 is None else round(s0, 3)),
            "threshold": (None if theta is None else {
                "theta": round(theta, 4),
                "s0": (None if s0 is None else round(s0, 4)),
                "ratio_pct": ratio_pct,
                "source": ("国家级阈值" if row.get("theta_applied")
                           else "病种分位阈值（技术默认）"),
                # §5.1：θ 来源要能追溯（规则 / v10 病参表），不只给一句人话
                "source_key": ("threshold_rule" if (row.get("theta_rule_ref")
                                                    or row.get("theta_applied"))
                               else "disease_params_v2"),
                "rule_id": row.get("theta_rule_ref"),
                "formal": bool(row.get("theta_rule_ref") or row.get("theta_applied")),
            }),
            "location_label": loc, "location_default": location_default,
            "observed_at": t0,
        },
        "warning": {
            "headline": head, "subline": sub,
            "reason": reason,
            "reason_zh": REASON_ZH.get(str(reason or ""), None),
            "evidence_level": evidence_of(row, state, cross_day),
            # 已越线就不再说"未来 30 天越线概率"：同一张卡不能既"已越线"又给未来概率
            "p30": (None if (p30 is None or crossed) else round(float(p30), 4)),
            "p30_pct": (None if (p30 is None or crossed) else int(round(float(p30) * 100))),
            "cross_day": cross_day,
            "cross_date": cross_date,
            "cross_window": cross_window,
            "consistency": consistency,
            "lead_days": (row.get("lead_days")
                          if state == "forecast" and not crossed else None),
            "window": win,
            "level": level, "level_zh": LEVEL_ZH.get(level, "未分级"),
            "uncertain": bool(row.get("uncertain")),
            "model_basis": model_basis,
            "basis_label": note_src,
            "mechanistic": row.get("path") == "mechanistic_cold",
            "review_date": rev, "review_days": rev_days,
        },
        "charts": {
            # 越线概率图只在"还没越线、且模型给了概率"时有意义；
            # 已越线/拒识/数据不足时不给，避免同屏出现"已越线 + 30 天越线概率"
            "risk": ({
                "points": [{"day": h, "date": _date_plus(t0, h), "p": probs[f"p{h}"],
                            "pct": int(round(probs[f"p{h}"] * 100))} for h in HORIZONS],
                "p30": (None if p30 is None else round(float(p30), 4)),
                "cross_day": cross_day, "line": 0.5,
                "note": "累计概率，只增不减；30 天是唯一结论数字（50% 为行动线）",
            } if state == "forecast" else None),
            "severity": sev,
            "cycle": (None if state in ("rejected", "healthy")
                      else _cycle(row, cross_day, crossed)),
            "sources": [
                {"key": "image", "label": "图像识别", "status": "used",
                 "evidence": (f"{disease_zh}，当前严重度 {_d_s0(s0):.2f}/判定线 {_d_theta(theta):.2f}"
                              if (s0 is not None and theta) else disease_zh)},
                {"key": "weather", "label": "气象窗口",
                 "status": ("used" if weather_used else
                            "unused" if state in ("rejected", "healthy") else "unavailable"),
                 "evidence": (weather_ev if weather_used else
                              "本次未使用气象" if state in ("rejected", "healthy")
                              else "本次未取得气象")},
                {"key": "kb", "label": "知识库", "status": "used" if n_kb else "unavailable",
                 "evidence": (f"该病种 {n_kb} 条内置措施（人工整理，未经专家复核）" if n_kb
                              else "该病种暂无内置措施，采用通用建议")},
                {"key": "external", "label": "外部情报",
                 "status": ("unused" if state in ("rejected", "healthy") else "pending"),
                 "evidence": ("本次不适用" if state in ("rejected", "healthy")
                              else "点智能分析获取")},
            ],
        },
        "actions": actions,
        "brief_available": state in ("forecast", "crossed"),
        "meta": {"contract": CONTRACT,
                 "axis_version": forecast_warning.AXIS_VERSION,
                 "feature_version": row.get("feature_version"),
                 "calibrator_version": row.get("calibrator_version"),
                 "stage_basis": _stage_basis(row),
                 "weather_basis": clim.get("weather_basis"),
                 "climate_site": clim.get("climate"),
                 "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")},
    }
