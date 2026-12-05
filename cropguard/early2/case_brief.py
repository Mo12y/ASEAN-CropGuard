# -*- coding: utf-8 -*-
"""T6：case 简报 = 外部情报层（检索 + LLM 组织），不复述主结论。

    POST /api/e2/cases/{case_id}/brief
    -> {summary, findings[], actions[], relationship{type,note}, citations[],
        fallback, cached, model}
    兼容字段：now/why/todo（旧页面/旧测试仍可用，内容与 summary/actions 同源）

护栏（契约 §8.6）：
- 数字白名单：summary/actions 里的数字必须来自 case 或检索片段；
- findings 必须有 URL 与日期，缺一个就丢弃；
- 禁止剂量（mg/L、ml/L、倍液、稀释、每亩、公顷）；
- 禁止第二结论（风险指数/等级为/概率为/p_star=）；
- 无检索 → summary 写“本次没有找到新的外部信息”，findings=[]，fallback=true；
- 缓存键：case_id + model_set + prompt_version（契约要求的 search_hash 记在内容里，
  同一 case 二次打开直接命中，不重复打外部 API）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.parse
import urllib.request

from . import analysis, cases, literature, schema

PROMPT_VERSION = "case-brief-v3"
MODEL_SET = "case-v1"
NO_EXTERNAL = "本次没有找到新的外部信息"
_DOSAGE = re.compile(r"(mg\s*/\s*L|ml\s*/\s*L|倍液|稀释|每亩|公顷|ppm)", re.I)
_SECOND = re.compile(r"(风险指数|等级为|概率为|p_star\s*=|预警提前期)")


def _cache_get(case_id: str) -> dict | None:
    with schema.connect() as c:
        r = c.execute("SELECT content,created_at FROM case_brief WHERE case_id=? AND "
                      "model_set=? AND prompt_version=?",
                      (case_id, MODEL_SET, PROMPT_VERSION)).fetchone()
    if not r:
        return None
    out = json.loads(r["content"])
    out["cached"] = True
    return out


def _cache_put(case_id: str, payload: dict) -> None:
    with schema.connect() as c:
        c.execute("INSERT OR REPLACE INTO case_brief(case_id,model_set,prompt_version,"
                  "content,created_at) VALUES(?,?,?,?,?)",
                  (case_id, MODEL_SET, PROMPT_VERSION,
                   json.dumps({k: v for k, v in payload.items() if k != "cached"},
                              ensure_ascii=False),
                   time.strftime("%Y-%m-%dT%H:%M:%S")))
        c.commit()


def _allowed_numbers(row: dict, retrieved: list[dict]) -> set[float]:
    nums = {row.get("p_star"), row.get("risk_index"), row.get("lead_days"),
            row.get("ratio"), row.get("s0")}
    for h in (3, 7, 14, 30):
        nums.add(float(h))
        if row.get(f"p{h}") is not None:
            nums.add(row[f"p{h}"])
    for d in (row.get("spray_window_start"), row.get("spray_window_end")):
        if d:
            for seg in str(d).split("T")[0].split("-"):
                if seg:
                    nums.add(float(seg))
    for it in retrieved or []:
        text = " ".join(str(it.get(k) or "") for k in ("title", "snippet", "date", "year"))
        for tok in re.findall(r"\d+(?:\.\d+)?", text):
            try:
                nums.add(float(tok))
            except ValueError:
                pass
    return {float(x) for x in nums if x is not None}


def _numbers_ok(text: str, allowed: set[float]) -> bool:
    def hit(tok: str) -> bool:
        v = float(tok)
        d = len(tok.split(".")[1]) if "." in tok else 0
        return any(abs(v - a) < 1e-6 or round(a, d) == v
                   or abs(v / 100 - a) < 1e-6 or round(a * 100, d) == v
                   for a in allowed)

    return all(hit(tok) for tok in re.findall(r"\d+(?:\.\d+)?", text or ""))


def _as_text(v) -> str:
    if isinstance(v, str):
        return v
    if v is None:
        return ""
    return json.dumps(v, ensure_ascii=False)


def _fallback(row: dict, retrieved: list[dict], relationship: dict | None = None) -> dict:
    p_star = row.get("p_star")
    lead = row.get("lead_days")
    ws, we = row.get("spray_window_start"), row.get("spray_window_end")
    now = (f"当前状态比 {row.get('ratio') if row.get('ratio') is None else round(float(row['ratio']), 2)}，"
           f"越线概率 {p_star if p_star is None else round(float(p_star), 2)}")
    why = (f"预警提前期 {lead} 天" if lead else "30 天内未达判定线")
    if row.get("advice_source") == "generic":
        why += "；给出的动作是通用建议，不是针对该田块的定制结论"
    todo = []
    if lead:
        todo.append({"action": "按预测窗口准备防治", "when": f"{ws} ~ {we}",
                     "source": "case"})
    else:
        todo.append({"action": "继续观察，按复查间隔复拍", "when": "观察",
                     "source": "case"})
    # §8.4/§8.5：summary 不复述主结论（概率/等级/窗口归主卡）；
    # 无检索时只写固定句，有检索时指向来源清单，系统结论不变。
    summary = (f"{NO_EXTERNAL}系统结论不变，按主卡执行。" if not retrieved
               else "外部信息见下方来源清单，系统结论不变。")
    if not retrieved:
        why += "；未检索到外部来源"
    return {
        "summary": summary, "findings": [], "actions": [
            {"when": "今天", "action": t["action"], "source": "system"} for t in todo],
        "relationship": relationship or {
            "type": "consistent", "note": "未取得外部来源，系统结论不变。"},
        "citations": [{"title": r.get("title"), "url": r.get("url")} for r in retrieved],
        "fallback": True, "model": "fallback_rules", "cached": False,
        # 兼容旧字段
        "now": now, "why": why, "todo": todo,
    }


def _web_search(query: str, limit: int = 3) -> list[dict]:
    """可配置的外部检索 provider：CG_SEARCH_URL 返回 {"items":[{title,url,date,snippet}]}。

    没配 provider 就返回空，绝不假装检索（契约 §8.3 末条）。
    """
    url = (os.environ.get("CG_SEARCH_URL") or "").strip()
    if not url or os.environ.get("CG_BRIEF_SEARCH", "1") == "0":
        return []
    try:
        sep = "&" if "?" in url else "?"
        req = urllib.request.Request(
            f"{url}{sep}q={urllib.parse.quote(query)}&limit={limit}",
            headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as r:
            doc = json.loads(r.read().decode())
        items = doc.get("items") or doc.get("results") or []
        out = []
        for it in items[:limit]:
            if not it.get("url"):
                continue
            out.append({"title": it.get("title") or it["url"], "url": it["url"],
                        "date": it.get("date"), "snippet": it.get("snippet") or "",
                        "source_type": it.get("source_type") or "web"})
        return out
    except Exception:      # noqa: BLE001
        return []


def _retrieve(row: dict) -> list[dict]:
    out: list[dict] = []
    try:
        for it in literature.search(row.get("crop"), row.get("disease"), limit=3):
            out.append({"title": it.get("title"), "url": it.get("url"),
                        "date": it.get("date") or str(it.get("year") or "") or None,
                        "snippet": it.get("abstract") or "", "source_type": "paper"})
    except Exception:      # noqa: BLE001
        pass
    zh = row.get("disease_zh") or row.get("disease") or ""
    for it in _web_search(f"{zh} 防治 发生 动态"):
        if it.get("url") and not any(x["url"] == it["url"] for x in out):
            out.append(it)
    return out


def _findings(retrieved: list[dict]) -> list[dict]:
    out = []
    for it in retrieved:
        if not it.get("url") or not it.get("date"):
            continue          # 缺 URL 或日期的不写
        out.append({"claim": (it.get("title") or "")[:60],
                    "source_title": it.get("title"), "source_url": it.get("url"),
                    "date": str(it["date"])[:10], "source_type": it.get("source_type")})
    return out[:5]


def _llm_call(payload: dict, retrieved: list[dict]) -> dict | None:
    cfg = analysis.llm_config()
    if not cfg.get("configured"):
        return None
    key = (os.environ.get("CG_LLM_KEY") or os.environ.get("LLM_API_KEY")
           or os.environ.get("OPENAI_API_KEY") or "").strip()
    if not key:
        return None
    url = cfg["endpoint"].rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    prompt = ("你是东盟热带作物病害预警助手。任务不是复述系统结论，而是用给定检索片段补充"
              "系统数据库里没有的外部信息（当地发生动态、防治措施、抗药性/品种/栽培）。\n"
              f"case: {json.dumps(payload, ensure_ascii=False)}\n"
              f"检索片段: {json.dumps(retrieved, ensure_ascii=False)}\n"
              "硬规则：1) 系统结论只读，不得改写 p_star/lead_days/window/review_date/level；"
              "2) summary 不复述概率/风险指数/等级；3) 只用检索片段里的事实，没有来源不写；"
              "4) findings 每条必须带 title/url/date；5) actions 最多 3 条，按今天/3 天内/7 天内，"
              "外部动作 source 写 URL，系统动作写 system；6) 与系统结论冲突时 relationship.type=conflict；"
              "7) 输出 JSON，不要 markdown，不要剂量。\n"
              "schema: {summary, findings[], actions[], relationship{type,note}, citations[]}")
    body = json.dumps({"model": cfg.get("model") or "gpt-4o-mini",
                       "messages": [{"role": "user", "content": prompt}],
                       "temperature": 0.2}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            doc = json.loads(r.read().decode())
        text = doc["choices"][0]["message"]["content"]
        text = text[text.find("{"): text.rfind("}") + 1]
        out = json.loads(text)
        out["summary"] = _as_text(out.get("summary") or out.get("now"))
        if not out["summary"]:
            return None
        out.setdefault("findings", [])
        out.setdefault("actions", [])
        out.setdefault("relationship", {"type": "consistent", "note": ""})
        out.setdefault("citations", [])
        out["model"] = cfg.get("model") or "llm"
        out["cached"] = False
        return out
    except Exception:      # noqa: BLE001
        return None


def _cites(items) -> list[dict]:
    if isinstance(items, str):
        items = [items] if items.strip() else []
    out = []
    for it in items or []:
        if isinstance(it, dict):
            out.append({"title": it.get("title") or it.get("text") or "",
                        "url": it.get("url")})
            continue
        text = str(it)
        if "未检索到" in text:
            continue
        m = re.search(r"(https?://\S+|doi:\S+)", text)
        out.append({"title": text, "url": m.group(1) if m else None})
    return out


def _conclusion_ok(summary: str, w: dict) -> bool:
    """brief 的 summary 必须与 headline 同结论（§6.7）：矛盾就丢弃 LLM 输出。"""
    s = str(summary or "")
    state = str(w.get("state") or "")
    wn = w.get("warning") or {}
    if state == "crossed":
        return ("已越线" in s or "越过判定线" in s) and "不会越线" not in s
    if state in ("healthy", "rejected", "insufficient"):
        return "%" not in s and "概率" not in s
    if state == "forecast":
        if "已越线" in s:
            return False
        pct = wn.get("p30_pct")
        if pct is not None and int(pct) < 50 and ("高风险" in s or "严重" in s):
            return False
    return True


def brief(case_id: str) -> dict:
    cached = _cache_get(case_id)
    if cached:
        return cached
    row = cases.get(case_id)
    level_zh = {"low": "低", "medium": "中", "high": "高", "severe": "重度"}.get(
        row.get("level"), row.get("level"))
    adv_src = "specific"
    try:
        with schema.connect() as _c:
            ev = _c.execute("SELECT detail_json FROM case_event WHERE case_id=? AND "
                            "detail_json LIKE '%advice_source%' ORDER BY id DESC LIMIT 1",
                            (case_id,)).fetchone()
        if ev:
            adv_src = (json.loads(ev["detail_json"]).get("advice_source") or "specific")
    except Exception:      # noqa: BLE001
        adv_src = "specific"
    row = dict(row)
    row["advice_source"] = adv_src
    payload = {"crop": row.get("crop"), "disease": row.get("disease"),
               "disease_zh": row.get("disease_zh"),
               "ratio": row.get("ratio"), "p_star": row.get("p_star"),
               "risk_index": row.get("risk_index"), "level": row.get("level"),
               "level_zh": level_zh, "advice_source": adv_src,
               "lead_days": row.get("lead_days"),
               "spray_window": [row.get("spray_window_start"), row.get("spray_window_end")],
               "curve": json.loads(row.get("curve_json") or "[]")}
    retrieved = _retrieve(row)
    out = _llm_call(payload, retrieved) or _fallback(row, retrieved)
    # 统一成契约 schema；旧字段（now/why/todo）与 summary/actions 同源
    out["summary"] = _as_text(out.get("summary") or out.get("now"))
    # findings 必须带 URL 与日期：模型给的不合格就退回检索片段生成的那一组
    llm_find = []
    for f in (out.get("findings") or []):
        url = f.get("source_url") or f.get("url")
        dt = f.get("date")
        if url and dt:
            llm_find.append({"claim": (f.get("claim") or f.get("title") or "")[:60],
                             "source_title": f.get("source_title") or f.get("title"),
                             "source_url": url, "date": str(dt)[:10],
                             "source_type": f.get("source_type") or "web"})
    out["findings"] = llm_find or _findings(retrieved)
    rel = out.get("relationship") or {}
    if rel.get("type") not in ("consistent", "supplement", "conflict"):
        rel = {"type": "consistent",
               "note": rel.get("note") or "外部信息与系统结论一致。"}
    out["relationship"] = rel
    actions = out.get("actions") or [{"when": t.get("when"), "action": t.get("action"),
                                      "source": t.get("source")} for t in (out.get("todo") or [])]
    out["actions"] = actions[:3]
    out.setdefault("relationship", {"type": "consistent",
                                    "note": ("外部信息与系统结论一致。" if retrieved
                                             else "未取得外部来源，系统结论不变。")})
    out["citations"] = _cites(out.get("citations") or
                              [{"title": r.get("title"), "url": r.get("url")}
                               for r in retrieved])
    out["fallback"] = bool(out.get("fallback") or out.get("model") == "fallback_rules")
    if not retrieved:
        if NO_EXTERNAL not in out["summary"]:
            out["summary"] = (out["summary"].rstrip("。") + "。" + NO_EXTERNAL)
        out.setdefault("why", "")
        if "未检索到外部来源" not in (out.get("why") or ""):
            out["why"] = (out.get("why") or out["summary"])
    from . import warning_view
    try:
        _w = warning_view.build(case_id)
    except Exception:      # noqa: BLE001  case 还没到可出结论的状态时不做同结论校验
        _w = {}
    allowed = _allowed_numbers(row, retrieved)
    bad = (not _numbers_ok(out["summary"], allowed)
           or _SECOND.search(out["summary"])
           or _DOSAGE.search(out["summary"])
           or not _conclusion_ok(out["summary"], _w)
           or any(_DOSAGE.search(a.get("action") or "") for a in out["actions"]))
    if bad:
        out = _fallback(row, retrieved)
        out["model"] = "fallback_rules:guard"
        out["fallback"] = True
        if _w.get("state") in ("healthy", "rejected", "insufficient"):
            # 这三种态不谈概率/风险：直接用页面同一句结论，避免"没病还说概率"
            _wn = _w.get("warning") or {}
            out["summary"] = " ".join(
                x for x in (_wn.get("headline"), _wn.get("subline")) if x)
    out.setdefault("now", out["summary"])
    out.setdefault("why", out["summary"])
    out.setdefault("todo", [{"action": a.get("action"), "when": a.get("when"),
                             "source": a.get("source") or "case"}
                            for a in out["actions"]])
    out["search_hash"] = hashlib.sha1(
        json.dumps([r.get("url") for r in retrieved if r.get("url")]).encode()).hexdigest()[:16]
    _cache_put(case_id, out)
    return out

# ---------------------------------------------------------------- 追问（ask）
# 用户对某条 case 的追问：能答的用 case 事实 + 检索片段答，答不了就说资料里没有。
# 与 brief 的边界：brief 是"外部情报补充"，ask 是"解释本 case 的判断与措施"。
ASK_VERSION = "case-ask-v1"
_ASK_INTENTS = (
    ("cycle", ("周期", "多久", "几天", "什么时候", "潜伏", "发病期", "进程")),
    ("spread", ("扩散", "传染", "蔓延", "传播", "周边")),
    ("control", ("怎么治", "用药", "打药", "药", "防治", "处理", "喷")),
    ("care", ("养护", "施肥", "浇水", "灌溉", "管理", "通风")),
    ("watch", ("观察", "复查", "注意", "后续", "还要")),
)


def _ask_context(w: dict, row: dict, retrieved: list[dict]) -> dict:
    fact = w.get("fact") or {}
    warn = w.get("warning") or {}
    charts = w.get("charts") or {}
    acts = w.get("actions") or {}
    cyc = charts.get("cycle") or {}
    sev = charts.get("severity") or {}
    return {
        "crop": fact.get("crop"), "disease": fact.get("disease_zh") or fact.get("disease"),
        "state": w.get("state"), "state_zh": w.get("state_zh"),
        "headline": warn.get("headline"),
        "p30_pct": warn.get("p30_pct"), "p30": warn.get("p30"),
        "cross_day": warn.get("cross_day"), "cross_date": warn.get("cross_date"),
        "level_zh": warn.get("level_zh"), "review_date": warn.get("review_date"),
        "threshold": fact.get("threshold"), "severity_now": fact.get("severity_now"),
        "severity_end": sev.get("end"), "severity_peak": sev.get("peak"),
        "incubation_days": cyc.get("incubation_days"),
        "stages": [{"label": s.get("label"), "start_day": s.get("start_day"),
                    "end_day": s.get("end_day"), "note": s.get("note")}
                   for s in (cyc.get("stages") or [])],
        "control": [a.get("title") for a in (acts.get("control") or [])],
        "care": [a.get("title") for a in (acts.get("care") or [])],
        "watch": [a.get("title") for a in (acts.get("watch") or [])],
        "observed_at": fact.get("observed_at"),
        "retrieved": [{"title": r.get("title"), "url": r.get("url"),
                       "date": r.get("date"), "snippet": (r.get("snippet") or "")[:200]}
                      for r in (retrieved or [])],
    }


def _ask_rules(w: dict, question: str) -> str:
    fact = w.get("fact") or {}
    warn = w.get("warning") or {}
    charts = w.get("charts") or {}
    acts = w.get("actions") or {}
    cyc = charts.get("cycle") or {}
    sev = charts.get("severity") or {}
    head = warn.get("headline") or ""
    state = w.get("state")
    intent = next((k for k, kws in _ASK_INTENTS if any(kw in question for kw in kws)), "why")
    parts: list[str] = []
    th = fact.get("threshold") or {}
    if intent == "cycle":
        inc = cyc.get("incubation_days")
        if inc:
            parts.append(f"该病潜育期约 {inc:g} 天：前 {inc:g} 天已侵染但未显症，是防治关键窗口；"
                         f"之后进入显症—扩散期。")
        if warn.get("cross_date"):
            parts.append(f"按当前轨迹，预计 {warn['cross_date']} 越过判定线。")
        elif warn.get("p30") is not None:
            parts.append(f"未来 30 天越线概率 {warn.get('p30_pct')}%。")
        parts.append(f"下次复查：{warn.get('review_date') or '按页面提示'}。")
    elif intent == "spread":
        if state == "crossed":
            parts.append("当前已越线，田间已有发病中心，扩散主要看密度、湿度和风雨传播，"
                         "优先清除病叶并降低田间湿度。")
        elif warn.get("p30") is not None:
            parts.append(f"未来 30 天越线概率 {warn.get('p30_pct')}%，"
                         f"扩散速度取决于密度、湿度和风雨；系统不给传播半径。")
        parts.append("周边已有发病田块时，把复查间隔缩短到 3 天。")
    elif intent == "control":
        items = [a.get("title") for a in (acts.get("control") or [])][:3]
        parts.append("现在要做的处理：" + ("；".join([i for i in items if i]) or "按页面动作执行"))
        if th.get("theta") is not None:
            parts.append(f"判定线 {float(th['theta']):.2f}，当前严重度 "
                         f"{float(th.get('s0') or 0):.2f}；越线后动作以控病为主，不再等预测。")
    elif intent == "care":
        items = [a.get("title") for a in (acts.get("care") or [])][:3]
        parts.append("养护上优先：" + ("；".join([i for i in items if i]) or "控氮、降湿、改善通风"))
        parts.append("这些是降低环境适合度的长期动作，不替代越线后的控病处理。")
    elif intent == "watch":
        items = [a.get("title") for a in (acts.get("watch") or [])][:3]
        parts.append("接下来要观察：" + ("；".join([i for i in items if i]) or "按复查日复拍"))
        if warn.get("review_date"):
            parts.append(f"下一次复查日 {warn['review_date']}。")
    else:
        parts.append(head)
        if state in ("forecast", "crossed"):
            if warn.get("cross_date"):
                parts.append(f"依据是未来 30 天越线概率 {warn.get('p30_pct')}%，"
                             f"预计 {warn['cross_date']} 越过判定线。")
            elif warn.get("p30") is not None:
                parts.append(f"依据是未来 30 天越线概率 {warn.get('p30_pct')}%。")
            cur, end = sev.get("current"), sev.get("end")
            if cur is not None and end is not None:
                parts.append(f"不干预情景下严重度从 {float(cur):.2f} 走到 {float(end):.2f}。")
        if th.get("theta") is not None:
            parts.append(f"判定线是 {float(th['theta']):.2f}，不是拍脑袋的固定值。")
    text = "".join([p if p.endswith(("。", "；")) else p + "。" for p in parts if p])
    return text[:400]


def _ask_llm(ctx: dict, question: str) -> dict | None:
    cfg = analysis.llm_config()
    if not cfg.get("configured"):
        return None
    key = (os.environ.get("CG_LLM_KEY") or os.environ.get("LLM_API_KEY")
           or os.environ.get("OPENAI_API_KEY") or "").strip()
    if not key:
        return None
    url = cfg["endpoint"].rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    system = ("你是东盟热带作物病害预警助手，回答农户对这条预警的追问。\n"
              "规则：1) 系统结论只读：不改写概率、判定线、等级和日期；"
              "2) 只依据给定 case 上下文与检索片段，没有依据就说“资料里没有”；"
              "3) 不编造数字；4) 不给剂量（mg/L、倍液、稀释、每亩、ppm）；"
              "5) 中文，最多 4 句或 3 条要点；6) 引用外部资料时给出标题与链接。")
    user = (f"case 上下文: {json.dumps(ctx, ensure_ascii=False)}\n"
            f"农户追问: {question}\n"
            "直接回答，不要客套，不要重复整段结论。")
    body = json.dumps({"model": cfg.get("model") or "gpt-4o-mini",
                       "messages": [{"role": "system", "content": system},
                                    {"role": "user", "content": user}],
                       "temperature": 0.2, "max_tokens": 500}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            doc = json.loads(r.read().decode())
        text = (doc["choices"][0]["message"]["content"] or "").strip()
    except Exception:      # noqa: BLE001
        return None
    if not text or _DOSAGE.search(text):
        return None
    allowed = {float(3), float(7), float(14), float(30)}
    for tok in re.findall(r"\d+(?:\.\d+)?", json.dumps(ctx, ensure_ascii=False)):
        try:
            allowed.add(float(tok))
        except ValueError:
            pass
    if not _numbers_ok(text, allowed):
        return None
    return {"answer": text[:600], "model": cfg.get("model") or "llm"}


def _basis_line(w: dict) -> str:
    """追问回答的"依据"尾注：数字全部来自 warning_view，保证与页面一致。"""
    wn = w.get("warning") or {}
    bits = []
    if wn.get("p30_pct") is not None:
        bits.append(f"p30 {wn['p30_pct']}%")
    if wn.get("cross_day") is not None:
        bits.append(f"最早越线第 {wn['cross_day']} 天")
    if wn.get("review_date"):
        bits.append(f"复查 {wn['review_date']}")
    if wn.get("reason_zh"):
        bits.append(str(wn["reason_zh"]))
    return ("\n（依据：" + "；".join(bits) + "）") if bits else ""


def ask(case_id: str, question: str) -> dict:
    """POST /api/e2/cases/{case_id}/ask 的实现：本 case 的追问，不是外部情报。"""
    from . import warning_view
    q = (question or "").strip()[:300]
    if not q:
        raise ValueError("问题为空")
    row = cases.get(case_id)
    try:
        w = warning_view.build(case_id)
    except warning_view.WarningNotFound:
        raise KeyError(case_id)
    retrieved = _retrieve(row)
    ctx = _ask_context(w, row, retrieved)
    got = _ask_llm(ctx, q)
    basis = _basis_line(w)
    cites = _cites([{"title": r.get("title"), "url": r.get("url")}
                    for r in retrieved])
    if not cites:
        # 没有外部来源就明说，不留空（A5：citations 至少 1 条，或明确"无外部引用"）
        basis += "\n（无外部引用：本次只用系统内数据）"
    if got:
        return {"answer": got["answer"] + basis, "citations": cites,
                "fallback": False, "model": got["model"], "version": ASK_VERSION,
                "state": w.get("state")}
    return {"answer": _ask_rules(w, q) + basis, "citations": cites,
            "fallback": True, "model": "rules:warning_v2", "version": ASK_VERSION,
            "state": w.get("state")}

