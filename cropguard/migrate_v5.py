# -*- coding: utf-8 -*-
"""v4 → v5 数据迁移：Assessment 回填、历史 Warning 收敛、关联核对。

原则（SPEC_V5_FREEZE §4.5）：
  - 不伪造历史判断：迁移生成 Assessment 标记 origin=backfill/migration，
    保留 event_ts（原事件时间）、migration_ts、原规则/模型版本与证据缺失项；
  - 无法还原的字段保持未知，不用当前模型重算结果冒充历史判断；
  - 单事务执行，可重复运行；前后计数与关联完整性写入报告。

运行：
    python -m cropguard.migrate_v5
"""
from __future__ import annotations

import json
import secrets
import time
from pathlib import Path

from . import config, repo, store

REPORT = config.ROOT / "data_v4" / "migration_v5_report.json"


def _json(raw, default):
    try:
        return json.loads(raw) if raw else default
    except Exception:
        return default


def _aid() -> str:
    return "A-" + time.strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(3)


def _insert_assessment(c, row: dict) -> None:
    cols = list(row)
    c.execute(f"INSERT INTO assessments({','.join(cols)}) "
              f"VALUES({','.join(':' + k for k in cols)})", row)


def _counts(c) -> dict:
    q = lambda s: c.execute(s).fetchone()[0]
    return {
        "recognitions": q("SELECT COUNT(*) FROM recognitions"),
        "warnings": q("SELECT COUNT(*) FROM warnings"),
        "warnings_open": q("SELECT COUNT(*) FROM warnings WHERE status!='closed'"),
        "warnings_formal_open": q("""SELECT COUNT(*) FROM warnings
                                     WHERE status!='closed' AND COALESCE(formal,1)=1
                                       AND level IN ('warning','urgent')"""),
        "warnings_legacy_level": q("""SELECT COUNT(*) FROM warnings
                                      WHERE level NOT IN ('warning','urgent')"""),
        "assessments": q("SELECT COUNT(*) FROM assessments"),
        "observations": q("SELECT COUNT(*) FROM observations"),
        "dispositions": q("SELECT COUNT(*) FROM dispositions"),
        "rec_without_assessment": q("""SELECT COUNT(*) FROM recognitions r
                                       WHERE NOT EXISTS (SELECT 1 FROM assessments a
                                                         WHERE a.recognition_id=r.id)"""),
        "formal_open_without_assessment": q("""SELECT COUNT(*) FROM warnings w
                                               WHERE w.status!='closed'
                                                 AND COALESCE(w.formal,1)=1
                                                 AND w.level IN ('warning','urgent')
                                                 AND COALESCE(w.assessment_refs_json,'[]')='[]'"""),
    }


def _trust_from_rec(rec, warning_level) -> tuple[str, str]:
    if warning_level in ("warning", "urgent"):
        return "reliable", "qualified"
    triage = (rec.get("triage") or "").lower()
    if triage == "auto":
        label = rec.get("label") or ""
        return "reliable", ("low_hazard" if label == "healthy" else "threshold_not_met")
    if triage == "review":
        return "review", "insufficient_evidence"
    return "unable", "insufficient_evidence"


def run() -> dict:
    repo.init()
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    with store.conn() as c:
        before = _counts(c)
        created_rec, created_warn, migrated_warn, linked = 0, 0, 0, 0

        # 1) 每条识别记录至少一条历史 Assessment
        warnings_by_rec: dict[str, dict] = {}
        for w in c.execute("""SELECT * FROM warnings
                              WHERE source_recognition_id IS NOT NULL""").fetchall():
            warnings_by_rec.setdefault(w["source_recognition_id"], dict(w))
        recs = [dict(r) for r in c.execute("SELECT * FROM recognitions ORDER BY ts")]
        for rec in recs:
            legacy = f"rec:{rec['id']}"
            if c.execute("SELECT 1 FROM assessments WHERE legacy_ref=?", (legacy,)).fetchone():
                continue
            if c.execute("SELECT 1 FROM assessments WHERE recognition_id=? LIMIT 1",
                         (rec["id"],)).fetchone():
                continue
            w = warnings_by_rec.get(rec["id"]) or {}
            trust, reason = _trust_from_rec(rec, w.get("level"))
            risk = w.get("level") if w.get("level") in (
                "none", "info", "watch", "warning", "urgent") else (
                "watch" if trust == "review" else
                ("none" if (rec.get("label") == "healthy" or trust == "unable") else "info"))
            missing = ["crop_gate", "image_quality", "risk_rule_snapshot"]
            row = {
                "id": _aid(), "ts": rec.get("ts") or now,
                "assessment_type": "recognition_assessment",
                "subject_type": "recognition", "subject_id": rec["id"],
                "recognition_id": rec["id"], "observation_id": None,
                "field_id": rec.get("field_id"), "batch_id": rec.get("batch_id"),
                "time_window": rec.get("captured_at") or rec.get("ts"),
                "evidence_json": json.dumps({
                    "recognition": {k: rec.get(k) for k in (
                        "id", "ts", "crop", "label", "conf", "triage", "ood_dist",
                        "sha256", "batch_id", "model_version")},
                    "migrated": True,
                    "migrated_from": "recognitions",
                    "warning_id": w.get("id"),
                }, ensure_ascii=False),
                "trust_status": trust, "risk_level": risk,
                "decision_reason": reason,
                "warning_id": w.get("id") if w.get("level") in ("warning", "urgent") else None,
                "crop": rec.get("crop"), "disease": rec.get("label"),
                "confidence": rec.get("conf"), "model_version": rec.get("model_version"),
                "policy_version": "diag-policy-v1",
                "origin": "backfill", "legacy_ref": legacy,
                "event_ts": rec.get("ts"), "migration_ts": now,
                "missing_evidence_json": json.dumps(missing, ensure_ascii=False),
                "created_by": "migration", "created_ts": now,
            }
            _insert_assessment(c, row)
            created_rec += 1

        # 2) watch/info Warning → Assessment + 关闭；保留事件与追溯
        legacy_warnings = [dict(r) for r in c.execute(
            """SELECT * FROM warnings WHERE level NOT IN ('warning','urgent')""")]
        for w in legacy_warnings:
            legacy = f"warn:{w['id']}"
            aid_row = c.execute("SELECT id FROM assessments WHERE legacy_ref=?",
                                (legacy,)).fetchone()
            if aid_row:
                aid = aid_row["id"]
            if not aid_row:
                atype = "field_trend_assessment" if w.get("type") == "trend" else "recognition_assessment"
                subject_type = ("field" if w.get("scope") == "field" else
                                ("province" if w.get("scope") == "region" else "recognition"))
                subject_id = (w.get("field_id") or w.get("province")
                              or w.get("source_recognition_id") or w["id"])
                aid = _aid()
                row = {
                    "id": aid, "ts": w.get("ts") or now,
                    "assessment_type": atype, "subject_type": subject_type,
                    "subject_id": subject_id,
                    "recognition_id": w.get("source_recognition_id"),
                    "observation_id": None, "field_id": w.get("field_id"),
                    "batch_id": w.get("batch_id"), "time_window": w.get("window_key"),
                    "evidence_json": json.dumps({
                        "migrated_warning": {
                            "id": w["id"], "level": w.get("level"),
                            "status": w.get("status"), "type": w.get("type"),
                            "scope": w.get("scope"), "evidence": _json(
                                w.get("evidence_json"), {}),
                        },
                        "migrated": True,
                        "note": "v4 watch/info 预警迁移为评估；原风险等级保留，不再作为正式预警",
                    }, ensure_ascii=False),
                    "trust_status": "review", "risk_level": w.get("level") or "watch",
                    "decision_reason": "threshold_not_met", "warning_id": None,
                    "crop": w.get("crop"), "disease": w.get("disease"),
                    "confidence": w.get("confidence") or w.get("probability"),
                    "model_version": w.get("model_version"),
                    "policy_version": w.get("policy_version") or "diag-policy-v1",
                    "origin": "migration", "legacy_ref": legacy,
                    "event_ts": w.get("ts"), "migration_ts": now,
                    "missing_evidence_json": json.dumps(
                        ["legacy_assessment", "crop_gate"], ensure_ascii=False),
                    "created_by": "migration", "created_ts": now,
                }
                _insert_assessment(c, row)
                created_warn += 1
            # 关闭旧预警（若未关闭），保留原等级到 legacy_level
            if w.get("status") != "closed":
                c.execute("""UPDATE warnings SET status='closed', formal=0,
                             legacy_level=?, close_by='migration', close_ts=?,
                             outcome='migrated_to_assessment',
                             outcome_note='v4 watch/info 预警已迁移为 Assessment/待复核',
                             migrated_to_assessment=?, updated_ts=?
                             WHERE id=?""",
                          (w.get("level"), now, aid, now, w["id"]))
                c.execute("""INSERT INTO warning_events(ts,warning_id,action,actor,
                             from_status,to_status,detail) VALUES(?,?,?,?,?,?,?)""",
                          (now, w["id"], "migrate", "migration", w.get("status"), "closed",
                           json.dumps({"to_assessment": aid, "legacy_level": w.get("level")},
                                      ensure_ascii=False)))
                migrated_warn += 1
            else:
                c.execute("""UPDATE warnings SET formal=0, legacy_level=?,
                             migrated_to_assessment=COALESCE(migrated_to_assessment,?),
                             updated_ts=? WHERE id=?""",
                          (w.get("level"), aid, now, w["id"]))
            c.execute("""INSERT INTO events(ts,actor,action,object_id,detail)
                         VALUES(?,?,?,?,?)""",
                      (now, "migration", "warning_migrate", w["id"],
                       json.dumps({"assessment_id": aid, "level": w.get("level")},
                                  ensure_ascii=False)))

        # 3) 正式 Warning 关联 Assessment；不足时补一条历史关联
        c.execute("""UPDATE warnings SET model_version=(
                       SELECT r.model_version FROM recognitions r
                       WHERE r.id=warnings.source_recognition_id)
                     WHERE (model_version IS NULL OR model_version='' OR model_version='auto')
                       AND source_recognition_id IS NOT NULL""")
        formal = [dict(r) for r in c.execute(
            """SELECT * FROM warnings WHERE level IN ('warning','urgent') ORDER BY ts""")]
        for w in formal:
            refs = _json(w.get("assessment_refs_json"), [])
            ev = _json(w.get("evidence_json"), {})
            rid = w.get("source_recognition_id")
            if rid:
                a = c.execute("SELECT id FROM assessments WHERE recognition_id=? ORDER BY ts LIMIT 1",
                              (rid,)).fetchone()
                if a and a["id"] not in refs:
                    refs.append(a["id"])
            for rid2 in (ev.get("recognition_ids") or [])[:40]:
                a = c.execute("SELECT id FROM assessments WHERE recognition_id=? ORDER BY ts LIMIT 1",
                              (rid2,)).fetchone()
                if a and a["id"] not in refs:
                    refs.append(a["id"])
            if not refs:
                legacy = f"warnlink:{w['id']}"
                aid_row = c.execute("SELECT id FROM assessments WHERE legacy_ref=?",
                                    (legacy,)).fetchone()
                if aid_row:
                    aid = aid_row["id"]
                else:
                    aid = _aid()
                    atype = "field_trend_assessment" if w.get("type") == "trend" else "recognition_assessment"
                    subject_type = ("field" if w.get("scope") == "field" else
                                    ("province" if w.get("scope") == "region" else "recognition"))
                    row = {
                        "id": aid, "ts": w.get("ts") or now,
                        "assessment_type": atype, "subject_type": subject_type,
                        "subject_id": (w.get("field_id") or w.get("province")
                                       or w.get("source_recognition_id") or w["id"]),
                        "recognition_id": w.get("source_recognition_id"),
                        "observation_id": None, "field_id": w.get("field_id"),
                        "batch_id": w.get("batch_id"), "time_window": w.get("window_key"),
                        "evidence_json": json.dumps({
                            "migrated_warning": {"id": w["id"], "level": w.get("level"),
                                                 "evidence": ev},
                            "migrated": True,
                            "note": "原预警无可用识别证据，保留原判断与缺失项",
                        }, ensure_ascii=False),
                        "trust_status": "reliable", "risk_level": w.get("level"),
                        "decision_reason": "qualified", "warning_id": w["id"],
                        "crop": w.get("crop"), "disease": w.get("disease"),
                        "confidence": w.get("confidence") or w.get("probability"),
                        "model_version": w.get("model_version"),
                        "policy_version": w.get("policy_version"),
                        "origin": "backfill", "legacy_ref": legacy,
                        "event_ts": w.get("ts"), "migration_ts": now,
                        "missing_evidence_json": json.dumps(
                            ["original_evidence"], ensure_ascii=False),
                        "created_by": "migration", "created_ts": now,
                    }
                    _insert_assessment(c, row)
                    created_warn += 1
                refs.append(aid)
            c.execute("""UPDATE warnings SET assessment_refs_json=?, updated_ts=?
                         WHERE id=?""",
                      (json.dumps(sorted(set(refs)), ensure_ascii=False), now, w["id"]))
            for aid in refs:
                c.execute("UPDATE assessments SET warning_id=COALESCE(warning_id,?) WHERE id=?",
                          (w["id"], aid))
            linked += 1

        # 4) 识别任务六状态快照
        for rec in recs:
            a = c.execute("""SELECT * FROM assessments WHERE recognition_id=?
                             ORDER BY ts DESC, created_ts DESC LIMIT 1""",
                          (rec["id"],)).fetchone()
            if not a:
                continue
            has_warning = bool(a["warning_id"]) or bool(
                c.execute("""SELECT 1 FROM warnings WHERE source_recognition_id=?
                             AND status!='closed' AND level IN ('warning','urgent') LIMIT 1""",
                          (rec["id"],)).fetchone())
            status = {(("reliable", True)): "reliable_warning",
                      ("reliable", False): "reliable_no_warning",
                      ("review", False): "review",
                      ("unable", False): "unable",
                      ("mismatch", False): "mismatch",
                      ("unsupported", False): "unsupported"}.get(
                          (a["trust_status"], has_warning), "review")
            c.execute("UPDATE recognitions SET task_status=?, assessment_id=? WHERE id=?",
                      (status, a["id"], rec["id"]))

        after = _counts(c)
        bad_refs = 0
        for row in c.execute("""SELECT assessment_refs_json FROM warnings
                                WHERE assessment_refs_json IS NOT NULL
                                  AND assessment_refs_json!='[]'"""):
            refs = _json(row["assessment_refs_json"], [])
            for ref in refs if isinstance(refs, list) else []:
                if not c.execute("SELECT 1 FROM assessments WHERE id=?",
                                 (ref,)).fetchone():
                    bad_refs += 1
        checks = {
            "every_recognition_has_assessment": after["rec_without_assessment"] == 0,
            "every_formal_open_warning_has_assessment":
                after["formal_open_without_assessment"] == 0,
            "no_formal_watch_info": c.execute(
                """SELECT COUNT(*) FROM warnings WHERE COALESCE(formal,1)=1
                   AND level NOT IN ('warning','urgent')""").fetchone()[0] == 0,
            "migrated_warnings_have_assessment": c.execute(
                """SELECT COUNT(*) FROM warnings WHERE level NOT IN ('warning','urgent')
                   AND migrated_to_assessment IS NULL""").fetchone()[0] == 0,
            "assessment_warning_refs_valid": c.execute(
                """SELECT COUNT(*) FROM assessments a WHERE a.warning_id IS NOT NULL
                   AND NOT EXISTS (SELECT 1 FROM warnings w WHERE w.id=a.warning_id)""").fetchone()[0] == 0,
            "warning_assessment_refs_valid": bad_refs == 0,
        }
        report = {
            "migration": "v5", "ts": now, "db": store.DB_PATH.name,
            "before": before, "after": after,
            "created": {"recognition_assessments": created_rec,
                        "warning_assessments": created_warn,
                        "migrated_warnings": migrated_warn,
                        "formally_linked_warnings": linked},
            "checks": checks, "ok": all(checks.values()),
            "notes": [
                "历史 Assessment 标记 origin=backfill/migration，保留 event_ts 与 migration_ts",
                "watch/info Warning 关闭并保留 legacy_level；不冒充正式预警",
                "无法还原的 crop gate/图像质量/风险规则快照记录在 missing_evidence",
            ],
        }
        c.execute("INSERT INTO events(ts,actor,action,object_id,detail) VALUES(?,?,?,?,?)",
                  (now, "migration", "migration_v5", "v4_to_v5",
                   json.dumps({"ok": report["ok"], "created": report["created"]},
                              ensure_ascii=False)))
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> None:
    out = run()
    print(json.dumps({k: out[k] for k in ("ok", "before", "after", "created", "checks")},
                     ensure_ascii=False, indent=2))
    print(f"报告：{REPORT}")


if __name__ == "__main__":
    main()
