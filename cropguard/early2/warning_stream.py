# -*- coding: utf-8 -*-
"""智能预警流式输出（SSE）。

与基础预警的分工：
  基础预警 = playbook 的确定性清单（养护/干预/观察），页面上已经展示；
  智能预警 = 把同一批数值组合成"离危险多远、先做哪件事、什么信号升级"的判断，
             以流式文本逐段推给前端，并可对追问继续流式回答。

数值全部来自诊断快照；LLM 只做组合与排序，不新增数字/药剂/来源。
未配置 LLM 时用确定性模板逐块输出，界面表现一致，不谎称模型生成。
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from datetime import datetime, timedelta

from . import playbook
from .analysis import _kb, _record, _state, llm_config

REVIEW_KEYS = {"high": "review_days_high", "medium": "review_days_medium",
               "low": "review_days_low"}


def _review_due_of(record: dict, risk: dict):
    """复查日期：按 active 规则包的天数配置计算，与诊断页保持一致。"""
    if record.get("review_due"):
        return record["review_due"]
    lvl = (risk or {}).get("level")
    if not lvl or not record.get("created_at"):
        return None
    try:
        from .schema import connect
        with connect() as c:
            rb = c.execute("SELECT version FROM rule_bundle WHERE status='active' LIMIT 1").fetchone()
            row = c.execute("SELECT value FROM warning_thresholds WHERE version=? AND key=?",
                            (rb["version"], REVIEW_KEYS.get(lvl))).fetchone() if rb else None
        if not row:
            return None
        days = int(float(row["value"]))
        base = datetime.strptime(str(record["created_at"])[:19], "%Y-%m-%dT%H:%M:%S")
        return (base + timedelta(days=days)).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return None

WARN_SYSTEM = """你在写一条给农户看的“智能预警”。读者已经在页面上看过基础清单（养护/干预/观察），
你要给出基础清单给不了的判断：这株病离危险还有多远、按当前天气会怎么走、先做哪一件事、什么信号出现必须升级处理。

写法：
- 纯文本，分 3 段，段间空一行，总长不超过 320 字。
- 第 1 段：一句判断，引用给定数值中的至少两个（当前严重度、干预阈值、越线日、环境适宜度、湿润日、复查日），
  说明余量或越线时间；可以做减法与比较，但不得引入新的数字。
- 第 2 段：3 条“今明两天”就能做完的动作，每条单独一行，以“① ② ③”开头；写清部位、范围、时机中的至少一项。
  不要写复查、观察、记录这类条目——它们属于第 3 段。
- 第 3 段：一条升级信号 + 下次复查日期（直接用 evidence.review_due 的日期，不要写“7 天后”这类相对时间）。

禁止：标题、Markdown 标记、免责句（以当地植保部门为准/仅供参考/不构成诊断/需结合实地）、
病害百科、重复基础清单原文、编造药剂名称与剂量、出现未在输入中给出的数字。
如果给了 question：只回答该问题，不超过 120 字，不分段，不解释方法。"""


def _sse(obj: dict) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def _evidence(record: dict, risk: dict, pb: dict) -> dict:
    w = (risk or {}).get("weather") or {}
    s0, th = risk.get("s0"), risk.get("theta")
    gap = None
    try:
        gap = round(float(th) - float(s0), 4)
    except (TypeError, ValueError):
        gap = None
    return {
        "crop": record.get("crop"),
        "disease": record.get("disease_name") or record.get("disease_class"),
        "state": record.get("state_band"),
        "confidence": record.get("confidence"),
        "current_severity": s0,
        "threshold": th,
        "gap_to_threshold": gap,
        "crossed": risk.get("crossed"),
        "cross_day": risk.get("day"),
        "horizon_days": risk.get("projection_horizon_days"),
        "spread": pb.get("spread"),
        "cycle": (pb.get("cycle") or {}).get("text"),
        "weather": {"t_mean": w.get("t_mean"), "rain_sum": w.get("rain_sum"),
                    "wet_days": w.get("wet_days"), "window_days": w.get("window_days"),
                    "forecast_days": w.get("forecast_days"),
                    "extended_days": w.get("extended_days")},
        "review_due": _review_due_of(record, risk) or record.get("review_due"),
        "base_checklist": {"care": pb.get("care"), "control": pb.get("control"),
                           "watch": pb.get("watch")},
    }


def _llm_stream(cfg: dict, messages: list[dict]):
    payload = {"model": cfg["model"], "temperature": 0.35, "stream": True,
               "max_tokens": 700, "messages": messages}
    url = cfg["endpoint"].rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    key = (os.environ.get("CG_LLM_KEY") or os.environ.get("LLM_API_KEY")
           or os.environ.get("OPENAI_API_KEY") or "")
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + key})
    with urllib.request.urlopen(req, timeout=90) as r:
        for raw in r:
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data or data == "[DONE]":
                if data == "[DONE]":
                    break
                continue
            try:
                obj = json.loads(data)
            except Exception:  # noqa: BLE001
                continue
            delta = ((obj.get("choices") or [{}])[0].get("delta") or {})
            piece = delta.get("content")
            if piece:
                yield piece


def _template_text(record: dict, risk: dict, pb: dict) -> str:
    s0 = risk.get("s0")
    th = risk.get("theta")
    h = risk.get("projection_horizon_days") or (
        max(0, len(risk.get("s_curve") or []) - 1) if risk.get("s_curve") else 30)
    due = record.get("review_due") or "按系统建议日期"
    w = risk.get("weather") or {}
    try:
        gap = f"{float(th) - float(s0):.2f}"
    except (TypeError, ValueError):
        gap = "—"
    if risk.get("crossed"):
        head = (f"未来 {h} 天内预计第 {risk.get('day')} 天越过干预阈值"
                f"（当前 {s0}，阈值 {th}）。")
    elif risk.get("crossed") is False:
        head = (f"未来 {h} 天内不会越过干预阈值，当前严重度 {s0} 距阈值 {th} 还有 {gap}；"
                f"窗口环境适宜度 {risk.get('f_mean')}，湿润日 {w.get('wet_days')}/{w.get('window_days')} 天。")
    else:
        head = f"本次只有当前状态（严重度 {s0}），没有可用气象窗口，无法判断越线时间。"
    control = (pb.get("control") or ["按基础清单复查"])[0]
    care = (pb.get("care") or ["保持冠层通风"])[0]
    watch = (pb.get("watch") or ["同部位复拍记录病斑变化"])[0]
    body = f"① {control}\n② {care}\n③ {watch}"
    tail = f"出现病斑连片或新叶显症，立即加大处理并复查；下次复查 {due}。"
    return head + "\n\n" + body + "\n\n" + tail


def _chunks(text: str, size: int = 5):
    for i in range(0, len(text), size):
        yield text[i:i + size]


def stream(did: int, user: dict, question: str | None = None):
    """先同步校验记录归属（失败抛 AnalysisNotFound→404），再返回 SSE 生成器。"""
    record = _record(did, user)
    risk = record.get("risk") or {}
    kb_rows = _kb(record.get("crop"), record.get("disease_class"))
    brief = None
    try:
        from . import warning_brief
        brief = warning_brief.build(record, risk)
    except Exception:  # noqa: BLE001
        brief = None
    pb = playbook.build(record, risk, kb_rows, brief)
    state_band, _ = _state(record, risk)
    record["state_band"] = record.get("state_band") or state_band
    ev = _evidence(record, risk, pb)
    record["review_due"] = ev.get("review_due")
    cfg = llm_config()

    def gen():
        yield _sse({"type": "meta", "record_id": did,
                    "source": "llm" if cfg["configured"] else "template",
                    "model": cfg["model"] if cfg["configured"] else None})
        produced = False
        if cfg["configured"]:
            msgs = [{"role": "system", "content": WARN_SYSTEM},
                    {"role": "user", "content": json.dumps(
                        {"evidence": ev, "question": question or ""}, ensure_ascii=False)}]
            try:
                for piece in _llm_stream(cfg, msgs):
                    produced = True
                    yield _sse({"type": "delta", "text": piece})
            except Exception as e:  # noqa: BLE001
                yield _sse({"type": "note", "text": "流式中断：" + type(e).__name__})
        if not produced:
            text = _template_text(record, risk, pb)
            if question:
                text = (pb.get("control") or [""])[0] + "；" + (pb.get("watch") or [""])[0]
            for piece in _chunks(text):
                yield _sse({"type": "delta", "text": piece})
                time.sleep(0.015)
        yield _sse({"type": "done"})

    return gen()
