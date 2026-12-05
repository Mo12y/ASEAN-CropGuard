# -*- coding: utf-8 -*-
"""数据资格（qualification）：判断一条记录凭什么是"业务"，而不是演示/仿真/未核实。

背景（CRG-MIDTERM-01）
--------------------
系统里同时存在四类东西：真实上传、历史演示图包、仿真时间序列、以及无法确认来源的旧记录。
过去它们都躺在同一张表里，用 `formal=1` 一刀切，导致"20 条紧急"这种把演示当成业务的错。

本模块只做一件事：给每条记录钉上六个正交维度，并且让"正式"变成可验证的结论而不是默认值。

    risk_time_basis   current | forecast        记录指向当前还是未来时间窗
    source_type       image_upload | image_batch | field_observation |
                      synthetic_timeseries | region_aggregate
    processing_stage  model_inference | rule_decision | simulation_output | manual_review
    qualification     validated | unvalidated | demo | simulation
    operational_status active | review_required | demo_only | simulation | retired
    claim_scope       复用 warnings.scope（plant / field / region）

硬规则
------
1. formal=1 ⇔ qualification=validated 且 operational_status=active；
2. demo / simulation / review_required 一律 formal=0，且不得通过接口提升为正式；
3. 未知（NULL）不升级：NULL 视为 unvalidated，绝不默认成正式业务；
4. forecast 只有在记录确实带有未来目标窗时才成立；仿真未来序列仍是 simulation。

迁移是幂等的：只填 NULL/空值，不动已经分类或人工修正过的行。
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

from . import config

# ---------------------------------------------------------------- 词表
QUAL_VALIDATED = "validated"
QUAL_UNVALIDATED = "unvalidated"
QUAL_DEMO = "demo"
QUAL_SIMULATION = "simulation"
# 规则型环境适宜性：有真实气象数据和规则依据，但不等于病害发生验证
QUAL_RULE_BASED = "rule_based"
QUALIFICATIONS = (QUAL_VALIDATED, QUAL_UNVALIDATED, QUAL_DEMO, QUAL_SIMULATION,
                  QUAL_RULE_BASED)

OP_ACTIVE = "active"
OP_REVIEW = "review_required"
OP_DEMO = "demo_only"
OP_SIMULATION = "simulation"
OP_ADVISORY = "advisory"
OP_RETIRED = "retired"
OPERATIONAL_STATUSES = (OP_ACTIVE, OP_REVIEW, OP_DEMO, OP_SIMULATION, OP_ADVISORY,
                        OP_RETIRED)

RISK_CURRENT = "current"
RISK_FORECAST = "forecast"

SRC_IMAGE_UPLOAD = "image_upload"
SRC_IMAGE_BATCH = "image_batch"
SRC_FIELD_OBS = "field_observation"
SRC_SYNTHETIC = "synthetic_timeseries"
SRC_REGION_AGG = "region_aggregate"
SRC_WEATHER = "weather_forecast"
SRC_SCENARIO = "scenario_weather"
SOURCE_TYPES = (SRC_IMAGE_UPLOAD, SRC_IMAGE_BATCH, SRC_FIELD_OBS,
                SRC_SYNTHETIC, SRC_REGION_AGG, SRC_WEATHER, SRC_SCENARIO)

STAGE_MODEL = "model_inference"
STAGE_RULE = "rule_decision"
STAGE_SIM = "simulation_output"
STAGE_MANUAL = "manual_review"

# 展示用中文标签（前端另有六语言字典；后端报告/CSV 用这套）
QUAL_ZH = {QUAL_VALIDATED: "正式", QUAL_UNVALIDATED: "待核查",
           QUAL_DEMO: "演示", QUAL_SIMULATION: "仿真",
           QUAL_RULE_BASED: "规则适宜性"}
OP_ZH = {OP_ACTIVE: "运行中", OP_REVIEW: "待核查", OP_DEMO: "演示只读",
         OP_SIMULATION: "仿真只读", OP_ADVISORY: "环境适宜性",
         OP_RETIRED: "已归档"}
SOURCE_ZH = {SRC_IMAGE_UPLOAD: "单图上传", SRC_IMAGE_BATCH: "图包批次",
             SRC_FIELD_OBS: "田间观测", SRC_SYNTHETIC: "仿真时序",
             SRC_REGION_AGG: "区域聚合", SRC_WEATHER: "气象预报",
             SRC_SCENARIO: "场景模拟气象"}
STAGE_ZH = {STAGE_MODEL: "模型推理", STAGE_RULE: "规则判定",
            STAGE_SIM: "仿真输出", STAGE_MANUAL: "人工复核"}

CONSEQUENCE = {
    QUAL_VALIDATED: "可进入正式预警队列并执行处置生命周期",
    QUAL_UNVALIDATED: "只作为待核查线索；补独立证据/人工核查后才可能升级",
    QUAL_DEMO: "仅用于演示与机制说明，不计入业务统计",
    QUAL_SIMULATION: "仅用于实验/情景推演，不代表真实风险或真实预测",
    QUAL_RULE_BASED: "只作环境适宜性提示，不代表病害发生，不进入正式病害预警队列",
}

# ---------------------------------------------------------------- 判定
def can_be_formal(qualification: str | None, operational_status: str | None) -> bool:
    """唯一判定入口：正式 = 已验证 且 运行中。别的组合都不是。"""
    return qualification == QUAL_VALIDATED and operational_status == OP_ACTIVE


def formal_from(qualification: str | None, operational_status: str | None,
                requested: int | None = None) -> int:
    """写入 formal 字段时统一走这里。

    不允许调用方"直接要求正式"：requested 只在资格成立时才被尊重，
    资格不成立时恒为 0。
    """
    if not can_be_formal(qualification, operational_status):
        return 0
    return 1 if requested is None else (1 if requested else 0)


def default_status(qualification: str) -> str:
    return {QUAL_VALIDATED: OP_ACTIVE, QUAL_UNVALIDATED: OP_REVIEW,
            QUAL_DEMO: OP_DEMO, QUAL_SIMULATION: OP_SIMULATION,
            QUAL_RULE_BASED: OP_ADVISORY}.get(
                qualification, OP_REVIEW)


def normalize_qual(v) -> str:
    q = (v or "").strip()
    return q if q in QUALIFICATIONS else QUAL_UNVALIDATED


def lifecycle_allowed(w: dict) -> tuple[bool, str]:
    """返回 (是否允许正式生命周期操作, 原因)。

    例外：execution_scope=scenario 的记录允许在**场景环境内**走完整生命周期
    （基线 §1.3），但它永远 formal=0、不出现在正式队列，也不对外发布。
    """
    if (w.get("execution_scope") or "") == "scenario":
        allowed, why = True, ""
        if w.get("status") == "closed":
            return False, "记录已关闭"
        return allowed, why
    q, op = w.get("qualification"), w.get("operational_status")
    if can_be_formal(q, op):
        return True, ""
    if q == QUAL_UNVALIDATED and op == OP_REVIEW:
        return False, "待核查线索只能记录观察或关闭线索，不能执行正式确认/处置/关闭"
    if q == QUAL_DEMO:
        return False, "演示数据只读，不参与处置流程"
    if q == QUAL_SIMULATION:
        return False, "仿真数据只读，不参与处置流程"
    if q == QUAL_RULE_BASED or op == OP_ADVISORY:
        return False, "环境适宜性只作参考，不进入病害处置流程"
    if op == OP_RETIRED:
        return False, "历史记录已归档，只读"
    return False, "当前记录不具备正式预警资格"


def resolve_time_basis(row: dict) -> tuple[str, str | None]:
    """风险时间依据 + 目标窗。

    只有确实是"未来目标窗"的记录才允许 forecast：
      - 类型必须是趋势/预测类；
      - 步长 ≥ 1；
      - 目标窗可由 target_week 或（预测起点 + 步长×7 天）解析出来；
      - 目标窗必须严格晚于预测起点。
    其余一律 current —— 宁可按"当前"处理，也不把没有未来窗口的记成预测。
    """
    wtype = (row.get("type") or "").lower()
    if wtype not in ("trend", "forecast"):
        return RISK_CURRENT, None
    try:
        step = int(row.get("horizon_steps") or row.get("target_step") or 0)
    except (TypeError, ValueError):
        step = 0
    if step < 1:
        return RISK_CURRENT, None
    origin = row.get("window_key") or row.get("week")
    target = row.get("target_week")
    if not target and origin:
        try:
            target = (date.fromisoformat(str(origin)[:10])
                      + timedelta(days=7 * step)).isoformat()
        except ValueError:
            target = None
    if not target:
        return RISK_CURRENT, None
    if origin:
        try:
            if date.fromisoformat(str(target)[:10]) <= date.fromisoformat(str(origin)[:10]):
                return RISK_CURRENT, target
        except ValueError:
            pass
    return RISK_FORECAST, target


# ---------------------------------------------------------------- 批次性质
def _sha256_file(p: Path) -> str | None:
    import hashlib
    try:
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def demo_batch_ids(c: sqlite3.Connection) -> set[str]:
    """历史演示图包批次。

    判定依据（任一成立即为 demo）：
      - 清单 SHA-256 与 data_v4/demo_pack/manifest.csv 一致；
      - raw_dir 落在 demo_pack 下；
      - batch_id 出现在 demo_pack/seed_summary.json；
      - settings.demo_batch_ids 显式登记。
    """
    ids: set[str] = set()
    demo_root = Path(config.ROOT) / "data_v4" / "demo_pack"
    sha = _sha256_file(demo_root / "manifest.csv")
    summary = demo_root / "seed_summary.json"
    seed_bid = None
    if summary.exists():
        try:
            seed_bid = json.loads(summary.read_text(encoding="utf-8")).get("batch_id")
        except Exception:
            seed_bid = None
    try:
        raw = c.execute("SELECT value FROM settings WHERE key='demo_batch_ids'").fetchone()
        if raw and raw[0]:
            ids.update(json.loads(raw[0]))
    except Exception:
        pass
    for r in c.execute("SELECT batch_id,manifest_sha256,raw_dir,note FROM batches"):
        bid, msha, rdir, note = r[0], r[1], (r[2] or ""), (r[3] or "")
        if bid == seed_bid:
            ids.add(bid)
        elif sha and msha and msha == sha:
            ids.add(bid)
        elif "demo_pack" in rdir.replace("\\", "/"):
            ids.add(bid)
        elif "demo" in note.lower() or "演示" in note:
            ids.add(bid)
    return ids


def batch_qualification(batch: dict | None, demo_ids: set[str]) -> str:
    if not batch:
        return QUAL_UNVALIDATED
    if batch.get("batch_id") in demo_ids:
        return QUAL_DEMO
    kind = (batch.get("batch_kind") or "").strip()
    if kind in ("demo", "simulation"):
        return kind
    q = (batch.get("qualification") or "").strip()
    if q in QUALIFICATIONS:
        return q
    return QUAL_UNVALIDATED


# ---------------------------------------------------------------- 主迁移
def pending_work(c: sqlite3.Connection) -> dict:
    """还没分类、需要回填的行数。全 0 时迁移是纯粹的空操作。"""
    def n(sql: str) -> int:
        try:
            return int(c.execute(sql).fetchone()[0] or 0)
        except sqlite3.Error:
            return 0
    return {
        "warnings": n("SELECT COUNT(*) FROM warnings "
                      "WHERE qualification IS NULL OR qualification=''"),
        "batches": n("SELECT COUNT(*) FROM batches "
                     "WHERE qualification IS NULL OR qualification=''"),
        "recognitions": n("SELECT COUNT(*) FROM recognitions "
                          "WHERE qualification IS NULL OR qualification=''"),
        "assessments": n("SELECT COUNT(*) FROM assessments "
                         "WHERE qualification IS NULL OR qualification=''"),
        "observations": n("SELECT COUNT(*) FROM observations "
                          "WHERE qualification IS NULL OR qualification=''"),
        "formal_violations": n("""SELECT COUNT(*) FROM warnings
                                  WHERE COALESCE(formal,1)=1 AND NOT (
                                    COALESCE(qualification,'')='validated'
                                    AND COALESCE(operational_status,'')='active')"""),
    }


def _backup(c: sqlite3.Connection, db_path: Path) -> str | None:
    """迁移前整库备份（sqlite 在线备份，WAL 下也一致）。"""
    try:
        bdir = db_path.parent / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        dest = bdir / f"{db_path.stem}-pre-midterm-{time.strftime('%Y%m%d-%H%M%S')}.db"
        target = sqlite3.connect(str(dest))
        try:
            c.backup(target)
        finally:
            target.close()
        return str(dest)
    except Exception:
        return None


def migrate(*, backup: bool = True, force: bool = False) -> dict:
    """幂等迁移：补列 → 分类 → 收紧 formal → 写报告。

    重复执行不改变任何已分类行；也不会把人工修正过的资格改回去。
    """
    from . import store

    db_path = Path(store.DB_PATH)
    with store.conn() as c:
        before = pending_work(c)
        report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "db": str(db_path),
                  "pending_before": before, "backup": None, "action": "noop",
                  "groups": {}, "changed": {}, "violations_before": before.get("formal_violations", 0),
                  "violations_fixed": 0}
        if not force and not any(before.values()):
            report["pending_after"] = before
            report["action"] = "noop"
            _log(report)
            return report

        if backup:
            report["backup"] = _backup(c, db_path)

        demo_ids = demo_batch_ids(c)

        # 1. 批次：先分类批次，识别记录才有依据
        for r in c.execute("SELECT batch_id,batch_kind,qualification,manifest_sha256,"
                           "raw_dir,note FROM batches").fetchall():
            row = dict(r)
            if row.get("qualification"):
                continue
            q = QUAL_DEMO if row["batch_id"] in demo_ids else QUAL_UNVALIDATED
            c.execute("""UPDATE batches SET qualification=?, batch_kind=?
                         WHERE batch_id=? AND (qualification IS NULL OR qualification='')""",
                      (q, "demo" if q == QUAL_DEMO else "real", row["batch_id"]))
            report["changed"]["batches"] = report["changed"].get("batches", 0) + 1

        # 2. 识别记录：继承批次性质；单图恒为未验证
        batch_q = {r["batch_id"]: (r["qualification"] or "")
                   for r in c.execute("SELECT batch_id,qualification FROM batches")}
        for r in c.execute("SELECT id,batch_id,provenance,qualification,source_type "
                           "FROM recognitions").fetchall():
            row = dict(r)
            if row.get("qualification"):
                continue
            bid = row.get("batch_id")
            q = batch_q.get(bid) or (QUAL_UNVALIDATED if bid else QUAL_UNVALIDATED)
            src = SRC_IMAGE_BATCH if bid else SRC_IMAGE_UPLOAD
            c.execute("""UPDATE recognitions SET qualification=?, source_type=?
                         WHERE id=? AND (qualification IS NULL OR qualification='')""",
                      (q, src, row["id"]))
            report["changed"]["recognitions"] = report["changed"].get("recognitions", 0) + 1

        # 3. 评估：识别类继承识别；趋势类恒为仿真
        rec_q = {r["id"]: (r["qualification"] or "") for r in
                 c.execute("SELECT id,qualification FROM recognitions")}
        for r in c.execute("SELECT id,assessment_type,recognition_id,qualification "
                           "FROM assessments").fetchall():
            row = dict(r)
            if row.get("qualification"):
                continue
            if row.get("assessment_type") == "field_trend_assessment":
                q = QUAL_SIMULATION
            else:
                q = rec_q.get(row.get("recognition_id")) or QUAL_UNVALIDATED
            c.execute("""UPDATE assessments SET qualification=?
                         WHERE id=? AND (qualification IS NULL OR qualification='')""",
                      (q, row["id"]))
            report["changed"]["assessments"] = report["changed"].get("assessments", 0) + 1

        # 4. 观测：历史仿真序列 → simulation；批次观测继承批次；其余未验证
        for r in c.execute("SELECT id,source,field_id,record_id,qualification "
                           "FROM observations").fetchall():
            row = dict(r)
            if row.get("qualification"):
                continue
            src = (row.get("source") or "").strip()
            if src == "field_history":
                q = QUAL_SIMULATION
            elif row.get("record_id"):
                rid = c.execute("SELECT batch_id FROM recognitions WHERE id=?",
                                (row["record_id"],)).fetchone()
                q = (batch_q.get(rid[0]) if rid else None) or QUAL_UNVALIDATED
            else:
                q = QUAL_UNVALIDATED
            c.execute("""UPDATE observations SET qualification=?
                         WHERE id=? AND (qualification IS NULL OR qualification='')""",
                      (q, row["id"]))
            report["changed"]["observations"] = report["changed"].get("observations", 0) + 1

        # 5. 预警：按实际 type/status/来源分类（不是按报告里的数字）
        for r in c.execute("""SELECT id,type,status,scope,level,formal,batch_id,source,
                                     horizon_steps,target_step,week,window_key,target_week,
                                     qualification,operational_status
                              FROM warnings""").fetchall():
            row = dict(r)
            if row.get("qualification"):
                continue
            wtype, status = (row["type"] or ""), (row["status"] or "")
            if wtype in ("trend", "forecast"):
                basis, target = resolve_time_basis(row)
                q, op = QUAL_SIMULATION, OP_SIMULATION
                src, stage = SRC_SYNTHETIC, STAGE_SIM
                reason = "仿真地块序列推演，未来窗为情景假设，不是真实预测"
                if basis == RISK_CURRENT:
                    reason = "仿真记录没有可解析的未来目标窗，按当前情景处理"
                if target and not row.get("target_week"):
                    c.execute("UPDATE warnings SET target_week=? WHERE id=? AND target_week IS NULL",
                              (target, row["id"]))
            else:
                bid = row.get("batch_id")
                bq = batch_q.get(bid) if bid else None
                basis, target = RISK_CURRENT, None
                if bq == QUAL_DEMO:
                    q = QUAL_DEMO
                    op = OP_RETIRED if status == "closed" else OP_DEMO
                    reason = ("历史演示批次归档记录，仅作追溯"
                              if status == "closed"
                              else "历史演示图包识别结果，未做真实田间核查")
                elif status == "closed":
                    q, op = QUAL_UNVALIDATED, OP_RETIRED
                    reason = "历史关闭记录且来源未核实；只保留追溯，不计入业务"
                else:
                    q, op = QUAL_UNVALIDATED, OP_REVIEW
                    reason = "来源未核实的识别记录，需独立证据或人工核查"
                src = SRC_REGION_AGG if row.get("scope") == "region" else SRC_IMAGE_BATCH
                if not bid and row.get("scope") != "region":
                    src = SRC_IMAGE_UPLOAD
                stage = STAGE_MODEL
            formal = formal_from(q, op, row.get("formal"))
            if row.get("formal") and not formal:
                report["violations_fixed"] += 1
            c.execute("""UPDATE warnings SET risk_time_basis=?,source_type=?,processing_stage=?,
                         qualification=?,operational_status=?,operational_status_reason=?,
                         formal=?, target_week=COALESCE(target_week,?)
                         WHERE id=? AND (qualification IS NULL OR qualification='')""",
                      (basis, src, stage, q, op, reason, formal, target, row["id"]))
            report["changed"]["warnings"] = report["changed"].get("warnings", 0) + 1

        # 6. 收紧 formal：任何资格不成立的行一律 formal=0（只减不增）
        cur = c.execute("""UPDATE warnings SET formal=0
                           WHERE COALESCE(formal,1)=1 AND NOT (
                             COALESCE(qualification,'')='validated'
                             AND COALESCE(operational_status,'')='active')""")
        report["violations_fixed"] = cur.rowcount or 0

        report["groups"] = group_counts(c)
        report["pending_after"] = pending_work(c)
        report["action"] = "migrated" if any(report["changed"].values()) else "tightened"
        _log(report)
        _write_report(report)
        return report


REPORT = Path(config.ROOT) / "data_v4" / "migration_midterm_report.json"
LOG = Path(config.ROOT) / "data_v4" / "migration_midterm_log.jsonl"


def _log(report: dict) -> None:
    """每次启动都留一行：迁移是不是空操作，一眼能看出来。"""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        brief = {k: report.get(k) for k in
                 ("ts", "action", "changed", "violations_fixed", "backup")}
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(brief, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _write_report(report: dict) -> None:
    try:
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------- 统计
def group_counts(c: sqlite3.Connection) -> dict:
    """按数据库真实分组返回，不做任何"应该是多少"的修饰。"""
    out: dict[str, dict] = {}
    sql = """SELECT COALESCE(NULLIF(qualification,''),'unclassified') q,
                    COALESCE(NULLIF(operational_status,''),'unclassified') op,
                    COUNT(*) n
             FROM warnings GROUP BY q, op ORDER BY n DESC"""
    for r in c.execute(sql):
        out.setdefault(r["q"], {})[r["op"]] = r["n"]
    return out


def stats(c: sqlite3.Connection) -> dict:
    """全局资格统计：五类对象 + 批次，统一口径。

    `operational` 恒为"可进入正式业务"的条数；未分类永远不计入。
    """
    def by(table: str, where: str = "") -> dict:
        q = f"""SELECT COALESCE(NULLIF(qualification,''),'unclassified') k, COUNT(*) n
                FROM {table} {where} GROUP BY k"""
        return {r["k"]: int(r["n"]) for r in c.execute(q)}

    # 环境隔离：业务统计默认不含 scenario（场景记录不进入正式队列，基线 §1.3）
    scope = "WHERE execution_scope IS NULL OR execution_scope IN ('operational','staging')"
    warnings = by("warnings", scope)
    batches = by("batches", scope)
    recs = by("recognitions", scope)
    assess = by("assessments", scope)
    obs = by("observations", scope)
    disp = {r["k"]: int(r["n"]) for r in c.execute(
        """SELECT COALESCE(NULLIF(w.qualification,''),'unclassified') k, COUNT(*) n
           FROM dispositions d LEFT JOIN warnings w ON w.id=d.warning_id
           WHERE w.execution_scope IS NULL OR w.execution_scope IN ('operational','staging')
           GROUP BY k""")}
    op_status = {r["k"]: int(r["n"]) for r in c.execute(
        """SELECT COALESCE(NULLIF(operational_status,''),'unclassified') k, COUNT(*) n
           FROM warnings
           WHERE execution_scope IS NULL OR execution_scope IN ('operational','staging')
           GROUP BY k""")}
    operational = int(c.execute(
        """SELECT COUNT(*) FROM warnings WHERE COALESCE(formal,0)=1
           AND qualification='validated' AND operational_status='active' AND (execution_scope IS NULL OR execution_scope IN ('operational','staging'))""").fetchone()[0])
    open_operational = int(c.execute(
        """SELECT COUNT(*) FROM warnings WHERE COALESCE(formal,0)=1
           AND qualification='validated' AND operational_status='active'
           AND status!='closed' AND (execution_scope IS NULL OR execution_scope IN ('operational','staging'))""").fetchone()[0])
    review_open = int(c.execute(
        """SELECT COUNT(*) FROM warnings WHERE qualification='unvalidated'
           AND operational_status='review_required' AND status!='closed' AND (execution_scope IS NULL OR execution_scope IN ('operational','staging'))""").fetchone()[0])
    # 业务口径：线索 = 未正式、仍在待确认；待处理 = 正式且未处置完
    clue_open = int(c.execute(
        """SELECT COUNT(*) FROM warnings WHERE COALESCE(formal,0)=0
           AND status='pending' AND (execution_scope IS NULL OR execution_scope IN ('operational','staging'))""").fetchone()[0])
    action_open = int(c.execute(
        """SELECT COUNT(*) FROM warnings WHERE COALESCE(formal,0)=1
           AND operational_status='active' AND status IN ('pending','acknowledged') AND (execution_scope IS NULL OR execution_scope IN ('operational','staging'))"""
    ).fetchone()[0])
    handled = int(c.execute(
        "SELECT COUNT(*) FROM warnings WHERE status='disposed'"" AND (execution_scope IS NULL OR execution_scope IN ('operational','staging'))").fetchone()[0])
    closed = int(c.execute(
        "SELECT COUNT(*) FROM warnings WHERE status='closed'"" AND (execution_scope IS NULL OR execution_scope IN ('operational','staging'))").fetchone()[0])
    advisory = int(c.execute(
        """SELECT COUNT(*) FROM warnings WHERE qualification='rule_based'
           AND operational_status='advisory' AND status!='closed' AND (execution_scope IS NULL OR execution_scope IN ('operational','staging'))""").fetchone()[0])
    return {
        "warnings": warnings, "batches": batches, "recognitions": recs,
        "assessments": assess, "observations": obs, "dispositions": disp,
        "operational_status": op_status,
        "operational": operational, "operational_open": open_operational,
        "review_open": review_open, "closed": closed, "advisory": advisory,
        "clue_open": clue_open, "action_open": action_open, "handled": handled,
        "totals": {k: sum(v.values()) for k, v in (
            ("warnings", warnings), ("batches", batches), ("recognitions", recs),
            ("assessments", assess), ("observations", obs), ("dispositions", disp))},
    }


def conclusion(st: dict) -> dict:
    """首页结论条：只讲业务状态，不讲数据是怎么来的。"""
    n_action = st.get("action_open") or 0
    n_clue = st.get("clue_open") or 0
    n_handled = st.get("handled") or 0
    if n_action:
        text = f"当前 {n_action} 条风险预警待处理；另有 {n_clue} 条线索待核查。"
        level = "operational"
    elif n_clue:
        text = f"当前没有待处理的风险预警；{n_clue} 条线索待核查，已处理 {n_handled} 条。"
        level = "review"
    else:
        text = "当前没有待处理事项。上传病害图片开始识别，或查看气象适宜性。"
        level = "empty"
    return {"level": level, "text": text,
            "counts": {"action": n_action, "clue": n_clue, "handled": n_handled,
                       "advisory": st.get("advisory", 0)}}


def decorate(w: dict) -> dict:
    """给一条 Warning 补展示用资格字段（幂等，不改库）。"""
    q = normalize_qual(w.get("qualification"))
    op = w.get("operational_status") or default_status(q)
    out = dict(w)
    out["qualification"] = q
    out["operational_status"] = op
    out["qualification_label"] = QUAL_ZH.get(q, q)
    out["operational_status_label"] = OP_ZH.get(op, op)
    out["source_type_label"] = SOURCE_ZH.get(w.get("source_type"), w.get("source_type"))
    out["processing_stage_label"] = STAGE_ZH.get(w.get("processing_stage"),
                                                 w.get("processing_stage"))
    out["risk_time_basis"] = w.get("risk_time_basis") or RISK_CURRENT
    out["formal"] = bool(w.get("formal")) and can_be_formal(q, op)
    out["operational"] = can_be_formal(q, op) and bool(w.get("formal"))
    out["consequence"] = CONSEQUENCE.get(q, "")
    allowed, why = lifecycle_allowed({**w, "qualification": q, "operational_status": op})
    out["lifecycle_allowed"] = allowed
    out["lifecycle_block_reason"] = why
    return out
