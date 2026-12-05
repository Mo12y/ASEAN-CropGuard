# -*- coding: utf-8 -*-
"""诊断预警策略：识别结果 → 诊断预警对象（单株 / 地块 / 区域提示），以及地块趋势预警。

三层严格分开：
  识别      vision.py          图片 → 作物/病害/置信度/分诊
  诊断预警  本模块             被识别的植株/地块 → 等级 + 依据 + 动作 + 时限
  地块趋势  field_trend.py     同一地块多次观测 → 未来 1–4 步风险（有回测才叫预测）

不变量由 repo 保证：同一对象同一时间窗只保留一个未关闭预警；关闭必须有 outcome。
"""
from __future__ import annotations

import json
from collections import defaultdict

from . import domain, kb, qualification, repo, risk_rules

LEVEL_ORDER = {"info": 0, "watch": 1, "warning": 2, "urgent": 3}
REASON_ZH = {
    "urgent": "高危害病害 + 高置信度识别，建议当天田间核查",
    "warning": "高危害病害，置信度达到自动分诊阈值",
    "watch": "置信度或危害分级不足以直接发布，先列入观察",
}


def _level_max(a: str, b: str) -> str:
    return a if LEVEL_ORDER.get(a, 0) >= LEVEL_ORDER.get(b, 0) else b


def _action(ev: dict, level: str, ts: str, extra: list[str] | None = None) -> dict:
    actions = list(ev.get("actions") or [])[:3]
    for x in extra or []:
        if x not in actions:
            actions.append(x)
    if not actions:
        actions = ["田间核查病斑类型与扩展范围", "清除病残体并隔离病株", "按当地登记药剂与标签使用"]
    deadline = domain.deadline(level, ts)
    hours = domain.LEVEL_DEADLINE_H.get(level, 48)
    return {"actions": actions[:3], "role": "field",
            "deadline_ts": deadline, "deadline_hint": f"{hours} 小时内",
            "level": level}


def _drivers(ev: dict, rec: dict) -> list[dict]:
    out = [{"key": "confidence", "label": "识别置信度", "value": rec.get("conf")},
           {"key": "hazard", "label": "危害等级", "value": ev.get("hazard")},
           {"key": "triage", "label": "分诊", "value": rec.get("triage")}]
    return out


def diagnosis(rec: dict, crop: str | None = None) -> dict:
    """对一条识别记录做诊断判断（不写库）。"""
    crop = crop or rec.get("crop")
    ev = risk_rules.evaluate(crop, rec.get("label") or rec.get("label_zh") or "", float(rec.get("conf") or 0),
                     rec.get("triage") or "review")
    level = ev.get("level")
    publish = bool(ev.get("publish"))
    # v5：只有 warning/urgent 进入正式预警；watch/info 只作为 Assessment 风险等级
    warn = level in ("warning", "urgent")
    return {"evaluation": ev, "level": level, "warning": warn, "publish": publish,
            "decision": ev.get("decision"), "why": ev.get("why"), "reason": ev.get("reason"),
            "actions": ev.get("actions") or []}


def emit_plant_warning(rec: dict, ev: dict, actor: str = "system",
                       assessment_id: str | None = None,
                       qual: str = qualification.QUAL_UNVALIDATED,
                       op_status: str = qualification.OP_REVIEW,
                       reason: str | None = None) -> str | None:
    """单张识别 → 单株诊断线索（每张图独立对象，不做时间窗合并）。

    只有 Assessment.trust_status=reliable 且 level ∈ {warning, urgent} 才调用。
    默认资格是 unvalidated + review_required：单图只是线索，formal 恒为 0；
    只有调用方显式传入 validated + active（人工核查流程），才可能成为正式预警。
    """
    level = ev.get("level")
    if level not in ("warning", "urgent"):
        return None
    ts = rec.get("ts") or domain.now()
    action = _action(ev, level, ts)
    route = {}
    try:
        route = json.loads(rec.get("route_json") or "{}")
    except Exception:
        route = {}
    evidence = {
        "decision": ev.get("decision"), "why": ev.get("why"), "reason": ev.get("reason"),
        "confidence": rec.get("conf"), "triage": rec.get("triage"),
        "hazard": ev.get("hazard"), "hazard_partial": ev.get("hazard_partial"),
        "top3": json.loads(rec.get("top3_json") or "[]") if isinstance(rec.get("top3_json"), str)
                else rec.get("top3") or [],
        "kb_curated": ev.get("kb_curated"),
        "impact": ev.get("impact"), "image_sha256": rec.get("sha256"),
        "recognition_id": rec.get("id"),
        "assessment_id": assessment_id,
        "crop_gate": route.get("crop_gate") or {},
    }
    wid = repo.add_warning({
        "ts": ts, "type": "diagnosis", "scope": "plant", "level": level,
        "source": "diagnosis",
        "crop": rec.get("crop"), "province": rec.get("region") or "unknown", "county": rec.get("county"),
        "field_id": rec.get("field_id"), "batch_id": rec.get("batch_id"),
        "disease": rec.get("label"), "confidence": rec.get("conf"),
        "probability": rec.get("conf"), "uncertainty": round(1 - float(rec.get("conf") or 0), 4),
        "model_version": rec.get("model_version"), "data_version": rec.get("data_version"),
        "source_recognition_id": rec.get("id"), "evidence": evidence,
        "drivers": _drivers(ev, rec), "action": action,
        "deadline_ts": action["deadline_ts"], "deadline_hint": action["deadline_hint"],
        "actor": actor, "assessment_id": assessment_id,
        "evidence_refs": {"recognition_id": rec.get("id"), "batch_id": rec.get("batch_id"),
                          "field_id": rec.get("field_id")},
        "qualification": qual, "operational_status": op_status,
        "operational_status_reason": reason or "单图识别线索，需独立证据或人工核查",
        # 识别针对的是"当前"，不可能指向未来窗：这里恒为 current
        "risk_time_basis": qualification.RISK_CURRENT,
        "source_type": (qualification.SRC_IMAGE_BATCH if rec.get("batch_id")
                        else qualification.SRC_IMAGE_UPLOAD),
        "processing_stage": qualification.STAGE_MODEL,
    })
    return wid


def emit_field_and_region(batch: dict, assessed: list[dict], actor: str = "system",
                          qual: str | None = None,
                          op_status: str | None = None) -> dict:
    """批次识别 → 地块级诊断线索 + 省/县级区域提示。

    assessed 只包含 trust_status=reliable 且 risk_level ∈ {warning, urgent} 的评估项：
        {"rec": 识别记录, "assessment": 评估记录, "ev": 风险规则结果}
    watch/info 不进入本函数，也不进入 Warning 队列。

    资格来自批次本身：演示图包 → demo/demo_only；真实上传批次 → unvalidated/review_required。
    两者都不会产生 formal=1。
    """
    if qual is None:
        raw = (batch.get("qualification") or "").strip()
        qual = raw if raw in qualification.QUALIFICATIONS else qualification.QUAL_UNVALIDATED
    if op_status is None:
        op_status = qualification.default_status(qual)
    reason = {qualification.QUAL_DEMO: "历史演示图包，未做真实田间核查",
              qualification.QUAL_SIMULATION: "仿真输出，不代表真实风险"}.get(
                  qual, "图包识别线索，尚未取得独立证据或人工核查")
    created_ts = domain.now()
    by_field: dict[tuple, list[dict]] = defaultdict(list)
    for item in assessed:
        rec = item["rec"]
        if not rec.get("field_id"):
            continue
        week = domain.week_of(rec.get("ts"))
        by_field[(rec["field_id"], rec["crop"], rec.get("label"), week)].append(
            {**rec, "level": item["assessment"]["risk_level"],
             "assessment_id": item["assessment"]["id"], "ev": item.get("ev") or {},
             "obs_week": week})

    field_warnings: dict[str, str] = {}
    for (field_id, crop, disease, week), items in by_field.items():
        top = max(items, key=lambda x: LEVEL_ORDER.get(x["level"], 0))
        level = top["level"]
        if level not in ("warning", "urgent"):
            continue
        conf = sum(float(x.get("conf") or 0) for x in items) / len(items)
        f = repo.get_field(field_id) or {}
        province = f.get("province") or top.get("region") or "unknown"
        county = f.get("county") or top.get("county")
        ev = dict(top["ev"])
        extra = [f"同地块 {len(items)} 张识别指向同一病害（{week}）"]
        action = _action(ev, level, created_ts, extra)
        existing = repo.find_open_warning("diagnosis", "field", field_id, crop,
                                          disease, week)
        if existing and (existing.get("qualification") or "") != qual:
            existing = None  # 演示/真实线索不得共用同一条记录
        assessment_ids = sorted({x["assessment_id"] for x in items if x.get("assessment_id")})
        evidence = {
            "why": REASON_ZH.get(level, top["ev"].get("why")),
            "reason": top["ev"].get("reason"),
            "hazard": top["ev"].get("hazard"),
            "observed_week": week,
            "n_images": len(items), "mean_confidence": round(conf, 4),
            "recognition_ids": [x["id"] for x in items][:20],
            "assessment_ids": assessment_ids[:20],
            "image_sha256": [x.get("sha256") for x in items][:5],
            "top3": json.loads(top.get("top3_json") or "[]") if isinstance(top.get("top3_json"), str)
                    else top.get("top3") or [],
            "batch_id": batch.get("batch_id"),
        }
        if existing:
            repo.touch_warning(existing["id"], actor,
                               {"recognition_ids": evidence["recognition_ids"],
                                "assessment_ids": assessment_ids,
                                "n_images": len(items), "observed_week": week})
            wid = existing["id"]
        else:
            wid = repo.add_warning({
                "ts": created_ts, "type": "diagnosis", "scope": "field", "level": level,
                "source": "diagnosis",
                "crop": crop, "province": province, "county": county,
                "field_id": field_id, "batch_id": batch.get("batch_id"), "disease": disease,
                "window_key": week, "confidence": round(conf, 4),
                "probability": round(conf, 4), "uncertainty": round(1 - conf, 4),
                "model_version": batch.get("model_version"),
                "data_version": batch.get("data_version"),
                "source_recognition_id": items[0]["id"], "evidence": evidence,
                "drivers": [
                    {"key": "n_images", "label": "同病图片", "value": len(items)},
                    {"key": "confidence", "label": "平均置信度", "value": round(conf, 3)},
                    {"key": "hazard", "label": "危害等级", "value": top["ev"].get("hazard")},
                ],
                "action": action, "deadline_ts": action["deadline_ts"],
                "deadline_hint": action["deadline_hint"], "actor": actor,
                "assessment_refs": assessment_ids,
                "evidence_refs": {"recognition_ids": evidence["recognition_ids"],
                                  "batch_id": batch.get("batch_id"), "field_id": field_id},
                "qualification": qual, "operational_status": op_status,
                "operational_status_reason": reason,
                "risk_time_basis": qualification.RISK_CURRENT,
                "source_type": qualification.SRC_IMAGE_BATCH,
                "processing_stage": qualification.STAGE_MODEL,
            })
        field_warnings[f"{field_id}:{disease}:{week}"] = wid
        for aid in assessment_ids:
            repo.link_assessment_warning(aid, wid)
        with repo.store.conn() as c:
            c.executemany("UPDATE recognitions SET warning_id=? WHERE id=? AND warning_id IS NULL",
                          [(wid, x["id"]) for x in items])

    # ---------------------------------------------------------------- 区域提示
    by_prov: dict[tuple, dict] = defaultdict(lambda: {"fields": set(), "n": 0,
                                                       "max_level": "info",
                                                       "assessment_ids": set()})
    for (field_id, crop, disease, week), items in by_field.items():
        f = repo.get_field(field_id) or {}
        prov = f.get("province")
        if not prov:
            continue
        g = by_prov[(prov, crop, disease, week)]
        g["fields"].add(field_id)
        g["n"] += len(items)
        g["assessment_ids"].update(x["assessment_id"] for x in items if x.get("assessment_id"))
        g["max_level"] = _level_max(g["max_level"], max(
            (x["level"] for x in items), key=lambda x: LEVEL_ORDER.get(x, 0)))
    region_ids = []
    for (prov, crop, disease, week), g in by_prov.items():
        if not (len(g["fields"]) >= 2 or g["n"] >= 3):
            continue
        if g["max_level"] not in ("warning", "urgent"):
            continue
        level = "urgent" if len(g["fields"]) >= 4 and g["max_level"] == "urgent" else "warning"
        entry = kb.get(crop, disease)
        action = _action({"actions": entry.get("actions") or []}, level, created_ts,
                         [f"同省 {len(g['fields'])} 个地块、{g['n']} 张识别指向{disease}"])
        existing = repo.find_open_warning("region_hint", "region", prov, crop, disease, week)
        if existing and (existing.get("qualification") or "") != qual:
            existing = None
        evidence = {"why": "同省多地块出现同类识别",
                    "province": prov, "observed_week": week,
                    "n_fields": len(g["fields"]), "n_images": g["n"],
                    "fields": sorted(g["fields"]), "batch_id": batch.get("batch_id"),
                    "assessment_ids": sorted(g["assessment_ids"]),
                    "hazard": entry.get("hazard")}
        if existing:
            repo.touch_warning(existing["id"], actor, evidence)
            wid = existing["id"]
        else:
            wid = repo.add_warning({
                "ts": created_ts, "type": "region_hint", "scope": "region",
                "level": level, "source": "diagnosis",
                "crop": crop, "province": prov, "disease": disease,
                "window_key": week, "confidence": None, "probability": None,
                "uncertainty": None, "model_version": batch.get("model_version"),
                "data_version": batch.get("data_version"),
                "batch_id": batch.get("batch_id"), "evidence": evidence,
                "action": action, "deadline_ts": action["deadline_ts"],
                "deadline_hint": action["deadline_hint"],
                "drivers": [
                    {"key": "n_fields", "label": "涉及地块", "value": len(g["fields"])},
                    {"key": "n_images", "label": "阳性识别", "value": g["n"]},
                    {"key": "hazard", "label": "危害等级", "value": entry.get("hazard")},
                ],
                "actor": actor,
                "assessment_refs": sorted(g["assessment_ids"]),
                "evidence_refs": {"fields": sorted(g["fields"]),
                                  "batch_id": batch.get("batch_id")},
                "qualification": qual, "operational_status": op_status,
                "operational_status_reason": reason,
                "risk_time_basis": qualification.RISK_CURRENT,
                "source_type": qualification.SRC_REGION_AGG,
                "processing_stage": qualification.STAGE_MODEL,
            })
        for aid in g["assessment_ids"]:
            repo.link_assessment_warning(aid, wid)
        region_ids.append(wid)
    return {"field_warnings": list(field_warnings.values()), "region_warnings": region_ids,
            "n_field_groups": len(by_field)}


def emit_trend_warning(field: dict, forecast: dict, actor: str = "system",
                       assessment_id: str | None = None) -> str | None:
    """地块趋势 → 正式预警（source=field_trend，scope=field）；只在 warning/urgent 时调用。"""
    level = forecast.get("level")
    if level not in ("warning", "urgent"):
        return None
    ts = domain.now()
    entry = kb.get(field.get("crop"), forecast.get("disease"))
    action = _action({"actions": entry.get("actions") or []}, level, ts,
                     [f"未来 {forecast.get('horizon', 1)} 个观测周期风险上升"])
    key = f"{field['field_id']}:{forecast.get('disease')}:h{forecast.get('horizon')}"
    window = domain.week_of(ts)
    existing = repo.find_open_warning("trend", "field", key, field.get("crop"),
                                      forecast.get("disease"), window)
    if existing and (existing.get("qualification") or "") != qualification.QUAL_SIMULATION:
        existing = None  # 不同资格不得共用同一条记录
    evidence = {
        "why": f"未来 {forecast.get('horizon')} 步高风险概率 {forecast.get('probability')}",
        "horizon": forecast.get("horizon"), "probability": forecast.get("probability"),
        "threshold": forecast.get("threshold"), "baseline_persistence": forecast.get("baseline"),
        "series_len": forecast.get("series_len"), "model_version": forecast.get("model_version"),
        "window": window, "assessment_id": assessment_id,
        "claim": "仿真情景推演，不是真实预测",
    }
    if existing:
        repo.touch_warning(existing["id"], actor, evidence)
        if assessment_id:
            repo.link_assessment_warning(assessment_id, existing["id"])
        return existing["id"]
    basis, target = qualification.resolve_time_basis({
        "type": "trend", "horizon_steps": forecast.get("horizon"),
        "window_key": window, "target_week": forecast.get("target_week")})
    wid = repo.add_warning({
        "ts": ts, "type": "trend", "scope": "field", "level": level,
        "source": "field_trend",
        "crop": field.get("crop"), "province": field.get("province"),
        "county": field.get("county"), "field_id": field.get("field_id"),
        "disease": forecast.get("disease"), "object_key": key, "window_key": window,
        "probability": forecast.get("probability"),
        "uncertainty": forecast.get("uncertainty"), "threshold": forecast.get("threshold"),
        "target_step": forecast.get("horizon"), "horizon_steps": forecast.get("horizon"),
        "target_week": target,
        "model_version": forecast.get("model_version"),
        "data_version": forecast.get("data_version"),
        "evidence": evidence, "action": action,
        "deadline_ts": action["deadline_ts"], "deadline_hint": action["deadline_hint"],
        "drivers": forecast.get("drivers") or [], "actor": actor,
        "assessment_id": assessment_id,
        "evidence_refs": {"field_id": field.get("field_id"),
                          "horizon": forecast.get("horizon")},
        # 地块趋势在本项目里只有仿真序列：资格恒为 simulation，formal 恒为 0
        "qualification": qualification.QUAL_SIMULATION,
        "operational_status": qualification.OP_SIMULATION,
        "operational_status_reason": "仿真地块序列推演，未来窗为情景假设，不是真实预测",
        "risk_time_basis": basis,
        "source_type": qualification.SRC_SYNTHETIC,
        "processing_stage": qualification.STAGE_SIM,
    })
    if assessment_id:
        repo.link_assessment_warning(assessment_id, wid)
    return wid


def public(w: dict, events: list[dict] | None = None) -> dict:
    """API 输出：解析 JSON、补对象名称，不暴露服务器路径。"""
    out = dict(w)
    for k in ("evidence", "drivers", "action", "assessment_refs", "evidence_refs"):
        raw = out.pop(k + "_json", None)
        default = [] if k in ("drivers", "assessment_refs") else {}
        try:
            out[k] = json.loads(raw) if raw else default
        except Exception:
            out[k] = default
    out["formal"] = bool(out.get("formal", 0))
    out = qualification.decorate(out)
    if out.get("source"):
        out["source_label"] = "地块趋势" if out["source"] == "field_trend" else "识别诊断"
    if out.get("province"):
        out["province_name"] = domain.province_name(out["province"])
    if out.get("county"):
        out["county_name"] = domain.county_name(out.get("province"), out["county"])
    if out.get("field_id"):
        f = repo.get_field(out["field_id"]) or {}
        out["field_name"] = f.get("name") or out["field_id"]
    if events is not None:
        out["events"] = events
    return out
