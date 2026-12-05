# -*- coding: utf-8 -*-
"""全链路 schema：新表 + 兼容列 + 幂等迁移。

被 `store.init()` 调用（store 末尾延迟导入），因此这里不能反向 import store。
所有 DDL 都是 IF NOT EXISTS；列迁移先查 PRAGMA；回填只补 NULL，不改已分类行。
"""
from __future__ import annotations

import sqlite3

DDL = """
CREATE TABLE IF NOT EXISTS pack_files(
  pack_id TEXT NOT NULL,
  rel_path TEXT NOT NULL,
  role TEXT,
  sha256 TEXT,
  bytes INTEGER,
  rows INTEGER,
  status TEXT NOT NULL DEFAULT 'ok',
  detail_json TEXT,
  created_at TEXT,
  PRIMARY KEY(pack_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_pack_files_role ON pack_files(pack_id, role);

CREATE TABLE IF NOT EXISTS model_bundles(
  bundle_id TEXT PRIMARY KEY,
  crop_id TEXT,
  model_type TEXT NOT NULL,
  architecture TEXT,
  weights_path TEXT,
  class_mapping_json TEXT,
  preprocessing_json TEXT,
  calibration_json TEXT,
  metrics_json TEXT,
  status TEXT NOT NULL DEFAULT 'candidate',
  created_at TEXT,
  activated_at TEXT,
  created_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_model_bundles ON model_bundles(model_type, status);

CREATE TABLE IF NOT EXISTS rule_bundles(
  bundle_id TEXT PRIMARY KEY,
  crop_id TEXT,
  pest_id TEXT,
  rule_type TEXT NOT NULL,
  version TEXT,
  condition_json TEXT,
  threshold_json TEXT,
  scope_json TEXT,
  effective_from TEXT,
  effective_to TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT,
  created_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_rule_bundles ON rule_bundles(rule_type, status);

CREATE TABLE IF NOT EXISTS runtime_configs(
  config_id TEXT PRIMARY KEY,
  version TEXT NOT NULL,
  name TEXT,
  config_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT,
  created_by TEXT
);

CREATE TABLE IF NOT EXISTS planting_cycles(
  cycle_id TEXT PRIMARY KEY,
  field_id TEXT NOT NULL,
  crop TEXT,
  planted_at TEXT,
  harvest_at TEXT,
  growth_stage TEXT,
  run_id TEXT,
  pack_id TEXT,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_planting_field ON planting_cycles(field_id, planted_at);

CREATE TABLE IF NOT EXISTS scenario_truth(
  truth_id TEXT PRIMARY KEY,
  run_id TEXT,
  scenario_id TEXT,
  field_id TEXT,
  crop TEXT,
  pest_id TEXT,
  state TEXT NOT NULL,
  onset_date TEXT,
  severity_timeline_json TEXT,
  spread_json TEXT,
  truth_version TEXT,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_truth_run ON scenario_truth(run_id, field_id);

CREATE TABLE IF NOT EXISTS scenario_weather(
  weather_id TEXT PRIMARY KEY,
  run_id TEXT,
  pack_id TEXT,
  scenario_id TEXT,
  field_id TEXT,
  event_time TEXT,
  valid_time TEXT,
  issued_at TEXT,
  temp_c REAL,
  rh_pct REAL,
  rain_mm REAL,
  wind_ms REAL,
  source TEXT,
  data_status TEXT NOT NULL DEFAULT 'simulated',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_scw_run ON scenario_weather(run_id, field_id, event_time);

CREATE TABLE IF NOT EXISTS feature_snapshots(
  snapshot_id TEXT PRIMARY KEY,
  run_id TEXT,
  feature_version TEXT,
  cutoff_time TEXT,
  target_window TEXT,
  rows_path TEXT,
  row_count INTEGER,
  schema_json TEXT,
  sha256 TEXT,
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS pipeline_runs(
  pipeline_id TEXT PRIMARY KEY,
  run_id TEXT,
  name TEXT,
  status TEXT NOT NULL DEFAULT 'queued',
  spec_json TEXT,
  created_at TEXT,
  started_at TEXT,
  finished_at TEXT,
  error TEXT
);
CREATE INDEX IF NOT EXISTS idx_pipeline_run ON pipeline_runs(run_id, created_at);

CREATE TABLE IF NOT EXISTS tasks(
  task_id TEXT PRIMARY KEY,
  pipeline_id TEXT,
  run_id TEXT,
  task_type TEXT NOT NULL,
  target TEXT,
  status TEXT NOT NULL DEFAULT 'queued',
  progress REAL NOT NULL DEFAULT 0,
  stage TEXT,
  attempt INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  input_json TEXT,
  output_json TEXT,
  idempotency_key TEXT UNIQUE,
  created_at TEXT,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_pipeline ON tasks(pipeline_id, created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, created_at);

CREATE TABLE IF NOT EXISTS task_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  from_status TEXT,
  to_status TEXT,
  detail_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_events ON task_events(task_id, id);

CREATE TABLE IF NOT EXISTS artifacts(
  artifact_id TEXT PRIMARY KEY,
  run_id TEXT,
  task_id TEXT,
  kind TEXT,
  path TEXT,
  sha256 TEXT,
  rows INTEGER,
  schema_json TEXT,
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS data_lineage(
  lineage_id TEXT PRIMARY KEY,
  run_id TEXT,
  from_type TEXT NOT NULL,
  from_id TEXT,
  to_type TEXT NOT NULL,
  to_id TEXT,
  relation TEXT,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_lineage_to ON data_lineage(to_type, to_id);
CREATE INDEX IF NOT EXISTS idx_lineage_from ON data_lineage(from_type, from_id);

CREATE TABLE IF NOT EXISTS warning_groups(
  group_id TEXT PRIMARY KEY,
  scope TEXT,
  object_key TEXT,
  crop TEXT,
  pest_id TEXT,
  window_from TEXT,
  window_to TEXT,
  status TEXT NOT NULL DEFAULT 'open',
  created_at TEXT,
  updated_at TEXT
);
"""

# 兼容列：表 -> {列: 类型}
COLUMNS = {
    "recognitions": {"run_id": "TEXT", "pack_id": "TEXT", "execution_scope": "TEXT"},
    "warnings": {
        "run_id": "TEXT", "pack_id": "TEXT", "execution_scope": "TEXT",
        "warning_group_id": "TEXT", "warning_type": "TEXT",
        "source_assessment_id": "TEXT", "prediction_id": "TEXT",
        "valid_from": "TEXT", "valid_until": "TEXT",
        "lifecycle_state": "TEXT", "rule_bundle_version": "TEXT",
    },
    "assessments": {
        "run_id": "TEXT", "pack_id": "TEXT", "execution_scope": "TEXT",
        "target_window": "TEXT", "feature_cutoff": "TEXT",
        "feature_snapshot_id": "TEXT", "method_type": "TEXT",
        "method_version": "TEXT", "risk_score": "REAL",
        "reason_codes_json": "TEXT", "evidence_refs_json": "TEXT",
        "prediction_id": "TEXT", "superseded_by": "TEXT",
    },
    "observations": {"run_id": "TEXT", "pack_id": "TEXT", "execution_scope": "TEXT",
                     "severity": "TEXT", "observed_at": "TEXT"},
    "dispositions": {"run_id": "TEXT", "execution_scope": "TEXT"},
    "batches": {"run_id": "TEXT", "pack_id": "TEXT", "execution_scope": "TEXT"},
    "fields": {"run_id": "TEXT", "pack_id": "TEXT", "execution_scope": "TEXT",
               "planting_date": "TEXT", "growth_stage": "TEXT"},
    "scenarios": {"run_id": "TEXT", "pack_id": "TEXT", "execution_scope": "TEXT"},
    "predictions": {
        "run_id": "TEXT", "pack_id": "TEXT", "execution_scope": "TEXT",
        "risk_target_id": "TEXT", "crop": "TEXT", "pest_id": "TEXT",
        "field_id": "TEXT", "issued_at": "TEXT", "feature_cutoff_time": "TEXT",
        "target_start": "TEXT", "target_end": "TEXT", "horizon": "INTEGER",
        "predicted_value": "REAL", "probability_new": "REAL",
        "risk_level": "TEXT", "trend": "TEXT", "feature_snapshot_id": "TEXT",
        "explanation_json": "TEXT", "model_bundle_version": "TEXT",
        "created_ts": "TEXT", "province": "TEXT",
    },
}

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_warn_scope ON warnings(execution_scope, status);
CREATE INDEX IF NOT EXISTS idx_rec_scope ON recognitions(execution_scope, ts);
CREATE INDEX IF NOT EXISTS idx_assess_scope ON assessments(execution_scope, ts);
CREATE INDEX IF NOT EXISTS idx_obs_scope ON observations(execution_scope, ts);
CREATE INDEX IF NOT EXISTS idx_field_scope ON fields(execution_scope, province);
CREATE INDEX IF NOT EXISTS idx_warn_group ON warnings(warning_group_id);
"""

SCOPED_TABLES = ("recognitions", "warnings", "assessments", "observations",
                 "dispositions", "batches", "fields", "scenarios", "predictions")


def _cols(c: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def init(c: sqlite3.Connection) -> dict:
    """建表 + 补列 + 回填 + 索引；返回本次实际做的动作，便于测试断言幂等。"""
    report = {"created": [], "added": {}, "backfilled": {}}
    c.executescript(DDL)
    for table, cols in COLUMNS.items():
        have = _cols(c, table)
        if not have:
            continue
        for col, typ in cols.items():
            if col not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
                report["added"].setdefault(table, []).append(col)
    # 历史行补环境：老数据都是正式运行产生的，标 operational；
    # 只补 NULL，不覆盖已显式写入的 scenario/staging。
    for table in SCOPED_TABLES:
        if "execution_scope" not in _cols(c, table):
            continue
        cur = c.execute(f"UPDATE {table} SET execution_scope='operational' "
                        f"WHERE execution_scope IS NULL OR execution_scope=''")
        if cur.rowcount:
            report["backfilled"][table] = cur.rowcount
    # 老预警补生命周期状态（与 status 一一投影）
    if "lifecycle_state" in _cols(c, "warnings"):
        for status, state in (("pending", "clue"), ("acknowledged", "in_progress"),
                              ("disposed", "pending_review"), ("closed", "closed")):
            c.execute("UPDATE warnings SET lifecycle_state=? WHERE status=? "
                      "AND (lifecycle_state IS NULL OR lifecycle_state='')",
                      (state, status))
    c.executescript(INDEXES)
    return report
