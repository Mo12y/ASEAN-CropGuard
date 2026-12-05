# -*- coding: utf-8 -*-
"""Export Mahalanobis OOD statistics for serving.

Training computes per-class means, a shared covariance and a 95% threshold on
val, but only prints them.  The service needs the numbers on disk, otherwise
triage would silently fall back to confidence-only.

Reads the trained checkpoint and the 256px cache; writes
models_v9/unified_v2/ood.npz with mu (n_classes x d), inv (d x d), tau.

Run: D:/DSH/thesis/.venv_gpu/Scripts/python.exe training/v9/export_ood.py
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "training" / "v9"))
from train_unified import DS, build_cache, build_model, features_of  # noqa: E402

LABELS = ROOT / "data_v9" / "labels"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=str(ROOT / "models_v9" / "unified_v2"))
    ap.add_argument("--size", type=int, default=192)
    ap.add_argument("--train-sample", type=int, default=12000)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    device = "cuda" if torch.cuda.is_available() else "cpu"

    out = Path(args.model)
    ck = torch.load(out / "model.pt", map_location="cpu", weights_only=False)
    classes = ck["classes"]
    model = build_model(ck.get("arch", "resnet18"), len(classes))
    model.load_state_dict(ck["state_dict"])
    model.to(device).eval()

    lab = pd.read_parquet(LABELS / "final_labels.parquet")
    lab = lab[~lab["class"].str.startswith("xd_")].copy()
    lab = lab[lab["class"].isin(classes)]
    tr = lab[(lab["split"] == "train") & (lab["is_exact_duplicate"] == 0)]
    va = lab[lab["split"] == "val"]
    tr = tr.sample(min(args.train_sample, len(tr)), random_state=7)
    va = va.sample(min(6000, len(va)), random_state=7)
    paths = build_cache(pd.concat([tr, va]), 256, args.workers)

    from torch.utils.data import DataLoader
    tl = DataLoader(DS(tr, paths, classes, False, args.size), batch_size=256,
                    shuffle=False, num_workers=args.workers)
    vl = DataLoader(DS(va, paths, classes, False, args.size), batch_size=256,
                    shuffle=False, num_workers=args.workers)

    def feats(loader):
        fs, ys = [], []
        with torch.no_grad():
            for x, y in loader:
                x = x.to(device)
                fs.append(features_of(model, x).float().cpu().numpy())
                ys.append(y.numpy())
        return np.concatenate(fs), np.concatenate(ys)

    ftr, ytr = feats(tl)
    fva, yva = feats(vl)
    d = ftr.shape[1]
    mu = np.zeros((len(classes), d), dtype=np.float32)
    for c in range(len(classes)):
        m = ytr == c
        if m.sum():
            mu[c] = ftr[m].mean(0)
    resid = ftr - mu[ytr]
    cov = np.cov(resid, rowvar=False) + np.eye(d) * 1e-3
    inv = np.linalg.inv(cov)
    vres = fva - mu[yva]
    vdist = np.einsum("ij,jk,ik->i", vres, inv, vres)
    tau = float(np.quantile(vdist, 0.95))
    np.savez_compressed(out / "ood.npz", mu=mu, inv=inv, tau=tau,
                        n_classes=len(classes), feature_dim=d)
    print(f"saved {out/'ood.npz'} mu={mu.shape} inv={inv.shape} tau={tau:.3f} "
          f"val_n={len(yva)} train_n={len(ytr)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
