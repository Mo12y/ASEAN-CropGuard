# -*- coding: utf-8 -*-
"""Warning 生命周期状态机 + 观察/处置 + 追溯。

状态（基线 §5.10）：
    clue → candidate → confirmed → published → in_progress
         → pending_review → closed
    可 rejected / cancelled / expired / reopened

兼容：`warnings.status` 仍是旧的四态投影（pending/acknowledged/disposed/closed），
`lifecycle_state` 才是完整状态；两者由 `project_status()` 保证一致。
场景记录允许走完整生命周期，但永远 formal=0、不能 publish。
"""
from __future__ import annotations

import json
import time
import uuid

from .. import qualification, repo, store
from . import runctx

STATES = ("clue", "candidate", "confirmed", "published", "in_progress",
          "pending_review", "closed", "rejected", "cancelled", "expired", "reopened")
TRANSITIONS = {
    "clue": ("candidate", "rejected", "expired"),
    "candidate": ("confirmed", "rejected", "expired"),
    # 处置可以在对外发布前开始；published 表示对外通告，是独立动作
    "confirmed": ("published", "in_progress", "cancelled", "expired"),
    "published": ("in_progress", "cancelled", "expired"),
    "in_progress": ("pending_review", "cancelled"),
    "pending_review": ("closed", "reopened"),
    "closed": ("reopened",),
    "rejected": ("reopened",),
    "cancelled": ("reopened",),
    "expired": ("reopened",),
    "reopened": ("in_progress", "candidate"),
}
STATUS_PROJECTION = {
    "clue": "pending", "candidate": "pending",
    "confirmed": "acknowledged", "published": "acknowledged",
    "in_progress": "acknowledged", "reopened": "pending",
    "pending_review": "disposed",
    "closed": "closed", "rejected": "closed", "cancelled": "closed",
    "expired": "closed",
}
LABELS = {"clue": "线索", "candidate": "候选", "confirmed": "已确认",
          "published": "已发布", "in_progress": "处置中",
          "pending_review": "待复核", "closed": "已关闭", "rejected": "已否决",
          "cancelled": "已取消", "expired": "已过期", "reopened": "已重启"}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def project_status(state: str) -> str:
    return STATUS_PROJECTION.get(state, "pending")


def current_state(w: dict) -> str:
    st = (w.get("lifecycle_state") or "").strip()
    if st in STATES:
        return st
    return {"pending": "clue", "acknowledged": "in_progress",
            "disposed": "pending_review", "closed": "closed"}.get(
        w.get("status") or "", "clue")


def allowed(w: dict) -> list[str]:
    return list(TRANSITIONS.get(current_state(w), ()))


def transition(warning_id: str, to_state: str, actor: str = "system",
               note: str | None = None, outcome: str | None = None,
               role: str | None = None) -> dict:
    if to_state not in STATES:
        raise ValueError(f"未知状态：{to_state}")
    w = repo.get_warning(warning_id)
    if not w:
        raise ValueError("预警不存在")
    frm = current_state(w)
    if to_state not in TRANSITIONS.get(frm, ()):
        raise ValueError(f"不允许 {frm} → {to_state}")
    if to_state == "closed" and not (outcome or w.get("outcome")):
        raise ValueError("关闭必须有 outcome")
    if to_state == "published":
        ok, why = runctx.can_publish(w.get("execution_scope") or "operational", role)
        if not ok:
            raise PermissionError(why)
        if not w.get("formal"):
            raise PermissionError("未取得正式资格的记录不能发布")
    if (w.get("execution_scope") or "") == "scenario" and to_state in ("published",
                                                                       "cancelled"):
        # 场景可以走到 confirmed/in_progress/pending_review/closed，但不发布、不取消真实队列
        if to_state == "published":
            raise PermissionError("场景记录不对外发布")
    ts = _now()
    status = project_status(to_state)
    with store.conn() as c:
        c.execute("""UPDATE warnings SET lifecycle_state=?, status=?, updated_ts=?
                     WHERE id=?""", (to_state, status, ts, warning_id))
        if to_state == "closed":
            c.execute("""UPDATE warnings SET close_by=?, close_ts=?, outcome=?,
                         outcome_note=? WHERE id=?""",
                      (actor, ts, outcome or w.get("outcome"), note, warning_id))
        c.execute("""INSERT INTO warning_events(ts,warning_id,action,actor,from_status,
                     to_status,detail) VALUES(?,?,?,?,?,?,?)""",
                  (ts, warning_id, to_state, actor, frm, to_state,
                   json.dumps({"note": note, "status": status,
                               "outcome": outcome}, ensure_ascii=False)))
    return {"warning_id": warning_id, "from": frm, "to": to_state,
            "status": status, "allowed_next": list(TRANSITIONS.get(to_state, ()))}


def history(warning_id: str) -> list[dict]:
    rows = repo.warning_events(warning_id)
    for r in rows:
        detail = r.get("detail")
        if isinstance(detail, str):
            try:
                r["detail"] = json.loads(detail)
            except Exception:
                r["detail"] = {}
    return rows


# ---------------------------------------------------------------- 观察 / 处置
def record_observation(run_id: str | None, field_id: str | None, crop: str,
                       disease: str, severity: str, actor: str,
                       observed_at: str | None = None, note: str = "",
                       evidence_ref: str | None = None,
                       environment: str | None = None) -> dict:
    """独立观察：不依赖 Warning，可先可后；写入后触发该地块的重新评估。"""
    if severity not in ("healthy", "mild", "moderate", "severe"):
        raise ValueError("severity 必须是 healthy/mild/moderate/severe")
    run = runctx.get_run(run_id) if run_id else None
    oid = "O-" + uuid.uuid4().hex[:12]
    ts = observed_at or _now()
    province = county = None
    if field_id:
        with store.conn() as c0:
            fr = c0.execute("SELECT province,county FROM fields WHERE field_id=?",
                            (field_id,)).fetchone()
        if fr:
            province, county = fr[0], fr[1]
    with store.conn() as c:
        c.execute("""INSERT INTO observations(id,ts,record_id,region,crop,disease,disease_zh,
                     week,source,note,actor,created_ts,field_id,county,confidence,triage,
                     warning_id,assessment_id,qualification,run_id,pack_id,execution_scope,
                     severity,observed_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (oid, ts, None, province or "unknown", crop, disease, None, ts[:10],
                   "field_entry", note or "", actor, _now(), field_id, county, None, None,
                   None, None,
                   "validated", run_id, (run or {}).get("pack_id"),
                   environment or (run or {}).get("execution_scope") or "operational",
                   severity, ts))
        c.execute("""INSERT INTO data_lineage(lineage_id,run_id,from_type,from_id,to_type,
                     to_id,relation,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                  (f"lin_{uuid.uuid4().hex[:12]}", run_id, "observation", oid,
                   "field", field_id, "observed_at", _now()))
    return {"observation_id": oid, "field_id": field_id, "severity": severity,
            "observed_at": ts}


def reassess_after_observation(observation: dict, actor: str = "system") -> dict | None:
    """观察到达后重跑当前评估；只生成新的 Assessment，不改历史结论。"""
    from . import assessment
    run_id = observation.get("run_id")
    if not run_id:
        with store.conn() as c:
            r = c.execute("""SELECT run_id FROM runs WHERE execution_scope=? AND status='running'
                             ORDER BY started_at DESC LIMIT 1""",
                          (observation.get("environment") or "operational",)).fetchone()
        run_id = r[0] if r else None
    if not run_id:
        return None
    out = assessment.assess_current(run_id, cutoff=observation["observed_at"][:10],
                                    actor=actor)
    return out


def add_disposition(warning_id: str, action: str, outcome: str | None, actor: str,
                    note: str = "", assessment_id: str | None = None) -> dict:
    """处置记录：只记录行动，不改任何风险字段；关闭仍要单独走状态机。"""
    w = repo.get_warning(warning_id)
    if not w:
        raise ValueError("预警不存在")
    did = repo.add_disposition({
        "warning_id": warning_id, "action": action, "outcome": outcome,
        "note": note, "actor": actor, "assessment_id": assessment_id,
    })
    with store.conn() as c:
        c.execute("""INSERT INTO data_lineage(lineage_id,run_id,from_type,from_id,to_type,
                     to_id,relation,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                  (f"lin_{uuid.uuid4().hex[:12]}", w.get("run_id"), "disposition", did,
                   "warning", warning_id, "disposed_by", _now()))
    return repo.list_dispositions(warning_id=warning_id, limit=1)[0]
