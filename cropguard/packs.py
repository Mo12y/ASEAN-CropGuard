# -*- coding: utf-8 -*-
"""DataPack 注册与 RunContext 最小实现（BUILD Phase 1）。

本模块只负责两件事：
1. 校验并登记一个符合 manifest 契约的数据包；
2. 为一次运行创建 run_id，绑定 pack、模型/规则/配置版本和环境。

它不导入图像、不执行识别、不生成预警；这些由后续 phase 接入。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from typing import Any

from . import store

MODES = ("scenario", "staging", "operational")
SCOPES = ("scenario", "staging", "operational")
CAPABILITIES = (
    "image_recognition", "image_labels", "field_metadata", "weather_history",
    "weather_forecast", "observations", "scenario_truth", "temporal_labels",
)
REQUIRED = ("pack_id", "pack_version", "schema_version", "name", "mode",
            "source", "license", "crop_scope", "pest_scope", "region_scope",
            "capabilities")
PACK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,79}$")


class PackError(ValueError):
    """manifest/运行参数不合法。"""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _sha(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def validate_manifest(manifest: dict) -> dict:
    """返回 {errors, warnings, normalized}；不写库。"""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(manifest, dict):
        return {"errors": ["manifest 必须是 JSON 对象"], "warnings": [], "normalized": {}}
    for key in REQUIRED:
        if key not in manifest or manifest.get(key) in (None, "", [], {}):
            errors.append(f"缺少必填字段：{key}")
    pack_id = str(manifest.get("pack_id") or "")
    if pack_id and not PACK_RE.match(pack_id):
        errors.append("pack_id 只能包含字母/数字/._-，长度 2-80")
    mode = str(manifest.get("mode") or "")
    if mode and mode not in MODES:
        errors.append(f"mode 必须是 {MODES}")
    caps = manifest.get("capabilities")
    if caps is not None and not isinstance(caps, dict):
        errors.append("capabilities 必须是对象")
        caps = {}
    if isinstance(caps, dict):
        unknown = [k for k in caps if k not in CAPABILITIES]
        if unknown:
            warnings.append("未知 capabilities：" + ",".join(unknown))
        if not any(bool(caps.get(k)) for k in CAPABILITIES):
            errors.append("capabilities 至少有一项为 true")
    for key in ("crop_scope", "pest_scope", "region_scope"):
        value = manifest.get(key)
        if value is not None and not isinstance(value, list):
            errors.append(f"{key} 必须是数组")
    normalized = {
        "pack_id": pack_id,
        "pack_version": str(manifest.get("pack_version") or ""),
        "schema_version": str(manifest.get("schema_version") or ""),
        "name": str(manifest.get("name") or ""),
        "mode": mode,
        "source": str(manifest.get("source") or ""),
        "license": str(manifest.get("license") or ""),
        "created_at": str(manifest.get("created_at") or _now()),
        "capabilities": {k: bool((caps or {}).get(k)) for k in CAPABILITIES},
        "crop_scope": list(manifest.get("crop_scope") or []),
        "pest_scope": list(manifest.get("pest_scope") or []),
        "region_scope": list(manifest.get("region_scope") or []),
        "description": str(manifest.get("description") or ""),
        "contact": str(manifest.get("contact") or ""),
        "manifest": manifest,
    }
    return {"errors": errors, "warnings": warnings, "normalized": normalized}


def register_pack(manifest: dict, actor: str = "system") -> dict:
    check = validate_manifest(manifest)
    if check["errors"]:
        raise PackError("；".join(check["errors"]))
    n = check["normalized"]
    raw = _json(n["manifest"])
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    with store.conn() as c:
        c.execute(
            """INSERT INTO packs(pack_id,pack_version,schema_version,name,mode,source,license,
                 created_at,manifest_json,manifest_sha256,capabilities_json,crop_scope_json,
                 pest_scope_json,region_scope_json,status,quality_json,activated_at,created_by)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(pack_id) DO UPDATE SET
                 pack_version=excluded.pack_version, schema_version=excluded.schema_version,
                 name=excluded.name, mode=excluded.mode, source=excluded.source,
                 license=excluded.license, created_at=excluded.created_at,
                 manifest_json=excluded.manifest_json, manifest_sha256=excluded.manifest_sha256,
                 capabilities_json=excluded.capabilities_json, crop_scope_json=excluded.crop_scope_json,
                 pest_scope_json=excluded.pest_scope_json, region_scope_json=excluded.region_scope_json,
                 status='validated', quality_json=NULL, activated_at=NULL, created_by=excluded.created_by""",
            (n["pack_id"], n["pack_version"], n["schema_version"], n["name"], n["mode"],
             n["source"], n["license"], n["created_at"], raw, digest,
             _json(n["capabilities"]), _json(n["crop_scope"]), _json(n["pest_scope"]),
             _json(n["region_scope"]), "validated", None, None, actor),
        )
    return get_pack(n["pack_id"]) or {}


def activate_pack(pack_id: str, actor: str = "system") -> dict:
    p = get_pack(pack_id)
    if not p:
        raise PackError("pack 不存在")
    if p["status"] not in ("validated", "active"):
        raise PackError(f"pack 状态不可激活：{p['status']}")
    with store.conn() as c:
        c.execute("UPDATE packs SET status='active', activated_at=? WHERE pack_id=?",
                  (_now(), pack_id))
    return get_pack(pack_id) or {}


def get_pack(pack_id: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM packs WHERE pack_id=?", (pack_id,)).fetchone()
    return _pack_row(dict(r)) if r else None


def list_packs(limit: int = 100) -> list[dict]:
    with store.conn() as c:
        rows = c.execute("SELECT * FROM packs ORDER BY created_at DESC LIMIT ?",
                         (max(1, min(int(limit), 500)),)).fetchall()
    return [_pack_row(dict(r)) for r in rows]


def _pack_row(r: dict) -> dict:
    out = dict(r)
    for key in ("manifest_json", "capabilities_json", "crop_scope_json",
                "pest_scope_json", "region_scope_json", "quality_json"):
        value = out.get(key)
        if isinstance(value, str) and value:
            try:
                out[key.replace("_json", "")] = json.loads(value)
            except Exception:
                out[key.replace("_json", "")] = None
    return out


def create_run(pack_id: str, execution_scope: str = "scenario",
               execution_type: str = "full", actor: str = "system",
               model_bundle_version: str | None = None,
               rule_bundle_version: str | None = None,
               runtime_config_version: str | None = None,
               meta: dict | None = None) -> dict:
    p = get_pack(pack_id)
    if not p:
        raise PackError("pack 不存在")
    if p["status"] != "active":
        raise PackError("pack 未激活，不能创建运行")
    if execution_scope not in SCOPES:
        raise PackError(f"execution_scope 必须是 {SCOPES}")
    if not execution_type:
        raise PackError("execution_type 不能为空")
    rid = f"run_{uuid.uuid4().hex[:20]}"
    with store.conn() as c:
        c.execute(
            """INSERT INTO runs(run_id,pack_id,execution_scope,execution_type,
                 model_bundle_version,rule_bundle_version,runtime_config_version,
                 status,started_at,created_by,meta_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (rid, pack_id, execution_scope, execution_type, model_bundle_version,
             rule_bundle_version, runtime_config_version, "queued", _now(), actor,
             _json(meta or {})),
        )
    return get_run(rid) or {}


def start_run(run_id: str) -> dict:
    with store.conn() as c:
        c.execute("UPDATE runs SET status='running' WHERE run_id=? AND status='queued'", (run_id,))
    return get_run(run_id) or {}


def finish_run(run_id: str, status: str = "succeeded", meta: dict | None = None) -> dict:
    if status not in ("succeeded", "failed", "cancelled", "partial"):
        raise PackError("非法 run 状态")
    with store.conn() as c:
        c.execute("UPDATE runs SET status=?, finished_at=?, meta_json=? WHERE run_id=?",
                  (status, _now(), _json(meta or {}), run_id))
    return get_run(run_id) or {}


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


def list_runs(pack_id: str | None = None, limit: int = 100) -> list[dict]:
    with store.conn() as c:
        if pack_id:
            rows = c.execute("SELECT * FROM runs WHERE pack_id=? ORDER BY started_at DESC LIMIT ?",
                             (pack_id, max(1, min(int(limit), 500)))).fetchall()
        else:
            rows = c.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?",
                             (max(1, min(int(limit), 500)),)).fetchall()
    return [get_run(dict(r)["run_id"]) or dict(r) for r in rows]
