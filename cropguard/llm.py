# -*- coding: utf-8 -*-
"""LLM 建议：后端代理 + 配额 + 审计 + 规则/知识库 fallback。

Key 只从环境变量读取（CG_LLM_KEY / LLM_API_KEY），不写入代码、前端或数据库。
未配置、超额、超时、失败时一律走规则/知识库 fallback，前端显示“规则研判”。
"""
from __future__ import annotations

import json
import os
import time
import urllib.request

from . import kb, repo, store

MODE_LLM = "llm"
MODE_RULES = "rules_kb"
FENCE = chr(96) * 3


def _env(*names: str, default: str | None = None) -> str | None:
    for n in names:
        v = os.environ.get(n)
        if v:
            return v
    return default


def endpoint() -> str | None:
    return _env("CG_LLM_ENDPOINT", "LLM_ENDPOINT")


def api_key() -> str | None:
    return _env("CG_LLM_KEY", "LLM_API_KEY", "OPENAI_API_KEY")


def model_name() -> str:
    return _env("CG_LLM_MODEL", "LLM_MODEL", default="gpt-4o-mini")


def configured() -> bool:
    return bool(endpoint() and api_key())


def _setting_int(key: str, default: int) -> int:
    try:
        return int(store.get_setting(key, str(default)) or default)
    except (TypeError, ValueError):
        return default


def limits() -> dict:
    return {
        "enabled": store.get_setting("llm_enabled", "1") == "1",
        "daily": _setting_int("llm_daily_limit", 200),
        "monthly": _setting_int("llm_monthly_limit", 3000),
        "per_user_daily": _setting_int("llm_per_user_daily", 40),
        "max_tokens": _setting_int("llm_max_tokens", 700),
        "timeout_s": _setting_int("llm_timeout_s", 20),
        "retry": _setting_int("llm_retry", 1),
        "fallback": store.get_setting("llm_fallback", "rules_kb"),
        "configured": configured(),
        "model": model_name() if configured() else None,
    }


def _counts(username: str) -> dict:
    day = time.strftime("%Y-%m-%d")
    month = time.strftime("%Y-%m")
    with store.conn() as c:
        def one(sql, args):
            return int(c.execute(sql, args).fetchone()[0])
        return {
            "day": one("SELECT COUNT(*) FROM llm_usage WHERE mode='llm' AND ts LIKE ?",
                       (day + "%",)),
            "month": one("SELECT COUNT(*) FROM llm_usage WHERE mode='llm' AND ts LIKE ?",
                         (month + "%",)),
            "user_day": one("SELECT COUNT(*) FROM llm_usage WHERE mode='llm' AND ts LIKE ? "
                            "AND username=?", (day + "%", username)),
        }


def quota_state(username: str) -> dict:
    lim = limits()
    n = _counts(username)
    remaining = {
        "daily": max(0, lim["daily"] - n["day"]),
        "monthly": max(0, lim["monthly"] - n["month"]),
        "per_user_daily": max(0, lim["per_user_daily"] - n["user_day"]),
    }
    if not lim["enabled"]:
        reason = "disabled"
    elif not lim["configured"]:
        reason = "unconfigured"
    elif n["day"] >= lim["daily"]:
        reason = "daily_limit"
    elif n["month"] >= lim["monthly"]:
        reason = "monthly_limit"
    elif n["user_day"] >= lim["per_user_daily"]:
        reason = "user_limit"
    else:
        reason = None
    return {"limits": lim, "used": n, "remaining": remaining, "blocked": reason}


def rule_advice(ctx: dict) -> dict:
    """规则 + 知识库：不依赖外部服务，任何环境都能给出可执行建议。"""
    crop = ctx.get("crop") or ""
    disease = ctx.get("disease") or ""
    ev = ctx.get("evaluation") or {}
    entry = kb.get(crop, disease) if crop and disease else {}
    level = ctx.get("level") or ev.get("level") or "watch"
    conf = ctx.get("confidence")
    why = ctx.get("why") or ev.get("why") or ""
    actions = (ctx.get("actions") or ev.get("actions") or entry.get("actions")
               or ["田间核查病斑类型与扩展范围", "清除病残体并隔离病株",
                   "按当地登记药剂与标签使用"])
    actions = list(actions)[:3]
    disease_zh = entry.get("disease_zh") or ctx.get("disease_zh") or disease
    parts = []
    if conf is not None:
        parts.append("识别置信度 %.0f%%" % (float(conf) * 100))
    hazard = ev.get("hazard") or entry.get("hazard")
    if hazard:
        parts.append("危害等级 %s" % hazard)
    triage = ctx.get("triage")
    if triage:
        parts.append("分诊 %s" % triage)
    basis = "；".join(parts)
    return {
        "summary": "%s：%s。%s" % (disease_zh, _level_zh(level),
                                   why or "按当前识别与知识库规则判断"),
        "reason": basis or why,
        "actions": actions,
        "watch": _watch_items(level, triage, entry),
        "sources": [s.get("title") for s in (entry.get("sources") or []) if s.get("title")][:2],
        "mode": MODE_RULES,
        "mode_label": "规则研判",
    }


def _level_zh(level: str) -> str:
    return {"urgent": "风险紧急，建议 24 小时内处置",
            "warning": "风险预警，建议 48 小时内核查",
            "watch": "列入观察，建议持续巡查",
            "info": "风险提示"}.get(level, "风险提示")


def _watch_items(level: str, triage: str | None, entry: dict) -> list[str]:
    out = []
    if triage == "review":
        out.append("置信度未达自动阈值，建议人工复核")
    if triage == "reject":
        out.append("图像被拒识，请重新拍摄叶片正面")
    if entry.get("partial"):
        out.append("该病害缺少本地危害分级，按观察处理")
    if level in ("warning", "urgent"):
        out.append("核查相邻植株，记录病株数与扩展方向")
    return out[:3]


def _prompt(ctx: dict) -> list[dict]:
    system = ("你是东盟作物植保助手。根据给定的识别结果与知识库，输出可执行的田间处置建议。"
              "只输出 JSON：summary(一句话结论)、reason(依据)、actions(3 条编号动作)、"
              "watch(需要观察的风险点数组)。不要编造未提供的农药剂量与法规。")
    user = {
        "crop": ctx.get("crop"), "disease": ctx.get("disease"),
        "disease_zh": ctx.get("disease_zh"), "level": ctx.get("level"),
        "confidence": ctx.get("confidence"), "triage": ctx.get("triage"),
        "hazard": ctx.get("hazard"), "knowledge_actions": ctx.get("actions"),
        "province": ctx.get("province"), "county": ctx.get("county"),
        "field_id": ctx.get("field_id"), "evidence": ctx.get("why"),
    }
    return [{"role": "system", "content": system},
            {"role": "user", "content": json.dumps(user, ensure_ascii=False)}]


def _post(payload: dict, timeout: int) -> dict:
    url = endpoint() or ""
    if not url.rstrip("/").endswith("/chat/completions"):
        url = url.rstrip("/") + "/chat/completions"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + (api_key() or ""))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _parse(text: str) -> dict:
    text = (text or "").strip()
    if text.startswith(FENCE):
        text = text.strip(chr(96))
        text = text[text.find("{"):]
    data = json.loads(text)
    return {"summary": data.get("summary") or "", "reason": data.get("reason") or "",
            "actions": [str(x) for x in (data.get("actions") or [])][:3],
            "watch": [str(x) for x in (data.get("watch") or [])][:3],
            "sources": [], "mode": MODE_LLM, "mode_label": "模型研判"}


def advice(ctx: dict, username: str, purpose: str = "diagnosis") -> dict:
    t0 = time.time()
    state = quota_state(username)
    fallback_reason = state["blocked"]
    if not fallback_reason:
        base = {"model": model_name(), "messages": _prompt(ctx),
                "max_tokens": state["limits"]["max_tokens"], "temperature": 0.2}
        for attempt in range(max(1, state["limits"]["retry"] + 1)):
            try:
                resp = _post(base, timeout=state["limits"]["timeout_s"])
                text = (resp.get("choices") or [{}])[0].get("message", {}).get("content", "")
                out = _parse(text)
                usage = resp.get("usage") or {}
                repo.log_llm({
                    "username": username, "mode": MODE_LLM, "purpose": purpose,
                    "prompt_tokens": usage.get("prompt_tokens", 0),
                    "completion_tokens": usage.get("completion_tokens", 0),
                    "total_tokens": usage.get("total_tokens", 0),
                    "latency_ms": int((time.time() - t0) * 1000), "ok": True,
                })
                store.log_event(username, "llm_call", purpose,
                                {"mode": MODE_LLM, "tokens": usage.get("total_tokens", 0)})
                return {**out, "quota": quota_state(username)}
            except Exception as e:  # 网络/解析/超时统一 fallback
                err = str(e)[:300]
                _ = err
        fallback_reason = "error"
    out = rule_advice(ctx)
    repo.log_llm({
        "username": username, "mode": MODE_RULES, "purpose": purpose,
        "latency_ms": int((time.time() - t0) * 1000), "ok": True,
        "fallback": fallback_reason, "error": None,
    })
    store.log_event(username, "llm_fallback", purpose,
                    {"reason": fallback_reason, "mode": MODE_RULES})
    out["fallback_reason"] = fallback_reason
    out["quota"] = quota_state(username)
    return out


def admin_payload() -> dict:
    lim = limits()
    usage = repo.llm_usage_stats()
    return {"limits": lim, "usage": usage,
            "configured": lim["configured"],
            "model": lim["model"],
            "key_set": bool(api_key()),
            "endpoint_set": bool(endpoint())}
