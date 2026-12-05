# -*- coding: utf-8 -*-
"""Decision Engine：Assessment/Prediction → no_warning / clue / candidate / warning。

按基线 §5.9 的顺序执行，每一步都能在返回里看到结论：
    证据资格 → 空间资格 → 时间资格 → 风险阈值 → 触发策略
    → 去重/合并 → 行动策略 → Warning

硬规则：
  - 单图只到 clue；独立观察才可能升级 current；
  - 预测只在目标窗内触发 future；气象只走 advisory，不产生 Warning；
  - 同对象/同窗口去重（warning_groups），升级取最高等级；
  - 服务端执行，前端不决定。
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import date, timedelta

from .. import kb, packs, repo, store
from . import resources, runctx

LEVEL_ORDER = {"none": 0, "info": 1, "watch": 2, "warning": 3, "urgent": 4}
TYPE_MAP = {
    "recognition_assessment": "current",
    "current_assessment": "current",
    "scenario_assessment": "current",
    "batch_assessment": "batch",
    "weather_suitability": "weather",
    "prediction_assessment": "future",
}
WARNING_TYPE_TO_COLUMN = {"current": "diagnosis", "batch": "diagnosis",
                          "future": "trend", "weather": "region_hint"}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _d(v) -> date:
    return date.fromisoformat(str(v)[:10])


def _max(a: str, b: str) -> str:
    return a if LEVEL_ORDER.get(a, 0) >= LEVEL_ORDER.get(b, 0) else b


def window_for(kind: str, target_start: str | None, target_end: str | None,
               basis_day: str) -> tuple[str, str]:
    """有效期：current 看当前窗口，future 看目标窗，weather 看未来 3 天。"""
    if kind == "future" and target_start:
        start = target_start[:10]
        end = (target_end or ( _d(start) + timedelta(days=7)).isoformat())[:10]
        return start, end
    if kind == "weather":
        return basis_day[:10], (_d(basis_day) + timedelta(days=3)).isoformat()
    return (_d(basis_day) - timedelta(days=3)).isoformat(), basis_day[:10]


def group_key(scope: str, object_key: str, crop: str | None, pest: str | None,
              start: str, end: str) -> str:
    raw = f"{scope}|{object_key}|{crop or ''}|{pest or ''}|{start}|{end}"
    import hashlib
    return "wg_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _rules(crop: str | None, pest: str | None) -> dict:
    return resources.active_rules(crop=crop, pest=pest)


def _rule_body(rules: dict, key: str) -> dict:
    return (rules.get(key) or {}).get("condition") or resources.DEFAULT_RULE.get(key, {})


def evaluate(a: dict, run: dict | None = None, rules: dict | None = None) -> dict:
    """只算不写。每个出口都带 state / reason / reasons / 有效期 / 分组键。"""
    run = run or (runctx.get_run(a.get("run_id")) if a.get("run_id") else None)
    scope_kind = TYPE_MAP.get(a.get("assessment_type") or "recognition_assessment",
                              "current")
    rules = rules or _rules(a.get("crop"), a.get("disease"))
    body = {k: _rule_body(rules, k) for k in ("evidence", "risk", "trigger", "dedup", "action")}
    reasons: list[str] = []
    level = a.get("risk_level") or "none"
    trust = a.get("trust_status") or "review"
    scope = {"field": "field", "region": "region"}.get(a.get("subject_type") or "")
    if not scope:
        scope = "plant" if (a.get("recognition_id") and not a.get("field_id")) else "field"
    object_key = a.get("field_id") or a.get("subject_id") or "unknown"
    if scope == "region":
        object_key = a.get("subject_id") or object_key
    basis = a.get("feature_cutoff") or a.get("ts") or _now()
    target_start = a.get("target_window") if scope_kind == "future" else None
    target_end = None
    out = {"assessment_id": a.get("id"), "warning_type": scope_kind, "scope": scope,
           "object_key": object_key, "level": level, "state": "no_warning",
           "reasons": reasons, "rule_version": resources.rule_bundle_version(rules),
           "formal": False, "scenario": (run or {}).get("execution_scope") == "scenario"}

    def finish(state: str, reason: str | None = None, **extra) -> dict:
        out["state"] = state
        out["reason"] = reason or state
        if state in ("clue", "warning_candidate", "warning", "advisory", "merged"):
            st, en = window_for(scope_kind, target_start, target_end, basis)
            out["valid_from"], out["valid_until"] = st, en
            out["group_id"] = group_key(scope, object_key, a.get("crop"), a.get("disease"),
                                        st, en)
        out.update(extra)
        return out

    # 1. 证据资格
    if trust != "reliable":
        reasons.append(f"trust_status={trust}：只作为线索，不发布")
        if trust in ("mismatch", "unsupported", "unable"):
            return finish("rejected", trust)
        return finish("clue" if level in ("watch", "info") else "no_warning",
                      f"trust_{trust}")
    req_trust = body["evidence"].get("require_trust") or ["reliable"]
    if trust not in req_trust:
        reasons.append("证据资格不满足 require_trust")
        return finish("rejected", "evidence_insufficient")

    # 2. 空间资格
    field_id = a.get("field_id")
    if field_id:
        with store.conn() as c:
            f = c.execute("SELECT * FROM fields WHERE field_id=?", (field_id,)).fetchone()
        if not f:
            reasons.append("地块不存在")
            return finish("rejected", "out_of_scope")
        fd = dict(f)
        province = fd.get("province")
        if run and run.get("pack_id"):
            p = packs.get_pack(run["pack_id"]) or {}
            regions = p.get("region_scope") or []
            if regions and province and province not in regions:
                reasons.append(f"地块省份 {province} 不在数据包范围 {regions}")
                return finish("rejected", "spatial_out_of_scope")
        reasons.append("空间资格通过")
    else:
        reasons.append("区域级判断，跳过地块校验")

    # 3. 时间资格
    if scope_kind == "future":
        pred_id = a.get("prediction_id")
        if not pred_id:
            reasons.append("未来预警必须来自 Prediction")
            return finish("rejected", "prediction_missing")
        with store.conn() as c:
            p = c.execute("SELECT * FROM predictions WHERE id=?", (pred_id,)).fetchone()
        if not p:
            reasons.append("预测记录不存在")
            return finish("rejected", "prediction_missing")
        pd = dict(p)
        if pd.get("target_start") and _d(pd["target_start"]) < _d(basis):
            reasons.append("目标窗已过去，预测不可再触发")
            return finish("expired", "window_not_reached")
        target_start = pd.get("target_start")
        target_end = pd.get("target_end")
        reasons.append(f"目标窗 {target_start}~{target_end}")
    else:
        if _d(basis) > date.today() + timedelta(days=1):
            reasons.append("评估时间在将来，当前窗不成立")
            return finish("expired", "window_not_reached")
        reasons.append(f"当前窗 {basis[:10]}")

    # 3.5 气象适宜性：只作提示，永不进入病害阈值分支
    if scope_kind == "weather" and body["trigger"].get("weather_only_advisory", True):
        reasons.append("气象适宜性只作提示，不生成病害预警")
        return finish("advisory" if level in ("info", "watch") else "no_warning",
                      "weather_advisory")

    # 4. 风险阈值（按等级序比较：warning_levels 收紧后，warning 自动落到线索）
    risk = body["risk"]
    warn_levels = risk.get("warning_levels") or ["warning", "urgent"]
    min_warn = min(LEVEL_ORDER.get(x, 3) for x in warn_levels)
    min_clue = min(LEVEL_ORDER.get(x, 2) for x in (risk.get("clue_levels")
                                                   or ["watch", "info"]))
    if LEVEL_ORDER.get(level, 0) >= min_warn:
        reasons.append(f"风险等级 {level} 达到预警阈值")
    elif LEVEL_ORDER.get(level, 0) >= min_clue:
        reasons.append(f"风险等级 {level} 只到线索")
        return finish("clue", "threshold_not_met")
    else:
        reasons.append("风险等级未达任何阈值")
        return finish("no_warning", "threshold_not_met")

    # 5. 触发策略
    trig = body["trigger"]
    single = bool(a.get("recognition_id")) and not a.get("prediction_id")
    if single and risk.get("single_image_warning_cap") == "clue":
        with store.conn() as c:
            # 只看 cutoff 前 7 天内的独立观察：不能用未来观测给当前判断背书
            obs = c.execute(
                """SELECT COUNT(*) FROM observations WHERE field_id=?
                   AND substr(COALESCE(observed_at,ts),1,10) BETWEEN ? AND ?""",
                (field_id, (_d(basis) - timedelta(days=7)).isoformat(),
                 _d(basis).isoformat())).fetchone()[0]
        if not obs:
            reasons.append("单图无独立观察：最高只到线索")
            return finish("clue", "single_image_only")
        reasons.append(f"有 {obs} 条独立观察，允许升级")

    # 6. 资格 → candidate / warning
    qual = (a.get("qualification") or "unvalidated").strip()
    formal_ok = (qual in (body["evidence"].get("formal_qualifications") or ["validated"])
                 and not out["scenario"])
    reasons.append(f"资格 {qual}" + ("，可发布" if formal_ok else "，只进候选"))
    return finish("warning" if formal_ok else "warning_candidate",
                  "qualified" if formal_ok else "review_required",
                  formal=formal_ok)


def apply(assessment_id: str, actor: str = "system", role: str | None = None) -> dict:
    """执行决策：必要时创建/合并 Warning，并把结论写回评估。"""
    a = repo.get_assessment(assessment_id)
    if not a:
        raise ValueError("评估不存在")
    run = runctx.get_run(a["run_id"]) if a.get("run_id") else None
    decision = evaluate(a, run)
    out = {**decision, "assessment_id": assessment_id, "warning_id": None}
    if decision["state"] == "advisory":
        # 气象适宜性只作提示，不产生任何 Warning 行
        return out
    if decision["state"] not in ("clue", "warning_candidate", "warning"):
        return out
    # 兼容既有口径：warnings 表只存 warning/urgent；watch/info 的线索留在评估里
    if LEVEL_ORDER.get(decision.get("level"), 0) < LEVEL_ORDER["warning"]:
        out["stored"] = False
        return out

    if decision.get("scenario") and not runctx.can_publish("scenario", role)[0]:
        # 场景内允许走完整生命周期，但不发布
        out["publish_blocked"] = runctx.can_publish("scenario", role)[1]

    rules = _rules(a.get("crop"), a.get("disease"))
    body = _rule_body(rules, "action")
    level = decision["level"]
    hours = (body.get("deadline_hours") or {}).get(level, 48)
    start, end = decision["valid_from"], decision["valid_until"]
    gid = decision["group_id"]
    ts = _now()

    with store.conn() as c:
        grp = c.execute("""SELECT * FROM warning_groups WHERE group_id=?""", (gid,)).fetchone()
        existing = c.execute(
            """SELECT * FROM warnings WHERE warning_group_id=?
               AND status IN ('pending','acknowledged','disposed')
               ORDER BY ts DESC LIMIT 1""", (gid,)).fetchone()
        if not grp:
            c.execute("""INSERT INTO warning_groups(group_id,scope,object_key,crop,pest_id,
                         window_from,window_to,status,created_at,updated_at)
                         VALUES(?,?,?,?,?,?,?,?,?,?)""",
                      (gid, decision["scope"], decision["object_key"], a.get("crop"),
                       a.get("disease"), start, end, "open", ts, ts))
        if existing:
            w = dict(existing)
            if LEVEL_ORDER.get(level, 0) > LEVEL_ORDER.get(w.get("level"), 0):
                c.execute("UPDATE warnings SET level=?,updated_ts=? WHERE id=?",
                          (level, ts, w["id"]))
                c.execute("""INSERT INTO warning_events(ts,warning_id,action,actor,
                             from_status,to_status,detail) VALUES(?,?,?,?,?,?,?)""",
                          (ts, w["id"], "upgrade", actor, w.get("level"), level,
                           json.dumps({"group_id": gid}, ensure_ascii=False)))
            else:
                c.execute("UPDATE warnings SET trigger_count=trigger_count+1,"
                          "last_trigger_ts=?,updated_ts=? WHERE id=?", (ts, ts, w["id"]))
            out["warning_id"] = w["id"]
            out["state"] = "merged"
            out["merged_into"] = w["id"]
            c.execute("UPDATE warning_groups SET updated_at=? WHERE group_id=?", (ts, gid))
    if out["state"] == "merged":
        repo.link_assessment_warning(assessment_id, out["warning_id"])
        return out

    qual = ("simulation" if decision.get("scenario")
            else "validated" if decision.get("formal") else "unvalidated")
    op = ("simulation" if decision.get("scenario")
          else "active" if decision.get("formal") else "review_required")
    reason = ("场景运行：环境隔离内完整生命周期，不进入正式队列"
              if decision.get("scenario") else
              "人工核查与独立证据齐备" if decision.get("formal")
              else "尚未取得独立证据或人工核查")
    kb_entry = kb.get(a.get("crop") or "", a.get("disease") or "") or {}
    actions = kb_entry.get("actions") or ["田间核查病斑扩展范围", "记录处置结果并复查"]
    action = {"actions": list(actions)[:3], "role": (body.get("roles") or ["field"])[0],
              "level": level, "deadline_hours": hours,
              "deadline_ts": (_d(ts) + timedelta(hours=hours)).isoformat() + "T00:00:00"}
    fd = {}
    if a.get("field_id"):
        with store.conn() as c:
            fr = c.execute("SELECT * FROM fields WHERE field_id=?",
                           (a["field_id"],)).fetchone()
        fd = dict(fr) if fr else {}
    pack = packs.get_pack(a.get("pack_id")) if a.get("pack_id") else {}
    disease = (a.get("disease") or (a.get("pest_id"))
               or ((pack or {}).get("pest_scope") or [None])[0] or "unknown")
    crop = a.get("crop") or fd.get("crop") or "unknown"
    wid = repo.add_warning({
        "ts": ts, "type": WARNING_TYPE_TO_COLUMN[decision["warning_type"]],
        "scope": decision["scope"], "level": level,
        "source": "decision_engine",
        "crop": crop, "province": fd.get("province"),
        "county": fd.get("county"), "field_id": a.get("field_id"),
        "disease": disease, "confidence": a.get("confidence"),
        "probability": a.get("confidence") if decision["warning_type"] == "future" else None,
        "model_version": a.get("model_version"),
        "data_version": a.get("method_version"),
        "evidence": {"decision": decision, "score": a.get("risk_score"),
                     "assessment_type": a.get("assessment_type")},
        "drivers": [{"key": "risk_level", "label": "风险等级", "value": level},
                    {"key": "method", "label": "评估方法", "value": a.get("method_type")}],
        "action": action, "deadline_hint": f"{hours} 小时内",
        "actor": actor, "assessment_id": assessment_id,
        "assessment_refs": [assessment_id],
        "evidence_refs": {"assessment_id": assessment_id,
                          "feature_snapshot_id": a.get("feature_snapshot_id"),
                          "prediction_id": a.get("prediction_id")},
        "qualification": qual, "operational_status": op,
        "operational_status_reason": reason,
        "risk_time_basis": ("forecast" if decision["warning_type"] == "future"
                            else "current"),
        "run_id": a.get("run_id"), "pack_id": a.get("pack_id"),
        "execution_scope": a.get("execution_scope") or "operational",
        "warning_group_id": gid, "warning_type": decision["warning_type"],
        "source_assessment_id": assessment_id,
        "prediction_id": a.get("prediction_id"),
        "valid_from": start, "valid_until": end,
        "lifecycle_state": ("confirmed" if decision.get("formal") else
                            "candidate" if decision["state"] == "warning_candidate"
                            else "clue"),
        "rule_bundle_version": decision.get("rule_version"),
    })
    repo.link_assessment_warning(assessment_id, wid)
    with store.conn() as c:
        c.execute("INSERT INTO data_lineage(lineage_id,run_id,from_type,from_id,to_type,"
                  "to_id,relation,created_at) VALUES(?,?,?,?,?,?,?,?)",
                  (f"lin_{uuid.uuid4().hex[:12]}", a.get("run_id"), "assessment",
                   assessment_id, "warning", wid, "decided", ts))
    out["warning_id"] = wid
    return out


def decide_pending(run_id: str, actor: str = "system", limit: int = 200) -> dict:
    """对一个 run 下所有未决策评估执行决策（幂等：已绑定 warning 的跳过）。"""
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT id FROM assessments WHERE run_id=? AND warning_id IS NULL
               ORDER BY ts LIMIT ?""", (run_id, limit))]
    out = {"run_id": run_id, "decisions": [], "n": 0}
    for r in rows:
        d = apply(r["id"], actor)
        out["decisions"].append(d)
        out["n"] += 1
    return out
