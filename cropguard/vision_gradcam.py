# -*- coding: utf-8 -*-
"""Grad-CAM：显示“模型关注区域”，不是病原定位。"""
from __future__ import annotations

import base64
import io

import numpy as np
import torch
from PIL import Image

from . import config


def _find_layer(net):
    # FeatNet.body = conv1...layer4, avgpool；layer4 是最后一个卷积阶段
    return net.body[-2]


def render(net, tf, img: Image.Image, class_idx: int) -> str:
    """返回叠加热区的 PNG data URL。"""
    layer = _find_layer(net)
    feats = {}
    grads = {}

    def fwd_hook(_m, _i, out):
        feats["a"] = out

    def bwd_hook(_m, _gi, go):
        grads["g"] = go[0]

    h1 = layer.register_forward_hook(fwd_hook)
    h2 = layer.register_full_backward_hook(bwd_hook)
    try:
        x = tf(img.convert("RGB")).unsqueeze(0)
        for p in net.parameters():
            p.requires_grad_(True)
        net.zero_grad()
        logits, _ = net(x)
        score = logits[0, class_idx]
        score.backward()
        act = feats["a"][0].detach()
        grad = grads["g"][0].detach()
        w = grad.mean(dim=(1, 2), keepdim=True)
        cam = torch.relu((w * act).sum(dim=0))
        cam = cam - cam.min()
        if float(cam.max()) > 0:
            cam = cam / cam.max()
        cam = cam.cpu().numpy()
    finally:
        h1.remove(); h2.remove()
    # 归一化到 224 并叠加
    base = img.convert("RGB").resize((224, 224))
    cam_img = Image.fromarray((cam * 255).astype(np.uint8)).resize((224, 224))
    heat = np.asarray(cam_img, dtype=np.float32) / 255.0
    arr = np.asarray(base, dtype=np.float32).copy()
    # 红-黄热区，透明度随关注度
    arr[..., 0] = np.clip(arr[..., 0] * (1 - 0.55 * heat) + 255 * 0.65 * heat, 0, 255)
    arr[..., 1] = np.clip(arr[..., 1] * (1 - 0.55 * heat) + 140 * 0.45 * heat, 0, 255)
    arr[..., 2] = np.clip(arr[..., 2] * (1 - 0.55 * heat), 0, 255)
    out = Image.fromarray(arr.astype(np.uint8))
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


@torch.enable_grad()
def for_vision(vision, crop: str, img: Image.Image, label: str) -> str | None:
    try:
        meta = vision._load(crop)
        classes = meta["classes"]
        if label not in classes:
            return None
        idx = classes.index(label)
        return render(meta["net"], vision.tf, img, idx)
    except Exception:
        return None
