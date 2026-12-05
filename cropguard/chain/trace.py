# -*- coding: utf-8 -*-
"""Trace / lineage：把一条结论追到 DataPack、run、模型、规则、快照与证据。

返回结构不是日志，而是链：
    DataPack → image/weather/observation → Recognition → Assessment/Prediction
    → Warning → Observation → Disposition → Event
每一步带 run_id / model_version / rule_version / data_version（有则带）。
"""
from __future__ import annotations

import json

from .. import packs, repo, store
from . import features, runctx


def _loads(raw, default):
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw) if raw else default
    except Exception:
        return default


def trace_warning(wid: str) -> dict:
    w = repo.get_warning(wid)
    if not w:
        raise ValueError("预警不存在")
    run = runctx.get_run(w.get("run_id")) if w.get("run_id") else None
    pack = packs.get_pack((run or {}).get("pack_id")) if (run or {}).get("pack_id") else None
    assessments = repo.assessments_for_warning(wid)
    aids = {a["id"] for a in assessments}
    if w.get("source_assessment_id"):
        a = repo.get_assessment(w["source_assessment_id"])
        if a and a["id"] not in aids:
            assessments.append(a)
            aids.add(a["id"])
    recs, preds, snaps, obs_ids = [], [], [], set()
    for a in assessments:
        if a.get("recognition_id"):
            r = store.get_recognition(a["recognition_id"])
            if r and r["id"] not in {x["id"] for x in recs}:
                recs.append(r)
        if a.get("prediction_id"):
            with store.conn() as c:
                p = c.execute("SELECT * FROM predictions WHERE id=?",
                              (a["prediction_id"],)).fetchone()
            if p:
                preds.append(dict(p))
        if a.get("feature_snapshot_id"):
            s = features.get_snapshot(a["feature_snapshot_id"])
            if s:
                snaps.append(s)
    with store.conn() as c:
        obs = [dict(r) for r in c.execute(
            "SELECT * FROM observations WHERE warning_id=? OR (field_id=? AND field_id IS NOT NULL)",
            (wid, w.get("field_id")))]
        disps = [dict(r) for r in c.execute(
            "SELECT * FROM dispositions WHERE warning_id=? ORDER BY ts", (wid,))]
        events = [dict(r) for r in c.execute(
            "SELECT * FROM warning_events WHERE warning_id=? ORDER BY id", (wid,))]
        lineage = [dict(r) for r in c.execute(
            "SELECT * FROM data_lineage WHERE (to_type='warning' AND to_id=?) "
            "OR (from_type='warning' AND from_id=?) ORDER BY created_at", (wid, wid))]
    versions = {
        "run_id": w.get("run_id"), "pack_id": (run or {}).get("pack_id"),
        "execution_scope": w.get("execution_scope"),
        "model_version": w.get("model_version"),
        "model_bundle_version": (run or {}).get("model_bundle_version"),
        "rule_version": w.get("rule_bundle_version") or (run or {}).get("rule_bundle_version"),
        "data_version": w.get("data_version"),
        "runtime_config_version": (run or {}).get("runtime_config_version"),
    }
    chain = [
        {"step": "datapack", "pack_id": (pack or {}).get("pack_id"),
         "pack_version": (pack or {}).get("pack_version"),
         "mode": (pack or {}).get("mode"), "status": (pack or {}).get("status")},
        {"step": "run", "run_id": (run or {}).get("run_id"),
         "execution_type": (run or {}).get("execution_type"),
         "status": (run or {}).get("status")},
    ]
    for s in snaps:
        chain.append({"step": "feature_snapshot", "snapshot_id": s["snapshot_id"],
                      "cutoff": s["cutoff_time"], "rows": s["row_count"],
                      "feature_version": s["feature_version"]})
    for r in recs:
        chain.append({"step": "recognition", "id": r["id"], "ts": r.get("ts"),
                      "crop": r.get("crop"), "label": r.get("label"),
                      "conf": r.get("conf"), "image": r.get("image_path"),
                      "run_id": r.get("run_id")})
    for a in assessments:
        chain.append({"step": "assessment", "id": a["id"], "type": a.get("assessment_type"),
                      "risk_level": a.get("risk_level"),
                      "trust_status": a.get("trust_status"),
                      "snapshot_id": a.get("feature_snapshot_id"),
                      "cutoff": a.get("feature_cutoff"),
                      "method": a.get("method_type"), "run_id": a.get("run_id")})
    for p in preds:
        chain.append({"step": "prediction", "id": p["id"],
                      "cutoff": p.get("feature_cutoff_time"),
                      "target": [p.get("target_start"), p.get("target_end")],
                      "probability": p.get("probability_new"),
                      "model": p.get("model_bundle_version")})
    chain.append({"step": "warning", "id": w["id"], "type": w.get("warning_type"),
                  "level": w.get("level"), "state": w.get("lifecycle_state"),
                  "status": w.get("status"), "formal": bool(w.get("formal")),
                  "valid_from": w.get("valid_from"), "valid_until": w.get("valid_until")})
    for o in obs:
        chain.append({"step": "observation", "id": o["id"], "ts": o.get("ts"),
                      "severity": o.get("severity"), "source": o.get("source")})
    for d in disps:
        chain.append({"step": "disposition", "id": d["id"], "action": d.get("action"),
                      "outcome": d.get("outcome"), "actor": d.get("actor")})
    for e in events:
        chain.append({"step": "event", "action": e.get("action"),
                      "from": e.get("from_status"), "to": e.get("to_status"),
                      "actor": e.get("actor"), "ts": e.get("ts")})
    return {"warning": w, "versions": versions, "chain": chain,
            "assessments": assessments, "predictions": preds,
            "snapshots": snaps, "observations": obs, "dispositions": disps,
            "events": events, "lineage": lineage}


def trace_run(run_id: str) -> dict:
    run = runctx.get_run(run_id)
    if not run:
        raise ValueError("run 不存在")
    with store.conn() as c:
        counts = {
            "recognitions": c.execute("SELECT COUNT(*) FROM recognitions WHERE run_id=?",
                                      (run_id,)).fetchone()[0],
            "assessments": c.execute("SELECT COUNT(*) FROM assessments WHERE run_id=?",
                                     (run_id,)).fetchone()[0],
            "predictions": c.execute("SELECT COUNT(*) FROM predictions WHERE run_id=?",
                                     (run_id,)).fetchone()[0],
            "warnings": c.execute("SELECT COUNT(*) FROM warnings WHERE run_id=?",
                                  (run_id,)).fetchone()[0],
            "observations": c.execute("SELECT COUNT(*) FROM observations WHERE run_id=?",
                                      (run_id,)).fetchone()[0],
            "dispositions": c.execute("SELECT COUNT(*) FROM dispositions WHERE run_id=?",
                                      (run_id,)).fetchone()[0],
            "artifacts": c.execute("SELECT COUNT(*) FROM artifacts WHERE run_id=?",
                                   (run_id,)).fetchone()[0],
            "snapshots": c.execute("SELECT COUNT(*) FROM feature_snapshots WHERE run_id=?",
                                   (run_id,)).fetchone()[0],
            "tasks": c.execute("SELECT COUNT(*) FROM tasks WHERE run_id=?",
                               (run_id,)).fetchone()[0],
        }
        artifacts = [dict(r) for r in c.execute(
            "SELECT artifact_id,kind,path,rows,sha256 FROM artifacts WHERE run_id=?",
            (run_id,))]
        lineage = [dict(r) for r in c.execute(
            "SELECT from_type,from_id,to_type,to_id,relation FROM data_lineage "
            "WHERE run_id=? ORDER BY created_at LIMIT 500", (run_id,))]
    return {"run": run, "counts": counts, "artifacts": artifacts, "lineage": lineage}


def trace_field(field_id: str) -> dict:
    with store.conn() as c:
        f = c.execute("SELECT * FROM fields WHERE field_id=?", (field_id,)).fetchone()
        if not f:
            raise ValueError("地块不存在")
        obs = [dict(r) for r in c.execute(
            "SELECT id,ts,severity,source FROM observations WHERE field_id=? ORDER BY ts",
            (field_id,))]
        recs = [dict(r) for r in c.execute(
            "SELECT id,ts,crop,label,conf FROM recognitions WHERE field_id=? ORDER BY ts",
            (field_id,))]
        warns = [dict(r) for r in c.execute(
            "SELECT id,level,status,lifecycle_state FROM warnings WHERE field_id=?", (field_id,))]
        preds = [dict(r) for r in c.execute(
            "SELECT id,risk_level,probability_new,target_start FROM predictions "
            "WHERE field_id=?", (field_id,))]
    return {"field": dict(f), "observations": obs, "recognitions": recs,
            "warnings": warns, "predictions": preds}
