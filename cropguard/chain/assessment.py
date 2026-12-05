# -*- coding: utf-8 -*-
"""评估引擎：当前 / 气象适宜性 / 批次 / 场景四类 Assessment。

设计约束
--------
  - 评估只写 assessments，不写 warnings；是否预警由 chain.decision 决定；
  - 每条评估都带 feature_snapshot_id 或明确的 evidence_refs，可回算；
  - 风险分数是**可复算的加权规则**，不是模型输出伪装成概率；
  - trust_status 只有在特征完整（缺测≤2 天）时才 reliable。
"""
from __future__ import annotations

import json
import time

from .. import repo, store
from . import features, runctx

METHOD_CURRENT = "rule-current-v1"
METHOD_BATCH = "rule-batch-v1"
METHOD_WEATHER = "wx-suitability-v1"
LEVEL_ORDER = {"none": 0, "info": 1, "watch": 2, "warning": 3, "urgent": 4}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _level(score: float) -> str:
    if score >= 0.78:
        return "urgent"
    if score >= 0.55:
        return "warning"
    if score >= 0.35:
        return "watch"
    if score >= 0.18:
        return "info"
    return "none"


def _f(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _suitability(t, rh, rain) -> float:
    t, rh, rain = _f(t), _f(rh), _f(rain)
    if t is None or rh is None:
        return 0.0
    t_score = 1.0 if 20 <= t <= 28 else max(0.0, 1 - abs(t - 24) / 12)
    rh_score = min(1.0, max(0.0, (rh - 70) / 30))
    rain_score = 1.0 if (rain or 0) > 0 else 0.0
    return round(min(1.0, 0.45 * t_score + 0.4 * rh_score + 0.15 * rain_score), 4)


def score_current(row: dict) -> tuple[float, dict]:
    """当前风险评估：气象适宜度 + 观测压力 + 识别压力（权重公开、可复算）。"""
    suit = _suitability(row.get("tmean_c"), row.get("rh_mean"), row.get("rain_sum_mm"))
    obs_sev = (_f(row.get("obs_max_severity")) or 0) / 3.0
    obs_days = min(1.0, (_f(row.get("obs_count")) or 0) / 3.0)
    n_rec = _f(row.get("rec_count")) or 0
    rec_ratio = ((_f(row.get("rec_positive")) or 0) / n_rec) if n_rec else 0.0
    score = round(0.45 * suit + 0.35 * (0.75 * obs_sev + 0.25 * obs_days)
                  + 0.20 * rec_ratio, 4)
    return score, {"weather_suitability": suit, "obs_severity": obs_sev,
                   "obs_days": obs_days, "rec_positive_ratio": round(rec_ratio, 4),
                   "weights": {"weather": 0.45, "observation": 0.35, "recognition": 0.20}}


def assess_current(run_id: str, cutoff: str | None = None, actor: str = "system",
                   snapshot_id: str | None = None) -> dict:
    run = runctx.require_run(run_id)
    snap = (features.get_snapshot(snapshot_id) if snapshot_id
            else features.build_snapshot(run_id, cutoff or _now()[:10]))
    rows = features.load_rows(snap["snapshot_id"])
    features.validate_rows(rows, run_id)
    created = []
    for r in rows:
        score, parts = score_current(r)
        level = _level(score)
        trust = "reliable" if (_f(r.get("missing_days")) or 0) <= 2 else "review"
        reason = ("qualified" if level in ("warning", "urgent") else
                  "threshold_not_met" if trust == "reliable" else "insufficient_evidence")
        aid = repo.add_assessment({
            "ts": snap["cutoff"] + "T23:59:59",
            "assessment_type": "current_assessment",
            "subject_type": "field", "subject_id": r["field_id"],
            "field_id": r["field_id"], "time_window": snap["cutoff"],
            "evidence": {"features": r, "score_parts": parts,
                         "window_days": r.get("window_days")},
            "trust_status": trust, "risk_level": level, "decision_reason": reason,
            "crop": r.get("crop"), "confidence": None,
            "origin": "live" if run["execution_scope"] == "operational" else "scenario",
            "created_by": actor,
            "qualification": ("simulation" if run["execution_scope"] == "scenario"
                              else "unvalidated"),
            "run_id": run_id, "pack_id": run.get("pack_id"),
            "execution_scope": run["execution_scope"],
            "target_window": f"{r.get('window_days') or 7}d",
            "feature_cutoff": snap["cutoff"],
            "feature_snapshot_id": snap["snapshot_id"],
            "method_type": METHOD_CURRENT, "method_version": METHOD_CURRENT,
            "risk_score": score,
            "reason_codes": [reason],
            "evidence_refs": {"snapshot_id": snap["snapshot_id"],
                              "field_id": r["field_id"]},
        })
        created.append({"assessment_id": aid, "field_id": r["field_id"],
                        "risk_level": level, "risk_score": score,
                        "trust_status": trust, "reason": reason})
    return {"run_id": run_id, "snapshot_id": snap["snapshot_id"],
            "cutoff": snap["cutoff"], "items": created,
            "n": len(created)}


def assess_weather(run_id: str, horizon_days: int = 3, actor: str = "system",
                   cutoff: str | None = None) -> dict:
    """气象适宜性：只用预报行，只产出 advisory（info/watch），永不 warning。"""
    run = runctx.require_run(run_id)
    cutoff = cutoff or _now()[:10]
    prov = None
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT field_id,event_time,temp_c,rh_pct,rain_mm FROM scenario_weather
               WHERE data_status='forecast' AND event_time>? AND event_time<=?
               ORDER BY field_id,event_time""",
            (cutoff, _plus(cutoff, horizon_days)))]
        fields = {r["field_id"]: dict(r) for r in c.execute(
            "SELECT * FROM fields WHERE (execution_scope IS NULL OR execution_scope=?)",
            (run["execution_scope"],))}
    by_field: dict[str, list[dict]] = {}
    for r in rows:
        if r["field_id"] in fields:
            by_field.setdefault(r["field_id"], []).append(r)
    out = []
    for fid, ws in by_field.items():
        scores = [_suitability(w["temp_c"], w["rh_pct"], w["rain_mm"]) for w in ws]
        mean = round(sum(scores) / len(scores), 4) if scores else 0.0
        level = "watch" if mean >= 0.55 else "info" if mean >= 0.3 else "none"
        f = fields[fid]
        aid = repo.add_assessment({
            "ts": _now(), "assessment_type": "weather_suitability",
            "subject_type": "field", "subject_id": fid, "field_id": fid,
            "time_window": f"{cutoff}..{_plus(cutoff, horizon_days)}",
            "evidence": {"daily": ws, "daily_suitability": scores,
                         "horizon_days": horizon_days, "advisory_only": True},
            "trust_status": "reliable" if len(ws) >= horizon_days else "review",
            "risk_level": level,
            "decision_reason": "qualified" if level != "none" else "threshold_not_met",
            "crop": f.get("crop"),
            "origin": "live" if run["execution_scope"] == "operational" else "scenario",
            "created_by": actor,
            "qualification": "rule_based",
            "run_id": run_id, "pack_id": run.get("pack_id"),
            "execution_scope": run["execution_scope"],
            "target_window": f"{horizon_days}d", "feature_cutoff": cutoff,
            "method_type": METHOD_WEATHER, "method_version": METHOD_WEATHER,
            "risk_score": mean, "reason_codes": ["weather_advisory"],
            "evidence_refs": {"field_id": fid, "horizon_days": horizon_days},
        })
        out.append({"assessment_id": aid, "field_id": fid, "risk_level": level,
                    "risk_score": mean, "advisory": True})
    return {"run_id": run_id, "horizon_days": horizon_days, "items": out, "n": len(out)}


def assess_batch(run_id: str, batch_id: str, actor: str = "system") -> dict:
    """批次评估：把批次内逐图评估汇总成地块级判断（不重复写单图结论）。"""
    run = runctx.require_run(run_id)
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT id,field_id,risk_level,trust_status,conf,label FROM assessments
               WHERE batch_id=? AND assessment_type='recognition_assessment'""",
            (batch_id,))]
        fields = {r["field_id"]: dict(r) for r in c.execute(
            "SELECT * FROM fields WHERE (execution_scope IS NULL OR execution_scope=?)",
            (run["execution_scope"],))}
    by_field: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("field_id"):
            by_field.setdefault(r["field_id"], []).append(r)
    out = []
    for fid, items in by_field.items():
        level = max((x.get("risk_level") or "none" for x in items),
                    key=lambda v: LEVEL_ORDER.get(v, 0))
        reliable = sum(1 for x in items if x.get("trust_status") == "reliable")
        f = fields.get(fid, {})
        aid = repo.add_assessment({
            "ts": _now(), "assessment_type": "batch_assessment",
            "subject_type": "field", "subject_id": fid, "field_id": fid,
            "batch_id": batch_id, "time_window": _now()[:10],
            "evidence": {"n_images": len(items), "n_reliable": reliable,
                         "recognition_assessment_ids": [x["id"] for x in items][:50]},
            "trust_status": "reliable" if reliable else "review",
            "risk_level": level,
            "decision_reason": "qualified" if level in ("warning", "urgent")
            else "threshold_not_met",
            "crop": f.get("crop"),
            "origin": "live" if run["execution_scope"] == "operational" else "scenario",
            "created_by": actor,
            "qualification": ("simulation" if run["execution_scope"] == "scenario"
                              else "unvalidated"),
            "run_id": run_id, "pack_id": run.get("pack_id"),
            "execution_scope": run["execution_scope"],
            "target_window": _now()[:10], "feature_cutoff": _now()[:10],
            "method_type": METHOD_BATCH, "method_version": METHOD_BATCH,
            "risk_score": None,
            "reason_codes": ["batch_aggregate"],
            "evidence_refs": {"batch_id": batch_id, "n_images": len(items)},
        })
        out.append({"assessment_id": aid, "field_id": fid, "risk_level": level,
                    "n_images": len(items)})
    return {"run_id": run_id, "batch_id": batch_id, "items": out, "n": len(out)}


def list_assessments(run_id: str | None = None, assessment_type: str | None = None,
                     environment: str | None = None, limit: int = 100) -> list[dict]:
    where, args = ["1=1"], []
    if run_id:
        where.append("run_id=?")
        args.append(run_id)
    if assessment_type:
        where.append("assessment_type=?")
        args.append(assessment_type)
    if environment:
        where.append("execution_scope=?")
        args.append(environment)
    else:
        where.append("(execution_scope IS NULL OR execution_scope IN ('operational','staging'))")
    with store.conn() as c:
        return [dict(r) for r in c.execute(
            f"SELECT * FROM assessments WHERE {' AND '.join(where)} "
            f"ORDER BY ts DESC LIMIT ?", args + [limit])]


def _plus(day: str, n: int) -> str:
    from datetime import date, timedelta
    return (date.fromisoformat(day[:10]) + timedelta(days=n)).isoformat()
