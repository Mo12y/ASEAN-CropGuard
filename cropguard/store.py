# -*- coding: utf-8 -*-
"""v3 SQLite 存储层（独立库，不动 v1 的 agri_app.db）。

表：
  users        账号（pbkdf2 口令）
  sessions     会话（只存 token 的 sha256）
  recognitions 识别记录（来源谱系 record_type/provenance + 人工确认状态 confirm_status）
  warnings     预警记录（概率/阈值/版本/状态/处置，全部留痕）
  settings     运行期设置（如告警阈值），修改写审计
  events       审计流水（含预警状态流转与处置）

口径：
  - 一条上传图 = 一条 recognition；`record_type` 表示**来源**（model / official_bulletin /
    field_survey / simulation），`confirm_status` 表示**人工确认**（pending / confirmed / rejected）。
    二者分开，避免"确认一次就把模型来源改写掉"。
  - 只有 `confirm_status='confirmed'` 的记录才允许进入区域发生率候选；
    单张图片永远不等于一次田间病害发生。
  - warnings 的 ack/dispose/close 是状态机，不改写模型输出；阈值与概率分别保存。
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path

from . import config, geo

DB_PATH = Path(os.environ.get("CG_DB", config.ROOT / "data_v4" / "app.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user',
  status TEXT NOT NULL DEFAULT 'active',
  created_ts TEXT NOT NULL,
  nickname TEXT,
  org TEXT,
  province TEXT
);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY,
  username TEXT NOT NULL,
  expires_ts REAL NOT NULL,
  created_ts TEXT NOT NULL,
  csrf TEXT
);
CREATE TABLE IF NOT EXISTS recognitions(
  id TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  crop TEXT NOT NULL,
  label TEXT NOT NULL,
  label_zh TEXT,
  conf REAL,
  triage TEXT,
  ood_dist REAL,
  region TEXT,
  image_path TEXT,
  record_type TEXT NOT NULL DEFAULT 'model',
  provenance TEXT NOT NULL DEFAULT 'upload',
  model_version TEXT,
  data_version TEXT,
  username TEXT,
  batch_id TEXT,
  sha256 TEXT,
  top3_json TEXT,
  raw_conf REAL,
  temperature REAL,
  confirm_status TEXT NOT NULL DEFAULT 'pending',
  confirm_by TEXT,
  confirm_ts TEXT,
  confirm_note TEXT,
  severity TEXT,
  warning_id TEXT
);
CREATE TABLE IF NOT EXISTS observations(
  id TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  record_id TEXT,
  region TEXT NOT NULL,
  crop TEXT NOT NULL,
  disease TEXT,
  disease_zh TEXT,
  week TEXT,
  source TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_ts TEXT,
  field_id TEXT,
  county TEXT,
  confidence REAL,
  triage TEXT,
  warning_id TEXT,
  assessment_id TEXT
);
CREATE TABLE IF NOT EXISTS assessments(
  id TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  assessment_type TEXT NOT NULL,
  subject_type TEXT NOT NULL,
  subject_id TEXT NOT NULL,
  recognition_id TEXT,
  observation_id TEXT,
  field_id TEXT,
  batch_id TEXT,
  time_window TEXT,
  evidence_json TEXT,
  trust_status TEXT NOT NULL,
  risk_level TEXT NOT NULL DEFAULT 'none',
  decision_reason TEXT NOT NULL,
  warning_id TEXT,
  crop TEXT,
  disease TEXT,
  confidence REAL,
  model_version TEXT,
  policy_version TEXT,
  origin TEXT NOT NULL DEFAULT 'live',
  legacy_ref TEXT,
  event_ts TEXT,
  migration_ts TEXT,
  missing_evidence_json TEXT,
  created_by TEXT,
  created_ts TEXT
);
CREATE TABLE IF NOT EXISTS dispositions(
  id TEXT PRIMARY KEY,
  warning_id TEXT NOT NULL,
  assessment_id TEXT,
  action TEXT NOT NULL,
  outcome TEXT,
  note TEXT,
  actor TEXT,
  ts TEXT NOT NULL,
  created_ts TEXT
);
CREATE TABLE IF NOT EXISTS warnings(
  id TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  type TEXT NOT NULL DEFAULT 'forecast',
  crop TEXT,
  region TEXT NOT NULL,
  disease TEXT NOT NULL,
  week TEXT,
  target_week TEXT,
  target_step INTEGER,
  horizon_steps INTEGER,
  level TEXT NOT NULL,
  p_low REAL, p_medium REAL, p_high REAL,
  probability REAL,
  uncertainty REAL,
  threshold REAL,
  model_version TEXT,
  data_version TEXT,
  policy_version TEXT,
  scenario_id TEXT,
  evidence_json TEXT,
  drivers_json TEXT,
  action_json TEXT,
  owner TEXT,
  deadline_hint TEXT,
  status TEXT NOT NULL DEFAULT 'pending',
  trigger_count INTEGER NOT NULL DEFAULT 1,
  last_trigger_ts TEXT,
  source_recognition_id TEXT,
  ack_by TEXT, ack_ts TEXT,
  published_by TEXT, published_ts TEXT,
  disposed_by TEXT, disposed_ts TEXT, disposition TEXT, disposition_note TEXT,
  close_by TEXT, close_ts TEXT,
  outcome TEXT, outcome_note TEXT
);
CREATE TABLE IF NOT EXISTS panel(
  region TEXT NOT NULL, crop TEXT NOT NULL, disease TEXT NOT NULL, week TEXT NOT NULL,
  n_obs INTEGER, n_pos INTEGER, rate REAL, missing INTEGER DEFAULT 0,
  latent_x REAL, high INTEGER, scenario_id TEXT, data_version TEXT,
  PRIMARY KEY(region, crop, disease, week, scenario_id)
);
CREATE TABLE IF NOT EXISTS forecast_runs(
  id TEXT PRIMARY KEY, ts TEXT NOT NULL, scenario_id TEXT, origin_week TEXT,
  horizon INTEGER, model_version TEXT, data_version TEXT,
  region TEXT, crop TEXT, disease TEXT, p_high REAL, threshold REAL,
  uncertainty REAL, drivers_json TEXT
);
CREATE TABLE IF NOT EXISTS backtest_runs(
  id TEXT PRIMARY KEY, ts TEXT NOT NULL, scenario_id TEXT, model_version TEXT,
  data_version TEXT, metrics_json TEXT
);
CREATE TABLE IF NOT EXISTS regions(
  region_id TEXT PRIMARY KEY, country TEXT, name TEXT, name_en TEXT,
  lat REAL, lng REAL, supported_crops TEXT, coverage_level TEXT
);
CREATE TABLE IF NOT EXISTS kb_entries(
  id TEXT PRIMARY KEY, crop TEXT, disease TEXT, disease_zh TEXT, disease_en TEXT,
  hazard TEXT, impact_json TEXT, actions_json TEXT, favorable_context_json TEXT,
  evidence_level TEXT, applies_to_regions_json TEXT, curated INTEGER, partial INTEGER,
  sources_json TEXT
);
CREATE TABLE IF NOT EXISTS model_registry(
  model_version TEXT PRIMARY KEY, type TEXT, path TEXT, metrics_json TEXT,
  seed INTEGER, data_version TEXT, created_ts TEXT
);
CREATE TABLE IF NOT EXISTS data_registry(
  data_version TEXT PRIMARY KEY, path TEXT, sha256 TEXT, sources_json TEXT,
  license TEXT, split_json TEXT, missing_rate REAL, created_ts TEXT
);
CREATE TABLE IF NOT EXISTS run_registry(
  run_id TEXT PRIMARY KEY, ts TEXT NOT NULL, pipeline TEXT, config_json TEXT,
  seed INTEGER, artifacts_json TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS settings(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_by TEXT,
  updated_ts TEXT
);
CREATE TABLE IF NOT EXISTS predictions(
  id TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  actor TEXT,
  source TEXT,
  region TEXT,
  disease TEXT,
  week TEXT,
  target_week TEXT,
  level TEXT,
  p_low REAL, p_medium REAL, p_high REAL,
  threshold REAL,
  model_version TEXT,
  data_version TEXT,
  recognition_id TEXT
);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  actor TEXT,
  action TEXT NOT NULL,
  object_id TEXT,
  detail TEXT
);
CREATE TABLE IF NOT EXISTS batches(
  batch_id TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  username TEXT,
  status TEXT NOT NULL DEFAULT 'pending',
  crop TEXT,
  country TEXT,
  province TEXT,
  county TEXT,
  field_id TEXT,
  n_files INTEGER NOT NULL DEFAULT 0,
  n_ok INTEGER NOT NULL DEFAULT 0,
  n_fail INTEGER NOT NULL DEFAULT 0,
  n_dup INTEGER NOT NULL DEFAULT 0,
  manifest_name TEXT,
  manifest_sha256 TEXT,
  raw_dir TEXT,
  model_version TEXT,
  data_version TEXT,
  error TEXT,
  started_ts TEXT,
  finished_ts TEXT,
  note TEXT
);
CREATE TABLE IF NOT EXISTS batch_files(
  batch_id TEXT NOT NULL,
  filename TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  sha256 TEXT,
  size_bytes INTEGER,
  captured_at TEXT,
  crop TEXT,
  country TEXT,
  province TEXT,
  county TEXT,
  field_id TEXT,
  lat REAL,
  lng REAL,
  error_code TEXT,
  error_msg TEXT,
  recognition_id TEXT,
  warning_id TEXT,
  layer TEXT,
  created_ts TEXT,
  PRIMARY KEY(batch_id, filename)
);
CREATE TABLE IF NOT EXISTS fields(
  field_id TEXT PRIMARY KEY,
  country TEXT,
  province TEXT NOT NULL,
  county TEXT,
  name TEXT,
  crop TEXT,
  lat REAL,
  lng REAL,
  area_ha REAL,
  owner TEXT,
  created_ts TEXT,
  data_version TEXT
);
CREATE TABLE IF NOT EXISTS field_forecasts(
  id TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  field_id TEXT NOT NULL,
  crop TEXT,
  disease TEXT,
  horizon INTEGER NOT NULL,
  probability REAL,
  threshold REAL,
  uncertainty REAL,
  level TEXT,
  target_ts TEXT,
  model_version TEXT,
  data_version TEXT,
  features_json TEXT
);
CREATE TABLE IF NOT EXISTS llm_usage(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  username TEXT,
  mode TEXT NOT NULL,
  purpose TEXT,
  prompt_tokens INTEGER DEFAULT 0,
  completion_tokens INTEGER DEFAULT 0,
  total_tokens INTEGER DEFAULT 0,
  latency_ms INTEGER,
  ok INTEGER NOT NULL DEFAULT 1,
  fallback TEXT,
  error TEXT
);
CREATE TABLE IF NOT EXISTS data_catalog(
  entry_id TEXT PRIMARY KEY,
  generated_at TEXT,
  payload_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_rec_ts ON recognitions(ts);
CREATE INDEX IF NOT EXISTS idx_rec_region ON recognitions(region, crop, ts);
CREATE INDEX IF NOT EXISTS idx_warn_status ON warnings(status);
CREATE INDEX IF NOT EXISTS idx_warn_key ON warnings(crop, region, disease, week, status);
CREATE INDEX IF NOT EXISTS idx_batch_files_b ON batch_files(batch_id, status);
CREATE INDEX IF NOT EXISTS idx_field_fc ON field_forecasts(field_id, id);
CREATE INDEX IF NOT EXISTS idx_assess_rec ON assessments(recognition_id, ts);
CREATE INDEX IF NOT EXISTS idx_assess_subject ON assessments(subject_type, subject_id, ts);
CREATE INDEX IF NOT EXISTS idx_assess_warn ON assessments(warning_id);
CREATE INDEX IF NOT EXISTS idx_disp_warn ON dispositions(warning_id, ts);
-- ---------------------------------------------------------------- 场景化气象链路
-- 场景是**配置的假设**：地点、时间、数据集都是模拟参数，不是图片的真实拍摄元数据。
CREATE TABLE IF NOT EXISTS scenarios(
  scenario_id TEXT PRIMARY KEY,
  scenario_name TEXT NOT NULL,
  crop TEXT NOT NULL,
  disease TEXT NOT NULL,
  location_country TEXT,
  location_province TEXT,
  county TEXT,
  latitude REAL, longitude REAL,
  assumed_start_date TEXT,
  assumed_end_date TEXT,
  dataset_id TEXT,
  scenario_assumption TEXT,
  weather_regime TEXT,
  label_mode TEXT DEFAULT 'simulated_label',
  qualification TEXT NOT NULL DEFAULT 'simulation',
  created_ts TEXT, created_by TEXT
);
CREATE TABLE IF NOT EXISTS scenario_samples(
  sample_id TEXT PRIMARY KEY,
  dataset_id TEXT, scenario_id TEXT,
  crop TEXT, disease TEXT, image_label TEXT,
  image_path TEXT, batch_id TEXT, recognition_id TEXT,
  label INTEGER, label_source TEXT,
  sim_label INTEGER, sim_label_source TEXT,
  data_version TEXT, assigned_ts TEXT
);
CREATE TABLE IF NOT EXISTS weather_runs(
  run_id TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  scenario_ids_json TEXT,
  start_date TEXT, end_date TEXT,
  regime TEXT, rule_version TEXT, seed INTEGER,
  n_records INTEGER DEFAULT 0, n_hours INTEGER DEFAULT 0, n_days INTEGER DEFAULT 0,
  n_scenarios INTEGER DEFAULT 0,
  status TEXT, error TEXT,
  coverage_json TEXT, quality_json TEXT,
  source TEXT NOT NULL DEFAULT 'synthetic',
  created_by TEXT
);
CREATE TABLE IF NOT EXISTS weather_records(
  id TEXT PRIMARY KEY,
  scenario_id TEXT NOT NULL,
  ts TEXT NOT NULL, date TEXT NOT NULL, hour INTEGER,
  temp_c REAL, rh_pct REAL, rain_mm REAL, wind_ms REAL,
  regime TEXT, rule_version TEXT, run_id TEXT,
  source TEXT NOT NULL DEFAULT 'synthetic',
  data_status TEXT NOT NULL DEFAULT 'simulated',
  created_ts TEXT
);
CREATE TABLE IF NOT EXISTS sample_weather(
  id TEXT PRIMARY KEY,
  sample_id TEXT, dataset_id TEXT, scenario_id TEXT,
  crop TEXT, disease TEXT, image_label TEXT,
  assumed_event_start TEXT, assumed_event_end TEXT,
  window_days INTEGER,
  weather_window_start TEXT, weather_window_end TEXT,
  feature_ref TEXT, association_method TEXT,
  feature_version TEXT, created_ts TEXT
);
CREATE TABLE IF NOT EXISTS weather_features(
  id TEXT PRIMARY KEY,
  scenario_id TEXT, window_days INTEGER,
  window_start TEXT, window_end TEXT,
  tmean_c REAL, tmax_c REAL, tmin_c REAL, rh_mean REAL,
  high_humidity_hours INTEGER, high_humidity_days INTEGER,
  rain_sum_mm REAL, rain_days INTEGER, consecutive_rain_days INTEGER,
  th_combo_hours INTEGER, missing_rate REAL, n_hours INTEGER, n_days INTEGER,
  feature_version TEXT, rule_version TEXT,
  source TEXT NOT NULL DEFAULT 'synthetic', created_ts TEXT
);
CREATE TABLE IF NOT EXISTS wx_train_sets(
  data_version TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  label_source TEXT, n_samples INTEGER, n_positive INTEGER, n_negative INTEGER,
  n_scenarios INTEGER, n_features INTEGER, feature_version TEXT,
  split_json TEXT, path TEXT, run_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_wx_rec ON weather_records(scenario_id, ts);
CREATE INDEX IF NOT EXISTS idx_wx_feat ON weather_features(scenario_id, window_days);
CREATE INDEX IF NOT EXISTS idx_sw_scan ON sample_weather(scenario_id, sample_id);
CREATE INDEX IF NOT EXISTS idx_ss_scen ON scenario_samples(scenario_id, label);
-- ---------------------------------------------------------------- 运行上下文 / 数据包
CREATE TABLE IF NOT EXISTS packs(
  pack_id TEXT PRIMARY KEY,
  pack_version TEXT NOT NULL,
  schema_version TEXT NOT NULL,
  name TEXT NOT NULL,
  mode TEXT NOT NULL DEFAULT 'scenario',
  source TEXT,
  license TEXT,
  created_at TEXT,
  manifest_json TEXT NOT NULL,
  manifest_sha256 TEXT,
  capabilities_json TEXT,
  crop_scope_json TEXT,
  pest_scope_json TEXT,
  region_scope_json TEXT,
  status TEXT NOT NULL DEFAULT 'validated',
  quality_json TEXT,
  activated_at TEXT,
  created_by TEXT
);
CREATE TABLE IF NOT EXISTS runs(
  run_id TEXT PRIMARY KEY,
  pack_id TEXT NOT NULL,
  execution_scope TEXT NOT NULL DEFAULT 'scenario',
  execution_type TEXT NOT NULL DEFAULT 'full',
  model_bundle_version TEXT,
  rule_bundle_version TEXT,
  runtime_config_version TEXT,
  status TEXT NOT NULL DEFAULT 'queued',
  started_at TEXT,
  finished_at TEXT,
  created_by TEXT,
  meta_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_packs_status ON packs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_runs_pack ON runs(pack_id, started_at);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status, started_at);
"""

# 表结构增量迁移：列名 -> ALTER 语句（SQLite 不支持 IF NOT EXISTS 加列）
_MIGRATE = {
    # 新库也必须带这三列：repo.user_info 会 SELECT nickname/org/province
    "users": {"nickname": "TEXT", "org": "TEXT", "province": "TEXT"},
    "recognitions": {
        "batch_id": "TEXT", "sha256": "TEXT", "top3_json": "TEXT", "raw_conf": "REAL",
        "temperature": "REAL", "confirm_status": "TEXT NOT NULL DEFAULT 'pending'",
        "confirm_by": "TEXT", "confirm_ts": "TEXT", "confirm_note": "TEXT",
        "severity": "TEXT", "warning_id": "TEXT", "field_id": "TEXT", "county": "TEXT",
        "crop_declared": "TEXT", "crop_pred": "TEXT", "crop_route": "TEXT",
        "image_quality_json": "TEXT", "route_json": "TEXT", "task_status": "TEXT",
        "assessment_id": "TEXT",
        # 中期资格：识别记录继承批次性质；单图恒为 unvalidated
        "qualification": "TEXT", "source_type": "TEXT",
    },
    "warnings": {
        "target_week": "TEXT", "trigger_count": "INTEGER NOT NULL DEFAULT 1",
        "last_trigger_ts": "TEXT", "source_recognition_id": "TEXT",
        "published_by": "TEXT", "published_ts": "TEXT",
        "disposed_by": "TEXT", "disposed_ts": "TEXT",
        "disposition": "TEXT", "disposition_note": "TEXT",
        "type": "TEXT NOT NULL DEFAULT 'forecast'", "target_step": "INTEGER",
        "horizon_steps": "INTEGER", "probability": "REAL", "uncertainty": "REAL",
        "policy_version": "TEXT", "scenario_id": "TEXT",
        "drivers_json": "TEXT", "action_json": "TEXT",
        "owner": "TEXT", "deadline_hint": "TEXT",
        # 诊断预警对象：scope/type/level/status + 层级与追溯字段
        "scope": "TEXT NOT NULL DEFAULT 'plant'", "field_id": "TEXT",
        "province": "TEXT", "county": "TEXT", "batch_id": "TEXT",
        "object_key": "TEXT", "window_key": "TEXT",
        "confidence": "REAL", "deadline_ts": "TEXT", "updated_ts": "TEXT",
        "origin_id": "TEXT",
        # v5：正式预警 source/追溯引用；watch/info 历史行保留但 formal=0
        "source": "TEXT", "formal": "INTEGER NOT NULL DEFAULT 1",
        "assessment_refs_json": "TEXT", "evidence_refs_json": "TEXT",
        "legacy_level": "TEXT", "migrated_to_assessment": "TEXT",
        # 中期资格模型（CRG-MIDTERM-01）：六个正交维度，缺一不可回答问题"它凭什么算业务"
        "risk_time_basis": "TEXT", "source_type": "TEXT",
        "processing_stage": "TEXT", "qualification": "TEXT",
        "operational_status": "TEXT", "operational_status_reason": "TEXT",
    },
    "batches": {
        # 批次来源性质：real（用户上传）/ demo（历史演示图包）；NULL 视为未核实
        "batch_kind": "TEXT", "qualification": "TEXT",
    },
    "assessments": {
        "qualification": "TEXT",
        # 严重度评价（任务书二级成果）：单独列，避免和识别置信度混为一谈
        "severity": "TEXT", "severity_status": "TEXT",
        "severity_source": "TEXT", "severity_version": "TEXT",
    },
    "observations": {
        "field_id": "TEXT", "county": "TEXT", "confidence": "REAL", "triage": "TEXT",
        "warning_id": "TEXT", "assessment_id": "TEXT", "qualification": "TEXT",
    },
    "sessions": {"csrf": "TEXT"},
    "users": {"nickname": "TEXT", "approved_by": "TEXT", "approved_ts": "TEXT",
              "last_login_ts": "TEXT"},
}

DEFAULT_SETTINGS = {
    "alert_p_high": "0.5",
    "alert_p_high_v2": "0.35",
    "risk_model_default": "v2",
    "batch_max_images": "30",
    # 第三层地块趋势：分级阈值与提示阈值
    "trend_level_threshold": "0.55",
    "trend_hint_threshold": "0.40",
    # LLM 配额：未配置 key 时一律走规则/知识库 fallback
    "llm_enabled": "1",
    "llm_daily_limit": "200",
    "llm_monthly_limit": "3000",
    "llm_per_user_daily": "40",
    "llm_max_tokens": "700",
    "llm_timeout_s": "20",
    "llm_retry": "1",
    "llm_fallback": "rules_kb",
    "registration_open": "1",
    "default_role": "field",
}


def conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        for table, cols in _MIGRATE.items():
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        # 旧口径迁移：manual_confirm 曾被写进 record_type，现拆成确认状态
        c.execute("""UPDATE recognitions SET confirm_status='confirmed',
                     confirm_ts=COALESCE(confirm_ts, ts), record_type='model'
                     WHERE record_type='manual_confirm'""")
        c.execute("""UPDATE warnings SET published_by=COALESCE(published_by, ack_by),
                     published_ts=COALESCE(published_ts, ack_ts)
                     WHERE ack_by IS NOT NULL""")
        c.execute("UPDATE warnings SET trigger_count=1 WHERE trigger_count IS NULL")
        # v4 口径迁移：4 状态 + info/watch/warning/urgent + 预警类型
        c.execute("UPDATE warnings SET status='acknowledged' WHERE status='ack'")
        c.execute("""UPDATE warnings SET level=CASE level
                     WHEN 'high' THEN 'warning' WHEN 'medium' THEN 'watch'
                     WHEN 'low' THEN 'info' ELSE level END
                     WHERE level IN ('high','medium','low')""")
        c.execute("UPDATE warnings SET type='forecast' WHERE type IS NULL OR type=''")
        c.execute("UPDATE warnings SET probability=COALESCE(probability, p_high)")
        c.execute("UPDATE warnings SET target_step=1 WHERE type='forecast' AND target_step IS NULL")
        c.execute("UPDATE warnings SET target_step=0 WHERE type='current_risk' AND target_step IS NULL")
        for k, v in DEFAULT_SETTINGS.items():
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        c.execute("CREATE INDEX IF NOT EXISTS idx_rec_warn ON recognitions(warning_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_obs_record ON observations(record_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_warn_type ON warnings(type, status)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_warn_qual ON warnings(qualification, operational_status, status)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_forecast_key ON forecast_runs(region, crop, disease, horizon, ts)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_panel_key ON panel(region, crop, disease, week)")
    # 全链路层（run/pack/资源/场景/评估/决策/编排）：新表 + 兼容列，幂等
    try:
        from .chain import schema as chain_schema
        with conn() as c2:
            chain_schema.init(c2)
    except Exception:
        pass


# ---------------------------------------------------------------- 口令/会话
def hash_password(pw: str, iterations: int = 120_000) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _a, it, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(it))
        return secrets.compare_digest(calc.hex(), dk)
    except Exception:
        return False


def ensure_admin(password: str | None = None) -> None:
    with conn() as c:
        row = c.execute("SELECT 1 FROM users WHERE username='admin'").fetchone()
        if row:
            return
        pw = password or secrets.token_urlsafe(12)
        c.execute("INSERT INTO users(username,password_hash,role,status,created_ts) VALUES(?,?,?,?,?)",
                  ("admin", hash_password(pw), "admin", "active", time.strftime("%Y-%m-%dT%H:%M:%S")))
        if not password:
            print(f"[store] 初始管理员口令：{pw}（仅本次打印，请登录后修改）", flush=True)


def login(username: str, password: str) -> tuple[str, str] | None:
    with conn() as c:
        r = c.execute("SELECT * FROM users WHERE username=? AND status='active'", (username,)).fetchone()
        if not r or not verify_password(password, r["password_hash"]):
            return None
        token = secrets.token_urlsafe(32); csrf = secrets.token_urlsafe(24)
        c.execute("INSERT INTO sessions(token_hash,username,expires_ts,created_ts,csrf) VALUES(?,?,?,?,?)",
                  (hashlib.sha256(token.encode()).hexdigest(), username,
                   time.time() + 12 * 3600, time.strftime("%Y-%m-%dT%H:%M:%S"), csrf))
        return token, csrf


def whoami(token: str) -> str | None:
    if not token:
        return None
    with conn() as c:
        r = c.execute("SELECT username,expires_ts FROM sessions WHERE token_hash=?",
                      (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        if not r or r["expires_ts"] < time.time():
            return None
        return r["username"]


def role_of(username: str) -> str:
    with conn() as c:
        r = c.execute("SELECT role FROM users WHERE username=?", (username,)).fetchone()
        return r["role"] if r else "user"


def csrf_of(token: str) -> str | None:
    if not token:
        return None
    with conn() as c:
        r = c.execute("SELECT csrf FROM sessions WHERE token_hash=?",
                      (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        return r["csrf"] if r else None


# ---------------------------------------------------------------- 业务写入
def add_recognition(rec: dict) -> None:
    rec = {"batch_id": None, "sha256": None, "top3_json": None, "raw_conf": None,
           "temperature": None, "confirm_status": "pending", "confirm_by": None,
           "confirm_ts": None, "confirm_note": None, "severity": None, "warning_id": None, **rec}
    with conn() as c:
        c.execute("""INSERT OR REPLACE INTO recognitions
            (id,ts,crop,label,label_zh,conf,triage,ood_dist,region,image_path,
             record_type,provenance,model_version,data_version,username,batch_id,sha256,
             top3_json,raw_conf,temperature,confirm_status,confirm_by,confirm_ts,
             confirm_note,severity,warning_id)
            VALUES(:id,:ts,:crop,:label,:label_zh,:conf,:triage,:ood_dist,:region,:image_path,
                   :record_type,:provenance,:model_version,:data_version,:username,:batch_id,:sha256,
                   :top3_json,:raw_conf,:temperature,:confirm_status,:confirm_by,:confirm_ts,
                   :confirm_note,:severity,:warning_id)""", rec)


def find_duplicate(sha256: str, crop: str, region: str, hours: int = 24) -> dict | None:
    if not sha256:
        return None
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - hours * 3600))
    with conn() as c:
        r = c.execute("""SELECT * FROM recognitions
                         WHERE sha256=? AND crop=? AND region=? AND ts>=?
                         ORDER BY ts DESC LIMIT 1""", (sha256, crop, region, since)).fetchone()
        return dict(r) if r else None


LEVEL_MAP = {"high": "warning", "medium": "watch", "low": "info"}


def norm_level(level: str | None) -> str:
    level = (level or "info").strip()
    return LEVEL_MAP.get(level, level)


def add_warning(w: dict) -> None:
    w = {"target_week": None, "target_step": None, "horizon_steps": None,
         "type": "forecast", "probability": w.get("p_high"), "uncertainty": None,
         "p_low": None, "p_medium": None, "p_high": None, "threshold": None,
         "model_version": None, "data_version": None, "evidence_json": "{}",
         "policy_version": "warn-policy-v1", "scenario_id": None,
         "drivers_json": None, "action_json": None, "owner": None, "deadline_hint": None,
         "trigger_count": 1, "last_trigger_ts": w.get("ts"),
         "source_recognition_id": None, "published_by": None, "published_ts": None,
         "disposed_by": None, "disposed_ts": None, "disposition": None,
         "disposition_note": None, **w}
    w["level"] = norm_level(w.get("level"))
    with conn() as c:
        c.execute("""INSERT OR REPLACE INTO warnings
            (id,ts,type,crop,region,disease,week,target_week,target_step,horizon_steps,level,
             p_low,p_medium,p_high,probability,uncertainty,threshold,
             model_version,data_version,policy_version,scenario_id,evidence_json,
             drivers_json,action_json,owner,deadline_hint,status,trigger_count,last_trigger_ts,
             source_recognition_id,published_by,published_ts,disposed_by,disposed_ts,
             disposition,disposition_note)
            VALUES(:id,:ts,:type,:crop,:region,:disease,:week,:target_week,:target_step,:horizon_steps,:level,
                   :p_low,:p_medium,:p_high,:probability,:uncertainty,:threshold,
                   :model_version,:data_version,:policy_version,:scenario_id,:evidence_json,
                   :drivers_json,:action_json,:owner,:deadline_hint,'pending',:trigger_count,:last_trigger_ts,
                   :source_recognition_id,:published_by,:published_ts,:disposed_by,:disposed_ts,
                   :disposition,:disposition_note)""", w)


def find_open_warning(crop: str, region: str, disease: str, week: str) -> dict | None:
    with conn() as c:
        r = c.execute("""SELECT * FROM warnings
                         WHERE crop=? AND region=? AND disease=? AND week=?
                           AND status IN ('pending','acknowledged','disposed')
                         ORDER BY ts DESC LIMIT 1""", (crop, region, disease, week)).fetchone()
        return dict(r) if r else None


def find_open_warning_v4(wtype: str, region: str, crop: str, disease: str,
                         target_step: int | None) -> dict | None:
    with conn() as c:
        r = c.execute("""SELECT * FROM warnings
                         WHERE type=? AND region=? AND crop=? AND disease=?
                           AND COALESCE(target_step,-1)=COALESCE(?,-1)
                           AND status IN ('pending','acknowledged','disposed')
                         ORDER BY ts DESC LIMIT 1""",
                      (wtype, region, crop, disease, target_step)).fetchone()
        return dict(r) if r else None


def touch_warning(wid: str, recognition_id: str | None, detail: dict | None = None) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    with conn() as c:
        c.execute("""UPDATE warnings SET trigger_count=trigger_count+1, last_trigger_ts=?,
                     source_recognition_id=COALESCE(?, source_recognition_id) WHERE id=?""",
                  (ts, recognition_id, wid))
        c.execute("INSERT INTO events(ts,actor,action,object_id,detail) VALUES(?,?,?,?,?)",
                  (ts, "system", "warning_trigger", wid,
                   json.dumps(detail or {"recognition_id": recognition_id}, ensure_ascii=False)))


def link_recognition(rid: str, wid: str) -> None:
    with conn() as c:
        c.execute("UPDATE recognitions SET warning_id=? WHERE id=?", (wid, rid))


def update_warning(wid: str, action: str, actor: str, outcome: str | None = None,
                   note: str | None = None, disposition: str | None = None) -> bool:
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    with conn() as c:
        if action == "ack":
            cur = c.execute("""UPDATE warnings SET status='acknowledged', ack_by=?, ack_ts=?,
                               published_by=COALESCE(published_by, ?),
                               published_ts=COALESCE(published_ts, ?)
                               WHERE id=? AND status='pending'""", (actor, ts, actor, ts, wid))
        elif action == "dispose":
            cur = c.execute("""UPDATE warnings SET status='disposed', disposed_by=?, disposed_ts=?,
                               disposition=?, disposition_note=?
                               WHERE id=? AND status IN ('pending','acknowledged')""",
                            (actor, ts, disposition, note, wid))
        elif action == "close":
            cur = c.execute("""UPDATE warnings SET status='closed', close_by=?, close_ts=?,
                               outcome=?, outcome_note=?
                               WHERE id=? AND status IN ('pending','acknowledged','disposed')""",
                            (actor, ts, outcome, note, wid))
        else:
            return False
        ok = cur.rowcount > 0
        if ok:
            c.execute("INSERT INTO events(ts,actor,action,object_id,detail) VALUES(?,?,?,?,?)",
                      (ts, actor, f"warning_{action}", wid,
                       json.dumps({"outcome": outcome, "note": note, "disposition": disposition},
                                  ensure_ascii=False)))
        return ok


def review_recognition(rid: str, actor: str, decision: str, note: str = "") -> dict | None:
    """人工复核：confirmed / rejected。不改写 record_type（模型来源保留）。"""
    if decision not in ("confirmed", "rejected"):
        return None
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    with conn() as c:
        cur = c.execute("""UPDATE recognitions SET confirm_status=?, confirm_by=?, confirm_ts=?,
                           confirm_note=? WHERE id=?""", (decision, actor, ts, note, rid))
        if cur.rowcount <= 0:
            return None
        c.execute("INSERT INTO events(ts,actor,action,object_id,detail) VALUES(?,?,?,?,?)",
                  (ts, actor, f"record_{decision}", rid, json.dumps({"note": note}, ensure_ascii=False)))
        r = c.execute("SELECT * FROM recognitions WHERE id=?", (rid,)).fetchone()
        return dict(r) if r else None


def confirm_recognition(rid: str, actor: str, note: str = "") -> bool:
    return review_recognition(rid, actor, "confirmed", note) is not None


def log_event(actor: str | None, action: str, object_id: str | None = None, detail: dict | None = None):
    with conn() as c:
        c.execute("INSERT INTO events(ts,actor,action,object_id,detail) VALUES(?,?,?,?,?)",
                  (time.strftime("%Y-%m-%dT%H:%M:%S"), actor, action, object_id,
                   json.dumps(detail or {}, ensure_ascii=False)))


# ---------------------------------------------------------------- 设置
def get_setting(key: str, default: str | None = None) -> str | None:
    with conn() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default


def get_alert_threshold() -> float:
    try:
        return float(get_setting("alert_p_high", "0.5") or 0.5)
    except ValueError:
        return 0.5


def get_v2_threshold() -> float:
    try:
        return float(get_setting("alert_p_high_v2", "0.35") or 0.35)
    except ValueError:
        return 0.35


def set_setting(key: str, value: str, actor: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    with conn() as c:
        c.execute("""INSERT INTO settings(key,value,updated_by,updated_ts) VALUES(?,?,?,?)
                     ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                     updated_by=excluded.updated_by, updated_ts=excluded.updated_ts""",
                  (key, value, actor, ts))
        c.execute("INSERT INTO events(ts,actor,action,object_id,detail) VALUES(?,?,?,?,?)",
                  (ts, actor, "setting_update", key, json.dumps({"value": value}, ensure_ascii=False)))


def list_settings() -> dict:
    with conn() as c:
        return {r["key"]: {"value": r["value"], "updated_by": r["updated_by"],
                           "updated_ts": r["updated_ts"]}
                for r in c.execute("SELECT * FROM settings ORDER BY key")}


# ---------------------------------------------------------------- 预测记录
def add_prediction(p: dict) -> None:
    with conn() as c:
        c.execute("""INSERT OR REPLACE INTO predictions
            (id,ts,actor,source,region,disease,week,target_week,level,p_low,p_medium,p_high,
             threshold,model_version,data_version,recognition_id)
            VALUES(:id,:ts,:actor,:source,:region,:disease,:week,:target_week,:level,
                   :p_low,:p_medium,:p_high,:threshold,:model_version,:data_version,:recognition_id)""", p)


def list_predictions(limit: int = 20, region: str | None = None,
                     disease: str | None = None) -> list[dict]:
    where = " WHERE 1=1"
    args: list = []
    if region:
        where += " AND region=?"; args.append(region)
    if disease:
        where += " AND disease=?"; args.append(disease)
    with conn() as c:
        return [dict(r) for r in c.execute(
            f"SELECT * FROM predictions{where} ORDER BY ts DESC LIMIT ?", args + [limit])]


# ---------------------------------------------------------------- 查询
def counts() -> dict:
    with conn() as c:
        q = lambda s, a=(): c.execute(s, a).fetchone()[0]
        return {
            "recognitions": q("SELECT COUNT(*) FROM recognitions"),
            "recognitions_today": q("SELECT COUNT(*) FROM recognitions WHERE ts>=date('now','localtime')"),
            "recognitions_confirmed": q("SELECT COUNT(*) FROM recognitions WHERE confirm_status='confirmed'"),
            "recognitions_review": q("SELECT COUNT(*) FROM recognitions WHERE triage='review'"),
            "recognitions_reject": q("SELECT COUNT(*) FROM recognitions WHERE triage='reject'"),
            "warnings": q("SELECT COUNT(*) FROM warnings"),
            "warnings_pending": q("SELECT COUNT(*) FROM warnings WHERE status='pending'"),
            "warnings_ack": q("SELECT COUNT(*) FROM warnings WHERE status IN ('acknowledged','ack')"),
            "warnings_open": q("SELECT COUNT(*) FROM warnings WHERE status IN ('pending','acknowledged','disposed','ack')"),
            "warnings_closed": q("SELECT COUNT(*) FROM warnings WHERE status='closed'"),
            "warnings_high": q("SELECT COUNT(*) FROM warnings WHERE level IN ('warning','urgent')"),
            "warnings_high_pending": q("SELECT COUNT(*) FROM warnings WHERE level IN ('warning','urgent') AND status='pending'"),
            "observations": q("SELECT COUNT(*) FROM observations"),
            "predictions": q("SELECT COUNT(*) FROM predictions"),
            "panel": q("SELECT COUNT(*) FROM panel"),
            "kb_entries": q("SELECT COUNT(*) FROM kb_entries"),
            "regions": q("SELECT COUNT(*) FROM regions"),
            "events": q("SELECT COUNT(*) FROM events"),
            "users": q("SELECT COUNT(*) FROM users"),
        }


def list_recognitions(limit: int = 50, offset: int = 0, crop: str | None = None,
                      label: str | None = None, triage: str | None = None,
                      region: str | None = None, confirm_status: str | None = None,
                      date_from: str | None = None, date_to: str | None = None,
                      sort: str = "ts", order: str = "desc", q: str | None = None,
                      country: str | None = None):
    where = " WHERE 1=1"
    args: list = []
    for col, val in (("crop", crop), ("label", label), ("triage", triage),
                     ("region", region), ("confirm_status", confirm_status)):
        if val:
            where += f" AND {col}=?"; args.append(val)
    if country:
        regions = geo.regions_of(country)
        if not regions:
            where += " AND 1=0"
        else:
            where += f" AND region IN ({','.join('?' * len(regions))})"
            args += regions
    if q:
        where += " AND (label LIKE ? OR label_zh LIKE ? OR region LIKE ? OR id LIKE ?)"
        args += [f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%"]
    if date_from:
        where += " AND ts>=?"; args.append(date_from)
    if date_to:
        where += " AND ts<=?"; args.append(date_to + "T23:59:59" if len(date_to) == 10 else date_to)
    sort = sort if sort in {"ts", "conf", "label", "triage", "ood_dist"} else "ts"
    order = "ASC" if str(order).lower() == "asc" else "DESC"
    sql = f"SELECT * FROM recognitions{where} ORDER BY {sort} {order} LIMIT ? OFFSET ?"
    with conn() as c:
        total = c.execute(f"SELECT COUNT(*) FROM recognitions{where}", args).fetchone()[0]
        items = [dict(r) for r in c.execute(sql, args + [limit, offset])]
    return {"total": int(total), "items": items}


def add_observation(o: dict) -> dict:
    """由已复核的识别记录生成标准化观测记录；同一记录幂等。"""
    if o.get("record_id"):
        existed = observation_for_record(o["record_id"])
        if existed:
            return existed
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    oid = "O-" + now.replace("-", "").replace(":", "").replace("T", "") + "-" + secrets.token_hex(3)
    row = {"id": oid, "ts": o.get("ts") or now, "record_id": o.get("record_id"),
           "region": o.get("region"), "crop": o.get("crop"), "disease": o.get("disease"),
           "disease_zh": o.get("disease_zh"), "week": o.get("week"),
           "source": o.get("source") or "recognition_review", "note": o.get("note") or "",
           "actor": o.get("actor"), "created_ts": now}
    with conn() as c:
        c.execute("""INSERT INTO observations
            (id,ts,record_id,region,crop,disease,disease_zh,week,source,note,actor,created_ts)
            VALUES(:id,:ts,:record_id,:region,:crop,:disease,:disease_zh,:week,:source,:note,:actor,:created_ts)""", row)
    return row


def observation_for_record(rid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM observations WHERE record_id=? ORDER BY created_ts DESC LIMIT 1",
                      (rid,)).fetchone()
    return dict(r) if r else None


def get_observation(oid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM observations WHERE id=?", (oid,)).fetchone()
    return dict(r) if r else None


def list_observations(limit: int = 50, offset: int = 0, region: str | None = None,
                      crop: str | None = None, q: str | None = None,
                      country: str | None = None):
    where = " WHERE 1=1"
    args: list = []
    for col, val in (("region", region), ("crop", crop)):
        if val:
            where += f" AND {col}=?"; args.append(val)
    if country:
        regions = geo.regions_of(country)
        if not regions:
            where += " AND 1=0"
        else:
            where += f" AND region IN ({','.join('?' * len(regions))})"
            args += regions
    if q:
        where += " AND (id LIKE ? OR disease LIKE ? OR disease_zh LIKE ? OR note LIKE ?)"
        args += [f"%{q}%"] * 4
    with conn() as c:
        total = c.execute(f"SELECT COUNT(*) FROM observations{where}", args).fetchone()[0]
        items = [dict(r) for r in c.execute(
            f"SELECT * FROM observations{where} ORDER BY created_ts DESC, id DESC LIMIT ? OFFSET ?",
            args + [limit, offset])]
    return {"total": int(total), "items": items}


def get_recognition(rid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM recognitions WHERE id=?", (rid,)).fetchone()
        return dict(r) if r else None


def list_users():
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT id,username,role,status,created_ts FROM users ORDER BY id")]


def create_user(username: str, password: str, role: str = "user") -> bool:
    try:
        with conn() as c:
            c.execute("INSERT INTO users(username,password_hash,role,status,created_ts) VALUES(?,?,?,?,?)",
                      (username, hash_password(password), role, "active",
                       time.strftime("%Y-%m-%dT%H:%M:%S")))
        return True
    except sqlite3.IntegrityError:
        return False


def reset_password(username: str, password: str) -> bool:
    with conn() as c:
        cur = c.execute("UPDATE users SET password_hash=? WHERE username=?",
                        (hash_password(password), username))
        return cur.rowcount > 0


def list_warnings(limit: int = 50, offset: int = 0, status: str | None = None,
                  crop: str | None = None, region: str | None = None,
                  level: str | None = None, q: str | None = None,
                  date_from: str | None = None, date_to: str | None = None,
                  country: str | None = None, type: str | None = None,
                  target_step: int | None = None):
    base = " WHERE 1=1"
    base_args: list = []
    for col, val in (("crop", crop), ("region", region), ("type", type)):
        if val:
            base += f" AND {col}=?"; base_args.append(val)
    if target_step is not None:
        base += " AND target_step=?"; base_args.append(int(target_step))
    if level:
        base += " AND level=?"; base_args.append(norm_level(level))
    if country:
        regions = geo.regions_of(country)
        if not regions:
            base += " AND 1=0"
        else:
            base += f" AND region IN ({','.join('?' * len(regions))})"
            base_args += regions
    if q:
        base += " AND (id LIKE ? OR disease LIKE ? OR region LIKE ? OR outcome LIKE ?)"
        base_args += [f"%{q}%"] * 4
    if date_from:
        base += " AND ts>=?"; base_args.append(date_from)
    if date_to:
        base += " AND ts<=?"; base_args.append(date_to + "T23:59:59" if len(date_to) == 10 else date_to)
    where, args = base, list(base_args)
    if status:
        where += " AND status=?"; args.append(status)
    with conn() as c:
        total = c.execute(f"SELECT COUNT(*) FROM warnings{where}", args).fetchone()[0]
        items = [dict(r) for r in c.execute(
            f"SELECT * FROM warnings{where} ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?",
            args + [limit, offset])]
        stats = {
            "total": c.execute(f"SELECT COUNT(*) FROM warnings{base}", base_args).fetchone()[0],
            "by_status": {r["status"]: r["n"] for r in c.execute(
                f"SELECT status,COUNT(*) n FROM warnings{base} GROUP BY status", base_args)},
            "by_level": {r["level"]: r["n"] for r in c.execute(
                f"SELECT level,COUNT(*) n FROM warnings{base} GROUP BY level", base_args)},
            "by_crop": {r["crop"]: r["n"] for r in c.execute(
                f"SELECT crop,COUNT(*) n FROM warnings{base} GROUP BY crop", base_args)},
        }
    return {"total": int(total), "items": items, "stats": stats}


def get_warning(wid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM warnings WHERE id=?", (wid,)).fetchone()
        return dict(r) if r else None


def warning_events(wid: str) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM events WHERE object_id=? ORDER BY id", (wid,))]


def events_for(obj_id: str, limit: int = 200) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM events WHERE object_id=? ORDER BY id LIMIT ?", (obj_id, limit))]


def warning_records(wid: str, limit: int = 50) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM recognitions WHERE warning_id=? ORDER BY ts DESC LIMIT ?", (wid, limit))]


def audit_events(limit: int = 100, action: str | None = None) -> list[dict]:
    where = "" if not action else " WHERE action=?"
    args: list = [] if not action else [action]
    with conn() as c:
        return [dict(r) for r in c.execute(
            f"SELECT * FROM events{where} ORDER BY id DESC LIMIT ?", args + [limit])]


def outcome_stats() -> dict:
    with conn() as c:
        rows = c.execute("""SELECT outcome, COUNT(*) n FROM warnings
                            WHERE outcome IS NOT NULL GROUP BY outcome""").fetchall()
        total = c.execute("SELECT COUNT(*) FROM warnings WHERE status='closed'").fetchone()[0]
    out = {r["outcome"]: r["n"] for r in rows}
    fp = out.get("false_positive", 0)
    return {"by_outcome": out, "total_closed": int(total),
            "false_positive_rate": round(fp / total, 4) if total else None}


def trend_recognitions(days: int = 14) -> list[dict]:
    with conn() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT substr(ts,1,10) d, crop, COUNT(*) n FROM recognitions
               WHERE ts>=date('now','localtime', ?) GROUP BY d, crop ORDER BY d""", (f"-{days} day",))]
    return rows


def top_diseases(limit: int = 10) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(
            """SELECT crop,label,label_zh,COUNT(*) n FROM recognitions
               GROUP BY crop,label ORDER BY n DESC LIMIT ?""", (limit,))]


def triage_dist() -> dict:
    with conn() as c:
        return {r["triage"]: r["n"] for r in c.execute(
            "SELECT triage,COUNT(*) n FROM recognitions GROUP BY triage")}


def warning_region_stats() -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(
            """SELECT region,COUNT(*) n,SUM(status='pending') pending,
                      SUM(status IN ('acknowledged','ack')) ack,SUM(status='disposed') disposed,
                      SUM(status='closed') closed,
                      SUM(level IN ('warning','urgent')) high
               FROM warnings GROUP BY region ORDER BY n DESC""")]


def coverage(country: str | None = None) -> list[dict]:
    where, args = "", []
    if country:
        regions = geo.regions_of(country)
        if not regions:
            return []
        where = f" WHERE region IN ({','.join('?' * len(regions))})"
        args = regions
    with conn() as c:
        rows = [dict(r) for r in c.execute(
            f"""SELECT region,crop,COUNT(*) n,SUM(confirm_status='confirmed') confirmed,
                      SUM(confirm_status='rejected') rejected,SUM(triage='review') review,
                      SUM(triage='reject') rejects,COUNT(DISTINCT substr(ts,1,10)) days,
                      COUNT(DISTINCT batch_id) batches,MIN(ts) first_ts,MAX(ts) last_ts
               FROM recognitions{where} GROUP BY region,crop ORDER BY n DESC""", args)]
        weeks = [dict(r) for r in c.execute(
            f"""SELECT region,crop,strftime('%Y-%W',ts) wk,COUNT(*) n
               FROM recognitions WHERE confirm_status='confirmed'
               {where.replace('WHERE', 'AND', 1) if where else ''}
               GROUP BY region,crop,wk HAVING n>=5""", args)]
    wkmap: dict = {}
    for w in weeks:
        wkmap.setdefault((w["region"], w["crop"]), set()).add(w["wk"])
    for r in rows:
        r["eligible_weeks"] = len(wkmap.get((r["region"], r["crop"]), set()))
    return rows


# ---------------------------------------------------------------- v4 区域图/知识/注册表
def upsert_regions(nodes: list[dict], edges: list[dict] | None = None) -> None:
    """只登记省/州节点；v4 地图按 config 的层级下钻，不建邻接边。"""
    with conn() as c:
        for n in nodes:
            c.execute("""INSERT OR REPLACE INTO regions
                (region_id,country,name,name_en,lat,lng,supported_crops,coverage_level)
                VALUES(?,?,?,?,?,?,?,?)""",
                      (n["region_id"], n["country"], n["name"], n["name_en"],
                       n["lat"], n["lng"], json.dumps(n["supported_crops"], ensure_ascii=False),
                       n["coverage_level"]))


def list_regions() -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM regions ORDER BY region_id")]


def upsert_kb(entries: list[dict]) -> None:
    with conn() as c:
        for e in entries:
            c.execute("""INSERT OR REPLACE INTO kb_entries
                (id,crop,disease,disease_zh,disease_en,hazard,impact_json,actions_json,
                 favorable_context_json,evidence_level,applies_to_regions_json,curated,
                 partial,sources_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (e["id"], e["crop"], e["disease"], e["disease_zh"], e["disease_en"],
                       e["hazard"], json.dumps(e["impact"], ensure_ascii=False),
                       json.dumps(e["actions"], ensure_ascii=False),
                       json.dumps(e["favorable_context"], ensure_ascii=False),
                       e["evidence_level"],
                       json.dumps(e["applies_to_regions"], ensure_ascii=False),
                       int(e["curated"]), int(e["partial"]),
                       json.dumps(e["sources"], ensure_ascii=False)))


def list_kb(crop: str | None = None) -> list[dict]:
    q = "SELECT * FROM kb_entries"
    args = []
    if crop:
        q += " WHERE crop=?"; args.append(crop)
    with conn() as c:
        rows = [dict(r) for r in c.execute(q, args)]
    for r in rows:
        for key in ("impact_json", "actions_json", "favorable_context_json",
                    "applies_to_regions_json", "sources_json"):
            try:
                r[key.replace("_json", "")] = json.loads(r.pop(key) or "null")
            except Exception:
                r[key.replace("_json", "")] = None
    return rows


def upsert_panel(rows: list[dict]) -> None:
    with conn() as c:
        c.executemany("""INSERT OR REPLACE INTO panel
            (region,crop,disease,week,n_obs,n_pos,rate,missing,latent_x,high,scenario_id,data_version)
            VALUES(:region,:crop,:disease,:week,:n_obs,:n_pos,:rate,:missing,
                   :latent_x,:high,:scenario_id,:data_version)""", rows)


def panel_counts(scenario_id: str | None = None) -> dict:
    where, args = "", []
    if scenario_id:
        where = " WHERE scenario_id=?"; args.append(scenario_id)
    with conn() as c:
        row = c.execute(f"""SELECT COUNT(*) n,COUNT(DISTINCT region) regions,
                            COUNT(DISTINCT week) weeks,COUNT(DISTINCT disease) diseases
                            FROM panel{where}""", args).fetchone()
        missing = c.execute(f"SELECT AVG(missing) m FROM panel{where}", args).fetchone()[0]
    return {**dict(row), "missing_rate": round(float(missing or 0), 4)}


def add_forecast_run(runs: list[dict]) -> None:
    with conn() as c:
        c.executemany("""INSERT OR REPLACE INTO forecast_runs
            (id,ts,scenario_id,origin_week,horizon,model_version,data_version,region,crop,
             disease,p_high,threshold,uncertainty,drivers_json)
            VALUES(:id,:ts,:scenario_id,:origin_week,:horizon,:model_version,:data_version,
                   :region,:crop,:disease,:p_high,:threshold,:uncertainty,:drivers_json)""", runs)


def latest_forecast(region: str | None = None, crop: str | None = None,
                    disease: str | None = None, limit: int = 500) -> list[dict]:
    where = " WHERE 1=1"; args = []
    for col, val in (("region", region), ("crop", crop), ("disease", disease)):
        if val:
            where += f" AND {col}=?"; args.append(val)
    with conn() as c:
        rows = [dict(r) for r in c.execute(
            f"SELECT * FROM forecast_runs{where} ORDER BY ts DESC, horizon LIMIT ?",
            args + [limit])]
    return rows


def add_backtest_run(b: dict) -> None:
    with conn() as c:
        c.execute("""INSERT OR REPLACE INTO backtest_runs
            (id,ts,scenario_id,model_version,data_version,metrics_json)
            VALUES(:id,:ts,:scenario_id,:model_version,:data_version,:metrics_json)""", b)


def latest_backtest(scenario_id: str | None = None) -> dict | None:
    q = "SELECT * FROM backtest_runs"
    args = []
    if scenario_id:
        q += " WHERE scenario_id=?"; args.append(scenario_id)
    q += " ORDER BY ts DESC LIMIT 1"
    with conn() as c:
        r = c.execute(q, args).fetchone()
    if not r:
        return None
    d = dict(r)
    try:
        d["metrics"] = json.loads(d.pop("metrics_json") or "{}")
    except Exception:
        d["metrics"] = {}
    return d


def registry_put(table: str, row: dict) -> None:
    allowed = {"model_registry", "data_registry", "run_registry"}
    if table not in allowed:
        raise ValueError(table)
    with conn() as c:
        keys = list(row)
        c.execute(f"INSERT OR REPLACE INTO {table}({','.join(keys)}) "
                  f"VALUES({','.join('?' * len(keys))})", [row[k] for k in keys])


def registry_all(table: str) -> list[dict]:
    if table not in {"model_registry", "data_registry", "run_registry"}:
        raise ValueError(table)
    with conn() as c:
        return [dict(r) for r in c.execute(f"SELECT * FROM {table}")]


def warning_counts_by_type() -> dict:
    with conn() as c:
        rows = c.execute("""SELECT type,status,COUNT(*) n FROM warnings GROUP BY type,status""")
        out: dict = {}
        for r in rows:
            out.setdefault(r["type"], {}).setdefault(r["status"], r["n"])
        return out
