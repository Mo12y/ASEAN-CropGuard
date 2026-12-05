# -*- coding: utf-8 -*-
"""V9 early2 数据库：DDL + 种子（18 类 / 建议 / 阈值 / 模型与规则指针）。

库：data_v9/app.db（与 data_pack 同库）。只做轻量表 + 指针，不做三套 CRUD。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# CG_DB_PATH 用于端到端演练/部署隔离；默认仍是 data_v9/app.db
DB = Path(os.environ.get("CG_DB_PATH") or (ROOT / "data_v9" / "app.db"))

CLASSES = [
    ("rice_healthy", "水稻", "健康", "none", 0.0),
    ("rice_blast", "水稻", "稻瘟病", "fungal", 0.15),
    ("rice_brown_spot", "水稻", "稻胡麻斑病", "fungal", 0.09),
    ("rice_narrow_brown_spot", "水稻", "稻窄条斑病", "fungal", 0.08),
    ("rice_bacterial_leaf_blight", "水稻", "白叶枯病", "bacterial", 0.14),
    ("rice_bacterial_leaf_streak", "水稻", "细菌性条斑病", "bacterial", 0.10),
    ("rice_bacterial_panicle_blight", "水稻", "细菌性穗枯病", "bacterial", 0.13),
    ("rice_sheath_blight", "水稻", "纹枯病", "fungal", 0.13),
    ("rice_leaf_tip_blight", "水稻", "叶尖枯病", "fungal", 0.12),
    ("rice_tungro", "水稻", "东格鲁病", "viral", 0.07),
    ("rice_hispa", "水稻", "稻铁甲虫", "pest", 0.0),
    ("rice_stem_borer", "水稻", "二化螟", "pest", 0.0),
    ("durian_algal", "榴莲", "藻斑病", "algal", 0.08),
    ("durian_blight", "榴莲", "疫病", "fungal", 0.14),
    ("durian_colletotrichum", "榴莲", "炭疽病", "fungal", 0.12),
    ("durian_healthy", "榴莲", "健康", "none", 0.0),
    ("durian_phomopsis", "榴莲", "拟茎点霉叶斑", "fungal", 0.09),
    ("durian_rhizoctonia", "榴莲", "立枯丝核病", "fungal", 0.11),
    # T4 taxonomy v2：Phomopsis 与 Leaf_rot 在照片上不可分（数据集 README 原文），合并为复合症；
    # 风险侧仍映射到 durian_phomopsis 的 θ/K 参数
    ("durian_phomopsis_complex", "榴莲", "拟茎点霉/叶腐复合症", "fungal", 0.09),
]

DDL = """
CREATE TABLE IF NOT EXISTS model_bundle(
  model_bundle_id TEXT PRIMARY KEY, version TEXT, crop TEXT, model_type TEXT,
  architecture TEXT, weights_path TEXT, class_mapping_json TEXT, preprocessing_json TEXT,
  calibration_json TEXT, ood_json TEXT, metrics_json TEXT, model_card_json TEXT,
  status TEXT, created_at TEXT, activated_at TEXT);

CREATE TABLE IF NOT EXISTS rule_bundle(
  rule_bundle_id TEXT PRIMARY KEY, version TEXT, crop TEXT, rule_type TEXT,
  thresholds_json TEXT, advice_json TEXT, status TEXT, created_at TEXT, activated_at TEXT);

CREATE TABLE IF NOT EXISTS diagnosis_record(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, pack_id TEXT, model_bundle_id TEXT,
  rule_bundle_id TEXT, image_path TEXT, sha256 TEXT, source_type TEXT DEFAULT 'online',
  crop TEXT, disease_class TEXT, confidence REAL, raw_conf REAL, calibrated_conf REAL,
  ood_score REAL, triage TEXT, severity INTEGER, severity_source TEXT, severity_conf REAL, lad REAL,
  lesion_count INTEGER, mean_lesion_area REAL, color_contrast REAL, progression_score REAL,
  diagnosis_status TEXT, model_version TEXT, data_version TEXT, created_by TEXT, created_at TEXT,
  user_id INTEGER, severity_model_version TEXT, theta_version TEXT, param_version TEXT,
  kb_version TEXT, weather_days_json TEXT, track_id INTEGER, capture_date TEXT);

CREATE TABLE IF NOT EXISTS forecast_record(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, diagnosis_id INTEGER,
  model_bundle_id TEXT, forecast_days INTEGER, predicted_severity REAL, predicted_trend TEXT,
  prediction_model_version TEXT, feature_version TEXT, label_status TEXT, evidence_status TEXT,
  generator_version TEXT, p_deteriorate REAL, lead_time_days INTEGER, future_lad REAL,
  created_at TEXT, UNIQUE(diagnosis_id, forecast_days, prediction_model_version));

CREATE TABLE IF NOT EXISTS warning_record(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, diagnosis_id INTEGER, rule_bundle_id TEXT,
  warning_type TEXT, warning_level TEXT, warning_reason TEXT, evidence_level TEXT,
  prediction_basis TEXT, generator_version TEXT, advice TEXT, confidence REAL,
  threshold_version TEXT, prediction_model_version TEXT, status TEXT DEFAULT 'active',
  created_at TEXT,
  UNIQUE(diagnosis_id, warning_type, threshold_version, prediction_model_version));

CREATE TABLE IF NOT EXISTS notification(
  id INTEGER PRIMARY KEY AUTOINCREMENT, object_id TEXT NOT NULL, day TEXT NOT NULL,
  level TEXT NOT NULL, payload TEXT, created_at TEXT,
  UNIQUE(object_id, day, level)
);

CREATE TABLE IF NOT EXISTS disease_class(
  class_code TEXT PRIMARY KEY, crop_type TEXT, disease_name TEXT, disease_type TEXT,
  description TEXT, progression_rate REAL);

CREATE TABLE IF NOT EXISTS warning_thresholds(key TEXT, value REAL, version TEXT, note TEXT);

CREATE TABLE IF NOT EXISTS disease_advice(crop TEXT, disease TEXT, level TEXT,
  advice TEXT, version TEXT, UNIQUE(crop, disease, level, version));

CREATE TABLE IF NOT EXISTS spark_job(job_id TEXT PRIMARY KEY, job_type TEXT, status TEXT,
  input_count INTEGER, output_count INTEGER, started_at TEXT, finished_at TEXT,
  error TEXT, meta_json TEXT);

CREATE TABLE IF NOT EXISTS dataset_info(id INTEGER PRIMARY KEY AUTOINCREMENT, pack_id TEXT,
  dataset_name TEXT, crop_type TEXT, source TEXT, version TEXT, license TEXT,
  image_count INTEGER, class_count INTEGER, status TEXT, quality_json TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS trace_event(id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT,
  entity_type TEXT, entity_id TEXT, action TEXT, payload_json TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS app_user(
  id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL, salt TEXT NOT NULL, role TEXT DEFAULT 'user',
  display_name TEXT, status TEXT DEFAULT 'active', created_at TEXT, last_login TEXT);

CREATE TABLE IF NOT EXISTS session_token(
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created_at TEXT, expires_at TEXT);

CREATE TABLE IF NOT EXISTS kb_entry(
  id INTEGER PRIMARY KEY AUTOINCREMENT, crop TEXT, class_code TEXT, symptom TEXT,
  prevention TEXT, source_ref TEXT, version TEXT, updated_at TEXT);

CREATE TABLE IF NOT EXISTS advice_record(
  id INTEGER PRIMARY KEY AUTOINCREMENT, diagnosis_id INTEGER, content TEXT,
  citations_json TEXT, fallback_used INTEGER DEFAULT 0, created_by INTEGER, created_at TEXT,
  sections_json TEXT, review_days INTEGER);

CREATE TABLE IF NOT EXISTS track_series(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, crop TEXT, site_key TEXT,
  label TEXT, created_at TEXT);
"""

# W2/W3/W6 新增表：本国·作物·病害维度的阈值、国家知识条目、预警生命周期、类别注册。
# 设计基准见 AI_DOCS/specs/FINAL_SIX_PACKAGE_DESIGN.md §5/§6/§9。
DDL_V2 = """
CREATE TABLE IF NOT EXISTS threshold_rule(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  country_code TEXT NOT NULL,
  crop TEXT NOT NULL,
  disease TEXT,
  stage TEXT,
  metric TEXT NOT NULL,
  theta REAL NOT NULL,
  comparator TEXT DEFAULT 'gte',
  source_type TEXT NOT NULL,
  source_ref TEXT NOT NULL,
  source_date TEXT,
  version TEXT NOT NULL,
  enabled INTEGER DEFAULT 1,
  note TEXT,
  created_by INTEGER, created_at TEXT,
  UNIQUE(country_code, crop, disease, stage, metric, version));

CREATE INDEX IF NOT EXISTS ux_threshold_lookup
  ON threshold_rule(country_code, crop, disease, stage, enabled);

CREATE TABLE IF NOT EXISTS knowledge_entry(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  country_code TEXT NOT NULL,
  crop TEXT NOT NULL,
  pest_or_disease TEXT,
  category TEXT,
  applicable_stage TEXT,
  content TEXT NOT NULL,
  language TEXT,
  source_type TEXT,
  source_ref TEXT NOT NULL,
  source_date TEXT,
  verified_status TEXT DEFAULT 'unverified',
  verified_by INTEGER, verified_at TEXT,
  version TEXT NOT NULL,
  created_at TEXT,
  legacy_kb_id INTEGER);

CREATE INDEX IF NOT EXISTS ux_kb_country_crop
  ON knowledge_entry(country_code, crop, pest_or_disease);

CREATE TABLE IF NOT EXISTS class_registry(
  class_code TEXT PRIMARY KEY,
  crop TEXT,
  label_zh TEXT,
  status TEXT DEFAULT 'known',
  support_images INTEGER DEFAULT 0,
  prototype_path TEXT,
  model_version TEXT,
  registered_by INTEGER,
  registered_at TEXT,
  note TEXT);

CREATE TABLE IF NOT EXISTS warning_observation(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  warning_id INTEGER NOT NULL,
  obs_date TEXT NOT NULL,
  image_path TEXT,
  severity REAL,
  note TEXT,
  by_user INTEGER,
  created_at TEXT);

CREATE INDEX IF NOT EXISTS ux_obs_warning ON warning_observation(warning_id);

CREATE TABLE IF NOT EXISTS warning_action(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  warning_id INTEGER NOT NULL,
  action_type TEXT,
  content TEXT,
  taken_at TEXT,
  result TEXT,
  knowledge_id INTEGER,
  by_user INTEGER,
  created_at TEXT);

CREATE INDEX IF NOT EXISTS ux_action_warning ON warning_action(warning_id);

CREATE TABLE IF NOT EXISTS warning_event(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  warning_id INTEGER NOT NULL,
  from_state TEXT,
  to_state TEXT,
  reason TEXT,
  by_user INTEGER,
  created_at TEXT);

CREATE INDEX IF NOT EXISTS ux_event_warning ON warning_event(warning_id);
"""

ADVICE = [
    ("rice", "rice_blast", "high", "立即全田复查病斑扩展；控氮、间隙灌溉降湿；按当地登记药剂轮换用药，3 天内复评。"),
    ("rice", "rice_blast", "medium", "3 天内复查中心病株；控氮、保持浅水层；备好登记药剂。"),
    ("rice", "rice_blast", "low", "保持观察，7 天后复查；记录病斑变化。"),
    ("rice", "rice_bacterial_leaf_blight", "high", "立即排水晒田、停止串灌；清除病叶；按登记药剂防治，3 天内复评。"),
    ("rice", "rice_bacterial_leaf_blight", "medium", "3 天内复查；避免偏施氮肥与串灌；准备药剂。"),
    ("rice", "rice_brown_spot", "high", "增施钾肥、改善通风；按登记药剂防治，5 天内复评。"),
    ("rice", "rice_brown_spot", "medium", "7 天内复查；平衡施肥，避免密植。"),
    ("rice", "rice_tungro", "high", "重点防蚜虫/叶蝉传播；拔除重病株；5 天内复查。"),
    ("rice", "rice_tungro", "medium", "监测媒介昆虫密度；7 天内复查。"),
    ("durian", "durian_blight", "high", "疏枝通风、降低冠层湿度；按登记药剂防治，3 天内复评。"),
    ("durian", "durian_blight", "medium", "5 天内复查；改善排水与通风。"),
    ("durian", "durian_colletotrichum", "high", "清除病叶病果；按登记药剂防治，5 天内复评。"),
    ("durian", "durian_colletotrichum", "medium", "7 天内复查；避免叶面长时间结露。"),
]

THRESHOLDS = [("moderate_lad", 0.25, "warn-v9-prog3", "中度行动阈值（LAD 预警带）"),
              ("severe_lad", 0.50, "warn-v9-prog3", "重度行动阈值（LAD）"),
              ("lead_time_severe_days", 3.0, "warn-v9-prog3", "重度提前量"),
              ("lead_time_moderate_days", 7.0, "warn-v9-prog3", "中度提前量"),
              ("p_high", 0.80, "warn-v9-prog3", "高等级恶化概率"),
              ("p_medium", 0.60, "warn-v9-prog3", "中等级恶化概率"),
              ("min_confidence", 0.60, "warn-v9-prog3", "最小置信度"),
              ("delta_high", 0.10, "warn-v9-prog3", "7 天相对恶化高等级线"),
              ("delta_medium", 0.05, "warn-v9-prog3", "7 天相对恶化中等级线"),
              ("sev_min_conf", 0.80, "warn-v9-prog3", "专家头判 3 的最低置信度"),
              # 13.2 用户等级：状态比 r = s0 / θ 的分界（WP0 起不再写在代码里）
              ("level_high_ratio", 1.0, "warn-v9-prog3", "状态比 r≥此值为高等级"),
              ("level_medium_ratio", 0.5, "warn-v9-prog3", "状态比 r≥此值为中等级"),
              ("env_f_high", 0.7, "warn-v9-prog3", "环境轴 f 分界（未来窗口适宜度均值）"),
              # 复查节奏（规格 §9.1 建议值，配置化：改这三行即可调整，不写进代码）
              ("review_days_high", 3, "warn-v9-prog3", "较高风险复查间隔（天）"),
              ("review_days_medium", 7, "warn-v9-prog3", "需关注复查间隔（天）"),
              ("review_days_low", 14, "warn-v9-prog3", "低风险复查间隔（天）"),
              # 仅管理端 05 对象聚合分档，不参与用户等级
              ("admin_aggregation_high", 0.66, "warn-v9-prog3", "对象聚合高分档（管理端）"),
              ("admin_aggregation_medium", 0.33, "warn-v9-prog3", "对象聚合中分档（管理端）")]


DDL_CASE = """
-- case 契约（SYSTEM_REINTEGRATION_PLAN §3）：一个 case 一行，八态流转
-- 注意：CASE 是 SQLite 保留字，建表与查询都必须写 "case"（带双引号），
-- 表名仍按契约叫 case，不做改名。
CREATE TABLE IF NOT EXISTS "case" (
  case_id TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  image_sha TEXT, t0 TEXT, site_key TEXT, lat REAL, lon REAL,
  crop TEXT, disease TEXT, s0 REAL,
  theta_class_p75 REAL, theta_decision REAL, theta_unit TEXT, theta_rule_ref TEXT,
  ratio REAL, features_json TEXT, feature_version TEXT,
  p3 REAL, p7 REAL, p14 REAL, p30 REAL, p_star REAL, p_star_horizon INTEGER,
  calibrator_version TEXT,
  lead_days INTEGER, spray_window_start TEXT, spray_window_end TEXT,
  risk_index INTEGER, level TEXT, drivers_json TEXT, curve_json TEXT,
  severity_json TEXT,
  path TEXT, error_code TEXT, uncertain INTEGER DEFAULT 0,
  version_vector_json TEXT, state TEXT NOT NULL,
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS case_event (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id TEXT NOT NULL, from_state TEXT, to_state TEXT,
  actor TEXT, detail_json TEXT, created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_case_state ON "case"(state);
CREATE INDEX IF NOT EXISTS ix_case_created ON "case"(created_at);
CREATE TABLE IF NOT EXISTS case_notification (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id TEXT NOT NULL, day TEXT NOT NULL, level TEXT NOT NULL,
  channel TEXT, status TEXT, created_at TEXT,
  UNIQUE(case_id, day, level)
);
CREATE TABLE IF NOT EXISTS pack (
  pack_id TEXT PRIMARY KEY, source TEXT, n_total INTEGER, n_done INTEGER,
  n_failed INTEGER, status TEXT, created_at TEXT, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS pack_error (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pack_id TEXT NOT NULL, file TEXT, error_code TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS case_brief (
  case_id TEXT, model_set TEXT, prompt_version TEXT,
  content TEXT, created_at TEXT, PRIMARY KEY(case_id, model_set, prompt_version)
);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(path or DB, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def _migrate_v2(c: sqlite3.Connection) -> None:
    """W2/W3/W6 加法式迁移：只加列/加表，不改历史行语义。

    - warning_record 增加生命周期字段（state/level/trigger_json/...）；
    - 建 FTS5 索引（若 SQLite 未编译 FTS5 则跳过，检索自动退回 LIKE）；
    - 首次把 theta_by_class.csv 的 θ 作为 model_bootstrap 阈值入库（enabled=0，
      只作技术默认值，不冒充田间标准）；
    - 首次把 kb_entry 迁入 knowledge_entry（country_code='*'，标未核实）。
    每个首次动作都有幂等守卫，init() 被每个请求调用也不会重复写。
    """
    cols = {r[1] for r in c.execute("PRAGMA table_info(warning_record)")}
    for _name, _ddl in (("state", "TEXT"), ("level", "TEXT"),
                        ("trigger_json", "TEXT"), ("threshold_rule_id", "INTEGER"),
                        ("knowledge_ids", "TEXT"), ("review_due", "TEXT"),
                        ("closed_reason", "TEXT"), ("updated_at", "TEXT"),
                        ("country_code", "TEXT"), ("crop", "TEXT"),
                        ("disease", "TEXT"), ("site_key", "TEXT"),
                        # 同一对象重复触发去重 / 风险升级 / 解除后复发：三条关系都要留痕
                        ("dedup_key", "TEXT"), ("supersedes_id", "INTEGER"),
                        ("reopens_id", "INTEGER"), ("deduped_from", "INTEGER")):
        if _name not in cols:
            c.execute(f"ALTER TABLE warning_record ADD COLUMN {_name} {_ddl}")
    c.execute("UPDATE warning_record SET state='pending' WHERE state IS NULL")
    c.execute("CREATE INDEX IF NOT EXISTS ux_warning_dedup "
              "ON warning_record(dedup_key, state)")

    # FTS5：缺失时不影响功能（knowledge.py 会退回 LIKE）
    try:
        c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5("
                  "content, crop, pest_or_disease, content='knowledge_entry', "
                  "content_rowid='id')")
    except sqlite3.OperationalError:
        pass

    # ① θ 作为 bootstrap 阈值入库（只读展示用，enabled=0）
    if not c.execute("SELECT 1 FROM threshold_rule LIMIT 1").fetchone():
        csv = ROOT / "data_v9" / "labels" / "theta_by_class.csv"
        if csv.exists():
            import csv as _csv
            now = time.strftime("%Y-%m-%dT%H:%M:%S")
            with csv.open(encoding="utf-8-sig") as fh:   # 该 CSV 带 BOM，用 utf-8-sig
                for row in _csv.DictReader(fh):
                    cls = (row.get("class") or "").strip()
                    crop = (row.get("crop") or "").strip()
                    try:
                        theta = float(row.get("theta") or 0)
                    except ValueError:
                        continue
                    if not cls or theta <= 0:
                        continue
                    c.execute(
                        "INSERT OR IGNORE INTO threshold_rule(country_code,crop,disease,"
                        "stage,metric,theta,comparator,source_type,source_ref,source_date,"
                        "version,enabled,note,created_by,created_at) "
                        "VALUES('*',?,?, '*','lad_ratio',?,'gte','model_bootstrap',?,?,"
                        "'th-bootstrap-v9',0,?,NULL,?)",
                        (crop, cls, theta, "data_v9/labels/theta_by_class.csv",
                         now[:10], "训练集 s0 的 P75，仅技术默认值", now))
            c.execute("INSERT OR IGNORE INTO class_registry(class_code,crop,label_zh,status,"
                      "support_images,registered_at,note) "
                      "SELECT class_code, crop_type, disease_name, 'known', 0, ?, "
                      "'初始 19 类' FROM disease_class", (now,))

    # ② kb_entry → knowledge_entry（一次性，保留 legacy_kb_id 便于回溯）
    if not c.execute("SELECT 1 FROM knowledge_entry WHERE legacy_kb_id IS NOT NULL "
                     "LIMIT 1").fetchone():
        rows = c.execute("SELECT id,crop,class_code,symptom,prevention,source_ref,version "
                         "FROM kb_entry").fetchall()
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        for r in rows:
            body = "；".join(x for x in [(r["symptom"] or "").strip(),
                                         (r["prevention"] or "").strip()] if x)
            if not body:
                continue
            c.execute(
                "INSERT INTO knowledge_entry(country_code,crop,pest_or_disease,category,"
                "applicable_stage,content,language,source_type,source_ref,source_date,"
                "verified_status,version,created_at,legacy_kb_id) "
                "VALUES('*',?,?,'management','全生育期',?,'zh','legacy',?,NULL,"
                "'unverified',?,?,?)",
                (r["crop"] or "", r["class_code"], body, r["source_ref"] or "legacy:kb_entry",
                 r["version"] or "kb-migrated-v1", now, r["id"]))


def init(path: Path | None = None) -> None:
    p = path or DB
    p.parent.mkdir(parents=True, exist_ok=True)
    with connect(p) as c:
        c.executescript(DDL)
        c.executescript(DDL_V2)
        c.executescript(DDL_CASE)
        # 加法式迁移：严重度 30 天趋势（机理推演）单独存，不混进概率 curve_json
        ccols = {r[1] for r in c.execute('PRAGMA table_info("case")')}
        if "severity_json" not in ccols:
            c.execute('ALTER TABLE "case" ADD COLUMN severity_json TEXT')
        c.executemany("INSERT OR REPLACE INTO disease_class VALUES(?,?,?,?,?,?)",
                      [(a, b, c_, d, "", e) for a, b, c_, d, e in CLASSES])
        # disease_advice 唯一键 (crop,disease,level,version)：先清历史重复，再建唯一索引
        c.execute("DELETE FROM disease_advice WHERE rowid NOT IN ("
                  "SELECT MIN(rowid) FROM disease_advice "
                  "GROUP BY crop,disease,level,version)")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_disease_advice "
                  "ON disease_advice(crop,disease,level,version)")
        c.executemany("INSERT OR IGNORE INTO disease_advice VALUES(?,?,?,?,?)",
                      [(a, b, c_, d, "adv-v9") for a, b, c_, d in ADVICE])
        for k, v, ver, note in THRESHOLDS:
            if not c.execute("SELECT 1 FROM warning_thresholds WHERE key=? AND version=?",
                             (k, ver)).fetchone():
                c.execute("INSERT INTO warning_thresholds VALUES(?,?,?,?)", (k, v, ver, note))
        if not c.execute("SELECT 1 FROM rule_bundle WHERE status='active'").fetchone():
            c.execute("INSERT INTO rule_bundle VALUES(?,?,?,?,?,?,?,?,?)",
                      ("rb-warn-v9-prog1", "warn-v9-prog1", "both", "warning",
                       json.dumps({k: v for k, v, _n, _x in THRESHOLDS}, ensure_ascii=False),
                       json.dumps({f"{a}|{b}|{c_}": d for a, b, c_, d in ADVICE},
                                  ensure_ascii=False),
                       "active", time.strftime("%Y-%m-%dT%H:%M:%S"),
                       time.strftime("%Y-%m-%dT%H:%M:%S")))
        # 规则包指针必须跟 rules.py 版本一致：确保 warn-v9-prog3 active，旧版退休
        ver = THRESHOLDS[0][2]
        rid = f"rb-{ver}"
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        ok = c.execute("SELECT 1 FROM rule_bundle WHERE rule_bundle_id=?", (rid,)).fetchone()
        if not ok:
            c.execute("INSERT INTO rule_bundle VALUES(?,?,?,?,?,?,?,?,?)",
                      (rid, ver, "both", "warning",
                       json.dumps({k: v for k, v, _n, _x in THRESHOLDS}, ensure_ascii=False),
                       json.dumps({f"{a}|{b}|{c_}": d for a, b, c_, d in ADVICE},
                                  ensure_ascii=False),
                       "active", now, now))
        c.execute("UPDATE rule_bundle SET status='retired' "
                  "WHERE status='active' AND rule_bundle_id<>?", (rid,))
        # 只在真正切换启用状态时写 activated_at：schema.init() 被每个请求调用，
        # 无条件 UPDATE 会把“规则包何时启用”刷成每次请求的时间（审计不可信）。
        cur = c.execute("SELECT status, activated_at FROM rule_bundle "
                        "WHERE rule_bundle_id=?", (rid,)).fetchone()
        if not cur or cur["status"] != "active" or not cur["activated_at"]:
            c.execute("UPDATE rule_bundle SET status='active', activated_at=? "
                      "WHERE rule_bundle_id=?", (now, rid))
        # 轻量迁移：旧库没有 severity_conf（prog3 规则需要它收严“专家头判 3”）
        # 种子管理员：固定 admin / 123456（按用户要求长期使用该账号）
        if not c.execute("SELECT 1 FROM app_user LIMIT 1").fetchone():
            import hashlib
            salt = "cg-init-salt"
            h = hashlib.sha256(("123456" + salt).encode()).hexdigest()
            c.execute("INSERT INTO app_user(username,password_hash,salt,role,display_name,"
                      "status,created_at) VALUES(?,?,?,?,?,?,?)",
                      ("admin", h, salt, "admin", "系统管理员", "active",
                       time.strftime("%Y-%m-%dT%H:%M:%S")))
        cols = {r[1] for r in c.execute("PRAGMA table_info(diagnosis_record)")}
        for _name, _ddl in (("severity_conf", "REAL"), ("s0", "REAL"),
                            ("site_key", "TEXT"), ("risk_json", "TEXT"),
                            # WP1：记录归属（NULL = 匿名或历史记录）
                            ("user_id", "INTEGER"),
                            # WP2：版本化与逐日天气快照
                            ("severity_model_version", "TEXT"), ("theta_version", "TEXT"),
                            ("param_version", "TEXT"), ("kb_version", "TEXT"),
                            ("weather_days_json", "TEXT"), ("track_id", "INTEGER"),
                            # V4 迁移 M1：拍摄日期（选填，加法式）
                            ("capture_date", "TEXT"),
                            # T3：30 天风险概率模型输出（概率入库存证，不只写文案）
                            ("risk_prob", "REAL"), ("risk_model_version", "TEXT"),
                            # T7：批次归属（单次上传为 NULL）
                            ("batch_id", "TEXT"),
                            # T4 taxonomy v2：复合症映射到风险参数表的具体子类
                            ("risk_subclass", "TEXT"),
                            # T12（设计报告 §14.5）：预测五项落库，供列表与追溯
                            ("risk_index", "INTEGER"), ("level", "TEXT"),
                            ("lead_days", "INTEGER"), ("spray_window", "TEXT"),
                            ("curve", "TEXT"), ("drivers", "TEXT"),
                            ("uncertain", "INTEGER"), ("forecast_source", "TEXT")):
            if _name not in cols:
                c.execute(f"ALTER TABLE diagnosis_record ADD COLUMN {_name} {_ddl}")
        # T7.1 批次台账：一次上传的多对象作为一组
        c.execute("""CREATE TABLE IF NOT EXISTS diagnosis_batch(
                       id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT UNIQUE,
                       user_id INTEGER, n_images INTEGER, created_at TEXT)""")
        # V4 迁移 M1：建议分段与复查间隔（加法式，旧记录保持 NULL）
        acols = {r[1] for r in c.execute("PRAGMA table_info(advice_record)")}
        for _name, _ddl in (("sections_json", "TEXT"), ("review_days", "INTEGER")):
            if _name not in acols:
                c.execute(f"ALTER TABLE advice_record ADD COLUMN {_name} {_ddl}")
        # 全系统设计：知识条目核实状态 + 最后修改人（加法式，历史行默认未核实）
        kcols = {r[1] for r in c.execute("PRAGMA table_info(kb_entry)")}
        for _name, _ddl in (("verification_status", "TEXT"), ("updated_by", "INTEGER")):
            if _name not in kcols:
                c.execute(f"ALTER TABLE kb_entry ADD COLUMN {_name} {_ddl}")
        c.execute("UPDATE kb_entry SET verification_status='unverified' "
                  "WHERE verification_status IS NULL")
        # 全系统设计：审计必须能回答“谁操作的”；旧行无操作人，保持 NULL 由前端标注
        tcols = {r[1] for r in c.execute("PRAGMA table_info(trace_event)")}
        if "user_id" not in tcols:
            c.execute("ALTER TABLE trace_event ADD COLUMN user_id INTEGER")
        # W2/W3/W6 迁移放最后：class_registry 依赖 disease_class 已 seed，
        # 阈值 bootstrap 依赖 theta_by_class.csv，kb 迁移依赖 kb_entry 存量。
        _migrate_v2(c)
