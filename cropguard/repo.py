# -*- coding: utf-8 -*-
"""v4 数据访问层：批次、地块、诊断预警、地块趋势、LLM 用量与数据目录。

所有 v4 表都写同一个 SQLite（store.DB_PATH），但本模块只负责 v4 业务对象：

  batches / batch_files          图包批次与逐文件状态（raw → ADS 全程留痕）
  fields                         地块（国家/省/县/作物/GPS）
  field_forecasts                地块趋势 1–4 步输出
  warnings / warning_events      诊断预警对象与生命周期事件
  observations                   地块观测（由识别确认或批次生成）
  llm_usage                      LLM 调用与 fallback 用量
  data_catalog                   数据目录快照

预警不变量（warnings）：
  scope  plant | field | region
  type   diagnosis | trend | region_hint
  level  info | watch | warning | urgent
  status pending | acknowledged | disposed | closed
  同一 (type, scope, object_key, crop, disease, window_key) 只保留一个未关闭预警；
  关闭必须带 outcome；关闭后不可改。
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import time
from datetime import datetime, timedelta

from . import config, domain, qualification, store

ACTIVE = ("pending", "acknowledged", "disposed")
LEVEL_RANK = {"urgent": 3, "warning": 2, "watch": 1, "info": 0}

V4_SCHEMA = """
CREATE TABLE IF NOT EXISTS warning_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  warning_id TEXT NOT NULL,
  action TEXT NOT NULL,
  actor TEXT,
  from_status TEXT,
  to_status TEXT,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_warning_events ON warning_events(warning_id, id);
CREATE INDEX IF NOT EXISTS idx_batch_ts ON batches(ts);
CREATE INDEX IF NOT EXISTS idx_fields_geo ON fields(country, province, county);
"""

_MIGRATE = {
    "warnings": {
        "scope": "TEXT NOT NULL DEFAULT 'plant'", "field_id": "TEXT",
        "province": "TEXT", "county": "TEXT", "batch_id": "TEXT",
        "object_key": "TEXT", "window_key": "TEXT",
        "confidence": "REAL", "deadline_ts": "TEXT", "updated_ts": "TEXT",
        "origin_id": "TEXT",
    },
    "batch_files": {"layer": "TEXT", "field_id": "TEXT"},
    "observations": {"field_id": "TEXT", "county": "TEXT", "confidence": "REAL",
                     "triage": "TEXT"},
    "recognitions": {"field_id": "TEXT", "county": "TEXT", "captured_at": "TEXT",
                     "batch_status": "TEXT"},
    "users": {"nickname": "TEXT", "approved_by": "TEXT", "approved_ts": "TEXT",
              "last_login_ts": "TEXT", "org": "TEXT", "province": "TEXT"},
}

DEFAULTS = {
    "registration_open": "1",
    "default_role": "field",
    "batch_max_images": "60",
    "batch_max_mb": "60",
    "trend_level_threshold": "0.55",
    "trend_hint_threshold": "0.40",
    "llm_enabled": "1",
    "llm_daily_limit": "200",
    "llm_monthly_limit": "3000",
    "llm_per_user_daily": "40",
    "llm_max_tokens": "700",
    "llm_timeout_s": "20",
    "llm_retry": "1",
    "llm_fallback": "rules_kb",
}


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def init() -> None:
    store.init()
    with store.conn() as c:
        c.executescript(V4_SCHEMA)
        for table, cols in _MIGRATE.items():
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        # 历史行补 scope/object_key，避免旧数据在 v4 列表里出现空对象
        c.execute("""UPDATE warnings SET scope=CASE type
                     WHEN 'region_hint' THEN 'region'
                     WHEN 'current_risk' THEN 'plant'
                     WHEN 'forecast' THEN 'plant'
                     ELSE COALESCE(scope,'plant') END
                     WHERE scope IS NULL OR scope=''""")
        c.execute("""UPDATE warnings SET province=COALESCE(province, region)
                     WHERE province IS NULL""")
        c.execute("""UPDATE warnings SET object_key=COALESCE(object_key,
                     CASE WHEN scope='region' THEN COALESCE(province,region)
                          ELSE COALESCE(field_id, source_recognition_id, region) END)""")
        c.execute("""UPDATE warnings SET window_key=COALESCE(window_key, week, '')
                     WHERE window_key IS NULL""")
        c.execute("""UPDATE warnings SET updated_ts=COALESCE(updated_ts, ts)""")
        # v5 来源口径：trend → field_trend；diagnosis/region_hint → diagnosis
        c.execute("""UPDATE warnings SET source=CASE
                     WHEN type='trend' THEN 'field_trend' ELSE 'diagnosis' END
                     WHERE source IS NULL OR source=''""")
        c.execute("""UPDATE warnings SET formal=CASE
                     WHEN level IN ('warning','urgent') THEN 1 ELSE 0 END
                     WHERE formal IS NULL""")
        c.execute("""UPDATE warnings SET legacy_level=level
                     WHERE legacy_level IS NULL AND level NOT IN ('warning','urgent')""")
        for k, v in DEFAULTS.items():
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        # 角色统一：admin / analyst / field（旧 user 视为 field，但保留其历史账号）
        c.execute("UPDATE users SET role='field' WHERE role='user'")
        c.execute("UPDATE users SET role='admin' WHERE username='admin' AND role!='admin'")
    # 中期资格迁移：幂等，只补未分类行；已分类/人工修正的数据不动
    qualification.migrate()


# ---------------------------------------------------------------- 用户
def create_user(username: str, password: str, role: str = "field",
                status: str = "active", nickname: str = "", org: str = "",
                province: str | None = None) -> dict | None:
    role = role if role in ("admin", "analyst", "field") else "field"
    try:
        with store.conn() as c:
            c.execute("""INSERT INTO users(username,password_hash,role,status,created_ts,
                         nickname,org,province) VALUES(?,?,?,?,?,?,?,?)""",
                      (username, store.hash_password(password), role, status, now(),
                       nickname or username, org, province))
            return {"username": username, "role": role, "status": status,
                    "province": province}
    except sqlite3.IntegrityError:
        return None


def set_user(username: str, actor: str, role: str | None = None,
             status: str | None = None, province: str | None = None) -> bool:
    sets, args = [], []
    if role:
        if role not in ("admin", "analyst", "field"):
            return False
        sets.append("role=?"); args.append(role)
    if status:
        if status not in ("active", "pending", "disabled"):
            return False
        sets.append("status=?"); args.append(status)
    if province is not None:
        if province and province not in config.REGIONS:
            return False
        sets.append("province=?"); args.append(province or None)
    if not sets:
        return False
    if status == "active":
        sets.append("approved_by=?"); args.append(actor)
        sets.append("approved_ts=?"); args.append(now())
    args.append(username)
    with store.conn() as c:
        cur = c.execute(f"UPDATE users SET {','.join(sets)} WHERE username=?", args)
        ok = cur.rowcount > 0
    if ok:
        store.log_event(actor, "user_update", username,
                        {"role": role, "status": status, "province": province})
    return ok


def list_users_full() -> list[dict]:
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id,username,role,status,created_ts,approved_by,approved_ts,last_login_ts,"
            "nickname,org,province FROM users ORDER BY id")]
    for r in rows:
        r.pop("password_hash", None)
    return rows


def user_info(username: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT id,username,role,status,nickname,org,province,created_ts "
                      "FROM users WHERE username=?", (username,)).fetchone()
    return dict(r) if r else None


def touch_login(username: str) -> None:
    with store.conn() as c:
        c.execute("UPDATE users SET last_login_ts=? WHERE username=?", (now(), username))


def user_counts() -> dict:
    with store.conn() as c:
        rows = c.execute("SELECT role,status,COUNT(*) n FROM users GROUP BY role,status").fetchall()
    by_role = {r["role"]: 0 for r in rows}
    by_status = {r["status"]: 0 for r in rows}
    for r in rows:
        by_role[r["role"]] = by_role.get(r["role"], 0) + r["n"]
        by_status[r["status"]] = by_status.get(r["status"], 0) + r["n"]
    return {"by_role": by_role, "by_status": by_status,
            "total": sum(by_role.values())}


# ---------------------------------------------------------------- 批次
def create_batch(b: dict) -> None:
    row = {"batch_id": b["batch_id"], "ts": b.get("ts") or now(),
           "username": b.get("username"), "status": b.get("status", "pending"),
           "crop": b.get("crop"), "country": b.get("country"),
           "province": b.get("province"), "county": b.get("county"),
           "field_id": b.get("field_id"), "n_files": b.get("n_files", 0),
           "n_ok": 0, "n_fail": 0, "n_dup": 0,
           "manifest_name": b.get("manifest_name"),
           "manifest_sha256": b.get("manifest_sha256"),
           "raw_dir": b.get("raw_dir"), "model_version": b.get("model_version"),
           "data_version": b.get("data_version"), "error": None,
           "started_ts": None, "finished_ts": None, "note": b.get("note"),
           # 用户上传批次默认 unvalidated：真实但未核实，绝不默认成正式业务
           "batch_kind": b.get("batch_kind") or "real",
           "qualification": b.get("qualification") or qualification.QUAL_UNVALIDATED}
    cols = ",".join(row)
    marks = ",".join(":" + k for k in row)
    with store.conn() as c:
        c.execute(f"INSERT INTO batches({cols}) VALUES({marks})", row)


def update_batch(batch_id: str, **fields) -> None:
    if not fields:
        return
    sets = ",".join(f"{k}=?" for k in fields)
    with store.conn() as c:
        c.execute(f"UPDATE batches SET {sets} WHERE batch_id=?", list(fields.values()) + [batch_id])


def get_batch(batch_id: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM batches WHERE batch_id=?", (batch_id,)).fetchone()
    return dict(r) if r else None


def list_batches(status: str | None = None, q: str | None = None,
                 limit: int = 50, offset: int = 0) -> dict:
    where, args = " WHERE 1=1", []
    if status:
        where += " AND status=?"; args.append(status)
    if q:
        where += " AND (batch_id LIKE ? OR username LIKE ? OR province LIKE ? OR field_id LIKE ?)"
        args += [f"%{q}%"] * 4
    with store.conn() as c:
        total = c.execute(f"SELECT COUNT(*) FROM batches{where}", args).fetchone()[0]
        items = [dict(r) for r in c.execute(
            f"SELECT * FROM batches{where} ORDER BY ts DESC LIMIT ? OFFSET ?",
            args + [limit, offset])]
        stats = {r["status"]: r["n"] for r in c.execute(
            f"SELECT status,COUNT(*) n FROM batches{where} GROUP BY status", args)}
    return {"total": int(total), "items": items, "stats": stats}


def add_batch_file(row: dict) -> None:
    cols = list(row)
    with store.conn() as c:
        c.execute(f"INSERT OR REPLACE INTO batch_files({','.join(cols)}) "
                  f"VALUES({','.join(':' + k for k in cols)})", row)


def update_batch_file(batch_id: str, filename: str, **fields) -> None:
    if not fields:
        return
    sets = ",".join(f"{k}=?" for k in fields)
    with store.conn() as c:
        c.execute(f"UPDATE batch_files SET {sets} WHERE batch_id=? AND filename=?",
                  list(fields.values()) + [batch_id, filename])


def get_batch_file(batch_id: str, filename: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM batch_files WHERE batch_id=? AND filename=?",
                      (batch_id, filename)).fetchone()
    return dict(r) if r else None


def list_batch_files(batch_id: str, status: str | None = None) -> list[dict]:
    where, args = " WHERE batch_id=?", [batch_id]
    if status:
        where += " AND status=?"; args.append(status)
    with store.conn() as c:
        return [dict(r) for r in c.execute(
            f"SELECT * FROM batch_files{where} ORDER BY filename", args)]


def batch_file_stats(batch_id: str) -> dict:
    with store.conn() as c:
        rows = c.execute("SELECT status,COUNT(*) n FROM batch_files WHERE batch_id=? "
                         "GROUP BY status", (batch_id,)).fetchall()
    return {r["status"]: r["n"] for r in rows}



# ---------------------------------------------------------------- 识别记录
def _batch_qual(c, batch_id: str | None) -> str:
    if not batch_id:
        return ""
    r = c.execute("SELECT qualification FROM batches WHERE batch_id=?", (batch_id,)).fetchone()
    return (r[0] or "") if r else ""


def add_recognition(rec: dict) -> None:
    """v4 识别记录：额外写 field_id / county / captured_at，保证批次可追溯。

    资格：继承所属批次（演示批次→demo，真实批次/单图→unvalidated）。
    绝不默认成 validated —— 识别本身只是线索。
    """
    with store.conn() as c:
        q = rec.get("qualification") or _batch_qual(c, rec.get("batch_id")) \
            or qualification.QUAL_UNVALIDATED
        src = rec.get("source_type") or (
            qualification.SRC_IMAGE_BATCH if rec.get("batch_id")
            else qualification.SRC_IMAGE_UPLOAD)
    row = {
        "id": rec["id"], "ts": rec.get("ts") or now(),
        "crop": rec["crop"], "label": rec["label"], "label_zh": rec.get("label_zh"),
        "conf": rec.get("conf"), "triage": rec.get("triage"),
        "ood_dist": rec.get("ood_dist"), "region": rec.get("region"),
        "image_path": rec.get("image_path"), "record_type": rec.get("record_type", "model"),
        "provenance": rec.get("provenance", "upload"),
        "model_version": rec.get("model_version"), "data_version": rec.get("data_version"),
        "username": rec.get("username"), "batch_id": rec.get("batch_id"),
        "sha256": rec.get("sha256"), "top3_json": rec.get("top3_json"),
        "raw_conf": rec.get("raw_conf"), "temperature": rec.get("temperature"),
        "confirm_status": rec.get("confirm_status", "pending"),
        "confirm_by": None, "confirm_ts": None, "confirm_note": None,
        "severity": rec.get("severity"), "warning_id": rec.get("warning_id"),
        "field_id": rec.get("field_id"), "county": rec.get("county"),
        "captured_at": rec.get("captured_at") or rec.get("ts") or now(),
        "batch_status": rec.get("batch_status"),
        "crop_declared": rec.get("crop_declared"), "crop_pred": rec.get("crop_pred"),
        "crop_route": rec.get("crop_route"),
        "image_quality_json": rec.get("image_quality_json"),
        "route_json": rec.get("route_json"), "task_status": rec.get("task_status"),
        "assessment_id": rec.get("assessment_id"),
        "qualification": q, "source_type": src,
        # 全链路：哪次运行/哪个数据包/哪个环境产生；老调用方不传则为空
        "run_id": rec.get("run_id"), "pack_id": rec.get("pack_id"),
        "execution_scope": rec.get("execution_scope"),
    }
    cols = list(row)
    with store.conn() as c:
        c.execute(f"INSERT OR REPLACE INTO recognitions({','.join(cols)}) "
                  f"VALUES({','.join(':' + k for k in cols)})", row)


# ---------------------------------------------------------------- 地块
def upsert_field(f: dict) -> None:
    row = {"field_id": f["field_id"], "country": f.get("country"),
           "province": f.get("province"), "county": f.get("county"),
           "name": f.get("name"), "crop": f.get("crop"), "lat": f.get("lat"),
           "lng": f.get("lng"), "area_ha": f.get("area_ha"),
           "owner": f.get("owner"), "created_ts": f.get("created_ts") or now(),
           "data_version": f.get("data_version")}
    with store.conn() as c:
        c.execute("""INSERT INTO fields(field_id,country,province,county,name,crop,lat,lng,
                     area_ha,owner,created_ts,data_version)
                     VALUES(:field_id,:country,:province,:county,:name,:crop,:lat,:lng,
                     :area_ha,:owner,:created_ts,:data_version)
                     ON CONFLICT(field_id) DO UPDATE SET
                     country=excluded.country, province=excluded.province,
                     county=excluded.county, name=excluded.name, crop=excluded.crop,
                     lat=excluded.lat, lng=excluded.lng, area_ha=excluded.area_ha,
                     owner=excluded.owner, data_version=excluded.data_version""", row)


def get_field(field_id: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM fields WHERE field_id=?", (field_id,)).fetchone()
    return dict(r) if r else None


def list_fields(province: str | None = None, county: str | None = None,
                country: str | None = None, crop: str | None = None) -> list[dict]:
    where, args = " WHERE 1=1", []
    for col, val in (("province", province), ("county", county),
                     ("country", country), ("crop", crop)):
        if val:
            where += f" AND {col}=?"; args.append(val)
    with store.conn() as c:
        return [dict(r) for r in c.execute(
            f"SELECT * FROM fields{where} ORDER BY field_id", args)]


def field_observations(field_id: str, limit: int = 200) -> list[dict]:
    """地块观测时间线：优先 observations；缺失时用识别记录补齐（含批次图片）。"""
    with store.conn() as c:
        obs = [dict(r) for r in c.execute(
            """SELECT id,ts,record_id,region AS province,county,crop,disease,disease_zh,
                      confidence,triage,source,note,created_ts
               FROM observations WHERE field_id=? ORDER BY ts""", (field_id,))]
        if obs:
            return obs[-limit:]
        rows = [dict(r) for r in c.execute(
            """SELECT id,COALESCE(captured_at,ts) ts,id record_id,region province,county,
                      crop,label disease,label_zh disease_zh,conf confidence,triage,
                      'recognition' source,'' note,ts created_ts
               FROM recognitions WHERE field_id=? ORDER BY COALESCE(captured_at,ts)""",
            (field_id,))]
    return rows[-limit:]


def save_field_forecast(rows: list[dict]) -> None:
    with store.conn() as c:
        for r in rows:
            c.execute("""INSERT OR REPLACE INTO field_forecasts(id,ts,field_id,crop,disease,
                         horizon,probability,threshold,uncertainty,level,target_ts,
                         model_version,data_version,features_json)
                         VALUES(:id,:ts,:field_id,:crop,:disease,:horizon,:probability,
                         :threshold,:uncertainty,:level,:target_ts,:model_version,
                         :data_version,:features_json)""", r)


def get_field_forecasts(field_id: str) -> list[dict]:
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM field_forecasts WHERE field_id=? ORDER BY ts DESC, horizon",
            (field_id,))]
    if not rows:
        return []
    latest = rows[0]["ts"]
    return [r for r in rows if r["ts"] == latest]


# ---------------------------------------------------------------- 观测
def add_observation(o: dict) -> dict:
    """批次/人工确认生成的地块观测；同一识别记录幂等。"""
    with store.conn() as c:
        if o.get("record_id"):
            r = c.execute("SELECT * FROM observations WHERE record_id=? LIMIT 1",
                          (o["record_id"],)).fetchone()
            if r:
                return dict(r)
    oid = "OBS-" + time.strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(3)
    src_kind = o.get("source") or "batch"
    with store.conn() as c:
        q = o.get("qualification")
        if not q:
            if src_kind == "field_history":
                q = qualification.QUAL_SIMULATION
            elif src_kind == "batch" and o.get("record_id"):
                r = c.execute("SELECT batch_id FROM recognitions WHERE id=?",
                              (o["record_id"],)).fetchone()
                q = _batch_qual(c, r[0] if r else None) or qualification.QUAL_UNVALIDATED
            else:
                q = qualification.QUAL_UNVALIDATED
    row = {"id": oid, "ts": o.get("ts") or now(), "record_id": o.get("record_id"),
           "region": o.get("province") or o.get("region"), "crop": o.get("crop"),
           "disease": o.get("disease"), "disease_zh": o.get("disease_zh"),
           "week": domain.week_of(o.get("ts") or now()), "source": src_kind,
           "note": o.get("note") or "", "actor": o.get("actor"),
           "created_ts": now(), "field_id": o.get("field_id"),
           "county": o.get("county"), "confidence": o.get("confidence"),
           "triage": o.get("triage"), "warning_id": o.get("warning_id"),
           "assessment_id": o.get("assessment_id"), "qualification": q}
    with store.conn() as c:
        c.execute("""INSERT INTO observations(id,ts,record_id,region,crop,disease,
                     disease_zh,week,source,note,actor,created_ts,field_id,county,
                     confidence,triage,warning_id,assessment_id,qualification)
                     VALUES(:id,:ts,:record_id,:region,:crop,:disease,:disease_zh,:week,
                     :source,:note,:actor,:created_ts,:field_id,:county,:confidence,:triage,
                     :warning_id,:assessment_id,:qualification)""",
                  row)
    return row


def list_observations(field_id: str | None = None, province: str | None = None,
                      county: str | None = None, limit: int = 100,
                      offset: int = 0) -> dict:
    where, args = " WHERE 1=1", []
    for col, val in (("field_id", field_id), ("region", province), ("county", county)):
        if val:
            where += f" AND {col}=?"; args.append(val)
    with store.conn() as c:
        total = c.execute(f"SELECT COUNT(*) FROM observations{where}", args).fetchone()[0]
        items = [dict(r) for r in c.execute(
            f"SELECT * FROM observations{where} ORDER BY ts DESC LIMIT ? OFFSET ?",
            args + [limit, offset])]
    return {"total": int(total), "items": items}


# ---------------------------------------------------------------- 评估
ASSESSMENT_TYPES = ("recognition_assessment", "field_trend_assessment",
                    # 全链路（基线 §5.7）：current / weather_suitability / batch /
                    # prediction / scenario 五类判断，与识别类共用一张表
                    "current_assessment", "weather_suitability", "batch_assessment",
                    "prediction_assessment", "scenario_assessment")
TRUST_STATUSES = ("reliable", "review", "unable", "mismatch", "unsupported")
DECISION_REASONS = ("threshold_not_met", "low_hazard", "insufficient_evidence",
                    "unsupported_crop", "image_quality", "model_unavailable",
                    "crop_mismatch", "qualified",
                    # 2026-11-19：未声明作物时只给候选、要求确认作物（不再给 reliable）
                    "crop_not_declared",
                    # 决策链新增：只在评估层记录，不改 Warning 语义
                    "window_not_reached", "out_of_scope", "duplicate_suppressed",
                    "single_image_only", "no_target_window", "rule_blocked",
                    "prediction_missing")


def new_assessment_id() -> str:
    return "A-" + time.strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(3)


def add_assessment(a: dict) -> str:
    """新增一条判断记录；不覆盖历史。返回 assessment id。"""
    atype = a.get("assessment_type") or "recognition_assessment"
    if atype not in ASSESSMENT_TYPES:
        raise ValueError(f"未知 assessment_type：{atype}")
    trust = a.get("trust_status") or "review"
    if trust not in TRUST_STATUSES:
        raise ValueError(f"未知 trust_status：{trust}")
    reason = a.get("decision_reason") or "insufficient_evidence"
    if reason not in DECISION_REASONS:
        raise ValueError(f"未知 decision_reason：{reason}")
    risk = a.get("risk_level") or "none"
    if risk not in ("none", "info", "watch", "warning", "urgent"):
        raise ValueError(f"未知 risk_level：{risk}")
    aid = a.get("id") or new_assessment_id()
    ts = a.get("ts") or now()
    with store.conn() as c:
        aq = a.get("qualification")
        if not aq:
            if atype == "field_trend_assessment":
                aq = qualification.QUAL_SIMULATION
            elif a.get("recognition_id"):
                r = c.execute("SELECT qualification FROM recognitions WHERE id=?",
                              (a["recognition_id"],)).fetchone()
                aq = (r[0] if r else "") or qualification.QUAL_UNVALIDATED
            else:
                aq = qualification.QUAL_UNVALIDATED
    row = {
        "id": aid, "ts": ts, "assessment_type": atype,
        "subject_type": a.get("subject_type") or "recognition",
        "subject_id": a.get("subject_id") or a.get("recognition_id") or "unknown",
        "recognition_id": a.get("recognition_id"),
        "observation_id": a.get("observation_id"),
        "field_id": a.get("field_id"), "batch_id": a.get("batch_id"),
        "time_window": a.get("time_window"),
        "evidence_json": json.dumps(a.get("evidence") or {}, ensure_ascii=False),
        "trust_status": trust, "risk_level": risk, "decision_reason": reason,
        "warning_id": a.get("warning_id"),
        "crop": a.get("crop"), "disease": a.get("disease"),
        "confidence": a.get("confidence"),
        "model_version": a.get("model_version"),
        "policy_version": a.get("policy_version") or "assessment-policy-v1",
        "origin": a.get("origin") or "live",
        "legacy_ref": a.get("legacy_ref"),
        "event_ts": a.get("event_ts") or ts,
        "migration_ts": a.get("migration_ts"),
        "missing_evidence_json": json.dumps(a.get("missing_evidence") or [],
                                            ensure_ascii=False),
        "created_by": a.get("created_by") or "system",
        "created_ts": a.get("created_ts") or now(),
        "qualification": aq,
        "severity": a.get("severity"),
        "severity_status": a.get("severity_status") or "not_assessable",
        "severity_source": a.get("severity_source") or "severity_model",
        "severity_version": a.get("severity_version"),
        # 全链路扩展：快照/方法/证据/预测引用（老调用方不传则为空）
        "run_id": a.get("run_id"), "pack_id": a.get("pack_id"),
        "execution_scope": a.get("execution_scope"),
        "target_window": a.get("target_window"),
        "feature_cutoff": a.get("feature_cutoff"),
        "feature_snapshot_id": a.get("feature_snapshot_id"),
        "method_type": a.get("method_type"),
        "method_version": a.get("method_version"),
        "risk_score": a.get("risk_score"),
        "reason_codes_json": json.dumps(a.get("reason_codes") or [], ensure_ascii=False),
        "evidence_refs_json": json.dumps(a.get("evidence_refs") or {}, ensure_ascii=False),
        "prediction_id": a.get("prediction_id"),
        "superseded_by": a.get("superseded_by"),
    }
    cols = list(row)
    with store.conn() as c:
        c.execute(f"INSERT INTO assessments({','.join(cols)}) "
                  f"VALUES({','.join(':' + k for k in cols)})", row)
        if row["recognition_id"]:
            c.execute("""UPDATE recognitions SET assessment_id=?, task_status=COALESCE(?, task_status)
                         WHERE id=?""",
                      (aid, a.get("task_status"), row["recognition_id"]))
    return aid


def get_assessment(aid: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM assessments WHERE id=?", (aid,)).fetchone()
    return dict(r) if r else None


def list_assessments(recognition_id: str | None = None, subject_type: str | None = None,
                     subject_id: str | None = None, assessment_type: str | None = None,
                     warning_id: str | None = None, limit: int = 100) -> list[dict]:
    where, args = " WHERE 1=1", []
    for col, val in (("recognition_id", recognition_id), ("subject_type", subject_type),
                     ("subject_id", subject_id), ("assessment_type", assessment_type),
                     ("warning_id", warning_id)):
        if val:
            where += f" AND {col}=?"
            args.append(val)
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            f"SELECT * FROM assessments{where} ORDER BY ts DESC, created_ts DESC LIMIT ?",
            args + [limit])]
    return rows


def latest_assessment(recognition_id: str) -> dict | None:
    rows = list_assessments(recognition_id=recognition_id, limit=1)
    return rows[0] if rows else None


def set_task_status(rid: str, status: str | None) -> None:
    with store.conn() as c:
        c.execute("UPDATE recognitions SET task_status=? WHERE id=?", (status, rid))


def link_assessment_warning(aid: str, wid: str) -> None:
    with store.conn() as c:
        c.execute("UPDATE assessments SET warning_id=? WHERE id=?", (wid, aid))
        row = c.execute("SELECT assessment_refs_json FROM warnings WHERE id=?",
                        (wid,)).fetchone()
        refs = _json_list(row["assessment_refs_json"] if row else None)
        if aid not in refs:
            refs.append(aid)
            c.execute("UPDATE warnings SET assessment_refs_json=? WHERE id=?",
                      (json.dumps(refs, ensure_ascii=False), wid))


def assessments_for_warning(wid: str) -> list[dict]:
    return list_assessments(warning_id=wid)


def _json_list(raw) -> list:
    try:
        v = json.loads(raw) if raw else []
        return v if isinstance(v, list) else []
    except Exception:
        return []


# ---------------------------------------------------------------- 处置
def add_disposition(d: dict) -> str:
    """行动记录：只记录谁做了什么、结果如何；不修改任何风险字段。"""
    did = d.get("id") or "D-" + time.strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(3)
    ts = d.get("ts") or now()
    row = {"id": did, "warning_id": d["warning_id"], "assessment_id": d.get("assessment_id"),
           "action": d.get("action") or "note", "outcome": d.get("outcome"),
           "note": d.get("note") or "", "actor": d.get("actor"), "ts": ts,
           "created_ts": now()}
    cols = list(row)
    with store.conn() as c:
        c.execute(f"INSERT INTO dispositions({','.join(cols)}) "
                  f"VALUES({','.join(':' + k for k in cols)})", row)
    return did


def list_dispositions(warning_id: str | None = None, limit: int = 100) -> list[dict]:
    where, args = "", []
    if warning_id:
        where, args = " WHERE warning_id=?", [warning_id]
    with store.conn() as c:
        return [dict(r) for r in c.execute(
            f"SELECT * FROM dispositions{where} ORDER BY ts DESC, rowid DESC LIMIT ?",
            args + [limit])]


# ---------------------------------------------------------------- 预警
def new_warning_id() -> str:
    return "W-" + time.strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(3)


def add_warning(w: dict) -> str:
    """写入一条预警行，并生成第一条 warning_events。

    v5：Warning 只接受 warning/urgent；watch/info 属于 Assessment.risk_level。
    中期：formal 不再由调用方决定，只由资格推导 —— 只有
    qualification=validated 且 operational_status=active 才可能 formal=1。
    单图/图包识别默认 unvalidated + review_required，因此不会产生正式预警。
    """
    scope = w.get("scope", "plant")
    wtype = w.get("type", "diagnosis")
    level = w.get("level", "info")
    if level not in ("warning", "urgent"):
        raise ValueError("正式预警只允许 warning/urgent")
    domain.check(scope, wtype, level, "pending")
    q = qualification.normalize_qual(w.get("qualification"))
    op = w.get("operational_status") or qualification.default_status(q)
    if op not in qualification.OPERATIONAL_STATUSES:
        op = qualification.default_status(q)
    formal = qualification.formal_from(q, op, w.get("formal"))
    reason = w.get("operational_status_reason") or ""
    if not reason:
        reason = {qualification.QUAL_VALIDATED: "独立证据与人工核查齐备",
                  qualification.QUAL_UNVALIDATED: "识别线索，尚无独立证据或人工核查",
                  qualification.QUAL_DEMO: "演示数据，不计入业务",
                  qualification.QUAL_SIMULATION: "仿真输出，不代表真实风险"}[q]
    basis = w.get("risk_time_basis")
    if basis not in (qualification.RISK_CURRENT, qualification.RISK_FORECAST):
        basis, target_w = qualification.resolve_time_basis(
            {**w, "type": wtype, "window_key": w.get("window_key") or w.get("week")})
        w = {**w, "target_week": w.get("target_week") or target_w}
    src = w.get("source_type") or (
        qualification.SRC_SYNTHETIC if wtype in ("trend", "forecast")
        else qualification.SRC_REGION_AGG if scope == "region"
        else qualification.SRC_IMAGE_BATCH if w.get("batch_id")
        else qualification.SRC_IMAGE_UPLOAD)
    stage = w.get("processing_stage") or (
        qualification.STAGE_SIM if wtype in ("trend", "forecast")
        else qualification.STAGE_MODEL)
    wid = w.get("id") or new_warning_id()
    province = w.get("province") or w.get("region") or "unknown"
    field_id = w.get("field_id")
    rid = w.get("source_recognition_id") or w.get("recognition_id")
    okey = w.get("object_key") or domain.object_key(scope, province, field_id, rid)
    window = w.get("window_key")
    if window is None:
        window = domain.window(scope, w.get("ts"))
    source = w.get("source") or ("field_trend" if wtype == "trend" else "diagnosis")
    refs = w.get("assessment_refs") or ([w["assessment_id"]] if w.get("assessment_id") else [])
    evidence_refs = w.get("evidence_refs") or {}
    row = {
        "id": wid, "ts": w.get("ts") or now(), "type": wtype, "scope": scope,
        "level": level, "status": "pending",
        "crop": w.get("crop"), "region": province, "province": province,
        "county": w.get("county"), "field_id": field_id, "batch_id": w.get("batch_id"),
        "disease": w.get("disease"), "object_key": okey, "window_key": window,
        "week": w.get("week") or domain.week_of(w.get("ts")),
        "confidence": w.get("confidence"), "probability": w.get("probability"),
        "uncertainty": w.get("uncertainty"), "threshold": w.get("threshold"),
        "deadline_ts": w.get("deadline_ts") or domain.deadline(level),
        "deadline_hint": w.get("deadline_hint"),
        "model_version": w.get("model_version"), "data_version": w.get("data_version"),
        "policy_version": w.get("policy_version", "diag-policy-v2"),
        "scenario_id": w.get("scenario_id"), "origin_id": w.get("origin_id"),
        "evidence_json": json.dumps(w.get("evidence") or {}, ensure_ascii=False),
        "drivers_json": json.dumps(w.get("drivers") or [], ensure_ascii=False),
        "action_json": json.dumps(w.get("action") or {}, ensure_ascii=False),
        "owner": w.get("owner"), "source_recognition_id": rid,
        "trigger_count": 1, "last_trigger_ts": w.get("ts") or now(),
        "updated_ts": w.get("ts") or now(),
        "target_step": w.get("target_step"), "target_week": w.get("target_week"),
        "horizon_steps": w.get("horizon_steps"),
        "p_high": w.get("probability"), "p_medium": None, "p_low": None,
        "source": source, "formal": formal,
        "assessment_refs_json": json.dumps(refs, ensure_ascii=False),
        "evidence_refs_json": json.dumps(evidence_refs, ensure_ascii=False),
        "risk_time_basis": basis, "source_type": src, "processing_stage": stage,
        "qualification": q, "operational_status": op,
        "operational_status_reason": reason,
        # 全链路：运行/数据包/环境/分组/生命周期/预测引用
        "run_id": w.get("run_id"), "pack_id": w.get("pack_id"),
        "execution_scope": w.get("execution_scope"),
        "warning_group_id": w.get("warning_group_id"),
        "warning_type": w.get("warning_type"),
        "source_assessment_id": w.get("source_assessment_id") or w.get("assessment_id"),
        "prediction_id": w.get("prediction_id"),
        "valid_from": w.get("valid_from"), "valid_until": w.get("valid_until"),
        "lifecycle_state": w.get("lifecycle_state") or "clue",
        "rule_bundle_version": w.get("rule_bundle_version"),
    }
    cols = list(row)
    with store.conn() as c:
        c.execute(f"INSERT INTO warnings({','.join(cols)}) "
                  f"VALUES({','.join(':' + k for k in cols)})", row)
        c.execute("""INSERT INTO warning_events(ts,warning_id,action,actor,from_status,
                     to_status,detail) VALUES(?,?,?,?,?,?,?)""",
                  (row["ts"], wid, "create", w.get("actor") or "system", None,
                   "pending", json.dumps({"type": wtype, "scope": scope,
                                          "level": row["level"], "source": source},
                                         ensure_ascii=False)))
        c.execute("INSERT INTO events(ts,actor,action,object_id,detail) VALUES(?,?,?,?,?)",
                  (row["ts"], w.get("actor") or "system", "warning_create", wid,
                   json.dumps({"type": wtype, "scope": scope, "level": row["level"],
                               "field_id": field_id, "batch_id": w.get("batch_id"),
                               "source": source}, ensure_ascii=False)))
        if rid:
            c.execute("UPDATE recognitions SET warning_id=? WHERE id=? AND warning_id IS NULL",
                      (wid, rid))
    return wid


def find_open_warning(wtype: str, scope: str, object_key: str, crop: str,
                      disease: str, window_key: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("""SELECT * FROM warnings WHERE type=? AND scope=? AND object_key=?
                         AND crop=? AND disease=? AND window_key=?
                         AND status IN ('pending','acknowledged','disposed')
                         ORDER BY ts DESC LIMIT 1""",
                      (wtype, scope, object_key, crop, disease, window_key)).fetchone()
    return dict(r) if r else None


def touch_warning(wid: str, actor: str, detail: dict | None = None) -> None:
    ts = now()
    with store.conn() as c:
        c.execute("UPDATE warnings SET trigger_count=trigger_count+1,last_trigger_ts=?,"
                  "updated_ts=? WHERE id=?", (ts, ts, wid))
        c.execute("""INSERT INTO warning_events(ts,warning_id,action,actor,from_status,
                     to_status,detail) VALUES(?,?,?,?,?,?,?)""",
                  (ts, wid, "trigger", actor or "system", None, None,
                   json.dumps(detail or {}, ensure_ascii=False)))


def transition_warning(wid: str, action: str, actor: str, outcome: str | None = None,
                       note: str | None = None, disposition: str | None = None,
                       assessment_id: str | None = None) -> dict:
    """pending → acknowledged → disposed → closed；关闭必须给 outcome，关闭后不可改。

    v5：dispose/close 同时写独立的 dispositions 行动记录，但不修改任何风险字段。
    """
    ts = now()
    action = {"ack": "acknowledge", "dispose": "dispose", "close": "close"}.get(action, action)
    with store.conn() as c:
        row = c.execute("SELECT * FROM warnings WHERE id=?", (wid,)).fetchone()
        if not row:
            return {"ok": False, "error": "预警不存在"}
        w = dict(row)
        if w["status"] == "closed":
            return {"ok": False, "error": "预警已关闭，不能修改"}
        allowed, why = qualification.lifecycle_allowed(w)
        # 场景记录（execution_scope=scenario）允许环境内完整生命周期，但它 formal=0
        allowed = allowed and (bool(w.get("formal"))
                              or (w.get("execution_scope") or "") == "scenario")
        if not allowed and action in ("acknowledge", "dispose"):
            return {"ok": False, "error": why or "当前记录不具备正式预警资格"}
        if not allowed and action == "close":
            # 待核查线索允许"关闭线索"：状态关闭，但记 close_clue，不算正式处置
            if not (qualification.normalize_qual(w.get("qualification")) == qualification.QUAL_UNVALIDATED
                    and (w.get("operational_status") or "") == qualification.OP_REVIEW):
                return {"ok": False, "error": why or "当前记录不可关闭"}
            if not outcome:
                return {"ok": False, "error": "关闭线索必须选择结果"}
            c.execute("""UPDATE warnings SET status='closed',lifecycle_state='closed',
                         close_by=?,close_ts=?,outcome=?,outcome_note=?,updated_ts=?
                         WHERE id=?""",
                      (actor, ts, outcome, note, ts, wid))
            c.execute("""INSERT INTO warning_events(ts,warning_id,action,actor,from_status,
                         to_status,detail) VALUES(?,?,?,?,?,?,?)""",
                      (ts, wid, "close_clue", actor, w["status"], "closed",
                       json.dumps({"outcome": outcome, "note": note}, ensure_ascii=False)))
            c.execute("INSERT INTO events(ts,actor,action,object_id,detail) VALUES(?,?,?,?,?)",
                      (ts, actor, "warning_close_clue", wid,
                       json.dumps({"outcome": outcome, "note": note}, ensure_ascii=False)))
            return {"ok": True, "status": "closed", "clue": True}
        if action == "acknowledge":
            if w["status"] != "pending":
                return {"ok": False, "error": "只有待确认预警可以确认"}
            new = "acknowledged"
            c.execute("""UPDATE warnings SET status=?,ack_by=?,ack_ts=?,updated_ts=?
                         WHERE id=?""", (new, actor, ts, ts, wid))
        elif action == "dispose":
            if w["status"] not in ("pending", "acknowledged"):
                return {"ok": False, "error": "当前状态不能标记处置"}
            if not disposition:
                return {"ok": False, "error": "请选择处置动作"}
            new = "disposed"
            c.execute("""UPDATE warnings SET status=?,disposed_by=?,disposed_ts=?,
                         disposition=?,disposition_note=?,updated_ts=? WHERE id=?""",
                      (new, actor, ts, disposition, note, ts, wid))
        elif action == "close":
            if not outcome:
                return {"ok": False, "error": "关闭预警必须选择结果"}
            new = "closed"
            c.execute("""UPDATE warnings SET status=?,close_by=?,close_ts=?,outcome=?,
                         outcome_note=?,updated_ts=? WHERE id=?""",
                      (new, actor, ts, outcome, note, ts, wid))
        else:
            return {"ok": False, "error": "未知操作"}
        c.execute("UPDATE warnings SET lifecycle_state=? WHERE id=?",
                  ({"acknowledged": "in_progress", "disposed": "pending_review",
                    "closed": "closed"}.get(new, "clue"), wid))
        c.execute("""INSERT INTO warning_events(ts,warning_id,action,actor,from_status,
                     to_status,detail) VALUES(?,?,?,?,?,?,?)""",
                  (ts, wid, action, actor, w["status"], new,
                   json.dumps({"outcome": outcome, "note": note,
                               "disposition": disposition}, ensure_ascii=False)))
        c.execute("INSERT INTO events(ts,actor,action,object_id,detail) VALUES(?,?,?,?,?)",
                  (ts, actor, "warning_" + action, wid,
                   json.dumps({"outcome": outcome, "disposition": disposition,
                               "note": note}, ensure_ascii=False)))
        if action in ("dispose", "close"):
            did = "D-" + time.strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(3)
            c.execute("""INSERT INTO dispositions(id,warning_id,assessment_id,action,outcome,
                         note,actor,ts,created_ts) VALUES(?,?,?,?,?,?,?,?,?)""",
                      (did, wid, assessment_id, "dispose" if action == "dispose" else "close",
                       outcome, note, actor, ts, ts))
    return {"ok": True, "status": new}


def promote_warning(wid: str, actor: str, reason: str,
                    evidence_refs: dict | None = None,
                    assessment_id: str | None = None) -> dict:
    """现场核查通过后的资格升级：unvalidated/review_required → validated/active。

    这是唯一的升级写入点；调用方（/api/warnings/{wid}/verify）必须先完成
    证据独立性校验与风险规则复算。demo / simulation 永远拒绝。
    """
    reason = (reason or "").strip()
    ts = now()
    with store.conn() as c:
        row = c.execute("SELECT * FROM warnings WHERE id=?", (wid,)).fetchone()
        if not row:
            return {"ok": False, "error": "预警不存在"}
        w = dict(row)
        q = qualification.normalize_qual(w.get("qualification"))
        if q in (qualification.QUAL_DEMO, qualification.QUAL_SIMULATION):
            return {"ok": False,
                    "error": "演示/仿真记录不可升级为正式预警，只能重新采集真实证据"}
        if w.get("status") == "closed":
            return {"ok": False, "error": "已关闭记录不可升级"}
        if qualification.can_be_formal(q, w.get("operational_status")) and w.get("formal"):
            return {"ok": False, "error": "该记录已是正式预警"}
        refs = {}
        try:
            refs = json.loads(w.get("evidence_refs_json") or "{}")
        except Exception:
            refs = {}
        if evidence_refs:
            refs.update(evidence_refs)
        if assessment_id:
            arefs = []
            try:
                arefs = json.loads(w.get("assessment_refs_json") or "[]")
            except Exception:
                arefs = []
            if assessment_id not in arefs:
                arefs.append(assessment_id)
        else:
            arefs = None
        note = reason or "现场核查证据通过独立性与规则复算"
        c.execute("""UPDATE warnings SET qualification='validated',operational_status='active',
                     operational_status_reason=?,formal=1,evidence_refs_json=?,updated_ts=?
                     WHERE id=?""",
                  (note, json.dumps(refs, ensure_ascii=False), ts, wid))
        if arefs is not None:
            c.execute("UPDATE warnings SET assessment_refs_json=? WHERE id=?",
                      (json.dumps(arefs, ensure_ascii=False), wid))
        c.execute("""INSERT INTO warning_events(ts,warning_id,action,actor,from_status,
                     to_status,detail) VALUES(?,?,?,?,?,?,?)""",
                  (ts, wid, "verify", actor, w["status"], w["status"],
                   json.dumps({"from": q, "to": "validated", "reason": note,
                               "evidence_refs": evidence_refs or {},
                               "assessment_id": assessment_id}, ensure_ascii=False)))
        c.execute("INSERT INTO events(ts,actor,action,object_id,detail) VALUES(?,?,?,?,?)",
                  (ts, actor, "warning_verify", wid,
                   json.dumps({"reason": note, "evidence_refs": evidence_refs or {}},
                              ensure_ascii=False)))
    return {"ok": True, "qualification": "validated", "operational_status": "active",
            "formal": True, "assessment_id": assessment_id}


def get_warning(wid: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM warnings WHERE id=?", (wid,)).fetchone()
    return dict(r) if r else None


def warning_events(wid: str) -> list[dict]:
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM warning_events WHERE warning_id=? ORDER BY id", (wid,))]
        if rows:
            return rows
        return [dict(r) for r in c.execute(
            "SELECT id,ts,object_id warning_id,action,actor,NULL from_status,"
            "NULL to_status,detail FROM events WHERE object_id=? ORDER BY id", (wid,))]


QUEUE_OPERATIONAL = "operational"
# 业务队列（前端只用这五个；上面按资格分的队列保留给审计/管理接口）
QUEUE_CLUE = "clue"
QUEUE_ACTION = "action"
QUEUE_HANDLED = "handled"
QUEUE_REVIEW = "review"
QUEUE_DEMO = "demo"
QUEUE_SIMULATION = "simulation"
QUEUE_ADVISORY = "advisory"
QUEUE_HISTORY = "history"
QUEUE_ALL = "all"
QUEUES = (QUEUE_OPERATIONAL, QUEUE_REVIEW, QUEUE_DEMO, QUEUE_SIMULATION,
          QUEUE_ADVISORY, QUEUE_HISTORY, QUEUE_ALL,
          QUEUE_CLUE, QUEUE_ACTION, QUEUE_HANDLED)


def _queue_clause(queue: str) -> str:
    """队列语义（口径写在 SQL 里，页面只能显式选，不能默认放宽）。

    operational  formal=1 且 validated+active（真正的业务队列）
    review       unvalidated + review_required 且未关闭（线索队列）
    demo         qualification=demo 且未关闭（演示只读）
    simulation   qualification=simulation 且未关闭（仿真只读）
    advisory     rule_based + advisory 且未关闭（气象适宜性，独立统计）
    history      status=closed —— 不按 formal 过滤：本次迁移把历史演示降到 formal=0，
                 若沿用 formal=1 会直接把历史队列清空
    all          审计视图
    """
    # ---- 业务队列：按工作流状态划分，不看数据来源
    if queue == QUEUE_CLUE:
        return " AND COALESCE(formal,0)=0 AND status='pending'"
    if queue == QUEUE_ACTION:
        return (" AND COALESCE(formal,0)=1 AND operational_status='active'"
                " AND status IN ('pending','acknowledged')")
    if queue == QUEUE_HANDLED:
        return " AND status='disposed'"
    if queue == QUEUE_OPERATIONAL:
        return (" AND COALESCE(formal,0)=1 AND qualification='validated'"
                " AND operational_status='active'")
    if queue == QUEUE_REVIEW:
        return (" AND qualification='unvalidated' AND operational_status='review_required'"
                " AND status!='closed'")
    if queue == QUEUE_DEMO:
        return " AND qualification='demo' AND status!='closed'"
    if queue == QUEUE_SIMULATION:
        return " AND qualification='simulation' AND status!='closed'"
    if queue == QUEUE_ADVISORY:
        return (" AND qualification='rule_based' AND operational_status='advisory'"
                " AND status!='closed'")
    if queue == QUEUE_HISTORY:
        return " AND status='closed'"
    return ""


def list_warnings(active: bool | None = None, status: str | None = None,
                  scope: str | None = None, wtype: str | None = None,
                  level: str | None = None, country: str | None = None,
                  province: str | None = None, county: str | None = None,
                  crop: str | None = None, q: str | None = None,
                  source: str | None = None, formal_only: bool | None = None,
                  queue: str | None = None, qualification_filter: str | None = None,
                  environment: str | None = None,
                  limit: int = 50, offset: int = 0) -> dict:
    where, args = " WHERE 1=1", []
    # 环境隔离：显式 environment 精确过滤；默认排除 scenario（场景记录不进业务队列）
    if environment:
        where += " AND execution_scope=?"
        args.append(environment)
    else:
        where += (" AND (execution_scope IS NULL OR execution_scope IN "
                  "('operational','staging'))")
    if queue in QUEUES and queue != QUEUE_ALL:
        where += _queue_clause(queue)
        formal_only = False
    elif active is True:
        where += " AND status IN ('pending','acknowledged','disposed')"
        if formal_only is None:
            formal_only = True
    elif active is False:
        where += " AND status='closed'"
    if formal_only:
        where += (" AND COALESCE(formal,0)=1 AND qualification='validated'"
                  " AND operational_status='active'")
    if qualification_filter:
        where += " AND COALESCE(qualification,'unvalidated')=?"
        args.append(qualification_filter)
    if status:
        where += " AND status=?"; args.append(status)
    for col, val in (("scope", scope), ("type", wtype), ("crop", crop),
                     ("province", province), ("county", county)):
        if val:
            where += f" AND {col}=?"; args.append(val)
    if level:
        where += " AND level=?"; args.append(level)
    if country:
        provinces = [k for k, r in config.REGIONS.items() if r["country"] == country]
        if not provinces:
            where += " AND 1=0"
        else:
            where += f" AND province IN ({','.join('?' * len(provinces))})"
            args += provinces
    if source:
        where += " AND COALESCE(source, CASE WHEN type='trend' THEN 'field_trend' ELSE 'diagnosis' END)=?"
        args.append(source)
    if q:
        where += " AND (id LIKE ? OR disease LIKE ? OR field_id LIKE ? OR province LIKE ? OR batch_id LIKE ?)"
        args += [f"%{q}%"] * 5
    with store.conn() as c:
        total = c.execute(f"SELECT COUNT(*) FROM warnings{where}", args).fetchone()[0]
        items = [dict(r) for r in c.execute(
            f"""SELECT * FROM warnings{where}
                ORDER BY CASE level WHEN 'urgent' THEN 3 WHEN 'warning' THEN 2
                         WHEN 'watch' THEN 1 ELSE 0 END DESC, ts DESC
                LIMIT ? OFFSET ?""", args + [limit, offset])]
        stats = {
            "by_status": {r["status"]: r["n"] for r in c.execute(
                f"SELECT status,COUNT(*) n FROM warnings{where} GROUP BY status", args)},
            "by_level": {r["level"]: r["n"] for r in c.execute(
                f"SELECT level,COUNT(*) n FROM warnings{where} GROUP BY level", args)},
            "by_type": {r["type"]: r["n"] for r in c.execute(
                f"SELECT type,COUNT(*) n FROM warnings{where} GROUP BY type", args)},
            "by_scope": {r["scope"]: r["n"] for r in c.execute(
                f"SELECT scope,COUNT(*) n FROM warnings{where} GROUP BY scope", args)},
            "by_qualification": {r["k"]: r["n"] for r in c.execute(
                f"""SELECT COALESCE(NULLIF(qualification,''),'unclassified') k,COUNT(*) n
                    FROM warnings{where} GROUP BY k""", args)},
        }
    items = [qualification.decorate(w) for w in items]
    return {"total": int(total), "items": items, "stats": stats, "queue": queue or "all"}


def warning_queue_counts() -> dict:
    """六个队列的真实条数，供首页/系统管理直接展示。"""
    out = {}
    with store.conn() as c:
        for q in QUEUES:
            if q == QUEUE_ALL:
                continue
            out[q] = int(c.execute(
                f"SELECT COUNT(*) FROM warnings WHERE 1=1{_queue_clause(q)}").fetchone()[0])
        out["total"] = int(c.execute("SELECT COUNT(*) FROM warnings").fetchone()[0])
    return out


def warning_lineage(w: dict) -> dict:
    """预警 → Assessment → 批次 → 图片/识别 → 观测 → 处置（+ 场景链路）。"""
    out = {"batch": None, "recognition": None, "observations": [],
           "assessments": [], "dispositions": [], "scenario": None,
           "weather": None, "features": None}
    with store.conn() as c:
        if w.get("batch_id"):
            r = c.execute("SELECT * FROM batches WHERE batch_id=?", (w["batch_id"],)).fetchone()
            if r:
                out["batch"] = dict(r)
        if w.get("scenario_id"):
            try:
                r = c.execute("SELECT scenario_id,scenario_name,crop,disease,dataset_id,"
                              "location_province,county,assumed_start_date,assumed_end_date,"
                              "weather_regime,scenario_assumption,qualification "
                              "FROM scenarios WHERE scenario_id=?",
                              (w["scenario_id"],)).fetchone()
                if r:
                    out["scenario"] = dict(r)
                n = c.execute("SELECT COUNT(*) FROM weather_records WHERE scenario_id=?",
                              (w["scenario_id"],)).fetchone()[0]
                rng = c.execute("SELECT MIN(ts),MAX(ts) FROM weather_records "
                                "WHERE scenario_id=?", (w["scenario_id"],)).fetchone()
                out["weather"] = {"n_records": int(n), "ts_min": rng[0], "ts_max": rng[1],
                                  "source": "synthetic", "data_status": "simulated"}
                f = c.execute("""SELECT COUNT(*) FROM weather_features
                                 WHERE scenario_id=?""", (w["scenario_id"],)).fetchone()[0]
                out["features"] = {"n_features": int(f), "feature_version": "wxfeat-v1.0"}
            except sqlite3.Error:
                pass
        rid = w.get("source_recognition_id")
        if rid:
            r = c.execute("SELECT * FROM recognitions WHERE id=?", (rid,)).fetchone()
            if r:
                out["recognition"] = dict(r)
        if w.get("field_id"):
            out["observations"] = [dict(r) for r in c.execute(
                "SELECT id,ts,crop,disease,disease_zh,confidence,triage,source,note "
                "FROM observations WHERE field_id=? ORDER BY ts DESC LIMIT 12",
                (w["field_id"],))]
        out["assessments"] = [dict(r) for r in c.execute(
            "SELECT * FROM assessments WHERE warning_id=? ORDER BY ts", (w["id"],))]
        out["dispositions"] = [dict(r) for r in c.execute(
            "SELECT * FROM dispositions WHERE warning_id=? ORDER BY ts", (w["id"],))]
    return out


# ---------------------------------------------------------------- LLM 用量
def log_llm(row: dict) -> None:
    with store.conn() as c:
        c.execute("""INSERT INTO llm_usage(ts,username,mode,purpose,prompt_tokens,
                     completion_tokens,total_tokens,latency_ms,ok,fallback,error)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  (row.get("ts") or now(), row.get("username"), row.get("mode"),
                   row.get("purpose"), row.get("prompt_tokens", 0),
                   row.get("completion_tokens", 0), row.get("total_tokens", 0),
                   row.get("latency_ms"), int(bool(row.get("ok", True))),
                   row.get("fallback"), row.get("error")))


def llm_usage_stats(day: str | None = None, month: str | None = None,
                    username: str | None = None) -> dict:
    day = day or time.strftime("%Y-%m-%d")
    month = month or time.strftime("%Y-%m")
    with store.conn() as c:
        def q(sql, args):
            return c.execute(sql, args).fetchone()[0]
        day_all = q("SELECT COUNT(*) FROM llm_usage WHERE ts LIKE ?", (day + "%",))
        month_all = q("SELECT COUNT(*) FROM llm_usage WHERE ts LIKE ?", (month + "%",))
        day_user = q("SELECT COUNT(*) FROM llm_usage WHERE ts LIKE ? AND username=?",
                     (day + "%", username)) if username else 0
        rows = [dict(r) for r in c.execute(
            """SELECT substr(ts,1,10) d,COUNT(*) n,SUM(ok) ok,
                      SUM(total_tokens) tokens,mode
               FROM llm_usage WHERE ts>=date('now','localtime','-30 day')
               GROUP BY d,mode ORDER BY d""")]
        by_mode = {r["mode"]: r["n"] for r in c.execute(
            "SELECT mode,COUNT(*) n FROM llm_usage GROUP BY mode")}
        total_tokens = q("SELECT COALESCE(SUM(total_tokens),0) FROM llm_usage", ())
    return {"day": day, "month": month, "day_all": day_all, "month_all": month_all,
            "day_user": day_user, "by_mode": by_mode, "total_tokens": total_tokens,
            "trend": rows}


# ---------------------------------------------------------------- 数据目录
def save_catalog(payload: dict) -> None:
    with store.conn() as c:
        c.execute("""INSERT OR REPLACE INTO data_catalog(entry_id,generated_at,payload_json)
                     VALUES(?,?,?)""",
                  (payload.get("catalog_version", "catalog-v1"), now(),
                   json.dumps(payload, ensure_ascii=False)))


def get_catalog() -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM data_catalog ORDER BY generated_at DESC LIMIT 1").fetchone()
    if not r:
        return None
    try:
        return json.loads(r["payload_json"])
    except Exception:
        return None
