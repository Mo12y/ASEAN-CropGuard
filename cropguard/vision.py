# -*- coding: utf-8 -*-
"""识别服务：ResNet18 + 温度校准 + Mahalanobis OOD + 三档分诊 + 自动作物路由。

本模块只负责“图片 → 作物/病害/置信度/分诊”，不做预警判断（预警在 warnings.py）。
模型权重与校准参数保持原样，不重训、不改写；自动作物只决定用哪个作物的模型。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from PIL import Image
from torchvision import transforms
from torchvision.models import resnet18, resnet50

from . import config, registry
from .ood import FeatNet
from .taxonomy import label_zh

CROPS = ("rice", "durian")


def _clamp(v: float) -> float:
    return float(max(0.0, min(1.0, v)))


class Vision:
    def __init__(self, crops: tuple[str, ...] = CROPS):
        self.crops = crops
        self.dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.tf = transforms.Compose([
            transforms.Resize(240), transforms.CenterCrop(224), transforms.ToTensor(),
            transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
        ])
        self.cache: dict = {}

    # ---------------------------------------------------------------- 加载
    def available(self) -> bool:
        return all((config.MODELS / c / "model.pt").exists() for c in self.crops)

    def _load(self, crop: str) -> dict:
        if crop not in self.crops:
            raise KeyError(crop)
        if crop in self.cache:
            return self.cache[crop]
        path = config.MODELS / crop / "model.pt"
        if not path.exists():
            raise FileNotFoundError(f"缺少 {crop} 模型")
        ck = torch.load(path, map_location="cpu", weights_only=False)
        fn = {"resnet18": resnet18, "resnet50": resnet50}[ck["arch"]]
        m = fn(weights=None)
        m.fc = nn.Linear(m.fc.in_features, len(ck["classes"]))
        m.load_state_dict(ck["state_dict"])
        net = FeatNet(m, m.fc).to(self.dev).eval()
        meta = {"classes": ck["classes"], "net": net, "arch": ck["arch"]}
        cal = config.ROOT / "models_v3" / "calib" / crop / "temperature.json"
        ood = config.ROOT / "models_v3" / "ood" / crop / "stats.npz"
        tri = config.ROOT / "models_v3" / "triage" / crop / "thresholds.json"
        meta["T"] = (json.loads(cal.read_text(encoding="utf-8"))["temperature"]
                     if cal.exists() else 1.0)
        if ood.exists():
            z = np.load(ood)
            meta.update(mu=z["mu"], inv=z["inv"], normalize=bool(int(z["normalize"])),
                        ood_th_npz=float(z["threshold"]))
        meta["triage"] = json.loads(tri.read_text(encoding="utf-8")) if tri.exists() else None
        # OOD 阈值单一口径：分诊产物（S1-4 选定）优先；npz 里的 99% 分位仅作审计对照。
        # 事故前两者不一致（rice 1.3826 vs 1.4677），导致“判定用的阈值”与“上报/门控用的阈值”不同源。
        if meta["triage"] and meta["triage"].get("ood_threshold") is not None:
            meta["ood_th"] = float(meta["triage"]["ood_threshold"])
            meta["ood_th_source"] = "models_v3/triage"
        else:
            meta["ood_th"] = meta.get("ood_th_npz")
            meta["ood_th_source"] = "models_v3/ood/stats.npz" if ood.exists() else None
        meta["model_version"] = registry.VISION_VERSION.get(crop, f"T1_{crop}")
        self.cache[crop] = meta
        return meta

    def _maha(self, f: np.ndarray, meta: dict) -> float:
        x = f.astype(np.float64)
        mu = meta["mu"]
        if meta["normalize"]:
            x = x / max(np.linalg.norm(x), 1e-12)
            mu = mu / np.maximum(np.linalg.norm(mu, axis=1, keepdims=True), 1e-12)
        diff = mu - x
        return float(np.min(np.einsum("ij,jk,ik->i", diff, meta["inv"], diff)))

    @torch.no_grad()
    def predict(self, crop: str, img: Image.Image) -> dict:
        meta = self._load(crop)
        x = self.tf(img.convert("RGB")).unsqueeze(0).to(self.dev)
        logits, feat = meta["net"](x)
        logits = logits[0].float().cpu().numpy()
        T = float(meta["T"])
        raw = np.exp(logits - logits.max()); raw = raw / raw.sum()
        prob = torch.softmax(torch.tensor(logits / T), 0).numpy()
        k = int(prob.argmax())
        classes = meta["classes"]
        dist = self._maha(feat[0].float().cpu().numpy(), meta) if "mu" in meta else None
        tri = "auto"
        if meta["triage"]:
            th = meta["triage"]
            if (dist is not None and dist > th["ood_threshold"]) or prob[k] < th["reject_conf"]:
                tri = "reject"
            elif prob[k] < th["auto_conf"]:
                tri = "review"
        elif prob[k] < 0.5:
            tri = "review"
        top = np.argsort(-prob)[:3]
        return {
            "crop": crop, "label": classes[k], "label_zh": label_zh(crop, classes[k]),
            "conf": round(_clamp(float(prob[k])), 4),
            "raw_conf": round(_clamp(float(raw[k])), 4),
            "temperature": round(T, 6),
            "ood_dist": None if dist is None else round(float(dist), 4),
            "ood_threshold": meta.get("ood_th"),
            "ood_threshold_source": meta.get("ood_th_source"),
            "ood_threshold_npz": meta.get("ood_th_npz"),
            "triage": tri,
            # conf 是“同分布留出集上拟合的温度校准概率”，只在该作物适用域内可解释；
            # 跨作物/新来源输入时它是无效数字（实测榴莲模型对水稻图给 0.94）。
            "conf_scope": "in_domain_calibrated",
            "conf_note": "校准概率，仅在声明作物与该作物分布一致时可解释；不用于跨作物比较",
            "top3": [{"label": classes[i], "zh": label_zh(crop, classes[i]),
                      "p": round(float(prob[i]), 4)} for i in top],
            "model_version": meta["model_version"],
            "data_version": registry.DATA_VERSION,
            "auto_crop": False,
        }

    def predict_auto(self, img: Image.Image, hint_crop: str | None = None) -> dict:
        """作物路由：指定作物直接跑；未指定时跑两个作物模型，取校准置信度高者。

        .. deprecated:: 2026-11-19
           仅保留给 v4 历史调用；v5 在线/批量统一走 `chain.inference.route`。
           “取置信度高者”= 跨作物比较校准概率，已被本文档与 V5 能力声明禁止，
           任何新代码不得再调用本方法。
        """
        if hint_crop in self.crops:
            return self.predict(hint_crop, img)
        best = None
        for crop in self.crops:
            try:
                r = self.predict(crop, img)
            except FileNotFoundError:
                continue
            # 同分时按“自动分诊优先、再按置信度”选择
            key = (r["triage"] == "auto", r["conf"])
            if best is None or key > (best["triage"] == "auto", best["conf"]):
                best = r
        if best is None:
            raise RuntimeError("识别模型不可用")
        best["auto_crop"] = True
        return best


VISION = Vision()


def read_image(path_or_bytes) -> Image.Image:
    if isinstance(path_or_bytes, (bytes, bytearray)):
        import io
        return Image.open(io.BytesIO(path_or_bytes))
    return Image.open(path_or_bytes)


def sha256_bytes(raw: bytes) -> str:
    import hashlib
    return hashlib.sha256(raw).hexdigest()
