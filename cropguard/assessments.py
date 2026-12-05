# -*- coding: utf-8 -*-
"""Assessment（判断记录）：一次 Recognition / 地块趋势的一次判断，不覆盖历史。

口径（SPEC_V5_FREEZE §1.2）：
  assessment_type  recognition_assessment | field_trend_assessment
  trust_status     reliable | review | unable | mismatch | unsupported
  risk_level       none | info | watch | warning | urgent
  decision_reason  threshold_not_met | low_hazard | insufficient_evidence |
                   unsupported_crop | image_quality | model_unavailable |
                   crop_mismatch | qualified

只有 trust_status=reliable 且 risk_level ∈ {warning, urgent} 时才允许生成正式 Warning；
watch/info 是 Assessment 的 risk_level，不是 Warning。
"""
from __future__ import annotations

import json

from . import qualification, repo, risk_rules

BUSINESS_OUTCOMES = ("formal_warning", "review_clue", "no_warning", "review",
                     "unable", "mismatch", "unsupported")
BUSINESS_LABELS = {
    "formal_warning": "正式预警",
    "review_clue": "待核查线索",
    "no_warning": "可信但未触发预警",
    "review": "需复核",
    "unable": "无法判断",
    "mismatch": "作物不符",
    "unsupported": "超出范围",
}

TASK_STATUS = {
    ("reliable", True): "reliable_warning",
    ("reliable", False): "reliable_no_warning",
    ("review", False): "review",
    ("unable", False): "unable",
    ("mismatch", False): "mismatch",
    ("unsupported", False): "unsupported",
}
TASK_LABELS = {
    "reliable_warning": "Reliable + Warning",
    "reliable_no_warning": "Reliable + No Warning",
    "review": "Review",
    "unable": "Unable",
    "mismatch": "Mismatch",
    "unsupported": "Unsupported",
}
REASON_LABELS = {
    "threshold_not_met": "未达预警阈值",
    "low_hazard": "低危害或健康",
    "insufficient_evidence": "证据不足",
    "unsupported_crop": "作物超出支持范围",
    "image_quality": "图像质量不足",
    "model_unavailable": "模型无法判断",
    "crop_mismatch": "作物与模型适用域不符",
    "crop_not_declared": "未声明作物，需确认作物后重新识别",
    "qualified": "达到发布条件",
}
TRUST_LABELS = {
    "reliable": "可信",
    "review": "需复核",
    "unable": "无法判断",
    "mismatch": "作物不符",
    "unsupported": "范围外",
}
RISK_LABELS = {"none": "无", "info": "提示", "watch": "观察",
               "warning": "预警", "urgent": "紧急"}
SEVERITY_LABELS = {"healthy": "健康", "mild": "轻度", "severe": "重度"}


def task_status_for(trust: str, has_warning: bool) -> str:
    return TASK_STATUS.get((trust, bool(has_warning)), "review")


def rec_qualification(rec: dict) -> str:
    """识别记录的资格：优先行内字段，其次批次，最后按未验证处理。

    单图上传恒为 unvalidated（识别只是线索），演示批次为 demo。
    """
    q = (rec.get("qualification") or "").strip()
    if q in qualification.QUALIFICATIONS:
        return q
    bid = rec.get("batch_id")
    if bid:
        with repo.store.conn() as c:
            r = c.execute("SELECT qualification FROM batches WHERE batch_id=?",
                          (bid,)).fetchone()
            if r and (r[0] or "").strip() in qualification.QUALIFICATIONS:
                return r[0]
    return qualification.QUAL_UNVALIDATED


def business_outcome_for(trust: str, risk: str, qual: str) -> str:
    """判断 → 业务去向。reliable+warning 不再自动等于"正式预警"。"""
    if trust != "reliable":
        return trust if trust in BUSINESS_OUTCOMES else "review"
    if risk not in ("warning", "urgent"):
        return "no_warning"
    if qualification.can_be_formal(qual, qualification.OP_ACTIVE):
        return "formal_warning"
    return "review_clue"


def _gate_summary(gate: dict) -> dict:
    if not gate:
        return {}
    pred = gate.get("pred") or {}
    return {
        "declared_crop": gate.get("crop_declared"),
        "crop_pred": gate.get("crop_pred"),
        "route": gate.get("route"),
        "model_used": pred.get("crop") if pred else None,
        "model_label": pred.get("label") if pred else None,
        "model_confidence": pred.get("conf") if pred else None,
        "triage": pred.get("triage") if pred else None,
        "ood_dist": pred.get("ood_dist") if pred else None,
        "ood_threshold": pred.get("ood_threshold") if pred else None,
        "image_quality": gate.get("image_quality"),
        "gate_reasons": gate.get("reasons") or [],
    }


def assess_recognition(rec: dict, gate: dict, *, actor: str = "system",
                       emit_warning: bool = True, assessment_ts: str | None = None,
                       origin: str = "live", evidence_extra: dict | None = None,
                       subject_type: str = "recognition",
                       subject_id: str | None = None,
                       severity: dict | None = None,
                       run_id: str | None = None, pack_id: str | None = None,
                       execution_scope: str | None = None) -> dict:
    """对一条识别记录生成 Assessment；reliable+warning 时可选生成线索。

    severity 是 severity.assess() 的结果：只有 status=assessed 才写等级，
    其余状态（not_assessable / not_applicable）如实记录原因，不猜等级。
    """
    trust = gate.get("trust_status") or "review"
    reason = gate.get("decision_reason") or "insufficient_evidence"
    rid = rec.get("id")
    sev = severity or {}
    sev_status = sev.get("status") or "not_assessable"
    ev, risk, disease = {}, "none", None
    if trust == "reliable":
        disease = rec.get("label")
        ev = risk_rules.evaluate(rec.get("crop") or "", disease or "",
                                 float(rec.get("conf") or 0),
                                 rec.get("triage") or "review")
        risk = ev.get("level") or "none"
        if ev.get("publish"):
            reason = "qualified"
        elif disease == "healthy" or ev.get("hazard") in ("none", "low"):
            reason = "low_hazard"
        else:
            reason = "threshold_not_met"
    evidence = {
        "crop_gate": _gate_summary(gate),
        "recognition": {
            "id": rid, "ts": rec.get("ts"), "crop": rec.get("crop"),
            "label": rec.get("label"), "conf": rec.get("conf"),
            "triage": rec.get("triage"), "ood_dist": rec.get("ood_dist"),
            "sha256": rec.get("sha256"), "batch_id": rec.get("batch_id"),
        },
        "risk_evaluation": ({
            "hazard": ev.get("hazard"), "publish": ev.get("publish"),
            "why": ev.get("why"), "rule_reason": ev.get("reason"),
            "actions": ev.get("actions"),
        } if ev else None),
        "severity": sev or None,
    }
    if evidence_extra:
        evidence.update(evidence_extra)
    aid = repo.add_assessment({
        "ts": assessment_ts or rec.get("ts"),
        "assessment_type": "recognition_assessment",
        "subject_type": subject_type,
        "subject_id": subject_id or rid,
        "recognition_id": rid,
        "field_id": rec.get("field_id"),
        "batch_id": rec.get("batch_id"),
        "time_window": rec.get("captured_at") or rec.get("ts"),
        "evidence": evidence,
        "trust_status": trust,
        "risk_level": risk,
        "decision_reason": reason,
        "crop": rec.get("crop") if trust == "reliable" else None,
        "disease": disease,
        "confidence": rec.get("conf"),
        "model_version": rec.get("model_version"),
        "origin": origin,
        "created_by": actor,
        "task_status": task_status_for(trust, False),
        "severity": sev.get("level") if sev_status == "assessed" else None,
        "severity_status": sev_status,
        "severity_source": sev.get("model_version") or "severity_model",
        "severity_version": sev.get("model_version"),
        # 全链路：识别评估同样带 run/pack/环境，便于按 run 追溯
        "run_id": run_id or rec.get("run_id"),
        "pack_id": pack_id or rec.get("pack_id"),
        "execution_scope": execution_scope or rec.get("execution_scope"),
        "evidence_refs": {"recognition_id": rid, "batch_id": rec.get("batch_id")},
        "method_type": "crop_gate_v1", "method_version": (rec.get("model_version") or ""),
    })
    wid = None
    if emit_warning and trust == "reliable" and risk in ("warning", "urgent") and disease:
        qual = rec_qualification(rec)
        outcome = business_outcome_for(trust, risk, qual)
        # 只有资格成立（validated+active）才是正式预警；
        # 其余（单图/演示批次）落一条线索：formal=0，进待核查/演示队列而不是正式队列。
        if outcome in ("formal_warning", "review_clue"):
            from . import warnings as warn_policy
            if outcome == "formal_warning":
                q_op, q_reason = qualification.OP_ACTIVE, "独立证据与人工核查齐备"
            else:
                q_op = qualification.default_status(qual)
                q_reason = ("单图识别线索，需独立证据或现场核查"
                            if qual == qualification.QUAL_UNVALIDATED
                            else "演示图包识别结果，未做真实田间核查")
            wid = warn_policy.emit_plant_warning(
                rec, ev, actor=actor, assessment_id=aid,
                qual=qual, op_status=q_op, reason=q_reason)
    if wid:
        repo.link_assessment_warning(aid, wid)
    repo.set_task_status(rid, task_status_for(trust, bool(wid)))
    qual = rec_qualification(rec)
    outcome = business_outcome_for(trust, risk, qual)
    return {"id": aid, "warning_id": wid, "trust_status": trust,
            "risk_level": risk, "decision_reason": reason,
            "task_status": task_status_for(trust, bool(wid)),
            "business_outcome": outcome,
            "qualification": qual,
            "operational_status": (qualification.OP_ACTIVE
                                   if outcome == "formal_warning"
                                   else qualification.default_status(qual)),
            "risk_time_basis": qualification.RISK_CURRENT}


def assess_trend(field: dict, forecast: dict, *, actor: str = "system",
                 emit_warning: bool = True, origin: str = "live",
                 assessment_ts: str | None = None) -> dict:
    """地块趋势的一次判断；只有 warning/urgent 生成正式 Warning。"""
    if not forecast.get("available"):
        aid = repo.add_assessment({
            "ts": assessment_ts,
            "assessment_type": "field_trend_assessment",
            "subject_type": "field", "subject_id": field.get("field_id"),
            "field_id": field.get("field_id"),
            "time_window": None,
            "evidence": {"forecast": forecast},
            "trust_status": "unable", "risk_level": "none",
            "decision_reason": "insufficient_evidence",
            "crop": field.get("crop"), "model_version": forecast.get("model_version"),
            "origin": origin, "created_by": actor,
        })
        return {"id": aid, "warning_id": None, "trust_status": "unable",
                "risk_level": "none", "decision_reason": "insufficient_evidence"}
    risk = forecast.get("level") or "none"
    reason = "qualified" if risk in ("warning", "urgent") else "threshold_not_met"
    evidence = {
        "forecast": {
            "horizon": forecast.get("horizon"),
            "probability": forecast.get("probability"),
            "threshold": forecast.get("threshold"),
            "baseline_persistence": forecast.get("baseline_persistence"),
            "uncertainty": forecast.get("uncertainty"),
            "series_len": forecast.get("series_len"),
            "model_version": forecast.get("model_version"),
            "scenario": forecast.get("scenario"),
        },
        "field": {k: field.get(k) for k in ("field_id", "name", "crop", "province",
                                            "county", "lat", "lng")},
    }
    aid = repo.add_assessment({
        "ts": assessment_ts,
        "assessment_type": "field_trend_assessment",
        "subject_type": "field", "subject_id": field.get("field_id"),
        "field_id": field.get("field_id"),
        "time_window": str(forecast.get("horizon") or ""),
        "evidence": evidence,
        "trust_status": "reliable", "risk_level": risk,
        "decision_reason": reason,
        "crop": field.get("crop"), "disease": forecast.get("disease"),
        "confidence": forecast.get("probability"),
        "model_version": forecast.get("model_version"),
        "origin": origin, "created_by": actor,
    })
    wid = None
    if emit_warning and risk in ("warning", "urgent"):
        from . import warnings as warn_policy
        wid = warn_policy.emit_trend_warning(field, forecast, actor=actor,
                                             assessment_id=aid)
    if wid:
        repo.link_assessment_warning(aid, wid)
    return {"id": aid, "warning_id": wid, "trust_status": "reliable",
            "risk_level": risk, "decision_reason": reason}


def public(a: dict) -> dict:
    """API 输出：解析 JSON，补状态与原因标签。"""
    out = dict(a)
    for key in ("evidence", "missing_evidence"):
        raw = out.pop(key + "_json", None)
        try:
            out[key] = json.loads(raw) if raw else ([] if key == "missing_evidence" else {})
        except Exception:
            out[key] = [] if key == "missing_evidence" else {}
    out["trust_label"] = TRUST_LABELS.get(out.get("trust_status"), out.get("trust_status"))
    out["risk_label"] = RISK_LABELS.get(out.get("risk_level"), out.get("risk_level"))
    out["reason_label"] = REASON_LABELS.get(out.get("decision_reason"),
                                             out.get("decision_reason"))
    out["severity_status"] = out.get("severity_status") or "not_assessable"
    out["severity_label"] = SEVERITY_LABELS.get(out.get("severity")) if out.get("severity") else None
    out["task_status"] = task_status_for(out.get("trust_status") or "review",
                                         bool(out.get("warning_id")))
    out["task_label"] = TASK_LABELS.get(out["task_status"], out["task_status"])
    out["qualification"] = qualification.normalize_qual(out.get("qualification"))
    out["business_outcome"] = business_outcome_for(
        out.get("trust_status") or "review", out.get("risk_level") or "none",
        out["qualification"])
    out["business_label"] = BUSINESS_LABELS.get(out["business_outcome"],
                                                out["business_outcome"])
    return out
