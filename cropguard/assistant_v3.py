# -*- coding: utf-8 -*-
"""预警研判助手：规则模板 + 可选 LLM（OpenAI 兼容）。

边界（沿用 V1 assistant 的口径并结构化）：
  - 只使用传入 context（概率、证据、KB 摘要、版本）；
  - 不生成/覆盖正式预测概率，不自动发布预警，不编造药剂、剂量、时间窗与来源；
  - 未配置 `LLM_ENDPOINT` / `LLM_API_KEY` 时走模板，fallback=True；
  - 永不抛异常，返回固定结构 {text, fallback, reason, sections}。
"""
from __future__ import annotations

import json
import os
import urllib.request

LEVEL_ZH = {"high": "高", "medium": "中", "low": "低", "none": "无"}


def _fmt(v, digits=3):
    if v is None:
        return "—"
    try:
        return f"{float(v):.{digits}f}"
    except (TypeError, ValueError):
        return str(v)


def _evidence_lines(ev: dict) -> list[str]:
    keys = ["本周发生率", "近4周均值", "上周发生率", "上周阳性数", "上周观测数",
            "近4周降雨(mm)", "周均温(℃)", "周均相对湿度(%)",
            "上周阳性均置信度(入模)", "本次识图置信度(仅证据)", "clim_rate"]
    return [f"{k}：{_fmt(ev.get(k))}" for k in keys if k in ev]


def _kb_text(kb: dict) -> tuple[str, list[str], list[str]]:
    h = kb.get("hazard") or {}
    l = kb.get("loss") or {}
    status = kb.get("status") or ("missing" if not h else "curated")
    if not h and not l:
        return "知识库尚无该病害条目，未给出危害与减产判断。", [], []
    parts = []
    if h.get("level"):
        parts.append(f"危害等级 {LEVEL_ZH.get(h['level'], h['level'])}")
    if h.get("basis"):
        parts.append(h["basis"])
    if l.get("pct_range"):
        parts.append(f"减产区间 {l['pct_range'][0]}–{l['pct_range'][1]}%")
    if l.get("qualitative"):
        parts.append(l["qualitative"])
    sources = list(dict.fromkeys((h.get("sources") or []) + (l.get("sources") or [])))
    gaps = []
    if status == "not_curated":
        gaps.append("该病害的知识库条目仅为占位（status=not_curated），危害/减产数字不可引用。")
    elif status == "missing":
        gaps.append("知识库尚无该病害条目，未给出危害与减产判断。")
    return "；".join(parts), sources, gaps


def build_sections(ctx: dict) -> dict:
    ev = ctx.get("evidence") or {}
    kb = ctx.get("kb") or {}
    level = ctx.get("level")
    level_zh = LEVEL_ZH.get(level, level or "—")
    p_high = ctx.get("p_high")
    threshold = ctx.get("threshold")
    kb_text, kb_sources, gaps = _kb_text(kb)
    hazard = (kb.get("hazard") or {}).get("level")
    explanation = (
        f"区域 {ctx.get('region')} 的 {ctx.get('disease')} 在目标周 "
        f"{ctx.get('target_week') or '下周'}处于{level_zh}风险（p_high={_fmt(p_high)}，"
        f"告警阈值 {_fmt(threshold)}）。该结论来自区域×周面板的随机森林预测，"
        f"不是田间发病率或疫情预测。"
    )
    if ctx.get("trigger_count") and int(ctx["trigger_count"]) > 1:
        explanation += f" 本周该预警已被 {ctx['trigger_count']} 次上传触发，说明同一区域重复出现同类识别。"
    review_items = [
        "现场复核症状、发病部位与大致范围，确认是否与识别类别一致。",
        "核对最近 7 天同区域同类上传记录与人工确认记录，避免把单张图片当作区域发生。",
        "关注 p_high 与阈值的距离；若接近阈值，追加采样而不是直接升级处置。",
    ]
    if hazard == "high":
        advice = "按当地植保方案准备防控，优先安排现场复核；确认后登记处置动作与结果。"
    elif hazard == "medium":
        advice = "加密巡查，先复核再决定是否处置；保留上传与确认记录用于回溯。"
    elif hazard == "low":
        advice = "以监测为主，暂不升级处置；如范围扩大再复核。"
    else:
        advice = "知识库无可靠危害等级，按常规监测与人工复核处理，不据此判断减产。"
    gaps = gaps + [
        "知识库未收录该病害的具体防治措施；本系统不提供药剂与剂量。",
        "当前区域面板的发生率来自模拟观测（origin=simulation），不是真实田间逐日监测。",
        "单张识别记录不能单独证明区域病害发生；只有人工确认记录才进入回流候选。",
    ]
    cov = ctx.get("coverage") or {}
    if cov:
        gaps.append(
            f"该区域当前识别记录 {cov.get('records') or 0} 条、人工确认 {cov.get('confirmed') or 0} 条、"
            f"待复核 {cov.get('review') or 0} 条、拒识 {cov.get('rejected') or 0} 条；"
            f"合格回流周 {cov.get('eligible_weeks') or 0} 周（需 ≥8 周才允许替换面板）。")
    sources = []
    if ctx.get("model_version"):
        sources.append(f"风险模型：{ctx['model_version']}")
    if ctx.get("data_version"):
        sources.append(f"数据版本：{ctx['data_version']}")
    sources += kb_sources
    return {"explanation": explanation,
            "evidence": _evidence_lines(ev),
            "gaps": list(dict.fromkeys(gaps)),
            "review_items": review_items,
            "advice": advice,
            "kb": kb_text,
            "sources": sources}


def template(ctx: dict) -> str:
    s = build_sections(ctx)
    return "\n".join([s["explanation"], "依据：" + "；".join(s["evidence"]),
                      "知识库：" + s["kb"], "处置建议：" + s["advice"],
                      "需复核：" + "；".join(s["review_items"])])


def _call_llm(ctx: dict) -> str | None:
    url = os.environ.get("LLM_ENDPOINT")
    key = os.environ.get("LLM_API_KEY")
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
    if not url or not key:
        return None
    prompt = ("你是农业预警研判助手。只依据以下 JSON 写 2-4 句中文研判：不得出现药剂、剂量、"
              "时间窗；不得说“已爆发/已确认爆发”；不得生成新的概率或覆盖给定概率。JSON:\n"
              + json.dumps(ctx, ensure_ascii=False))
    body = json.dumps({"model": model, "temperature": 0.2,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.load(r)
        return d["choices"][0]["message"]["content"].strip()
    except Exception:
        return None


def answer(ctx: dict) -> dict:
    sections = build_sections(ctx)
    try:
        text = _call_llm(ctx)
        if text:
            sections = {**sections, "explanation": text}
            return {"text": text, "fallback": False, "reason": "", "sections": sections}
        return {"text": template(ctx), "fallback": True,
                "reason": "llm_not_configured_or_failed", "sections": sections}
    except Exception as e:  # noqa: BLE001
        return {"text": template(ctx), "fallback": True, "reason": f"error:{type(e).__name__}",
                "sections": sections}
