# -*- coding: utf-8 -*-
"""RunContext：一次运行的唯一凭据。

所有业务记录必须带 run_id（或可经 lineage 追到 run_id）；场景/试运行/正式三套环境
在数据层用 execution_scope 隔离，查询默认排除 scenario。
"""
from __future__ import annotations

import json
import time
import uuid

from .. import packs, store
from . import resources

SCOPES = ("scenario", "staging", "operational")
TYPES = ("online", "batch", "scenario", "prediction", "full")
RUN_STATUS = ("queued", "running", "succeeded", "failed", "cancelled", "partial")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _json(v) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def open_run(pack_id: str, execution_scope: str = "scenario",
             execution_type: str = "full", actor: str = "system",
             meta: dict | None = None) -> dict:
    """创建并立即启动一次运行；版本号取自当前 active 资源。"""
    p = packs.get_pack(pack_id)
    if not p:
        raise packs.PackError("pack 不存在")
    if p["status"] != "active":
        raise packs.PackError("pack 未激活，不能创建运行")
    if execution_scope not in SCOPES:
        raise packs.PackError(f"execution_scope 必须是 {SCOPES}")
    if execution_type not in TYPES:
        raise packs.PackError(f"execution_type 必须是 {TYPES}")
    model_b = resources.active_model_bundle("recognition")
    rules = resources.active_rules()
    runtime = resources.active_runtime_config()
    meta = dict(meta or {})
    meta.setdefault("pack_version", p.get("pack_version"))
    meta.setdefault("pack_mode", p.get("mode"))
    meta.setdefault("capabilities", p.get("capabilities"))
    rid = f"run_{uuid.uuid4().hex[:16]}"
    with store.conn() as c:
        c.execute("""INSERT INTO runs(run_id,pack_id,execution_scope,execution_type,
                     model_bundle_version,rule_bundle_version,runtime_config_version,
                     status,started_at,created_by,meta_json)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  (rid, pack_id, execution_scope, execution_type,
                   (model_b or {}).get("bundle_id"),
                   resources.rule_bundle_version(rules),
                   (runtime or {}).get("version"), "running", _now(), actor, _json(meta)))
    return get_run(rid) or {}


def get_run(run_id: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if not r:
        return None
    out = dict(r)
    try:
        out["meta"] = json.loads(out.get("meta_json") or "{}")
    except Exception:
        out["meta"] = {}
    return out


def finish_run(run_id: str, status: str = "succeeded", meta: dict | None = None) -> dict:
    if status not in RUN_STATUS:
        raise packs.PackError("非法 run 状态")
    cur = get_run(run_id) or {}
    merged = {**(cur.get("meta") or {}), **(meta or {})}
    with store.conn() as c:
        c.execute("UPDATE runs SET status=?, finished_at=?, meta_json=? WHERE run_id=?",
                  (status, _now(), _json(merged), run_id))
    return get_run(run_id) or {}


def list_runs(pack_id: str | None = None, scope: str | None = None,
              limit: int = 100) -> list[dict]:
    where, args = ["1=1"], []
    if pack_id:
        where.append("pack_id=?")
        args.append(pack_id)
    if scope:
        where.append("execution_scope=?")
        args.append(scope)
    with store.conn() as c:
        rows = c.execute(f"SELECT * FROM runs WHERE {' AND '.join(where)} "
                         f"ORDER BY started_at DESC LIMIT ?", args + [limit]).fetchall()
    return [get_run(dict(r)["run_id"]) or dict(r) for r in rows]


def runs_for_pack(pack_id: str) -> list[dict]:
    return list_runs(pack_id=pack_id)


def require_run(run_id: str, scope: str | None = None) -> dict:
    r = get_run(run_id)
    if not r:
        raise packs.PackError("run 不存在")
    if scope and r["execution_scope"] != scope:
        raise packs.PackError(f"run 环境是 {r['execution_scope']}，不是 {scope}")
    return r


# ---------------------------------------------------------------- 环境隔离
def scope_sql(alias: str = "", scope: str | None = None,
              include_scenario: bool = False) -> tuple[str, list]:
    """返回 (SQL 片段, 参数)。

    默认只看非场景数据（正式 + 试运行）；显式 scope 才精确过滤。
    """
    col = f"{alias}.execution_scope" if alias else "execution_scope"
    if scope:
        if scope not in SCOPES:
            raise ValueError(f"execution_scope 必须是 {SCOPES}")
        return f"{col}=?", [scope]
    if include_scenario:
        return "1=1", []
    return f"({col} IS NULL OR {col} IN ('operational','staging'))", []


def can_publish(scope: str, role: str | None = None) -> tuple[bool, str]:
    """发布权限：场景永不对外发布；正式发布要 admin/analyst。"""
    if scope == "scenario":
        return False, "场景运行不对外发布"
    if role and role not in ("admin", "analyst"):
        return False, "只有管理员/分析员可以发布"
    return True, ""
