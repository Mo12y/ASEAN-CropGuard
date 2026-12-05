# -*- coding: utf-8 -*-
"""case 契约：一个 case 一行，八态状态机（SYSTEM_REINTEGRATION_PLAN §3）。

注意：CASE 是 SQLite 保留字，表名在 SQL 里必须写成 "case"（双引号），否则建表直接语法错。
本模块只管"建一行、推一个状态、读写本行字段"；业务模块各自只写自己那一段。
"""
from __future__ import annotations

import json
import time
import uuid

from . import schema

STATES = ("received", "recognized", "featured", "forecasted",
          "decided", "notified", "observed", "closed")

ALLOWED = {
    "received": ("recognized",),
    "recognized": ("featured", "closed"),
    "featured": ("forecasted", "closed"),
    "forecasted": ("decided", "closed"),
    "decided": ("notified", "observed", "closed"),
    "notified": ("observed", "closed"),
    "observed": ("closed",),
    "closed": (),
}

TBL = '"case"'

# 允许通过 create/update_fields 写入的列（白名单，避免拼 SQL 时被注入）
_WRITABLE = {
    "image_sha", "t0", "site_key", "lat", "lon", "crop", "disease", "s0",
    "theta_class_p75", "theta_decision", "theta_unit", "theta_rule_ref", "ratio",
    "features_json", "feature_version", "p3", "p7", "p14", "p30", "p_star",
    "p_star_horizon", "calibrator_version", "lead_days", "spray_window_start",
    "spray_window_end", "risk_index", "level", "drivers_json", "curve_json",
    "severity_json",
    "path", "error_code", "uncertain", "version_vector_json",
}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def create(source: str, case_id: str | None = None, **fields) -> str:
    """新建一个 case，state=received；未知字段直接报错，避免写空列。"""
    if source not in ("single", "pack", "scheduled"):
        raise ValueError(f"未知 source：{source}")
    bad = set(fields) - _WRITABLE
    if bad:
        raise ValueError(f"case 不支持这些字段：{sorted(bad)}")
    cid = case_id or "c" + uuid.uuid4().hex[:16]
    with schema.connect() as c:
        cols = ["case_id", "source", "state", "created_at", "updated_at", *fields]
        vals = [cid, source, "received", _now(), _now(), *fields.values()]
        c.execute(f"INSERT INTO {TBL}({','.join(cols)}) "
                  f"VALUES({','.join('?' * len(cols))})", vals)
        c.execute("INSERT INTO case_event(case_id,from_state,to_state,actor,created_at) "
                  "VALUES(?,?,?,?,?)", (cid, None, "received", "system", _now()))
        c.commit()
    return cid


def get(case_id: str) -> dict:
    with schema.connect() as c:
        r = c.execute(f"SELECT * FROM {TBL} WHERE case_id=?", (case_id,)).fetchone()
    if not r:
        raise KeyError(case_id)
    return dict(r)


def advance(case_id: str, to_state: str, actor: str = "system",
            detail: dict | None = None) -> dict:
    """按状态机推进；非法流转抛 ValueError（不回退、不猜测）。"""
    row = get(case_id)
    if to_state not in ALLOWED.get(row["state"], ()):
        raise ValueError(f"illegal transition {row['state']} -> {to_state}")
    with schema.connect() as c:
        c.execute(f"UPDATE {TBL} SET state=?,updated_at=? WHERE case_id=?",
                  (to_state, _now(), case_id))
        c.execute("INSERT INTO case_event(case_id,from_state,to_state,actor,detail_json,"
                  "created_at) VALUES(?,?,?,?,?,?)",
                  (case_id, row["state"], to_state, actor,
                   json.dumps(detail, ensure_ascii=False) if detail else None, _now()))
        c.commit()
    return get(case_id)


def update_fields(case_id: str, **fields) -> dict:
    """只更新本行字段，不改 state；白名单外的列抛错。"""
    bad = set(fields) - _WRITABLE
    if bad:
        raise ValueError(f"case 不支持这些字段：{sorted(bad)}")
    if not fields:
        return get(case_id)
    sets = ", ".join(f"{k}=?" for k in fields)
    with schema.connect() as c:
        c.execute(f"UPDATE {TBL} SET {sets}, updated_at=? WHERE case_id=?",
                  [*fields.values(), _now(), case_id])
        c.commit()
    return get(case_id)


def list_open(limit: int = 500) -> list[dict]:
    """所有未关闭的 case（daily 重算的输入）。"""
    with schema.connect() as c:
        rows = c.execute(
            f"SELECT * FROM {TBL} WHERE state<>'closed' ORDER BY created_at LIMIT ?",
            (int(limit),)).fetchall()
    return [dict(r) for r in rows]


def events(case_id: str) -> list[dict]:
    with schema.connect() as c:
        rows = c.execute("SELECT * FROM case_event WHERE case_id=? ORDER BY id",
                         (case_id,)).fetchall()
    return [dict(r) for r in rows]
