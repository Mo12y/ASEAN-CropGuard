# -*- coding: utf-8 -*-
"""四类资源：DataPack（packs.py）、ModelBundle、RuleBundle、RuntimeConfig。

版本规则（与基线 §4 一致）：
  - 训练/新增只写 candidate，不覆盖 active；
  - 发布 = 切换 active 指针，旧版本保留；
  - 回滚只改指针，不改历史记录里的版本号；
  - 规则是结构化 JSON + 执行器，不散落在 if/else 里。
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from .. import store

MODEL_TYPES = ("recognition", "severity", "prediction")
RULE_TYPES = ("evidence", "risk", "trigger", "action", "dedup")
BUNDLE_STATUS = ("candidate", "active", "retired")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _json(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def _loads(raw, default):
    try:
        return json.loads(raw) if raw else default
    except Exception:
        return default


# ---------------------------------------------------------------- ModelBundle
def register_model_bundle(b: dict, actor: str = "system") -> dict:
    mtype = (b.get("model_type") or "").strip()
    if mtype not in MODEL_TYPES:
        raise ValueError(f"model_type 必须是 {MODEL_TYPES}")
    bid = b.get("bundle_id") or f"mb_{mtype}_{uuid.uuid4().hex[:12]}"
    row = {
        "bundle_id": bid,
        "crop_id": b.get("crop_id"),
        "model_type": mtype,
        "architecture": b.get("architecture") or "",
        "weights_path": b.get("weights_path") or "",
        "class_mapping_json": _json(b.get("class_mapping") or {}),
        "preprocessing_json": _json(b.get("preprocessing") or {}),
        "calibration_json": _json(b.get("calibration") or {}),
        "metrics_json": _json(b.get("metrics") or {}),
        "status": "candidate",
        "created_at": _now(),
        "activated_at": None,
        "created_by": actor,
    }
    with store.conn() as c:
        c.execute("""INSERT INTO model_bundles(bundle_id,crop_id,model_type,architecture,
                     weights_path,class_mapping_json,preprocessing_json,calibration_json,
                     metrics_json,status,created_at,activated_at,created_by)
                     VALUES(:bundle_id,:crop_id,:model_type,:architecture,:weights_path,
                     :class_mapping_json,:preprocessing_json,:calibration_json,
                     :metrics_json,:status,:created_at,:activated_at,:created_by)""", row)
    return get_model_bundle(bid) or {}


def activate_model_bundle(bundle_id: str) -> dict:
    b = get_model_bundle(bundle_id)
    if not b:
        raise ValueError("bundle 不存在")
    with store.conn() as c:
        c.execute("""UPDATE model_bundles SET status='retired'
                     WHERE model_type=? AND COALESCE(crop_id,'')=COALESCE(?,'')
                     AND status='active' AND bundle_id!=?""",
                  (b["model_type"], b.get("crop_id"), bundle_id))
        c.execute("UPDATE model_bundles SET status='active', activated_at=? WHERE bundle_id=?",
                  (_now(), bundle_id))
    return get_model_bundle(bundle_id) or {}


def get_model_bundle(bundle_id: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM model_bundles WHERE bundle_id=?", (bundle_id,)).fetchone()
    return _model_row(dict(r)) if r else None


def active_model_bundle(model_type: str, crop_id: str | None = None) -> dict | None:
    with store.conn() as c:
        r = c.execute("""SELECT * FROM model_bundles WHERE model_type=? AND status='active'
                         AND (crop_id=? OR crop_id IS NULL OR ? IS NULL)
                         ORDER BY (crop_id IS NOT NULL) DESC, activated_at DESC LIMIT 1""",
                      (model_type, crop_id, crop_id)).fetchone()
    return _model_row(dict(r)) if r else None


def list_model_bundles(model_type: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM model_bundles", []
    if model_type:
        sql += " WHERE model_type=?"
        args.append(model_type)
    with store.conn() as c:
        return [_model_row(dict(r)) for r in c.execute(sql + " ORDER BY created_at DESC", args)]


def _model_row(r: dict) -> dict:
    out = dict(r)
    for k in ("class_mapping", "preprocessing", "calibration", "metrics"):
        out[k] = _loads(out.pop(k + "_json", None), {})
    return out


# ---------------------------------------------------------------- RuleBundle
def register_rule_bundle(b: dict, actor: str = "system") -> dict:
    rtype = (b.get("rule_type") or "").strip()
    if rtype not in RULE_TYPES:
        raise ValueError(f"rule_type 必须是 {RULE_TYPES}")
    bid = b.get("bundle_id") or f"rb_{rtype}_{b.get('version') or uuid.uuid4().hex[:8]}"
    row = {
        "bundle_id": bid, "crop_id": b.get("crop_id"), "pest_id": b.get("pest_id"),
        "rule_type": rtype, "version": b.get("version") or "v1",
        "condition_json": _json(b.get("condition") or {}),
        "threshold_json": _json(b.get("threshold") or {}),
        "scope_json": _json(b.get("scope") or {}),
        "effective_from": b.get("effective_from"), "effective_to": b.get("effective_to"),
        "status": b.get("status") if b.get("status") in BUNDLE_STATUS else "active",
        "created_at": _now(), "created_by": actor,
    }
    with store.conn() as c:
        c.execute("""INSERT INTO rule_bundles(bundle_id,crop_id,pest_id,rule_type,version,
                     condition_json,threshold_json,scope_json,effective_from,effective_to,
                     status,created_at,created_by)
                     VALUES(:bundle_id,:crop_id,:pest_id,:rule_type,:version,
                     :condition_json,:threshold_json,:scope_json,:effective_from,
                     :effective_to,:status,:created_at,:created_by)""", row)
    return get_rule_bundle(bid) or {}


def get_rule_bundle(bundle_id: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM rule_bundles WHERE bundle_id=?", (bundle_id,)).fetchone()
    return _rule_row(dict(r)) if r else None


def list_rule_bundles(rule_type: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM rule_bundles", []
    if rule_type:
        sql += " WHERE rule_type=?"
        args.append(rule_type)
    with store.conn() as c:
        return [_rule_row(dict(r)) for r in c.execute(sql + " ORDER BY created_at DESC", args)]


def active_rules(crop: str | None = None, pest: str | None = None) -> dict:
    """取当前生效规则：crop/pest 专用优先，其次通用；每类一条，保留版本号。"""
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM rule_bundles WHERE status='active' "
            "ORDER BY created_at DESC, rowid DESC")]
    picked: dict[str, dict] = {}
    for r in rows:
        row = _rule_row(r)
        key = row["rule_type"]
        spec = (row.get("crop_id") or "", row.get("pest_id") or "")
        best = picked.get(key)
        if best is None:
            picked[key] = row
            continue
        bspec = (best.get("crop_id") or "", best.get("pest_id") or "")
        # 越具体越优先：同 crop 同 pest > 同 crop > 通用
        score = lambda s: (bool(s[0]) and s[0] == crop) + (bool(s[1]) and s[1] == pest)
        if score(spec) > score(bspec):
            picked[key] = row
    return picked


def rule_bundle_version(picked: dict | None) -> str:
    picked = picked or {}
    return "|".join(f"{k}:{v.get('version')}" for k, v in sorted(picked.items())) or "none"


def _rule_row(r: dict) -> dict:
    out = dict(r)
    for k in ("condition", "threshold", "scope"):
        out[k] = _loads(out.pop(k + "_json", None), {})
    return out


# ---------------------------------------------------------------- RuntimeConfig
DEFAULT_RUNTIME = {
    "crops": ["rice", "durian", "dragonfruit"],
    "regions": ["long_an_vn", "tien_giang_vn", "dong_thap_vn", "can_tho_vn",
                "phnom_penh_kh", "battambang_kh", "chiang_mai_th", "khon_kaen_th"],
    "timezone": "Asia/Ho_Chi_Minh",
    "prediction_horizon_days": 7,
    "feature_windows_days": [3, 7, 14],
    "task_concurrency": 2,
    "task_max_attempts": 2,
    "publish_roles": ["admin", "analyst"],
    "scenario_publication": False,
}


def ensure_runtime_config(actor: str = "system") -> dict:
    with store.conn() as c:
        r = c.execute("SELECT * FROM runtime_configs WHERE status='active' "
                      "ORDER BY created_at DESC LIMIT 1").fetchone()
    if r:
        return _runtime_row(dict(r))
    return register_runtime_config({"version": "rc-v1", "name": "默认运行配置",
                                    "config": DEFAULT_RUNTIME}, actor)


def register_runtime_config(cfg: dict, actor: str = "system") -> dict:
    cid = cfg.get("config_id") or f"rc_{uuid.uuid4().hex[:10]}"
    row = {"config_id": cid, "version": cfg.get("version") or "rc-v1",
           "name": cfg.get("name") or "", "config_json": _json(cfg.get("config") or {}),
           "status": "active", "created_at": _now(), "created_by": actor}
    with store.conn() as c:
        c.execute("""INSERT INTO runtime_configs(config_id,version,name,config_json,
                     status,created_at,created_by)
                     VALUES(:config_id,:version,:name,:config_json,:status,:created_at,
                     :created_by)""", row)
    return get_runtime_config(cid) or {}


def get_runtime_config(cid: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM runtime_configs WHERE config_id=?", (cid,)).fetchone()
    return _runtime_row(dict(r)) if r else None


def active_runtime_config() -> dict:
    return ensure_runtime_config()


def _runtime_row(r: dict) -> dict:
    out = dict(r)
    out["config"] = _loads(out.pop("config_json", None), {})
    return out


# ---------------------------------------------------------------- 默认规则种子
DEFAULT_RULE = {
    "evidence": {
        "require_trust": ["reliable"],
        "formal_qualifications": ["validated"],
        "single_image_max_state": "clue",
        "hint": "单图/未核实只到线索；正式预警必须 validated + active",
    },
    "risk": {
        "clue_levels": ["watch", "info"],
        "warning_levels": ["warning", "urgent"],
        "urgent_levels": ["urgent"],
        "single_image_warning_cap": "clue",
    },
    "trigger": {
        "current_min_evidence": 1,
        "future_requires_prediction": True,
        "weather_only_advisory": True,
        "min_horizon_days": 1,
    },
    "dedup": {"window_days": 7, "merge": "max_level", "reopen_after_days": 14},
    "action": {
        "template": "scout",
        "deadline_hours": {"urgent": 24, "warning": 48, "watch": 96, "info": 168},
        "roles": ["field"],
    },
}
DEFAULT_RULE_VERSION = "rules-v1"


def ensure_default_rules(actor: str = "system") -> dict:
    """首次启动写一套通用规则（幂等：同版本已存在就不写）。"""
    existing = {r["rule_type"]: r for r in list_rule_bundles()}
    created = {}
    for rtype, body in DEFAULT_RULE.items():
        if rtype in existing:
            created[rtype] = existing[rtype]["bundle_id"]
            continue
        b = register_rule_bundle({"rule_type": rtype, "version": DEFAULT_RULE_VERSION,
                                 "condition": body}, actor)
        created[rtype] = b["bundle_id"]
    ensure_runtime_config(actor)
    return created


# ---------------------------------------------------------------- 默认模型 Bundle
def ensure_default_models(actor: str = "system") -> dict:
    """把仓库里已训练完成的模型登记成 active bundle（幂等，不重训）。"""
    from .. import config, registry
    out = {}
    metrics_by_crop = {}
    for crop in ("rice", "durian"):
        p = config.ROOT / "reports_v3" / f"metrics_{crop}.json"
        if p.exists():
            try:
                metrics_by_crop[crop] = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                metrics_by_crop[crop] = {}
    for crop in ("rice", "durian"):
        if active_model_bundle("recognition", crop):
            out[crop] = active_model_bundle("recognition", crop)["bundle_id"]
            continue
        weights = config.ROOT / "models_v2" / crop / "model.pt"
        if not weights.exists():
            continue
        b = register_model_bundle({
            "model_type": "recognition", "crop_id": crop, "architecture": "resnet18",
            "weights_path": str(weights.relative_to(config.ROOT)).replace("\\", "/"),
            "metrics": metrics_by_crop.get(crop, {}),
            "calibration": {"method": "temperature", "dir": f"models_v3/calib/{crop}"},
            "preprocessing": {"resize": 256, "crop": 224, "norm": "imagenet"},
            "class_mapping": {"source": f"models_v2/{crop}"},
        }, actor=actor)
        activate_model_bundle(b["bundle_id"])
        out[crop] = b["bundle_id"]
    # 严重度：只有 rice 有产物
    if not active_model_bundle("severity", "rice"):
        w = config.ROOT / "models_v3" / "severity" / "rice" / "model_ts.pt"
        if w.exists():
            meta = {}
            mp = w.parent / "metrics.json"
            if mp.exists():
                try:
                    meta = json.loads(mp.read_text(encoding="utf-8")).get("test") or {}
                except Exception:
                    meta = {}
            b = register_model_bundle({
                "model_type": "severity", "crop_id": "rice", "architecture": "resnet18",
                "weights_path": str(w.relative_to(config.ROOT)).replace("\\", "/"),
                "metrics": meta, "class_mapping": {"classes": ["healthy", "mild", "severe"]},
            }, actor=actor)
            activate_model_bundle(b["bundle_id"])
            out["severity_rice"] = b["bundle_id"]
    return out
