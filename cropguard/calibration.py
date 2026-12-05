# -*- coding: utf-8 -*-
"""阶段一 S1-2：温度校准（独立实验，不改 V2 默认产物）。

对 V2 已训练的 ResNet18（models_v2/<crop>/model.pt）：
  1) 在 val/test 上落 logits；
  2) 在 val 上拟合单温度 T（LBFGS 最小化 NLL）；
  3) 报告校准前后 Accuracy / ECE(15 bin，与 V1 对齐) / ECE(10 bin，与 V2 基线对齐) / NLL / Brier。

产物写 models_v3/calib/<crop>/，不覆盖 models_v2/；未通过验收前不接入服务。

用法：
  python -m cropguard.calibration --crop durian
"""
from __future__ import annotations

import argparse
import json
import time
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

OUT_ROOT = config.ROOT / "models_v3" / "calib"


class ListDS(Dataset):
    def __init__(self, df: pd.DataFrame, c2i: dict, tf):
        self.paths = df["path"].tolist()
        self.y = [c2i[v] for v in df["label"]]
        self.tf = tf

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, i):
        with Image.open(self.paths[i]) as im:
            img = im.convert("RGB")      # 与服务端一致：原图解码
        return self.tf(img), self.y[i]


@torch.no_grad()
def dump_logits(model, dl, device):
    zs, ys = [], []
    for x, y in dl:
        z = model(x.to(device, non_blocking=True))
        zs.append(z.float().cpu().numpy())
        ys.append(y.numpy())
    return np.concatenate(zs), np.concatenate(ys)


def softmax(z: np.ndarray) -> np.ndarray:
    z = z - z.max(1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(1, keepdims=True)


def fit_temperature(logits: np.ndarray, y: np.ndarray, max_iter: int = 100) -> float:
    z = torch.tensor(logits, dtype=torch.float64)
    yy = torch.tensor(y, dtype=torch.long)
    lossf = nn.CrossEntropyLoss()
    logt = torch.zeros(1, dtype=torch.float64, requires_grad=True)
    opt = torch.optim.LBFGS([logt], lr=0.1, max_iter=max_iter, line_search_fn="strong_wolfe")

    def closure():
        opt.zero_grad()
        loss = lossf(z / torch.exp(logt), yy)
        loss.backward()
        return loss

    opt.step(closure)
    return float(min(max(float(torch.exp(logt.detach())), 0.05), 50.0))


def ece(probs: np.ndarray, y: np.ndarray, bins: int) -> float:
    conf, pred = probs.max(1), probs.argmax(1)
    edges = np.linspace(0, 1, bins + 1)
    e = 0.0
    for i in range(bins):
        m = (conf > edges[i]) & (conf <= edges[i + 1]) if i else (conf >= edges[i]) & (conf <= edges[i + 1])
        if m.sum():
            e += m.mean() * abs(float((pred[m] == y[m]).mean()) - float(conf[m].mean()))
    return float(e)


def nll(probs: np.ndarray, y: np.ndarray) -> float:
    return float(-np.mean(np.log(np.clip(probs[np.arange(len(y)), y], 1e-12, 1.0))))


def brier(probs: np.ndarray, y: np.ndarray) -> float:
    onehot = np.zeros_like(probs)
    onehot[np.arange(len(y)), y] = 1.0
    return float(np.mean(np.sum((probs - onehot) ** 2, axis=1)))


def evaluate(probs, y):
    pred = probs.argmax(1)
    return {
        "n": int(len(y)),
        "acc": round(float((pred == y).mean()), 4),
        "ece15": round(ece(probs, y, 15), 4),
        "ece10": round(ece(probs, y, 10), 4),
        "nll": round(nll(probs, y), 4),
        "brier": round(brier(probs, y), 4),
    }


def run(crop: str, batch: int = 128, model_dir: str | None = None, out_dir: str | None = None):
    man = pd.read_csv(config.DATA / "manifest.csv")
    df = man[man.crop == crop].reset_index(drop=True)
    va = df[df.split == "val"].reset_index(drop=True)
    te = df[df.split == "test"].reset_index(drop=True)

    mdir = Path(model_dir) if model_dir else (config.MODELS / crop)
    ck = torch.load(mdir / "model.pt", map_location="cpu", weights_only=False)
    classes = ck["classes"]
    c2i = {c: i for i, c in enumerate(classes)}
    if crop == "durian":                       # 与训练一致：排除少样本类
        rare = {"leaf_rot", "root_disease"}
        va = va[~va.label.isin(rare)].reset_index(drop=True)
        te = te[~te.label.isin(rare)].reset_index(drop=True)
    fn = {"resnet18": resnet18, "resnet50": resnet50}[ck["arch"]]
    model = fn(weights=None)
    model.fc = nn.Linear(model.fc.in_features, len(classes))
    model.load_state_dict(ck["state_dict"])
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model.to(device).eval()

    tf = transforms.Compose([
        transforms.Resize(240), transforms.CenterCrop(224), transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])
    dl_va = DataLoader(ListDS(va, c2i, tf), batch_size=batch, shuffle=False)
    dl_te = DataLoader(ListDS(te, c2i, tf), batch_size=batch, shuffle=False)
    zv, yv = dump_logits(model, dl_va, device)
    zt, yt = dump_logits(model, dl_te, device)

    T = fit_temperature(zv, yv)
    res = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "crop": crop,
        "model": str(config.MODELS / crop / "model.pt"),
        "n_val": int(len(yv)), "n_test": int(len(yt)),
        "temperature": round(T, 6),
        "val_before": evaluate(softmax(zv), yv),
        "val_after": evaluate(softmax(zv / T), yv),
        "test_before": evaluate(softmax(zt), yt),
        "test_after": evaluate(softmax(zt / T), yt),
        "note": "T 在 val 上拟合；val 亦用于训练早期选型，存在轻微乐观偏差，已在报告中注明。",
    }
    out = Path(out_dir) if out_dir else (OUT_ROOT / crop)
    out.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out / "logits_val.npz", logits=zv, y=yv)
    np.savez_compressed(out / "logits_test.npz", logits=zt, y=yt)
    (out / "temperature.json").write_text(json.dumps(
        {"crop": crop, "temperature": T, "classes": classes}, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "metrics.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--crop", required=True, choices=["durian", "rice"])
    ap.add_argument("--batch", type=int, default=128)
    ap.add_argument("--model-dir", default=None)
    ap.add_argument("--out-dir", default=None)
    a = ap.parse_args()
    run(a.crop, a.batch, a.model_dir, a.out_dir)
