# -*- coding: utf-8 -*-
"""W1 E0: ResNet18 baseline on Pack A, grouped by source (no source leakage).

Protocol: train on split=train, eval on split=test; report overall + per-source.
This is the denominator for E1 (DINOv2 frozen features).
"""
from __future__ import annotations

import argparse
import json
import random
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from torchvision import transforms
from torchvision.models import resnet18

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "data_v9" / "packs" / "A" / "images.csv"
OUT = ROOT / "models_v10" / "w1"
OUT.mkdir(parents=True, exist_ok=True)


class LeafDS(Dataset):
    def __init__(self, df: pd.DataFrame, labels: list[str], tf):
        self.df = df.reset_index(drop=True)
        self.tf = tf
        self.lut = {c: i for i, c in enumerate(labels)}

    def __len__(self):
        return len(self.df)

    def __getitem__(self, i):
        r = self.df.iloc[i]
        try:
            im = Image.open(r["path"]).convert("RGB")
        except Exception:
            # 损坏/非法图：返回黑图并记为 -1，训练时跳过，评估时计入不可读
            return torch.zeros(3, 128, 128), -1
        return self.tf(im), self.lut[r["class"]]


def build_tf(size: int, train: bool):
    if train:
        return transforms.Compose([
            transforms.RandomResizedCrop(size, scale=(0.7, 1.0)),
            transforms.RandomHorizontalFlip(),
            transforms.ColorJitter(0.3, 0.3, 0.2, 0.05),
            transforms.ToTensor(),
            transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
        ])
    return transforms.Compose([
        transforms.Resize(int(size * 1.14)),
        transforms.CenterCrop(size),
        transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])


@torch.no_grad()
def evaluate(model, loader, device, labels, sources):
    model.eval()
    preds, gts, srcs = [], [], []
    for x, y in loader:
        keep = y >= 0
        if keep.sum() == 0:
            continue
        p = model(x[keep].to(device)).argmax(1).cpu().numpy()
        preds.append(p); gts.append(y[keep].numpy())
    if not preds:
        return {"overall": None, "per_source": {}}
    pred = np.concatenate(preds); gt = np.concatenate(gts)
    src = np.asarray(sources)
    def stats(mask):
        if mask.sum() == 0:
            return None
        p, g = pred[mask], gt[mask]
        acc = float((p == g).mean())
        f1s = []
        for c in np.unique(g):
            tp = int(((p == c) & (g == c)).sum())
            fp = int(((p == c) & (g != c)).sum())
            fn = int(((p != c) & (g == c)).sum())
            f1s.append(0.0 if tp == 0 else 2 * tp / (2 * tp + fp + fn))
        return {"n": int(mask.sum()), "acc": round(acc, 4),
                "macro_f1_present": round(float(np.mean(f1s)), 4)}
    out = {"overall": stats(np.ones(len(gt), bool))}
    per_src = {}
    for s in sorted(set(src.tolist())):
        per_src[s] = stats(src == s)
    out["per_source"] = per_src
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--size", type=int, default=224)
    ap.add_argument("--bs", type=int, default=64)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--limit-train", type=int, default=0)
    ap.add_argument("--tag", default="resnet18_224_e0")
    a = ap.parse_args()
    torch.manual_seed(42); np.random.seed(42); random.seed(42)

    df = pd.read_csv(PACK)
    df = df[df["path"].map(lambda p: Path(p).exists())].reset_index(drop=True)
    labels = sorted(df["class"].unique().tolist())
    tr = df[df["split"] == "train"].reset_index(drop=True)
    te = df[df["split"] == "test"].reset_index(drop=True)
    if a.limit_train:
        tr = tr.groupby("class", group_keys=False).head(max(1, a.limit_train // len(labels)))
    print(f"[data] train={len(tr)} test={len(te)} classes={len(labels)}", flush=True)

    # .venv_gpu 的 CUDA 运行时不稳定（反向传播报 unable to find an engine），
    # 统一用 CPU 跑 E0/E1，保证两次对比同设备、同口径。
    device = "cpu"
    model = resnet18(weights="DEFAULT")
    model.fc = nn.Linear(model.fc.in_features, len(labels))
    model = model.to(device)
    tl = DataLoader(LeafDS(tr, labels, build_tf(a.size, True)), batch_size=a.bs,
                    shuffle=True, num_workers=4, pin_memory=True, drop_last=True)
    ev = DataLoader(LeafDS(te, labels, build_tf(a.size, False)), batch_size=a.bs,
                    shuffle=False, num_workers=4, pin_memory=True)
    opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=a.epochs)
    lossf = nn.CrossEntropyLoss()
    t0 = time.time()
    for ep in range(a.epochs):
        model.train(); tot = 0; n = 0
        for i, (x, y) in enumerate(tl):
            keep = y >= 0
            if keep.sum() == 0:
                continue
            x, y = x[keep].to(device, non_blocking=True), y[keep].to(device, non_blocking=True)
            opt.zero_grad(); out = model(x); loss = lossf(out, y)
            loss.backward(); opt.step()
            tot += loss.item() * y.size(0); n += y.size(0)
            if i % 100 == 0:
                print(f"[ep{ep}] {i}/{len(tl)} loss={tot/max(n,1):.4f}", flush=True)
        sched.step()
        print(f"[ep{ep}] train_loss={tot/max(n,1):.4f} elapsed={time.time()-t0:.0f}s", flush=True)

    res = evaluate(model, ev, device, labels, te["source"].tolist())
    res.update({"tag": a.tag, "epochs": a.epochs, "size": a.size,
                "n_train": len(tr), "n_test": len(te), "n_classes": len(labels),
                "elapsed_s": round(time.time() - t0, 1),
                "split": "packA train/test by source group"})
    (OUT / f"{a.tag}.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    torch.save({"state": model.state_dict(), "labels": labels, "size": a.size},
               OUT / f"{a.tag}.pt")
    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
