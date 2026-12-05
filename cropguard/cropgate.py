# -*- coding: utf-8 -*-
"""Crop gate：模型适用性门控（不是作物分类器）。

能力边界（docs/V5_CROP_GATE_CAPABILITY.md）：
  - 现有模型是两个作物级病害分类器（rice / durian），没有独立作物分类模型；
  - 不同作物的校准置信度不可比较，禁止用“谁置信度高”当作物识别；
  - 本模块只根据“用户声明的作物先验 + 该作物模型的 OOD/分诊”做保守门控。

门控规则（SPEC_V5_FREEZE §4.2；2026-11-19 事故后收紧第 3 条）：
  声明作物 + 模型 auto + OOD 正常           → reliable，继续识别/评估
  声明作物 + reject / OOD 高 / 低置信        → mismatch（作物不符）或 unable（图像/模型）
  未声明 + 恰好一个模型 auto                 → **review（crop_not_declared）**：
                                              只把该模型输出作为“候选”，请用户确认作物后重跑；
                                              不得据此宣布 reliable 结论（见下）
  未声明 + 两个都 auto 或都非 auto           → review / unable，请用户确认作物
  作物不在支持范围                            → unsupported

为什么第 3 条必须降级（2026-11-19 事故 A-1）：
  “某作物模型恰好处于 auto”只说明该模型认为图片**落在自己的病害分布内**，
  不等于“图片是该作物”。不同作物的模型各自温度校准、各自 OOD，没有可比性
  （本文档 §1 已明确禁止跨模型比较）。实测：水稻图喂榴莲模型，8.9% 会以
  平均 0.89 的校准置信度进入 auto；线上事故即由此产生（水稻图 → 榴莲粉蚧 94.3%，
  route=auto_single，trust=reliable）。故“未声明作物”一律不得产出可对外发布的诊断。
"""
from __future__ import annotations

from PIL import Image, ImageOps, ImageStat

SUPPORTED_CROPS = ("rice", "durian")
KNOWN_UNSUPPORTED = ("cassava",)
CROP_LABELS = {"rice": "水稻", "durian": "榴莲", "cassava": "木薯"}


def normalize_crop(value: str | None) -> str | None:
    v = (value or "").strip().lower()
    if not v or v in ("auto", "unknown", "any"):
        return None
    aliases = {"paddy": "rice", "稻": "rice", "水稻": "rice",
               "榴莲": "durian", "木薯": "cassava"}
    return aliases.get(v, v)


def image_quality(img: Image.Image) -> dict:
    """轻量图像质量提示；只用于解释无法判断，不参与模型打分。"""
    img = ImageOps.exif_transpose(img).convert("RGB")
    w, h = img.size
    gray = img.convert("L").resize((96, 96))
    stat = ImageStat.Stat(gray)
    mean = float(stat.mean[0]) / 255.0
    std = float(stat.stddev[0]) / 255.0
    small = gray.resize((24, 24)).resize((96, 96))
    blur = sum(abs(a - b) for a, b in zip(gray.tobytes()[::7], small.tobytes()[::7]))
    blur = blur / max(1, len(gray.tobytes()[::7])) / 255.0
    issues = []
    if min(w, h) < 64:
        issues.append("low_resolution")
    if std < 0.02:
        issues.append("low_contrast")
    if mean > 0.97:
        issues.append("overexposed")
    if mean < 0.03:
        issues.append("underexposed")
    if blur < 0.01 and std >= 0.02:
        issues.append("blur")
    severe = min(w, h) < 32 or std < 0.01 or mean > 0.99 or mean < 0.01
    score = max(0.0, min(1.0, 0.35 + std * 1.6 + blur * 2.0 - (0.3 if min(w, h) < 64 else 0)))
    return {"ok": not issues, "severe": severe, "score": round(score, 3),
            "width": w, "height": h, "mean": round(mean, 3), "std": round(std, 3),
            "issues": issues, "note": "图像质量或作物不符" if issues else ""}


def _judge(pred: dict, quality: dict) -> tuple[str, str, list[str]]:
    """返回 (trust_status, decision_reason, reasons)。"""
    triage = (pred or {}).get("triage") or "reject"
    ood = pred.get("ood_dist") if pred else None
    ood_th = pred.get("ood_threshold") if pred else None
    ood_high = ood is not None and ood_th is not None and float(ood) > float(ood_th)
    reasons = []
    if ood_high:
        reasons.append("ood_high")
    if triage == "reject":
        reasons.append("triage_reject")
    elif triage == "review":
        reasons.append("triage_review")
    if triage == "auto" and not ood_high:
        return "reliable", "qualified", reasons or ["auto"]
    if quality.get("severe"):
        return "unable", "image_quality", reasons + ["image_quality"]
    if triage == "review":
        return "review", "insufficient_evidence", reasons
    # reject 且图像质量可读：模型适用域与声明作物冲突（不是“识别出作物”）
    return "mismatch", "crop_mismatch", reasons


def route(img: Image.Image, declared: str | None, predictor) -> dict:
    """保守门控；predictor 需实现 predict(crop, img)。"""
    declared = normalize_crop(declared)
    quality = image_quality(img)
    out = {"crop_declared": declared, "crop_pred": None, "route": None,
           "trust_status": "review", "decision_reason": "insufficient_evidence",
           "pred": None, "results": [], "image_quality": quality, "reasons": [],
           "needs_crop_confirm": False}
    if declared and declared not in SUPPORTED_CROPS:
        out.update(trust_status="unsupported", decision_reason="unsupported_crop",
                   route="unsupported", reasons=["unsupported_crop"])
        return out
    if declared:
        try:
            pred = predictor.predict(declared, img)
        except Exception as e:  # noqa: BLE001 - 模型缺失/加载失败要显式降级
            out.update(trust_status="unable", decision_reason="model_unavailable",
                       route="unavailable", reasons=["model_unavailable"],
                       error=type(e).__name__)
            return out
        out.update(pred=pred, results=[pred], route="declared")
        trust, reason, reasons = _judge(pred, quality)
        out.update(trust_status=trust, decision_reason=reason, reasons=reasons)
        return out

    results = []
    for crop in SUPPORTED_CROPS:
        try:
            results.append(predictor.predict(crop, img))
        except Exception:
            continue
    out["results"] = results
    if not results:
        out.update(trust_status="unable", decision_reason="model_unavailable",
                   route="unavailable", reasons=["model_unavailable"])
        return out
    autos = [r for r in results if (r.get("triage") == "auto"
                                     and not (r.get("ood_dist") is not None
                                              and r.get("ood_threshold") is not None
                                              and float(r["ood_dist"]) > float(r["ood_threshold"])))]
    if len(autos) == 1:
        pred = autos[0]
        # 不宣布作物：只把该模型输出作为候选，要求用户确认作物后重跑。
        # （跨作物实测：rice→durian 有 8.9% 落到 auto，平均置信度 0.89；据此宣布结论即事故。）
        out.update(pred=pred, crop_pred=pred.get("crop"), route="auto_single",
                   trust_status="review", decision_reason="crop_not_declared",
                   reasons=["single_auto_model", "crop_not_declared"],
                   needs_crop_confirm=True)
        return out
    if len(autos) > 1:
        out.update(route="ambiguous", trust_status="review",
                   decision_reason="insufficient_evidence",
                   reasons=["multiple_auto_models"])
        return out
    if quality.get("severe"):
        out.update(route="unable", trust_status="unable",
                   decision_reason="image_quality", reasons=["image_quality"])
        return out
    if all(r.get("triage") == "reject" for r in results):
        out.update(route="unable", trust_status="unable",
                   decision_reason="model_unavailable", reasons=["no_auto_model"])
        return out
    out.update(route="ambiguous_review", trust_status="review",
               decision_reason="insufficient_evidence", reasons=["no_auto_model"])
    return out
