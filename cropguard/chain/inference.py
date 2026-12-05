# -*- coding: utf-8 -*-
"""InferenceCore：在线单图与批量识别共用的一条推理入口。

约束（基线 §5.3、§14）：
  - 推理不读 labels.csv；本模块只接受图像 + 用户声明的作物；
  - 在线/批量同代码：batch.py 与 /api/diagnose 都走 `route()`；
  - 识别不写 Warning：本模块只产出 Recognition 候选，决策在 chain.decision；
  - 作物不支持返回 unsupported，拒识返回 rejected，不伪造具体病害。
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from pathlib import Path

from PIL import Image, ImageOps

from .. import cropgate, registry, severity, vision

CORE_VERSION = "inference-core-v1"


def route(img: Image.Image, declared: str | None) -> dict:
    """唯一的作物路由 + 模型推理入口（在线与批量共用）。"""
    return cropgate.route(img, declared, vision.VISION)


def assess_severity(img: Image.Image, gate: dict, label: str | None) -> dict:
    """严重度：只对"可信 + 病叶"评估；其余如实不可评估。"""
    if gate.get("trust_status") != "reliable":
        return {"available": False, "status": "not_assessable",
                "reason": "识别未达可信，不做严重度评价",
                "caveat": severity.CAVEAT}
    crop = (gate.get("pred") or {}).get("crop") or gate.get("crop_declared")
    return severity.assess(img, crop, label=label)


def build_recognition(*, gate: dict, image_path: str, sha256: str, actor: str,
                      ts: str | None = None, region: str | None = None,
                      county: str | None = None, field_id: str | None = None,
                      batch_id: str | None = None, provenance: str = "single",
                      rid: str | None = None, run_id: str | None = None,
                      pack_id: str | None = None, execution_scope: str = "operational") -> dict:
    """把一次推理结果落成 Recognition 行（不写库）。"""
    pred = gate.get("pred") or {}
    declared = gate.get("crop_declared")
    return {
        "id": rid or "R-" + time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:5],
        "ts": ts or time.strftime("%Y-%m-%dT%H:%M:%S"),
        "crop": pred.get("crop") or declared or "unknown",
        "label": pred.get("label") or "unknown",
        "label_zh": pred.get("label_zh") or "无法判断",
        "conf": pred.get("conf"), "triage": pred.get("triage") or "reject",
        "ood_dist": pred.get("ood_dist"), "region": region,
        "image_path": image_path, "record_type": "model", "provenance": provenance,
        "model_version": pred.get("model_version"),
        "data_version": registry.DATA_VERSION, "username": actor,
        "batch_id": batch_id, "sha256": sha256,
        "top3_json": json.dumps(pred.get("top3") or [], ensure_ascii=False),
        "raw_conf": pred.get("raw_conf"), "temperature": pred.get("temperature"),
        "field_id": field_id, "county": county, "captured_at": None,
        "crop_declared": declared, "crop_pred": gate.get("crop_pred"),
        "crop_route": gate.get("route"),
        "image_quality_json": json.dumps(gate.get("image_quality") or {},
                                         ensure_ascii=False),
        "route_json": json.dumps({"crop_gate": {
            "route": gate.get("route"), "reasons": gate.get("reasons"),
            "needs_crop_confirm": bool(gate.get("needs_crop_confirm")),
            "image_quality": gate.get("image_quality"),
            "results": [{k: r.get(k) for k in (
                "crop", "label", "conf", "triage", "ood_dist", "ood_threshold",
                "model_version")} for r in gate.get("results") or []],
        }}, ensure_ascii=False),
        "run_id": run_id, "pack_id": pack_id, "execution_scope": execution_scope,
    }


def infer(*, img: Image.Image, declared: str | None, image_path: str, sha256: str,
          actor: str, severity_on: bool = True, **ctx) -> dict:
    """一次完整推理：route → severity → recognition 行。"""
    gate = route(img, declared)
    rec = build_recognition(gate=gate, image_path=image_path, sha256=sha256,
                            actor=actor, **ctx)
    sev = assess_severity(img, gate, rec["label"]) if severity_on else {
        "available": False, "status": "not_assessable", "reason": "未启用严重度"}
    if sev.get("status") == "assessed":
        rec["severity"] = sev.get("level")
    return {"gate": gate, "recognition": rec, "severity": sev,
            "core_version": CORE_VERSION}


def infer_paths(paths: list[Path], declared: str | None = None, actor: str = "system",
                **ctx) -> list[dict]:
    """批量：同一条核心（供 Spark 前的本地批量与测试使用）。"""
    out = []
    for p in paths:
        raw = p.read_bytes()
        img = ImageOps.exif_transpose(Image.open(p)).convert("RGB")
        out.append(infer(img=img, declared=declared,
                         image_path=str(p), sha256=hashlib.sha256(raw).hexdigest(),
                         actor=actor, provenance="batch", **ctx))
    return out


def describe() -> dict:
    """给模型页/审计用的能力声明：这套核心能做什么、不能做什么。"""
    return {
        "version": CORE_VERSION,
        "shared_by": ["POST /api/diagnose", "batch.run", "chain.spark_jobs"],
        "steps": ["crop_route", "vision_infer", "calibration", "ood", "triage",
                  "severity"],
        "cannot": ["作物一致性分类", "跨模型置信度比较", "从图片得到地块病情指数"],
        "reads_labels": False,
        "writes_warning": False,
    }
