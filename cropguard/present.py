# -*- coding: utf-8 -*-
"""API 呈现层：把 Warning/Assessment 转成用户可读的四块结构。

只做展示口径转换，不参与判断、不改状态、不补造数据。
"""
from __future__ import annotations

import json

from . import assessments, domain, kb, qualification, repo

LEVEL_ZH = {"warning": "预警", "urgent": "紧急"}
SOURCE_ZH = {"diagnosis": "识别诊断", "field_trend": "地块趋势",
             "scenario_model": "场景气象模型"}
STATUS_ZH = {"pending": "待确认", "acknowledged": "处理中",
             "disposed": "已处置", "closed": "已关闭"}
RISK_TIME_ZH = {"current": "当前", "forecast": "未来窗口"}


def _json(raw, default):
    try:
        return json.loads(raw) if raw else default
    except Exception:
        return default


def object_name(w: dict) -> str:
    if w.get("field_id"):
        f = repo.get_field(w["field_id"]) or {}
        return f.get("name") or w["field_id"]
    if w.get("scope") == "region":
        return domain.province_name(w.get("province"))
    if w.get("source_recognition_id"):
        return w["source_recognition_id"]
    return domain.province_name(w.get("province"))


def warning_brief(w: dict) -> dict:
    """队列行：不显示裸百分比；概率必须带语义。"""
    out = dict(w)
    out["source"] = w.get("source") or (
        "field_trend" if w.get("type") == "trend"
        else ("scenario_model" if w.get("type") == "scenario_risk" else "diagnosis"))
    out["source_label"] = SOURCE_ZH.get(out["source"], out["source"])
    out["level_label"] = LEVEL_ZH.get(w.get("level"), w.get("level"))
    out["status_label"] = STATUS_ZH.get(w.get("status"), w.get("status"))
    out["object_name"] = object_name(w)
    out["province_name"] = domain.province_name(w.get("province"))
    out["county_name"] = domain.county_name(w.get("province"), w.get("county"))
    out["disease_zh"] = (kb.get(w.get("crop"), w.get("disease")) or {}).get(
        "disease_zh") or w.get("disease")
    if out["source"] == "field_trend":
        target = str(w.get("target_week") or w.get("window_key") or "")[:10]
        out["probability_label"] = ("地块趋势研判" + (f" · {target}" if target else ""))
    elif w.get("confidence") is not None:
        out["probability_label"] = f"识别置信度 {float(w['confidence']):.0%}"
    else:
        out["probability_label"] = None
    out["formal"] = bool(w.get("formal", 0))
    out = qualification.decorate(out)
    out["risk_time_basis_label"] = RISK_TIME_ZH.get(out.get("risk_time_basis"),
                                                    out.get("risk_time_basis"))
    return out


def warning_blocks(w: dict, a_list: list[dict], lineage: dict,
                   nearby: list[dict] | None = None) -> dict:
    source = w.get("source") or ("field_trend" if w.get("type") == "trend" else "diagnosis")
    q = qualification.normalize_qual(w.get("qualification"))
    op = w.get("operational_status") or qualification.default_status(q)
    ev = _json(w.get("evidence_json"), {})
    action = _json(w.get("action_json"), {})
    latest = a_list[-1] if a_list else None
    obj = object_name(w)
    disease = (kb.get(w.get("crop"), w.get("disease")) or {}).get("disease_zh") \
        or w.get("disease") or "—"
    level = LEVEL_ZH.get(w.get("level"), w.get("level"))
    trigger = ev.get("why") or ev.get("reason") or "达到正式预警条件"
    why = {
        "conclusion": f"{obj} · {disease} · {level}",
        "object_name": obj, "crop": w.get("crop"), "disease_key": w.get("disease"),
        "disease": disease, "level": w.get("level"),
        "trigger": trigger,
        "trigger_kind": ("region" if w.get("scope") == "region" else source),
        "trigger_data": {
            "confidence": w.get("confidence"),
            "hazard": ev.get("hazard"),
            "horizon": w.get("horizon_steps") or w.get("target_step"),
            "probability": w.get("probability"),
            "threshold": w.get("threshold"),
            "n_fields": ev.get("n_fields"), "n_images": ev.get("n_images"),
            "observed_week": ev.get("observed_week") or w.get("window_key"),
        },
        "deadline": w.get("deadline_ts"),
        "deadline_hint": w.get("deadline_hint"),
    }
    judgment = {
        "source": source,
        "source_label": SOURCE_ZH.get(source, source),
        "assessment": assessments.public(latest) if latest else None,
        "risk_level": w.get("level"),
        "risk_label": level,
        "status": w.get("status"),
        "status_label": STATUS_ZH.get(w.get("status"), w.get("status")),
        "target": (f"未来一周（{str(w.get('target_week') or w.get('window_key') or '')[:10]}）"
                   if source == "field_trend"
                   else "当前识别"),
        "model_version": w.get("model_version"),
        "policy_version": w.get("policy_version"),
    }
    evidence = []
    technical = {
        "sha256": (lineage.get("recognition") or {}).get("sha256")
        or (ev.get("image_sha256") if isinstance(ev.get("image_sha256"), str) else None),
        "observed_week": ev.get("observed_week") or w.get("window_key"),
        "threshold": w.get("threshold"),
        "step": w.get("horizon_steps") or w.get("target_step"),
        "model_version": w.get("model_version"),
        "data_version": w.get("data_version"),
        "batch_id": w.get("batch_id"),
    }
    if source == "diagnosis":
        rec = lineage.get("recognition")
        rids = ev.get("recognition_ids") or ([rec["id"]] if rec else [])
        imgs = []
        seen = set()
        for rid in rids[:6]:
            if not rid or rid in seen:
                continue
            seen.add(rid)
            rr = repo.store.get_recognition(rid) or (rec if rec and rec.get("id") == rid else None)
            if rr and rr.get("image_path"):
                imgs.append({"recognition_id": rid,
                             "url": f"/api/recognitions/{rid}/image"})
        evidence.append({
            "kind": "image",
            "title": "识别图片" if len(rids) <= 1 else f"识别图片（{len(rids)} 张）",
            "items": imgs,
            "crop": w.get("crop"), "disease": disease,
            "confidence": w.get("confidence"),
            "confidence_label": (f"识别置信度 {float(w['confidence']):.0%}"
                                 if w.get("confidence") is not None else None),
            "qualification": q,
        })
        if w.get("batch_id"):
            evidence.append({"kind": "batch", "title": "来源批次",
                             "batch_id": w["batch_id"],
                             "n_images": ev.get("n_images")})
        if w.get("scope") == "region":
            evidence.append({"kind": "region", "title": "同省多地块",
                             "n_fields": ev.get("n_fields"), "n_images": ev.get("n_images"),
                             "fields": ev.get("fields") or []})
    else:
        evidence.append({
            "kind": "trend",
            "title": "地块趋势",
            "field_id": w.get("field_id"), "field_name": obj,
            "crop": w.get("crop"), "disease": disease,
            "disease_key": w.get("disease"),
            "horizon": w.get("horizon_steps"),
            "level": w.get("level"),
            "probability": w.get("probability"),
            "threshold": w.get("threshold"),
            "series_len": ev.get("series_len"),
            "window": ev.get("window") or w.get("window_key"),
            "claim": ev.get("claim"),
            "qualification": q,
        })
        obs = lineage.get("observations") or []
        if obs:
            evidence.append({"kind": "observations", "title": "最近地块观测",
                             "items": obs[:6]})
    q = qualification.normalize_qual(w.get("qualification"))
    op = w.get("operational_status") or qualification.default_status(q)
    qblock = {
        "risk_time_basis": w.get("risk_time_basis") or qualification.RISK_CURRENT,
        "risk_time_basis_label": RISK_TIME_ZH.get(
            w.get("risk_time_basis") or qualification.RISK_CURRENT),
        "source_type": w.get("source_type"),
        "source_type_label": qualification.SOURCE_ZH.get(w.get("source_type"),
                                                         w.get("source_type")),
        "processing_stage": w.get("processing_stage"),
        "processing_stage_label": qualification.STAGE_ZH.get(w.get("processing_stage"),
                                                             w.get("processing_stage")),
        "qualification": q, "qualification_label": qualification.QUAL_ZH.get(q, q),
        "operational_status": op,
        "operational_status_label": qualification.OP_ZH.get(op, op),
        "operational_status_reason": w.get("operational_status_reason"),
        "claim_scope": w.get("scope"),
        "claim_scope_label": w.get("scope"),
        "consequence": qualification.CONSEQUENCE.get(q, ""),
        "formal": bool(w.get("formal")) and qualification.can_be_formal(q, op),
    }
    allowed, block_reason = qualification.lifecycle_allowed(
        {**w, "qualification": q, "operational_status": op})
    qblock["lifecycle_allowed"] = allowed and bool(w.get("formal"))
    qblock["lifecycle_block_reason"] = block_reason
    if qblock["risk_time_basis"] == qualification.RISK_FORECAST and q != qualification.QUAL_VALIDATED:
        qblock["forecast_note"] = "未来窗为情景推演，不是已验证的真实预测"
    nearby_summary = None
    if nearby:
        by_level = {}
        fields = set()
        for n in nearby:
            by_level[n.get("level")] = by_level.get(n.get("level"), 0) + 1
            if n.get("field_id"):
                fields.add(n["field_id"])
        nearby_summary = {"n": len(nearby), "by_level": by_level,
                          "n_fields": len(fields),
                          "items": [{"id": n["id"], "object_name": object_name(n),
                                     "field_id": n.get("field_id"), "province": n.get("province"),
                                     "county": n.get("county"),
                                     "crop": n.get("crop"), "disease_key": n.get("disease"),
                                     "disease_zh": (kb.get(n.get("crop"), n.get("disease"))
                                                    or {}).get("disease_zh") or n.get("disease"),
                                     "level": n.get("level")}
                                    for n in nearby[:5]]}
    return {
        "why": why,
        "judgment": judgment,
        "qualification": qblock,
        "evidence": evidence,
        "actions": action,
        "lifecycle": {
            "status": w.get("status"), "status_label": STATUS_ZH.get(w.get("status")),
            "events": [], "dispositions": lineage.get("dispositions") or [],
            "allowed": qblock["lifecycle_allowed"],
            "block_reason": qblock["lifecycle_block_reason"],
        },
        "technical": technical,
        "nearby": nearby_summary,
        "assessments": [assessments.public(a) for a in a_list],
    }
