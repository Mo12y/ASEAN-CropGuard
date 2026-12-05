# -*- coding: utf-8 -*-
"""阶段一 S1-1：口径对齐——同一权重、两条输入管线的对照评测。

口径决定（2026-11-14）：**以服务端原图管线为准**（Resize240 → CenterCrop224，读原图）。
训练期缓存（cache320，ImageOps.fit 方图）只作训练加速，不再作为对外指标口径。

产物：models_v3/eval_service/<crop>/metrics.json（不改 models_v2/）

用法：python -m cropguard.eval_service --crop durian
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from torchvision import transforms
from torchvision.models import resnet18, resnet50

from . import config

OUT_ROOT = config.ROOT / "models_v3" / "eval_service"


class DS(Dataset):
    def __init__(self, df: pd.DataFrame, c2i: dict, tf, cache_dir: Path | None):
        self.paths = df["path"].tolist()
        self.y = [c2i[v] for v in df["label"]]
        self.tf = tf
        self.cache = ([cache_dir / s[:2] / f"{s}.jpg" for s in df["sha256"]]
                      if cache_dir is not None else [None] * len(self.paths))
        self.draft = cache_dir is not None      # 原图管线不降采样解码，与服务端一致

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, i):
        p = self.cache[i] if self.cache[i] is not None and self.cache[i].exists() else self.paths[i]
        with Image.open(p) as im:
            if self.draft:
                im.draft("RGB", (320, 320))
            img = im.convert("RGB")
        return self.tf(img), self.y[i]


def softmax(z):
    z = z - z.max(1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(1, keepdims=True)


def ece(probs, y, bins):
    conf, pred = probs.max(1), probs.argmax(1)
    edges = np.linspace(0, 1, bins + 1)
    e = 0.0
    for i in range(bins):
        m = ((conf > edges[i]) & (conf <= edges[i + 1])) if i else ((conf >= 0) & (conf <= edges[1]))
        if m.sum():
            e += m.mean() * abs(float((pred[m] == y[m]).mean()) - float(conf[m].mean()))
    return float(e)


def macro_f1(y, p, n):
    f1s = []
    for c in range(n):
        tp = int(((p == c) & (y == c)).sum()); fp = int(((p == c) & (y != c)).sum()); fn = int(((p != c) & (y == c)).sum())
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * prec * rec / (prec + rec) if prec + rec else 0.0)
    return float(np.mean(f1s))


@torch.no_grad()
def infer(model, dl, device):
    zs, ys = [], []
    for x, y in dl:
        zs.append(model(x.to(device, non_blocking=True)).float().cpu().numpy())
        ys.append(y.numpy())
    return np.concatenate(zs), np.concatenate(ys)


def summarize(z, y, n_cls):
    p = softmax(z)
    pred = p.argmax(1)
    onehot = np.zeros_like(p); onehot[np.arange(len(y)), y] = 1.0
    return {
        "n": int(len(y)),
        "acc": round(float((pred == y).mean()), 4),
        "macro_f1": round(macro_f1(y, pred, n_cls), 4),
        "ece15": round(ece(p, y, 15), 4),
        "ece10": round(ece(p, y, 10), 4),
        "nll": round(float(-np.mean(np.log(np.clip(p[np.arange(len(y)), y], 1e-12, 1)))), 4),
        "brier": round(float(np.mean(np.sum((p - onehot) ** 2, 1))), 4),
    }


def run(crop: str, batch: int = 128, model_dir: str | None = None, out_dir: str | None = None):
    man = pd.read_csv(config.DATA / "manifest.csv")
    df = man[man.crop == crop].reset_index(drop=True)
    if crop == "durian":
        df = df[~df.label.isin({"leaf_rot", "root_disease"})].reset_index(drop=True)
    mdir = Path(model_dir) if model_dir else (config.MODELS / crop)
    ck = torch.load(mdir / "model.pt", map_location="cpu", weights_only=False)
    classes, c2i = ck["classes"], {c: i for i, c in enumerate(ck["classes"])}
    m = {"resnet18": resnet18, "resnet50": resnet50}[ck["arch"]](weights=None)
    m.fc = nn.Linear(m.fc.in_features, len(classes))
    m.load_state_dict(ck["state_dict"])
    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    m.to(dev).eval()

    tf_orig = transforms.Compose([
        transforms.Resize(240), transforms.CenterCrop(224), transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])
    tf_cache = transforms.Compose([
        transforms.Resize(240), transforms.CenterCrop(224), transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])
    cache_dir = config.DATA / "cache320"
    out = {"crop": crop, "model": str(mdir / "model.pt"),
           "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "note": "原图管线 = 服务口径；cache320 管线 = 训练期口径。两者同一权重、同一批样本。"}
    for split in ("val", "test"):
        sub = df[df.split == split].reset_index(drop=True)
        res = {}
        for name, cd, tf in (("origin", None, tf_orig), ("cache320", cache_dir, tf_cache)):
            dl = DataLoader(DS(sub, c2i, tf, cd), batch_size=batch, shuffle=False)
            z, y = infer(m, dl, dev)
            res[name] = summarize(z, y, len(classes))
            if name == "origin" and split == "test":
                pred = softmax(z).argmax(1)
                sub2 = sub.copy(); sub2["pred"] = [classes[i] for i in pred]
                res["by_source"] = {
                    s: {"n": int(len(g)), "acc": round(float((g.label == g.pred).mean()), 4)}
                    for s, g in sub2.groupby("source") if len(g) >= 10
                }
        out[split] = res
    d = Path(out_dir) if out_dir else (OUT_ROOT / crop)
    d.mkdir(parents=True, exist_ok=True)
    (d / "metrics.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--crop", required=True, choices=["durian", "rice"])
    ap.add_argument("--batch", type=int, default=128)
    ap.add_argument("--model-dir", default=None)
    ap.add_argument("--out-dir", default=None)
    a = ap.parse_args()
    run(a.crop, a.batch, a.model_dir, a.out_dir)
