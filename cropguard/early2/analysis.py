# -*- coding: utf-8 -*-
"""诊断记录的智能分析编排（真实工具链 + 可选 LLM 综合）。

工具链按顺序读取：诊断记录 → 已存气象/预测 → 本地知识库 → Europe PMC。
每一步都记录真实状态；工具失败只影响该步，不丢弃已取得的诊断与预测结果。
未配置 LLM 时输出“规则综合”，并在响应中明确标注，不把规则文本冒充模型推理。
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from datetime import datetime

from . import literature, playbook, progression, schema, warning_brief

STATE_ZH = {"healthy": "健康", "mild": "轻度", "moderate": "中度",
            "severe": "重度", "unknown": "无法判断"}
RISK_ZH = {"low": "低", "medium": "中", "high": "高", "attention": "需关注"}
CROP_ZH = {"rice": "水稻", "coffee": "咖啡", "banana": "香蕉", "durian": "榴莲"}
TRIAGE_ZH = {"auto": "可信", "review": "建议复核", "reject": "无法判断"}
REASON_ZH = {
    "low_confidence": "识别可信度不足",
    "unknown_class": "病种未能判定",
    "no_params": "该作物暂无严重度模型",
    "weather_unavailable": "未取得当地气象数据",
    "stale_weather": "气象数据已过期",
    "no_threshold": "该病种缺少有效干预阈值",
    "historical_capture": "历史拍摄时间无法对应未来预报",
}
SOURCE_ZH = {"user": "用户确认", "exif": "图片 EXIF", "assumed": "按上传时间估算"}


class AnalysisNotFound(LookupError):
    pass


def _step(key: str, label: str, status: str, detail: str = "", ms: float | None = None) -> dict:
    return {"key": key, "label": label, "status": status, "detail": detail,
            "ms": round(ms, 1) if ms is not None else None}


def llm_config() -> dict:
    endpoint = (os.environ.get("CG_LLM_ENDPOINT") or os.environ.get("LLM_ENDPOINT") or "").strip()
    key = (os.environ.get("CG_LLM_KEY") or os.environ.get("LLM_API_KEY")
           or os.environ.get("OPENAI_API_KEY") or "").strip()
    model = (os.environ.get("CG_LLM_MODEL") or os.environ.get("LLM_MODEL")
             or "gpt-4o-mini").strip()
    return {"endpoint": endpoint, "configured": bool(endpoint and key),
            "model": model if endpoint and key else None}


def _record(did: int, user: dict) -> dict:
    schema.init()
    with schema.connect() as c:
        r = c.execute("SELECT * FROM diagnosis_record WHERE id=?", (did,)).fetchone()
        if not r:
            raise AnalysisNotFound("诊断不存在")
        row = dict(r)
        # 匿名历史记录不属于任何账号，管理员也不可见（与详情接口同口径）
        if row.get("user_id") is None:
            raise AnalysisNotFound("诊断不存在")
        if user.get("role") != "admin" and row.get("user_id") != user.get("id"):
            raise AnalysisNotFound("诊断不存在")
        dc = c.execute("SELECT disease_name FROM disease_class WHERE class_code=?",
                       (row.get("disease_class"),)).fetchone()
        row["disease_name"] = dc["disease_name"] if dc else row.get("disease_class")
        try:
            row["risk"] = json.loads(row.get("risk_json") or "null")
        except Exception:  # noqa: BLE001
            row["risk"] = None
        try:
            row["weather_days"] = json.loads(row.get("weather_days_json") or "null") or []
        except Exception:  # noqa: BLE001
            row["weather_days"] = []
        _r = row.get("risk") or {}
        row["capture_date_source"] = _r.get("capture_date_source")
        row["projection_start"] = _r.get("projection_start")
        row["projection_horizon_days"] = _r.get("projection_horizon_days")
        row["time_alignment"] = _r.get("time_alignment")
    return row


def _kb(crop: str | None, class_code: str | None) -> list[dict]:
    if not crop or not class_code:
        return []
    with schema.connect() as c:
        rows = [dict(x) for x in c.execute(
            "SELECT id,crop,class_code,symptom,prevention,source_ref,version,updated_at "
            "FROM kb_entry WHERE crop=? AND class_code=? ORDER BY id DESC LIMIT 3",
            (crop, class_code))]
    return rows


def _state(record: dict, risk: dict | None) -> tuple[str, str]:
    th = (risk or {}).get("theta")
    if th is None:
        try:
            _, theta = progression._load()
            if record.get("disease_class") in theta.index:
                th = float(theta.loc[record["disease_class"], "theta"])
        except Exception:  # noqa: BLE001
            th = None
    band = progression.state_band(record.get("disease_class"), record.get("s0"), th,
                                  record.get("triage") or "auto")
    return band["band"], (band.get("reason") or "")


def _risk_band(risk: dict | None) -> str:
    return progression.risk_band(risk)["band"]


def _horizon(risk: dict | None) -> int:
    """新记录带 projection_horizon_days；旧记录按快照曲线长度还原，不冒称 14 天。"""
    n = (risk or {}).get("projection_horizon_days")
    if n:
        return int(n)
    curve = (risk or {}).get("s_curve") or []
    return max(0, len(curve) - 1) if curve else 14


def _pct(v, digits=0):
    try:
        return f"{float(v) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


def _num(v, digits=2):
    try:
        return f"{float(v):.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def _actions(kb_rows: list[dict]) -> list[str]:
    out: list[str] = []
    for row in kb_rows:
        text = (row.get("prevention") or "").strip()
        for part in text.replace("；", "。").replace(";", "。").split("。"):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    if not out:
        return ["暂无经核实的防治建议；请以当地植保部门意见为准。"]
    return out[:5]


def _sections(record: dict, risk: dict | None, kb_rows: list[dict], papers: list[dict],
              state_band: str, state_reason: str) -> list[dict]:
    disease = record.get("disease_name") or record.get("disease_class") or "—"
    crop_raw = record.get("crop") or "—"
    crop = CROP_ZH.get(crop_raw, crop_raw)
    horizon = _horizon(risk)
    weather = (risk or {}).get("weather") or {}
    s_curve = (risk or {}).get("s_curve") or []
    s_end = s_curve[-1] if s_curve else None
    prob = record.get("risk_prob")
    if prob is None:
        prob = (risk or {}).get("risk_prob")
    # 仅当前状态/历史拍摄时，risk_prob 不是可解释的未来概率，宁可不展示。
    if ((risk or {}).get("level_basis") == "state_only"
            or ((risk or {}).get("capture_lag_days") or 0) > 30):
        prob = None

    if not risk or not risk.get("ok"):
        reason = REASON_ZH.get((risk or {}).get("reason"), (risk or {}).get("reason") or "依据不足")
        summary = (f"当前识别为{crop}·{disease}，当前状态为{STATE_ZH.get(state_band, state_band)}；"
                   f"由于{reason}，未能完成未来 {horizon} 天推演。")
    elif risk.get("level_basis") == "state_only":
        summary = (f"当前识别为{crop}·{disease}，当前状态为{STATE_ZH.get(state_band, state_band)}；"
                   f"本次未取得可用气象序列，只能给出当前状态评估，不能给出未来 {horizon} 天结论。")
    fc_n = (risk or {}).get("forecast") or {}
    if fc_n.get("p_star") is not None:
        lv_n = fc_n.get("level")
        summary = (f"当前识别为{crop}·{disease}，当前状态为{STATE_ZH.get(state_band, state_band)}；"
                   f"30 天内越线概率 {float(fc_n['p_star']) * 100:.1f}%，"
                   f"风险指数 {fc_n.get('risk_index')}"
                   f"（{RISK_ZH.get(lv_n, lv_n or '—')}）。")
    elif (risk or {}).get("s_curve"):
        # 没有 p_star：不给判定，只列情景数值（参考）
        summary = (f"当前识别为{crop}·{disease}，当前状态为{STATE_ZH.get(state_band, state_band)}；"
                   f"本次没有模型判定量，不给出风险等级；情景推演（参考）"
                   f"当前严重度 {_num((risk or {}).get('s0'), 3)} → 窗口末 {_num(s_end, 3)}，"
                   f"严重度阈值 {_num((risk or {}).get('theta'), 3)}。")
    else:
        summary = (f"当前识别为{crop}·{disease}，当前状态为{STATE_ZH.get(state_band, state_band)}；"
                   f"本次没有模型判定量，不给出风险等级。")

    if prob is not None and fc_n.get("p_star") is None:
        summary += (f" 本次没有模型判定量（{(risk or {}).get('reason') or '规则参考'}），"
                    f"不给出风险等级结论。")
    if fc_n.get("lead_days"):
        win = fc_n.get("spray_window") or []
        summary += f" 预警提前期 {fc_n['lead_days']} 天"
        summary += (f"，防治窗口 {win[0]} ~ {win[1]}。" if len(win) == 2 else "。")

    current = [
        f"识别置信度 {_pct(record.get('confidence'))}"
        f"（{TRIAGE_ZH.get(record.get('triage'), record.get('triage') or '—')}）。",
        f"病斑 {record.get('lesion_count') if record.get('lesion_count') is not None else '—'} 个，"
        f"面积占比 {_pct(record.get('lad'), 2)}。",
        f"当前状态 {STATE_ZH.get(state_band, state_band)}"
        + (f"；无法判断原因：{REASON_ZH.get(state_reason, state_reason)}" if state_reason else "。"),
    ]

    if not risk or not risk.get("ok"):
        future = f"无法评估：{REASON_ZH.get((risk or {}).get('reason'), '依据不足')}。"
    elif risk.get("level_basis") == "state_only":
        future = ("未取得气象序列，本次只保留当前状态评估；不能把当前等级当作未来风险。"
                  + (f"（{REASON_ZH.get(risk.get('reason'), risk.get('reason'))}）" if risk.get("reason") else ""))
    else:
        future = (f"推演窗口 {horizon} 天，起点 {risk.get('projection_start') or '—'}；"
                  f"当前严重度 {_num(risk.get('s0'), 3)}，干预阈值 {_num(risk.get('theta'), 3)}，"
                  f"窗口末值 {_num(s_end, 3)}。")
        if fc_n.get("p_star") is not None:
            future += (f"判定按 30 天内越线概率 {float(fc_n['p_star']) * 100:.1f}%，"
                       f"风险指数 {fc_n.get('risk_index')}"
                       f"（{RISK_ZH.get(fc_n.get('level'), fc_n.get('level') or '—')}）")
            future += (f"，预警提前期 {fc_n['lead_days']} 天。"
                       if fc_n.get("lead_days") else "，30 天内未达判定线。")
        else:
            future += "本次没有 p_star，不作风险等级判定。"
        future += " 严重度曲线为情景推演（参考），不参与判级。"

    drivers = []
    if weather.get("ok"):
        drivers.append(f"气象窗口 {weather.get('window_days')} 天（预报 {weather.get('forecast_days')} 天、"
                       f"延伸 {weather.get('extended_days')} 天），平均气温 {_num(weather.get('t_mean'), 1)}℃，"
                       f"累计降雨 {_num(weather.get('rain_sum'), 1)} 毫米，湿润日 {weather.get('wet_days')} 天。")
    else:
        drivers.append("本次没有可用气象摘要，环境驱动因素无法解释。")
    if risk and risk.get("f_mean") is not None:
        drivers.append(f"模型使用的窗口平均环境适宜度为 {_num(risk.get('f_mean'), 3)}（0–1）。")
    drivers.append("气象是模型输入之一，不等于病害严重度，也不构成因果证明。")

    events = [f"第 0 天：当前严重度基线 {_num((risk or {}).get('s0'), 3)}。"]
    if risk and risk.get("crossed") is not None:
        events.append(f"情景推演（参考）：窗口末严重度 {_num(s_end, 3)}，"
                      f"严重度阈值 {_num((risk or {}).get('theta'), 3)}。")
    else:
        events.append("严重度情景：本次没有可用曲线。")
    if record.get("capture_date"):
        events.append(f"拍摄日期：{record.get('capture_date')}"
                      f"（{SOURCE_ZH.get(record.get('capture_date_source'), '来源未记录')}）。")
    if risk and risk.get("time_alignment") == "capture_before_projection":
        events.append("拍摄日早于推演起点：曲线从今天起算，不代表拍摄日起的发展。")

    prob_limit = ("未来 " + str(horizon) + " 天曲线为条件推演，不是发生概率；另附的模型越线概率来自风险模型，两者口径不同。"
                  if prob is not None else
                  "未来 " + str(horizon) + " 天曲线为条件推演，不是发生概率；当前证据不足，不给出概率。")
    limits = [
        prob_limit,
        "气象为城市/网格尺度，不能代表具体田块的微气候。",
        "外部文献是跨地区证据，需核对当地适用性；本分析不自动生成药剂剂量或处方。",
    ]
    if record.get("quality_warning") or (risk or {}).get("quality_warning"):
        limits.append("图片短边小于 224 像素，识别与状态结果的可靠性下降。")
    if risk and risk.get("evidence") == "weak":
        limits.append("该病种参数证据较弱，风险等级已按规则封顶。")
    if not papers:
        limits.append("本次未取得可用的外部文献证据，结论仅基于记录、模型和本地知识库。")
    if (risk or {}).get("theta_basis") == "train_s0_p75":
        limits.append("干预阈值 θ 由训练分数 P75 生成，不是独立田间干预标准；"
                      "未越线不等于安全，需结合病斑实测与专家复核。")

    return [
        {"key": "summary", "title": "核心判断", "body": summary, "items": []},
        {"key": "current", "title": "当前情况", "body": "", "items": current},
        {"key": "future", "title": f"未来 {horizon} 天", "body": future, "items": []},
        {"key": "drivers", "title": "风险形成原因", "body": "", "items": drivers},
        {"key": "events", "title": "关键时间节点", "body": "", "items": events},
        {"key": "actions", "title": "早期干预建议", "body": "", "items": _actions(kb_rows)},
        {"key": "limits", "title": "不确定性与限制", "body": "", "items": limits},
    ]


def _evidence(record: dict, risk: dict | None, kb_rows: list[dict],
              papers: list[dict]) -> dict:
    weather = (risk or {}).get("weather") or {}
    return {
        "model": {
            "disease_class": record.get("disease_class"),
            "disease_name": record.get("disease_name"),
            "confidence": record.get("confidence"),
            "triage": record.get("triage"),
            "s0": record.get("s0"),
            "theta": (risk or {}).get("theta"),
            "theta_basis": (risk or {}).get("theta_basis"),
            "s0_evidence": (risk or {}).get("s0_evidence"),
            "level": (risk or {}).get("level"),
            "level_basis": (risk or {}).get("level_basis"),
            "crossed": (risk or {}).get("crossed"),
            "day": (risk or {}).get("day"),
            "risk_prob": (None if ((risk or {}).get("level_basis") == "state_only"
                                   or ((risk or {}).get("capture_lag_days") or 0) > 30)
                          else (record.get("risk_prob") if record.get("risk_prob") is not None
                                else (risk or {}).get("risk_prob"))),
            "risk_band_model": (None if ((risk or {}).get("level_basis") == "state_only"
                                          or ((risk or {}).get("capture_lag_days") or 0) > 30)
                                 else (record.get("risk_band_model") or (risk or {}).get("risk_band_model"))),
            "risk_subclass": record.get("risk_subclass"),
            "s_curve_points": len((risk or {}).get("s_curve") or []),
            "model_version": record.get("model_version"),
            "theta_version": record.get("theta_version"),
        },
        "weather": {
            "ok": bool(weather.get("ok")),
            "source": "Open-Meteo",
            "fetched_at": (risk or {}).get("fetched_at"),
            "window": weather,
            "site": (risk or {}).get("site"),
            "capture_date": record.get("capture_date"),
            "capture_date_source": record.get("capture_date_source"),
            "projection_start": (risk or {}).get("projection_start"),
        },
        "knowledge": [{
            "id": x.get("id"), "symptom": x.get("symptom"),
            "prevention": x.get("prevention"), "source_ref": x.get("source_ref"),
        } for x in kb_rows],
        "literature": papers,
    }


def _rules_answer(question: str, sections: list[dict]) -> str:
    q = (question or "").strip()
    if not q:
        return ""
    buckets = {
        "actions": ("建议", "怎么办", "防治", "处理", "打药", "用药"),
        "future": ("未来", "预测", "趋势", "越线", "阈值", "几天", "多久"),
        "drivers": ("天气", "气象", "原因", "为什么", "降雨", "温度"),
        "limits": ("不确定", "可靠", "限制", "准不准", "风险"),
    }
    for key, words in buckets.items():
        if any(w in q for w in words):
            sec = next((s for s in sections if s.get("key") == key), None)
            if sec:
                text = sec.get("body") or "；".join(sec.get("items") or [])
                return f"{sec.get('title')}：{text}"
    return "当前为规则综合，未配置 LLM，无法进行自由追问。可以先查看上方的核心判断、未来窗口和不确定性说明。"


def _brief(sections: list[dict], risk: dict | None, record: dict) -> dict:
    by = {s.get("key"): s for s in sections}
    summary = by.get("summary") or {}
    future = by.get("future") or {}
    drivers = by.get("drivers") or {}
    actions = by.get("actions") or {}
    limits = by.get("limits") or {}
    why = future.get("body") or "；".join(drivers.get("items") or []) or "本次证据有限。"
    headline = str(summary.get("body") or "本次诊断分析").strip()
    for sep in ("。", "；"):
        if sep in headline:
            headline = headline.split(sep, 1)[0] + sep
            break
    if len(headline) > 78:
        headline = headline[:75].rstrip() + "…"
    do_items = (actions.get("items") or [])[:3]
    if do_items and all("暂无经核实" in str(x) for x in do_items):
        do_items = []
    if not do_items:
        try:
            do_items = warning_brief.build(record, risk).get("actions", [])[:3]
        except Exception:  # noqa: BLE001
            do_items = []
    return {
        "headline": headline,
        "why": str(why).strip(),
        "do": do_items,
        "unknown": (limits.get("items") or [])[:2],
        "ask": "",
    }


def _llm_synthesize(sections: list[dict], evidence: dict, question: str | None) -> dict | None:
    cfg = llm_config()
    if not cfg["configured"]:
        return None
    payload = {
        "model": cfg["model"], "temperature": 0.2, "max_tokens": 1200,
        "messages": [
            {"role": "system", "content": (
                "你是东盟作物植保助手。只输出条目，不写分析报告、不写解释、不写免责声明。"
                "不得新增数字、概率、药剂名称、剂量、法规或未提供的来源。"
                "只输出 JSON：summary, current, future, drivers, events(数组), actions(数组), limits(数组), answer, "
                "playbook={care(数组), control(数组), watch(数组)}。"
                "playbook 三类各 3 条，每条不超过 30 字，动词开头，写田间能直接执行的动作："
                "care 只写通风、排水、控氮、调整灌溉、清园等栽培管理；"
                "control 只写复查、清除病叶、按登记药剂防治、复评等处置动作；"
                "watch 只写复查日期、记录病斑数、查看新叶等观察项。"
                "禁止出现“以当地植保部门为准”“不自行确定剂量”“仅供参考”“需结合实地”“无法确认”这类句子。"
                "summary/current/future 各不超过 70 字；actions 1-3 条、limits 1-2 条。"
                "answer 仅在 question 非空时输出，不超过 60 字，直接回答问题。"
                "不要重复页面已经展示的数字，不写病害百科。")},
            {"role": "user", "content": json.dumps(
                {"evidence": evidence, "rules_draft": sections,
                 "question": question or ""}, ensure_ascii=False)},
        ],
    }
    url = cfg["endpoint"].rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    key = (os.environ.get("CG_LLM_KEY") or os.environ.get("LLM_API_KEY")
           or os.environ.get("OPENAI_API_KEY") or "")
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 method="POST", headers={
                                     "Content-Type": "application/json",
                                     "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = json.loads(r.read().decode("utf-8"))
        text = (body.get("choices") or [{}])[0].get("message", {}).get("content", "")
        text = text.strip().strip("`")
        if text.startswith("json"):
            text = text[4:].strip()
        data = json.loads(text)
    except Exception:  # noqa: BLE001
        return None
    by_key = {s.get("key"): s for s in sections}
    mapping = {"summary": "summary", "current": "current", "future": "future",
               "drivers": "drivers", "events": "events", "actions": "actions",
               "limits": "limits"}
    for k, sk in mapping.items():
        if k not in data:
            continue
        sec = by_key.get(sk)
        if not sec:
            continue
        if isinstance(data[k], list):
            sec["items"] = [str(x) for x in data[k] if str(x).strip()][:8]
        else:
            sec["body"] = str(data[k])
    return {"used": True, "model": cfg["model"],
            "answer": str(data.get("answer") or "").strip(),
            "playbook": data.get("playbook") if isinstance(data.get("playbook"), dict) else None}


def analyze(did: int, user: dict, question: str | None = None,
            *, literature_search=None) -> dict:
    """执行一次可追踪的多步分析。literature_search 仅用于测试注入。"""
    t_all = time.time()
    steps: list[dict] = []
    trace: list[dict] = []
    record = _record(did, user)
    risk = record.get("risk") or {}
    steps.append(_step("record", "读取诊断记录", "done",
                       f"记录 #{did} · {record.get('disease_name') or record.get('disease_class')}"))

    weather_ok = bool((risk.get("weather") or {}).get("ok"))
    if weather_ok:
        steps.append(_step("weather", "获取气象数据", "done",
                           f"Open-Meteo · {risk['weather'].get('window_days')} 天窗口 · "
                           f"抓取于 {risk.get('fetched_at') or '未记录'}"))
    elif risk.get("site"):
        steps.append(_step("weather", "获取气象数据", "failed",
                           REASON_ZH.get(risk.get("reason"), risk.get("reason") or "气象数据不可用")))
    else:
        steps.append(_step("weather", "获取气象数据", "skipped", "记录未提供地点，未纳入未来天气"))

    if risk.get("ok") and risk.get("s_curve"):
        steps.append(_step("projection", "调用病害发展预测", "done",
                           f"{_horizon(risk)} 天逐日推演"
                           f"{'（记录时旧口径）' if not risk.get('projection_horizon_days') else ''} · "
                           f"{len(risk.get('s_curve') or [])} 个时间点"))
    elif risk.get("level_basis") == "state_only":
        steps.append(_step("projection", "调用病害发展预测", "skipped",
                           "无可用气象序列，仅保留当前状态评估"))
    else:
        steps.append(_step("projection", "调用病害发展预测", "failed",
                           REASON_ZH.get(risk.get("reason"), risk.get("reason") or "预测不可用")))

    t0 = time.time()
    kb_rows = _kb(record.get("crop"), record.get("disease_class"))
    trace.append({"tool": "kb.search", "ok": True, "n": len(kb_rows),
                  "ms": round((time.time() - t0) * 1000, 1)})
    steps.append(_step("knowledge", "检索本地知识库", "done" if kb_rows else "skipped",
                       f"{len(kb_rows)} 条匹配" if kb_rows else "知识库无该病种条目",
                       (time.time() - t0) * 1000))

    papers: list[dict] = []
    t0 = time.time()
    fn = literature_search or literature.search
    try:
        papers = fn(record.get("crop"), record.get("disease_class"), limit=5)
        trace.append({"tool": "literature.search", "ok": True, "n": len(papers),
                      "ms": round((time.time() - t0) * 1000, 1)})
        src = papers[0].get("source") if papers else "OpenAlex"
        steps.append(_step("literature", "检索专业文献", "done",
                           f"{src} · {len(papers)} 条" if papers else "专业文献 · 0 条",
                           (time.time() - t0) * 1000))
    except Exception as e:  # noqa: BLE001
        trace.append({"tool": "literature.search", "ok": False,
                      "error": type(e).__name__, "ms": round((time.time() - t0) * 1000, 1)})
        steps.append(_step("literature", "检索专业文献", "failed",
                           f"检索失败：{type(e).__name__}；本次不纳入外部文献",
                           (time.time() - t0) * 1000))

    state_band, state_reason = _state(record, risk)
    sections = _sections(record, risk, kb_rows, papers, state_band, state_reason)
    evidence = _evidence(record, risk, kb_rows, papers)

    cfg = llm_config()
    llm = {"configured": cfg["configured"], "used": False, "model": cfg["model"],
           "note": ("已配置 OpenAI 兼容端点，本次尝试模型综合" if cfg["configured"]
                    else "未配置 LLM 密钥；本次为规则综合，不冒充模型推理")}
    if cfg["configured"]:
        t0 = time.time()
        used = _llm_synthesize(sections, evidence, question)
        if used:
            llm.update(used)
            steps.append(_step("synthesis", "综合推理", "done",
                               f"LLM 综合 · {cfg['model']}", (time.time() - t0) * 1000))
        else:
            steps.append(_step("synthesis", "综合推理", "done",
                               "LLM 调用失败，已保留规则综合结果", (time.time() - t0) * 1000))
            llm["note"] = "LLM 调用失败，已降级为规则综合"
    else:
        steps.append(_step("synthesis", "综合推理", "done", "规则综合（未配置 LLM）"))

    answer = (llm.get("answer") or "") if question else ""
    if question and not answer:
        answer = _rules_answer(question, sections)
    brief = _brief(sections, risk, record)
    # 概览卡片与智能分析共用同一份条目；LLM 只改文案，不改数值
    pb = playbook.build(record, risk, kb_rows, brief,
                        llm.get("playbook") if isinstance(llm.get("playbook"), dict) else None)
    return {
        "ok": True,
        "record_id": did,
        "mode": "llm" if llm["used"] else "rules",
        "mode_label": "模型综合" if llm["used"] else "规则综合",
        "llm": llm,
        "steps": steps,
        "sections": sections,
        "brief": brief,
        "playbook": pb,
        "evidence": evidence,
        "sources": ([{"type": "knowledge", "title": x.get("source_ref") or "本地知识库",
                      "url": "", "detail": x.get("prevention") or ""} for x in kb_rows]
                    + [{"type": "literature", "title": p.get("title"), "url": p.get("url"),
                        "detail": f"{p.get('authors') or ''} {p.get('journal') or ''} {p.get('year') or ''}".strip()}
                       for p in papers]),
        "followup": answer,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "elapsed_ms": round((time.time() - t_all) * 1000, 1),
        "trace": trace,
        "context": {
            "crop": record.get("crop"),
            "disease": record.get("disease_name") or record.get("disease_class"),
            "disease_class": record.get("disease_class"),
            "state_band": state_band,
            "risk_band": _risk_band(risk),
            "confidence": record.get("confidence"),
            "created_at": record.get("created_at"),
            "image": record.get("image_path"),
        },
    }
