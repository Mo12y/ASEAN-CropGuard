# -*- coding: utf-8 -*-
"""W6：预警生命周期（生成 → 观察 → 处置 → 复查 → 解除）。

现状与设计的关系（设计基准 §9）：
  - 旧实现只有"预警快照"：`GET /api/e2/warnings` 直接读 `diagnosis_record.risk_json`，
    没有可写的状态，也没有观察/处置记录，所以无法形成闭环；
  - 本模块把"一次诊断的风险事件"落成 `warning_record` 行（幂等），
    再用 `warning_observation / warning_action / warning_event` 记录过程；
  - 状态机写死在 `FLOW` 里，非法流转抛 `IllegalTransition`，由 API 层转 409；
  - 不重算等级、不改历史：等级取自诊断当时的 risk 快照，保证"当时为什么报"可回查。
"""
from __future__ import annotations

import json
import time

from . import schema

PENDING = "pending"
OBSERVING = "observing"
TREATED = "treated"
REVIEWED = "reviewed"
CLOSED = "closed"

STATES = (PENDING, OBSERVING, TREATED, REVIEWED, CLOSED)

#: 允许的流转；closed 是终态（复发须新建预警，不允许原地复活）
FLOW: dict[str, tuple[str, ...]] = {
    PENDING: (OBSERVING, TREATED, CLOSED),
    OBSERVING: (TREATED, CLOSED),
    TREATED: (REVIEWED, OBSERVING),
    REVIEWED: (CLOSED, OBSERVING),
    CLOSED: (),
}

STATE_LABEL = {PENDING: "待处理", OBSERVING: "观察中", TREATED: "已采取措施",
               REVIEWED: "已复查", CLOSED: "已解除"}

ACTION_TYPES = ("chemical", "cultural", "monitor", "other")


class IllegalTransition(Exception):
    def __init__(self, frm: str, to: str):
        self.frm, self.to = frm, to
        super().__init__(f"不允许从 {frm} 流转到 {to}")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def can(frm: str, to: str) -> bool:
    """纯函数：状态机判定（单测直接打这个，不依赖数据库）。"""
    return to in FLOW.get(frm, ())


def ensure_warning(diagnosis_id: int, *, conn=None, user_id: int | None = None) -> dict:
    """把一次诊断的风险快照落成预警行；已存在则直接返回（幂等）。

    等级/依据全部取自诊断当时的 risk_json，不在这里重算。
    """
    own = conn is None
    c = conn or schema.connect()
    try:
        d = c.execute("SELECT * FROM diagnosis_record WHERE id=?", (diagnosis_id,)).fetchone()
        if not d:
            raise KeyError(diagnosis_id)
        risk = json.loads(d["risk_json"] or "null") or {}
        level = risk.get("level")
        if level not in ("low", "medium", "high"):
            raise ValueError("该诊断没有产生预警（风险等级为空）")
        row = c.execute("SELECT * FROM warning_record WHERE diagnosis_id=? "
                        "ORDER BY id DESC LIMIT 1", (diagnosis_id,)).fetchone()
        if row:
            return dict(row)
        trigger = {
            "level": level,
            "r_state": risk.get("r_state"),
            "theta": risk.get("theta"),
            "f_mean": risk.get("f_mean"),
            "cross_day": risk.get("day"),
            "risk_prob": risk.get("risk_prob"),
            "threshold_scope": risk.get("threshold_scope"),
            "threshold_source": risk.get("threshold_source_ref"),
        }
        site_key = d["site_key"] or ""
        country = (risk.get("site") or {}).get("country") or ""
        # 同一对象 = 同国家+同作物+同病害+同地块（site_key）。去重窗口内的重复触发
        # 不再新建事件，避免同一地块每天生成一条一样的预警。
        dedup_key = f"{country}|{d['crop']}|{d['disease_class']}|{site_key}"
        open_row = c.execute(
            "SELECT * FROM warning_record WHERE dedup_key=? AND IFNULL(state,'')<>'closed' "
            "ORDER BY id DESC LIMIT 1", (dedup_key,)).fetchone()
        if open_row:
            if _rank(open_row["level"]) >= _rank(level):
                # 同级或更低：合并到已有事件，只在流水里留一条"重复触发"记录
                c.execute("INSERT INTO warning_event(warning_id,from_state,to_state,reason,"
                          "by_user,created_at) VALUES(?,?,?,?,?,?)",
                          (open_row["id"], open_row["state"], open_row["state"],
                           f"重复触发已合并（诊断 #{diagnosis_id}）", user_id, _now()))
                if own:
                    c.commit()
                out = dict(open_row)
                out["_action"] = "deduped"
                return out
            # 风险升级：新事件接管，旧事件关闭并写明由谁接管
            supersedes = int(open_row["id"])
        else:
            supersedes = None

        closed_row = c.execute(
            "SELECT id FROM warning_record WHERE dedup_key=? AND state='closed' "
            "ORDER BY id DESC LIMIT 1", (dedup_key,)).fetchone()
        reopens = int(closed_row["id"]) if closed_row else None

        row_vals = {
            "diagnosis_id": diagnosis_id,
            "rule_bundle_id": d["rule_bundle_id"],
            "warning_type": "risk_event",
            "warning_level": level,
            "warning_reason": json.dumps(trigger, ensure_ascii=False),
            "evidence_level": "risk_snapshot",
            "prediction_basis": "state+env",
            "generator_version": "warn-lifecycle-v2",
            "advice": risk.get("advice") or "",
            "confidence": d["confidence"],
            "threshold_version": d["theta_version"],
            "prediction_model_version": d["risk_model_version"],
            "status": "active",
            "created_at": _now(),
            "state": PENDING,
            "level": level,
            "trigger_json": json.dumps(trigger, ensure_ascii=False),
            "threshold_rule_id": risk.get("threshold_rule_id"),
            "review_due": _review_due(risk),
            "updated_at": _now(),
            "country_code": country,
            "crop": d["crop"],
            "disease": d["disease_class"],
            "site_key": site_key or None,
            "dedup_key": dedup_key,
            "supersedes_id": supersedes,
            "reopens_id": reopens,
        }
        cols = ",".join(row_vals)
        marks = ",".join(f":{k}" for k in row_vals)
        cur = c.execute(f"INSERT INTO warning_record({cols}) VALUES({marks})", row_vals)
        wid = cur.lastrowid
        reason = ("预警升级（接管 #%d）" % supersedes) if supersedes else (
            "复发（原事件 #%d 已解除）" % reopens if reopens else "预警生成")
        c.execute("INSERT INTO warning_event(warning_id,from_state,to_state,reason,"
                  "by_user,created_at) VALUES(?,NULL,?,?,?,?)",
                  (wid, PENDING, reason, user_id, _now()))
        if supersedes:
            _move(c, supersedes, CLOSED, f"风险升级，由 #{wid} 接管", user_id)
        if own:
            c.commit()
        out = dict(c.execute("SELECT * FROM warning_record WHERE id=?", (wid,)).fetchone())
        out["_action"] = ("upgraded" if supersedes else ("reopened" if reopens else "created"))
        return out
    finally:
        if own:
            c.close()


_LEVEL_RANK = {"low": 1, "medium": 2, "high": 3}


def _rank(level: str | None) -> int:
    """风险等级排序（纯函数）：未知等级按最低处理，避免 null 把升级判断带崩。"""
    return _LEVEL_RANK.get(str(level or "").lower(), 0)


def _review_due(risk: dict) -> str | None:
    days = risk.get("review_days")
    try:
        days = int(days)
    except (TypeError, ValueError):
        return None
    if days <= 0:
        return None
    from datetime import date, timedelta
    return (date.today() + timedelta(days=days)).isoformat()


def detail(warning_id: int, *, conn=None) -> dict:
    own = conn is None
    c = conn or schema.connect()
    try:
        w = c.execute("SELECT * FROM warning_record WHERE id=?", (warning_id,)).fetchone()
        if not w:
            raise KeyError(warning_id)
        w = dict(w)
        d = None
        if w.get("diagnosis_id"):
            row = c.execute("SELECT d.*, dc.disease_name FROM diagnosis_record d "
                            "LEFT JOIN disease_class dc ON dc.class_code=d.disease_class "
                            "WHERE d.id=?", (w["diagnosis_id"],)).fetchone()
            if row:
                d = dict(row)
                d["risk"] = json.loads(d.pop("risk_json") or "null")
        obs = [dict(r) for r in c.execute(
            "SELECT * FROM warning_observation WHERE warning_id=? ORDER BY obs_date,id",
            (warning_id,))]
        acts = [dict(r) for r in c.execute(
            "SELECT * FROM warning_action WHERE warning_id=? ORDER BY id", (warning_id,))]
        events = [dict(r) for r in c.execute(
            "SELECT * FROM warning_event WHERE warning_id=? ORDER BY id", (warning_id,))]
        # 追溯：阈值规则 + 诊断当时用的版本链
        rule = None
        if w.get("threshold_rule_id"):
            r = c.execute("SELECT * FROM threshold_rule WHERE id=?",
                          (w["threshold_rule_id"],)).fetchone()
            rule = dict(r) if r else None
        return {"warning": w, "state_label": STATE_LABEL.get(w.get("state"), w.get("state")),
                "allowed_next": list(FLOW.get(w.get("state") or PENDING, ())),
                "diagnosis": d, "observations": obs, "actions": acts, "events": events,
                "threshold_rule": rule,
                "trigger": json.loads(w.get("trigger_json") or "null")}
    finally:
        if own:
            c.close()


def add_observation(warning_id: int, *, obs_date: str, note: str = "",
                    image_path: str | None = None, severity: float | None = None,
                    user_id: int | None = None, conn=None) -> int:
    own = conn is None
    c = conn or schema.connect()
    try:
        _require_open(c, warning_id)
        cur = c.execute(
            "INSERT INTO warning_observation(warning_id,obs_date,image_path,severity,note,"
            "by_user,created_at) VALUES(?,?,?,?,?,?,?)",
            (warning_id, obs_date, image_path, severity, note, user_id, _now()))
        oid = int(cur.lastrowid)
        # 首次观察自动进入观察中（pending → observing），避免用户还要手点一步
        w = c.execute("SELECT state FROM warning_record WHERE id=?", (warning_id,)).fetchone()
        if w and w["state"] == PENDING:
            _move(c, warning_id, OBSERVING, "新增观察", user_id)
        if own:
            c.commit()
        return oid
    finally:
        if own:
            c.close()


def add_action(warning_id: int, *, action_type: str, content: str, taken_at: str | None = None,
               result: str | None = None, knowledge_id: int | None = None,
               user_id: int | None = None, conn=None) -> int:
    if action_type not in ACTION_TYPES:
        raise ValueError(f"未知 action_type：{action_type}")
    own = conn is None
    c = conn or schema.connect()
    try:
        _require_open(c, warning_id)
        cur = c.execute(
            "INSERT INTO warning_action(warning_id,action_type,content,taken_at,result,"
            "knowledge_id,by_user,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (warning_id, action_type, content, taken_at or _now(), result, knowledge_id,
             user_id, _now()))
        aid = int(cur.lastrowid)
        w = c.execute("SELECT state FROM warning_record WHERE id=?", (warning_id,)).fetchone()
        if w and w["state"] in (PENDING, OBSERVING):
            _move(c, warning_id, TREATED, "记录处置", user_id)
        if own:
            c.commit()
        return aid
    finally:
        if own:
            c.close()


def transition(warning_id: int, to_state: str, *, reason: str = "",
               user_id: int | None = None, conn=None) -> dict:
    if to_state not in STATES:
        raise ValueError(f"未知状态：{to_state}")
    own = conn is None
    c = conn or schema.connect()
    try:
        w = c.execute("SELECT state FROM warning_record WHERE id=?", (warning_id,)).fetchone()
        if not w:
            raise KeyError(warning_id)
        frm = w["state"] or PENDING
        if not can(frm, to_state):
            raise IllegalTransition(frm, to_state)
        _move(c, warning_id, to_state, reason or STATE_LABEL[to_state], user_id)
        if own:
            c.commit()
        return dict(c.execute("SELECT * FROM warning_record WHERE id=?",
                              (warning_id,)).fetchone())
    finally:
        if own:
            c.close()


def _require_open(c, warning_id: int) -> None:
    w = c.execute("SELECT state FROM warning_record WHERE id=?", (warning_id,)).fetchone()
    if not w:
        raise KeyError(warning_id)
    if (w["state"] or PENDING) == CLOSED:
        raise IllegalTransition(CLOSED, "edit")


def _move(c, warning_id: int, to_state: str, reason: str, user_id: int | None) -> None:
    frm = (c.execute("SELECT state FROM warning_record WHERE id=?",
                     (warning_id,)).fetchone() or {"state": None})["state"]
    extra = ""
    args: list = []
    if to_state == CLOSED:
        extra = ", closed_reason=?"
        args.append(reason)
    c.execute(f"UPDATE warning_record SET state=?, updated_at=?{extra} WHERE id=?",
              (to_state, _now(), *args, warning_id))
    c.execute("INSERT INTO warning_event(warning_id,from_state,to_state,reason,by_user,"
              "created_at) VALUES(?,?,?,?,?,?)",
              (warning_id, frm, to_state, reason, user_id, _now()))


def workbench(*, country: str | None = None, crop: str | None = None,
              level: str | None = None, state: str | None = None,
              include_closed: bool = False, limit: int = 200, conn=None) -> dict:
    """多对象风险工作台：每个对象一行（同 dedup_key 只留最新），按风险与越线时间排序。

    与"批量诊断"的分工：批量诊断回答"每张图是什么"，工作台回答"谁最该先看"。
    """
    own = conn is None
    c = conn or schema.connect()
    try:
        where = ["1=1"]
        args: list = []
        if not include_closed:
            where.append("IFNULL(w.state,'')<>'closed'")
        if country:
            where.append("w.country_code=?")
            args.append(country.upper())
        if crop:
            where.append("w.crop=?")
            args.append(crop)
        if level:
            where.append("w.level=?")
            args.append(level)
        if state:
            where.append("w.state=?")
            args.append(state)
        rows = c.execute(
            "SELECT w.*, d.site_key AS d_site, d.image_path, d.s0, "
            "dc.disease_name AS disease_name "
            "FROM warning_record w "
            "LEFT JOIN diagnosis_record d ON d.id=w.diagnosis_id "
            "LEFT JOIN disease_class dc ON dc.class_code=w.disease "
            "WHERE " + " AND ".join(where) + " ORDER BY w.id DESC", args).fetchall()
        seen: dict[str, dict] = {}
        for r in rows:
            k = r["dedup_key"] or f"diag:{r['diagnosis_id']}"
            if k in seen:            # 同对象只留最新一条（id 倒序，先到者即最新）
                continue
            trig = json.loads(r["trigger_json"] or "null") or {}
            seen[k] = {
                "warning_id": r["id"], "object_key": k,
                "country": r["country_code"] or "", "crop": r["crop"] or "",
                "disease": r["disease"] or "", "disease_name": r["disease_name"] or "",
                "site": r["d_site"] or "", "level": r["level"], "state": r["state"],
                "state_label": STATE_LABEL.get(r["state"], r["state"]),
                "r_state": trig.get("r_state"), "cross_day": trig.get("cross_day"),
                "risk_prob": trig.get("risk_prob"), "s0": r["s0"],
                "review_due": r["review_due"], "overdue": _is_overdue(r["review_due"]),
                "diagnosis_id": r["diagnosis_id"], "image_path": r["image_path"],
                "updated_at": r["updated_at"] or r["created_at"],
            }
        objs = sorted(seen.values(),
                      key=lambda o: (-_rank(o["level"]),
                                     o["cross_day"] if o["cross_day"] is not None else 999,
                                     o["object_key"]))[:limit]
        summary = {
            "objects": len(objs),
            "high": sum(1 for o in objs if o["level"] == "high"),
            "medium": sum(1 for o in objs if o["level"] == "medium"),
            "low": sum(1 for o in objs if o["level"] == "low"),
            "crossed": sum(1 for o in objs if o["r_state"] is not None and o["r_state"] >= 1),
            "expected_cross": sum(1 for o in objs
                                  if o["cross_day"] is not None and 0 < o["cross_day"]),
            "overdue": sum(1 for o in objs if o["overdue"]),
        }
        return {"summary": summary, "items": objs,
                "filters": {"country": country, "crop": crop, "level": level,
                            "state": state, "include_closed": include_closed}}
    finally:
        if own:
            c.close()


def _is_overdue(due: str | None) -> bool:
    if not due:
        return False
    return due < time.strftime("%Y-%m-%d")


def analytics(*, conn=None) -> dict:
    """按国家/作物/等级/状态聚合，供多对象工作台与 ECharts 用。"""
    own = conn is None
    c = conn or schema.connect()
    try:
        rows = [dict(r) for r in c.execute(
            "SELECT country_code,crop,level,state,COUNT(*) n FROM warning_record "
            "GROUP BY country_code,crop,level,state")]
        by_state = {s: 0 for s in STATES}
        by_level = {"low": 0, "medium": 0, "high": 0}
        for r in rows:
            by_state[r["state"] or PENDING] = by_state.get(r["state"] or PENDING, 0) + r["n"]
            if r["level"] in by_level:
                by_level[r["level"]] += r["n"]
        overdue = c.execute(
            "SELECT COUNT(*) FROM warning_record WHERE state<>'closed' AND review_due IS NOT NULL "
            "AND review_due < ?", (time.strftime("%Y-%m-%d"),)).fetchone()[0]
        return {"total": sum(by_state.values()), "by_state": by_state, "by_level": by_level,
                "overdue_review": int(overdue), "groups": rows}
    finally:
        if own:
            c.close()
