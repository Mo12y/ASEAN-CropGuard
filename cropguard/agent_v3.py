# -*- coding: utf-8 -*-
"""ASEAN 农业病虫害智能研判 Agent（确定性底座）。

定位：不训练模型、不替代 Spark 预测、不写业务状态。它把
  - 业务数据（预警、识别记录、覆盖与回流计数）
  - 模型输出（p(high)、等级、阈值、模型版本）
  - 观测/气象（面板发生率、降雨、温度）
  - 东盟知识库（带来源、适用范围、证据级别）
组织成可解释研判，并显式区分三类证据。

LLM 仅预留：默认关闭；`CG_LLM_ENABLE=1` 且配置 endpoint/key 才尝试，且始终标记未验证。
"""
from __future__ import annotations

import json
import os
import time
import urllib.request

from . import asean_kb, geo
from .taxonomy import label_zh

LEVEL_ZH = {"high": "高", "medium": "中", "low": "低", "none": "无"}
CROP_ZH = {"durian": "榴莲", "rice": "水稻"}
EVIDENCE_ZH = {"A": "较强", "B": "中等", "C": "较弱", "D": "不足"}
SOURCE_TYPE_ZH = {
    "peer_reviewed": "同行评议论文", "review": "综述",
    "institutional_database": "农业机构资料库", "official_bulletin": "官方公报",
    "extension_material": "推广资料",
}
TOOL_SPECS = [
    {"name": "warning.records", "desc": "读取预警关联的识别记录、分诊与人工确认状态"},
    {"name": "risk.snapshot", "desc": "读取区域×病害在线风险概率、等级与阈值"},
    {"name": "panel.context", "desc": "读取面板本周发生率、近 4 周均值与气象"},
    {"name": "kb.search", "desc": "按国家/区域/作物/病害检索东盟知识库"},
    {"name": "coverage.region", "desc": "读取区域识别覆盖与回流就绪度"},
    {"name": "country.meta", "desc": "读取国家归属与区域名称"},
    {"name": "record.get", "desc": "读取单条识别记录（诊断辅助场景）"},
]
REFUSED_ACTIONS = ("publish", "ack", "confirm", "dispose", "close", "set_threshold")
PERMISSION_NOTE = "本 Agent 只解释与建议；发布、确认、处置、关闭与阈值修改由授权人员在业务页面操作。"


class ToolBox:
    """显式工具调用与轨迹记录；调用失败不抛给页面，转为证据缺口。"""

    def __init__(self, impl: dict):
        self.impl = impl
        self.trace: list[dict] = []

    def call(self, name: str, **kw):
        t0 = time.time()
        fn = self.impl.get(name)
        if not fn:
            self.trace.append({"tool": name, "args": kw, "ok": False, "error": "not_registered"})
            return None
        try:
            out = fn(**kw)
            self.trace.append({"tool": name, "args": kw, "ok": True,
                               "ms": round((time.time() - t0) * 1000, 1)})
            return out
        except Exception as e:  # noqa: BLE001
            self.trace.append({"tool": name, "args": kw, "ok": False, "error": type(e).__name__})
            return None


def _fmt(v, digits=3):
    if v is None or v == "":
        return "—"
    try:
        return f"{float(v):.{digits}f}"
    except (TypeError, ValueError):
        return str(v)


def _pct(v, digits=1):
    try:
        return f"{float(v) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


def _level(lv):
    return LEVEL_ZH.get(lv, lv or "—")


def _region_short(name: str | None) -> str:
    name = name or "—"
    return name.split("·")[-1] if "·" in name else name


def status() -> dict:
    configured = bool(os.environ.get("LLM_ENDPOINT") and os.environ.get("LLM_API_KEY"))
    enabled = bool(os.environ.get("CG_LLM_ENABLE") == "1")
    return {
        "agent": "ASEAN 农业病虫害智能研判 Agent",
        "deterministic": {
            "enabled": True,
            "scenarios": ["warning_brief", "diagnosis_assist"],
            "tools": TOOL_SPECS,
            "evidence": ["model", "observation", "knowledge"],
        },
        "llm": {
            "interface": "OpenAI 兼容 HTTP（预留）",
            "configured": configured,
            "enabled": bool(configured and enabled),
            "verified": False,
            "note": "接口预留；当前运行确定性底座。即使配置密钥，LLM 路径也未经评测，不得表述为已接入/已验证。",
        },
        "permissions": {"can_publish": False, "can_confirm": False,
                        "can_close": False, "can_set_threshold": False, "note": PERMISSION_NOTE},
        "boundaries": [
            "不生成或覆盖预测概率，不改变风险等级",
            "不发布/确认/关闭预警，不修改阈值",
            "识别结果不等于确诊，也不等于田间发生",
            "面板发生率为模拟观测时必须显式标注",
        ],
    }


def refuse(action: str) -> dict:
    if action in REFUSED_ACTIONS:
        return {"allowed": False, "action": action, "reason": PERMISSION_NOTE}
    return {"allowed": False, "action": action, "reason": "该动作不在智能体可执行范围内。"}


def _source_rows(entries: list[dict]) -> list[dict]:
    rows = []
    for e in entries:
        s = e.get("source") or {}
        rows.append({
            "id": e.get("id"),
            "title": s.get("title"),
            "outlet": s.get("outlet"),
            "year": s.get("year"),
            "url": s.get("url") or s.get("file") or "",
            "type": e.get("source_type"),
            "type_zh": SOURCE_TYPE_ZH.get(e.get("source_type"), e.get("source_type")),
            "evidence_level": e.get("evidence_level"),
            "evidence_zh": EVIDENCE_ZH.get(e.get("evidence_level"), "—"),
            "scope": e.get("geographic_scope"),
            "in_region": e.get("in_region"),
            "applicability": e.get("applicability"),
        })
    return rows


def _conflicts(local: list[dict]) -> list[dict]:
    by_level: dict[str, list[str]] = {}
    for e in local:
        lv = e.get("hazard_level")
        if lv:
            by_level.setdefault(lv, []).append(e["id"])
    if len(by_level) <= 1:
        return []
    return [{
        "type": "hazard_level_disagreement",
        "values": {k: v for k, v in by_level.items()},
        "note": "同一区域存在危害等级不一致的来源，保留双方，不擅自择一作为事实。",
    }]


def _kb_payload(tools: ToolBox, country: str | None, crop: str, labels: list[str], mode: str):
    if mode == "template" or not labels:
        return [], [], []
    items = tools.call("kb.search", country=country, crop=crop,
                       disease=labels[0] if labels else None) or []
    local = [x for x in items if x.get("in_region")]
    cross = [x for x in items if not x.get("in_region")]
    return local, cross, items


def _knowledge_lines(local: list[dict], cross: list[dict]) -> list[str]:
    lines = []
    for e in local:
        lines.append(f"{e['disease_or_pest']}（证据 {e['evidence_level']}，{e.get('geographic_scope')}）："
                     + "；".join((e.get('symptoms') or [])[:2]))
    for e in cross:
        lines.append(f"跨区域参考：{e['disease_or_pest']}（{e.get('geographic_scope')}，证据 {e['evidence_level']}），"
                     "仅作参照，不作为当地发生证据。")
    return lines


def brief(warning: dict, tools: ToolBox, mode: str = "kb") -> dict:
    wid = warning.get("id")
    country = geo.country_of(warning.get("region"))
    records = tools.call("warning.records", wid=wid) or []
    snapshot = tools.call("risk.snapshot", region=warning.get("region"), disease=warning.get("disease"))
    panel = tools.call("panel.context", region=warning.get("region"), disease=warning.get("disease")) or {}
    cov = tools.call("coverage.region", region=warning.get("region"), crop=warning.get("crop")) or {}
    local, cross, all_kb = _kb_payload(tools, country, warning.get("crop") or "", [warning.get("disease") or ""], mode)

    p_high = warning.get("p_high")
    threshold = warning.get("threshold") or (snapshot or {}).get("decision_threshold")
    level = warning.get("level")
    origin = "simulation"
    n_rec = len(records)
    n_conf = sum(1 for r in records if r.get("confirm_status") == "confirmed")
    n_review = sum(1 for r in records if r.get("triage") == "review")
    n_reject = sum(1 for r in records if r.get("triage") == "reject")
    disease_zh = warning.get("disease_zh") or label_zh(warning.get("crop") or "", warning.get("disease") or "")
    region_name = geo.region_name(warning.get("region"))
    country_name = geo.name(country)

    explain = (
        f"地理归属：{country_name}（{country or '—'}）· {_region_short(region_name)}；作物 {CROP_ZH.get(warning.get('crop'), warning.get('crop'))}，"
        f"病害 {disease_zh}。模型在目标周 {warning.get('target_week') or '下周'}给出{_level(level)}风险"
        f"（p(high)={_fmt(p_high)}，告警阈值 {_fmt(threshold)}，模型 {warning.get('model_version') or '—'}）。"
        f"这是区域×周面板的随机森林风险提示，不是田间发病率或疫情预测。"
    )
    if mode != "template" and local:
        explain += f" 知识库命中 {len(local)} 条本地适用资料（最高证据 {local[0]['evidence_level']} 级）。"
    elif mode != "template" and cross:
        explain += f" 本地无适用条目，仅有 {len(cross)} 条跨区域资料可作参照，不能当作本地发生证据。"
    elif mode != "template":
        explain += " 东盟区域知识库（含跨区域参照）无该病害条目，未给出区域适用性与防治判断。"

    evidence_groups = {
        "model": [
            {"label": "p(high)", "value": _pct(p_high), "note": "下一周高风险概率"},
            {"label": "风险等级", "value": _level(level), "note": "面板分级"},
            {"label": "告警阈值", "value": _fmt(threshold), "note": "当前模型阈值"},
            {"label": "目标周", "value": warning.get("target_week") or "—", "note": "预测对象"},
            {"label": "模型版本", "value": warning.get("model_version") or "—", "note": "导出树在线推理"},
        ],
        "observation": [
            {"label": "关联识别记录", "value": n_rec, "note": "同区域同病害上传"},
            {"label": "人工确认", "value": n_conf, "note": "确认后才进入回流候选"},
            {"label": "待复核 / 拒识", "value": f"{n_review} / {n_reject}", "note": "质量状态"},
            {"label": "触发次数", "value": warning.get("trigger_count") or 1, "note": "重复上传累加"},
            {"label": "本周发生率", "value": _fmt(panel.get("rate")), "note": "面板观测，origin=simulation"},
            {"label": "近4周均值", "value": _fmt(panel.get("roll4")), "note": "面板观测"},
            {"label": "近4周降雨(mm)", "value": panel.get("rain_4w"), "note": "面板气象"},
        ],
        "knowledge": [
            {"label": e["disease_or_pest"], "value": f"{e['evidence_level']} 级",
             "note": e.get("applicability"), "source": (e.get("source") or {}).get("title"),
             "scope": e.get("geographic_scope"), "in_region": True}
            for e in local
        ] + [
            {"label": e["disease_or_pest"], "value": f"{e['evidence_level']} 级（跨区域）",
             "note": e.get("applicability"), "source": (e.get("source") or {}).get("title"),
             "scope": e.get("geographic_scope"), "in_region": False}
            for e in cross
        ],
    }

    uncertainty = ["区域面板发生率来自模拟观测（origin=simulation），不是真实田间逐日监测。"]
    if n_conf < 5:
        uncertainty.append(f"该区域人工确认记录仅 {n_conf} 条，低于 5 条/区域周的替换门槛。")
    if (cov.get("eligible_weeks") or 0) < 8:
        uncertainty.append(f"合格回流周 {cov.get('eligible_weeks') or 0} 周，不足 8 周，面板未替换。")
    if cross and not local:
        uncertainty.append("知识资料为跨区域来源，适用性未在本地验证。")
    if not local and not cross:
        uncertainty.append("东盟区域知识库无该病害条目，区域适用性与防治建议缺失。")
    try:
        if p_high is not None and threshold is not None and abs(float(p_high) - float(threshold)) <= 0.05:
            uncertainty.append("p(high) 与阈值距离 ≤0.05，处于边界，建议追加采样。")
    except (TypeError, ValueError):
        pass
    if level == "high" and n_conf == 0:
        uncertainty.append("模型为高风险但尚无人工确认记录，需现场核实后再处置。")

    review_items = [
        "现场复核症状、发病部位与大致范围，确认是否与识别类别一致。",
        "核对近 7 天同区域同类上传与人工确认记录，避免把单张图片当作区域发生。",
    ]
    if cross and not local:
        review_items.append("核查本地是否有该病害的官方公报或调查记录；跨区域资料只能作参照。")
    if not local and not cross:
        review_items.append("补充本地调查或公报，再评估是否需要知识库条目。")
    if n_review:
        review_items.append(f"优先人工复核 {n_review} 条低置信/边界记录。")
    if level == "high":
        review_items.append("确认前不升级为对外预警；处置动作由授权人员登记。")

    advice = []
    for e in local[:2]:
        advice += (e.get("control") or [])[:2]
    if not advice:
        advice = ["以监测与人工复核为主，不据此判断减产或发布对外预警。"]
    advice.append("本系统不提供药剂与剂量；具体用药以当地登记标签和植保部门指导为准。")

    conflicts = _conflicts(local)
    gaps = list(uncertainty)
    if mode == "template":
        gaps.insert(0, "消融模式：仅规则模板，未调用知识库。")

    sections = {
        "explanation": explain,
        "evidence": [f"{x['label']}：{x['value']}" for x in evidence_groups["model"] + evidence_groups["observation"]],
        "gaps": gaps,
        "review_items": list(dict.fromkeys(review_items)),
        "advice": "；".join(dict.fromkeys(advice)),
        "kb": "；".join(_knowledge_lines(local, cross)) or "知识库无该病害条目。",
        "sources": [s["title"] for s in _source_rows(all_kb) if s.get("title")],
    }
    text = "\n".join([
        explain,
        "模型证据：" + "；".join(f"{x['label']} {x['value']}" for x in evidence_groups["model"]),
        "观测证据：" + "；".join(f"{x['label']} {x['value']}" for x in evidence_groups["observation"]),
        "知识证据：" + ("；".join(_knowledge_lines(local, cross)) or "无"),
        "数据缺口：" + "；".join(gaps),
        "建议：" + sections["advice"],
    ])

    out = {
        "id": wid,
        "scenario": "warning_brief",
        "mode": mode,
        "agent": {"mode": "deterministic", "llm": False,
                  "tools_called": [t["tool"] for t in tools.trace],
                  "trace": tools.trace},
        "text": text,
        "fallback": True,
        "reason": "llm_not_configured",
        "sections": sections,
        "evidence_groups": evidence_groups,
        "applicability": {
            "country": country, "country_name": country_name, "region": warning.get("region"),
            "local_entries": len(local), "cross_region_entries": len(cross),
        },
        "conflicts": conflicts,
        "uncertainty": uncertainty,
        "data_origin": origin,
        "permissions": status()["permissions"],
        "sources": _source_rows(all_kb),
        "note": "确定性底座：规则 + 知识检索 + 业务工具；LLM 未配置未验证。",
    }
    return _maybe_llm(out, warning)


def diagnose(record: dict, tools: ToolBox, mode: str = "kb") -> dict:
    rid = record.get("id")
    crop = record.get("crop")
    label = record.get("label")
    label_zh = record.get("label_zh") or label
    country = geo.country_of(record.get("region"))
    cov = tools.call("coverage.region", region=record.get("region"), crop=crop) or {}
    local, cross, all_kb = _kb_payload(tools, country, crop or "", [label or ""], mode)
    conf = record.get("conf")
    triage = record.get("triage")

    explain = (
        f"识别结果：{label_zh}（校准置信度 {_pct(conf)}，分诊 {triage or '—'}），"
        f"来自 {_region_short(geo.region_name(record.get('region')))} 的上传记录 {rid}。"
        "这是模型对图片的分类结果，不是确诊，也不能单独证明田间病害发生。"
    )
    if triage == "reject":
        explain += " 该记录被判为拒识，不应据此采取处置。"
    elif triage == "review":
        explain += " 该记录置信度处于边界，建议人工复核。"
    if local:
        explain += f" 本地知识库命中 {len(local)} 条资料，可用于核对症状。"
    elif cross:
        explain += " 本地无适用资料，仅有跨区域资料可作症状参照。"
    else:
        explain += " 知识库无该类别条目，无法给出症状与防治参考。"

    model_ev = [
        {"label": "校准置信度", "value": _pct(conf)},
        {"label": "原始 softmax", "value": _pct(record.get("raw_conf"))},
        {"label": "OOD 距离", "value": _fmt(record.get("ood_dist"))},
        {"label": "分诊", "value": triage or "—"},
        {"label": "模型版本", "value": record.get("model_version") or "—"},
    ]
    obs_ev = [
        {"label": "区域记录数", "value": cov.get("n", 0)},
        {"label": "人工确认", "value": cov.get("confirmed", 0)},
        {"label": "待复核 / 拒识", "value": f"{cov.get('review', 0)} / {cov.get('rejects', 0)}"},
    ]
    knowledge = local + cross
    symptoms = [s for e in local for s in (e.get("symptoms") or [])][:4]
    control = [c for e in local for c in (e.get("control") or [])][:3]

    review_items = []
    if triage in ("review", "reject") or (conf is not None and float(conf) < 0.6):
        review_items.append("人工复核图片与症状，必要时补拍背面、病斑特写或送检。")
    review_items.append("对照知识库症状描述，确认病斑形状、颜色与部位是否吻合。")
    if cross and not local:
        review_items.append("跨区域资料只作参照，需核对本地是否有该病害记录。")
    if not knowledge:
        review_items.append("补充本地调查或官方公报后再判断。")
    review_items.append("如同一区域出现多条同类记录，按区域风险流程复核，而不是逐张下结论。")

    gaps = ["单张图片不能证明区域发生；需要人工确认记录与区域面板共同支持。"]
    if not local:
        gaps.append("东盟区域知识库无该作物/病害条目。")
    if cov.get("n", 0) < 5:
        gaps.append("该区域记录量不足，历史证据有限。")

    sections = {
        "explanation": explain,
        "evidence": [f"{x['label']}：{x['value']}" for x in model_ev + obs_ev],
        "gaps": gaps,
        "review_items": review_items,
        "advice": "；".join(dict.fromkeys(control + ["本系统不提供药剂与剂量；具体用药以当地登记标签和植保部门指导为准。"])),
        "kb": "；".join(_knowledge_lines(local, cross)) or "知识库无该类别条目。",
        "sources": [s["title"] for s in _source_rows(knowledge) if s.get("title")],
    }
    text = "\n".join([
        explain,
        "模型证据：" + "；".join(f"{x['label']} {x['value']}" for x in model_ev),
        "症状参考：" + ("；".join(symptoms) if symptoms else "无本地资料"),
        "需复核：" + "；".join(review_items),
    ])
    return {
        "id": rid,
        "scenario": "diagnosis_assist",
        "mode": mode,
        "agent": {"mode": "deterministic", "llm": False,
                  "tools_called": [t["tool"] for t in tools.trace], "trace": tools.trace},
        "text": text,
        "fallback": True,
        "reason": "llm_not_configured",
        "sections": sections,
        "evidence_groups": {
            "model": model_ev, "observation": obs_ev,
            "knowledge": [{"label": e["disease_or_pest"], "value": f"{e['evidence_level']} 级",
                           "note": e.get("applicability"), "in_region": e.get("in_region", False),
                           "source": (e.get("source") or {}).get("title")} for e in knowledge],
        },
        "applicability": {"country": country, "country_name": geo.name(country),
                          "local_entries": len(local), "cross_region_entries": len(cross)},
        "conflicts": _conflicts(local),
        "uncertainty": gaps,
        "data_origin": "record",
        "permissions": status()["permissions"],
        "sources": _source_rows(knowledge),
        "note": "确定性底座：规则 + 知识检索 + 业务工具；LLM 未配置未验证。",
    }


def _maybe_llm(out: dict, ctx: dict) -> dict:
    """LLM 仅显式启用时尝试；失败保留确定性结果，且始终 verified=False。"""
    if os.environ.get("CG_LLM_ENABLE") != "1":
        return out
    url, key = os.environ.get("LLM_ENDPOINT"), os.environ.get("LLM_API_KEY")
    if not url or not key:
        return out
    body = json.dumps({
        "model": os.environ.get("LLM_MODEL", "gpt-4o-mini"), "temperature": 0.2,
        "messages": [{"role": "user", "content":
                      "只依据以下确定性研判结果写 2-4 句中文摘要，不得新增事实、概率、药剂或时间窗：\n"
                      + json.dumps(out.get("sections"), ensure_ascii=False)}],
    }).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            txt = json.load(r)["choices"][0]["message"]["content"].strip()
        out["sections"]["explanation"] = txt
        out["agent"]["llm"] = True
        out["agent"]["llm_verified"] = False
        out["fallback"] = False
        out["reason"] = "llm_enabled_unverified"
    except Exception:
        pass
    return out
