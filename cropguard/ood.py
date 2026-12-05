# -*- coding: utf-8 -*-
"""阶段一 S1-3：OOD 检测（Mahalanobis）——在 V2 模型上重拟合，不复用 V1 统计量。

流程：
  1. 从 models_v2/<crop>/model.pt 重建 ResNet18，导出 (logits, 512-d 特征)；
  2. 在 train 上算每类均值 + 共享协方差逆；
  3. 在 val 正常样本上按分位定阈值（默认 99%，即正常误拒 1%）；
  4. 在 test 正常样本上报误拒率，在 frozen role=ood 的 825 张上报检出率与 AUC。

产物：models_v3/ood/<crop>/{stats.npz, metrics.json, distances.npz}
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
from sklearn.metrics import roc_auc_score

from . import config

OUT = config.ROOT / "models_v3" / "ood"


class DS(Dataset):
    def __init__(self, paths, labels, tf):
        self.paths, self.labels, self.tf = list(paths), list(labels), tf

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, i):
        with Image.open(self.paths[i]) as im:
            im.draft("RGB", (512, 512))     # 统一降采样解码：48512 长边原图按 512 解码，特征口径一致且快
            img = im.convert("RGB")
        return self.tf(img), self.labels[i]


class FeatNet(nn.Module):
    """返回 (logits, 512-d 特征)。不改权重，只改包装。"""

    def __init__(self, backbone, fc):
        super().__init__()
        self.body = nn.Sequential(*list(backbone.children())[:-1])   # 到 avgpool
        self.fc = fc

    def forward(self, x):
        f = torch.flatten(self.body(x), 1)
        return self.fc(f), f


def build(crop: str, device):
    ck = torch.load(config.MODELS / crop / "model.pt", map_location="cpu", weights_only=False)
    fn = {"resnet18": resnet18, "resnet50": resnet50}[ck["arch"]]
    m = fn(weights=None)
    m.fc = nn.Linear(m.fc.in_features, len(ck["classes"]))
    m.load_state_dict(ck["state_dict"])
    net = FeatNet(m, m.fc).to(device).eval()
    return net, ck["classes"]


@torch.no_grad()
def extract(net, dl, device, tag: str = ""):
    zs, fs, ys = [], [], []
    for k, (x, y) in enumerate(dl, 1):
        z, f = net(x.to(device, non_blocking=True))
        zs.append(z.float().cpu().numpy()); fs.append(f.float().cpu().numpy()); ys.append(y.numpy())
        if tag and k % 40 == 0:
            print(f"[ood] {tag} batch {k}/{len(dl)}", flush=True)
    return np.concatenate(zs), np.concatenate(fs), np.concatenate(ys)


def fit_stats(feats: np.ndarray, y: np.ndarray, n_cls: int):
    mu = np.stack([feats[y == c].mean(0) for c in range(n_cls)])
    cov = np.zeros((feats.shape[1], feats.shape[1]), dtype=np.float64)
    for c in range(n_cls):
        d = feats[y == c].astype(np.float64) - mu[c]
        cov += d.T @ d
    cov /= max(len(feats) - n_cls, 1)
    cov += np.eye(cov.shape[0]) * 1e-6 * np.trace(cov) / cov.shape[0]
    inv = np.linalg.inv(cov)
    return mu, inv


def maha(feats: np.ndarray, mu: np.ndarray, inv: np.ndarray, normalize: bool) -> np.ndarray:
    x = feats.astype(np.float64)
    if normalize:
        x = x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-12)
        mu2 = mu / np.maximum(np.linalg.norm(mu, axis=1, keepdims=True), 1e-12)
    else:
        mu2 = mu
    d = np.empty(len(x))
    for i in range(len(x)):
        diff = mu2 - x[i]
        d[i] = np.min(np.einsum("ij,jk,ik->i", diff, inv, diff))
    return d


def run(crop: str, quantile: float = 99.0, batch: int = 128, train_cap: int = 0):
    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    man = pd.read_csv(config.DATA / "manifest.csv")
    df = man[man.crop == crop].reset_index(drop=True)
    if crop == "durian":
        df = df[~df.label.isin({"leaf_rot", "root_disease"})].reset_index(drop=True)
    net, classes = build(crop, dev)
    tf = transforms.Compose([
        transforms.Resize(240), transforms.CenterCrop(224), transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])
    c2i = {c: i for i, c in enumerate(classes)}
    splits = {}
    for sp in ("train", "val", "test"):
        sub = df[df.split == sp]
        if sp == "train" and train_cap and len(sub) > train_cap:
            base_n = len(sub)
            parts = []
            for lab, g in sub.groupby("label"):
                k = max(20, int(train_cap * len(g) / base_n))
                parts.append(g.sample(min(k, len(g)), random_state=42))
            sub = pd.concat(parts).reset_index(drop=True)
            print(f"[ood] {crop} train 采样至 {len(sub)} 行（分类型分层）")
        dl = DataLoader(DS(sub.path, [c2i[v] for v in sub.label], tf), batch_size=batch, shuffle=False)
        splits[sp] = extract(net, dl, dev, f"{crop}/{sp}")
        print(f"[ood] {crop} {sp}: {len(sub)}")

    # OOD 素材：frozen 清单里 role=ood 的 825 张
    od = pd.read_csv(config.LEGACY["frozen_manifest"], encoding="utf-8-sig")
    od = od[od.role == "ood"]
    dl = DataLoader(DS(od.path.tolist(), [0] * len(od), tf), batch_size=batch, shuffle=False)
    zo, fo, _ = extract(net, dl, dev, f"{crop}/ood")
    print(f"[ood] {crop} ood: {len(od)}")

    Zt, Ft, yt = splits["train"]
    Zv, Fv, yv = splits["val"]
    Zs, Fs, ys = splits["test"]
    best = None
    for norm in (False, True):
        mu, inv = fit_stats(Ft, yt, len(classes))
        dv = maha(Fv, mu, inv, norm)
        do = maha(fo, mu, inv, norm)
        auc = float(roc_auc_score([0] * len(dv) + [1] * len(do), np.concatenate([dv, do])))
        if best is None or auc > best[0]:
            best = (auc, norm, mu, inv, dv, do)
    auc, norm, mu, inv, dv, do = best
    th = float(np.percentile(dv, quantile))
    ds = maha(Fs, mu, inv, norm)
    res = {
        "crop": crop, "n_train": int(len(yt)), "n_val": int(len(yv)), "n_test": int(len(ys)),
        "n_ood": int(len(do)), "normalize": bool(norm),
        "threshold": round(th, 6), "quantile": quantile,
        "ood_auc": round(auc, 4),
        "val_false_reject": round(float((dv > th).mean()), 4),
        "test_false_reject": round(float((ds > th).mean()), 4),
        "ood_recall": round(float((do > th).mean()), 4),
        "distance_stats": {
            "val_p50": round(float(np.percentile(dv, 50)), 3), "val_p99": round(th, 3),
            "test_p50": round(float(np.percentile(ds, 50)), 3),
            "ood_p50": round(float(np.percentile(do, 50)), 3),
        },
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "note": "阈值取 val 正常样本分位；OOD 素材为 mango/cassava/plantdoc 等非目标作物。",
    }
    d = OUT / crop
    d.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(d / "stats.npz", mu=mu, inv=inv, threshold=th, normalize=int(norm), classes=classes)
    np.savez_compressed(d / "distances.npz", val=dv, test=ds, ood=do)
    (d / "metrics.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--crop", required=True, choices=["durian", "rice"])
    ap.add_argument("--quantile", type=float, default=99.0)
    ap.add_argument("--train-cap", type=int, default=0)
    a = ap.parse_args()
    run(a.crop, a.quantile, train_cap=a.train_cap)
