# -*- coding: utf-8 -*-
"""严重度评价：单张图像的病害表现等级（healthy / mild / severe）。

现状
----
仓库里已有一个**训练完成但从未接入系统**的水稻严重度模型
（`models_v3/severity/rice/`，3 类，去重组隔离留出集 n=180，
macro-F1 0.9833 / acc 0.9778 / ECE 0.1005）。本模块只负责把它接进
识别→评估链路，不改模型、不重训。

边界（必须随结果一起返回）
--------------------------
1. 严重度是**单张图片的视觉表现等级**，不是地块病情指数，也不是产量损失；
2. 训练数据来自 Kaggle 严重度数据集（去重组留出），不代表任意新果园/新设备；
3. 没有对应作物模型时返回 `not_assessable`，绝不猜；
4. 模型置信度 ≠ 严重度数值，不输出连续"发病率"。

当前只有 rice 有产物；durian/dragonfruit 返回 not_assessable 并说明原因。
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from PIL import Image, ImageOps

from . import config

ART = Path(config.ROOT) / "models_v3" / "severity"
VERSION_PREFIX = "sev-v1"
CAVEAT = ("单张图片的视觉严重度等级，不是地块病情指数；"
          "训练数据为去重组留出，不代表任意新果园或新设备")
LABELS = {"healthy": "健康", "mild": "轻度", "severe": "重度"}
_LOCK = threading.Lock()
_CACHE: dict[str, dict] = {}


def available(crop: str | None) -> bool:
    return bool(crop) and (ART / crop / "model_ts.pt").exists()


def metrics(crop: str | None) -> dict:
    if not crop:
        return {}
    p = ART / crop / "metrics.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _load(crop: str) -> dict:
    with _LOCK:
        if crop in _CACHE:
            return _CACHE[crop]
        import torch
        from torchvision import transforms

        d = ART / crop
        meta = json.loads((d / "classes.json").read_text(encoding="utf-8"))
        classes = list(meta["class_order"])
        model = torch.jit.load(str(d / "model_ts.pt"), map_location="cpu").eval()
        torch.set_num_threads(2)
        # 与训练一致的预处理：Resize 256 → CenterCrop 224 → ImageNet 归一化
        tf = transforms.Compose([
            transforms.Resize(256), transforms.CenterCrop(224),
            transforms.ToTensor(),
            transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225])])
        out = {"model": model, "tf": tf, "classes": classes,
               "version": f"{VERSION_PREFIX}-{crop}", "metrics": metrics(crop)}
        _CACHE[crop] = out
        return out


def _to_probs(v):
    """把模型输出统一成概率。

    训练脚本导出的 TorchScript 有两种头：一种直接 softmax，一种输出 logits。
    这里不赌是哪一种：先看是否符合"非负且和为 1"，否则做 softmax。
    """
    import numpy as np
    x = np.asarray(v, dtype="float64").reshape(-1)
    if np.all(x >= 0) and abs(float(x.sum()) - 1.0) < 1e-3:
        return x
    z = x - x.max()
    e = np.exp(z)
    return e / e.sum()


def assess(img: Image.Image, crop: str | None, label: str | None = None) -> dict:
    """返回严重度结论；无法评估时 available=False 且给出原因。

    label 是识别类别：健康叶不做严重度评价（严重度只对病叶有意义）。
    """
    if not crop or crop == "unknown":
        return {"available": False, "status": "not_assessable",
                "reason": "作物未确定，无法选择严重度模型",
                "caveat": CAVEAT}
    if label == "healthy":
        return {"available": False, "status": "not_applicable",
                "reason": "识别为健康，不做严重度评价",
                "caveat": CAVEAT}
    if not available(crop):
        return {"available": False, "status": "not_assessable",
                "reason": f"没有 {crop} 的严重度模型产物",
                "caveat": CAVEAT}
    import torch
    try:
        m = _load(crop)
        x = m["tf"](ImageOps.exif_transpose(img).convert("RGB")).unsqueeze(0)
        with torch.no_grad():
            out = m["model"](x)
        raw = out[0] if isinstance(out, (tuple, list)) else out
        p = _to_probs(raw[0].float().cpu().numpy())
        idx = int(p.argmax())
        classes = m["classes"]
        level = classes[idx]
        mt = m["metrics"].get("test") or {}
        return {
            "available": True, "status": "assessed",
            "level": level, "label": LABELS.get(level, level),
            "probability": round(float(p[idx]), 4),
            "probs": {classes[i]: round(float(p[i]), 4) for i in range(len(classes))},
            "model_version": m["version"],
            "trained_on": "kaggle_severity",
            "test_metrics": {"n": mt.get("n"), "acc": mt.get("acc"),
                             "macro_f1": mt.get("macro_f1"), "ece": mt.get("ece")},
            "basis": "单图严重度模型（resnet18，3 级）",
            "caveat": CAVEAT,
            "levels": [{"key": k, "label": LABELS.get(k, k)} for k in classes],
        }
    except Exception as exc:  # 产物损坏/依赖缺失：如实报不可评估
        return {"available": False, "status": "not_assessable",
                "reason": f"严重度推理失败：{type(exc).__name__}",
                "caveat": CAVEAT}


def summary_for_api(crop: str | None) -> dict:
    """模型页展示：有哪些作物的严重度模型、指标与边界。"""
    out = []
    for crop_dir in sorted(ART.glob("*")) if ART.exists() else []:
        if not (crop_dir / "model_ts.pt").exists():
            continue
        mt = metrics(crop_dir.name).get("test") or {}
        out.append({"crop": crop_dir.name, "available": True,
                    "version": f"{VERSION_PREFIX}-{crop_dir.name}",
                    "test": {"n": mt.get("n"), "acc": mt.get("acc"),
                             "macro_f1": mt.get("macro_f1"), "ece": mt.get("ece")},
                    "caveat": CAVEAT})
    return {"models": out,
            "missing": [c for c in ("rice", "durian", "dragonfruit")
                        if not available(c)],
            "caveat": CAVEAT}
