# -*- coding: utf-8 -*-
"""W1-E1：冻结骨干 + 线性探针（frozen backbone linear probe）。

目的：在 Pack A 的 28 类、11 个来源上，用**不微调**的通用视觉骨干提取特征，
只训练一个线性分类器，量化"跨来源/跨域"条件下的可分性。这是 W1 的第一步：
先确认特征本身携带多少可迁移信息，再决定是否需要 domain adaptation。

与 E0 的区别：E0 是 ResNet18 端到端微调（小样本基线）；E1 冻结骨干，只动最后一层，
因此可以直接比较"特征质量"与"端到端拟合"的差距。

用法：
  python training/v10/w1_e1_dino.py --per-class 40 --backbone dinov2_vits14
  python training/v10/w1_e1_dino.py --per-class 12 --backbone resnet50 --tag smoke

产出：
  models_v10/w1/E1_<tag>.json     指标
  models_v10/w1/E1_<tag>_feat.npz 特征缓存（可复用，避免重复前向）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "data_v9" / "packs" / "A" / "images.csv"
OUT = ROOT / "models_v10" / "w1"
CACHE = ROOT / "data" / "cache" / "torch"


def load_rows(per_class: int, seed: int = 42):
    import pandas as pd

    df = pd.read_csv(PACK, low_memory=False)
    df = df[df["role"] != "cross_domain"]
    df = df[df["split"].isin(["train", "test"])]
    rng = np.random.default_rng(seed)
    keep = []
    for cls, g in df.groupby("class"):
        for sp, quota in (("train", per_class), ("test", max(per_class // 2, 4))):
            sub = g[g["split"] == sp]
            if len(sub) == 0:
                continue
            idx = rng.choice(len(sub), size=min(quota, len(sub)), replace=False)
            keep.append(sub.iloc[np.sort(idx)])
    out = pd.concat(keep, ignore_index=True)
    return out


def build_model(name: str, device):
    import torch
    from torchvision import models as tvm

    if name.startswith("dinov2"):
        torch.hub.set_dir(str(CACHE / "hub"))
        m = torch.hub.load("facebookresearch/dinov2", name, trust_repo=True)
        tf = _tf(224, 14)
        dim = {"dinov2_vits14": 384, "dinov2_vitb14": 768}.get(name, 384)
    elif name == "resnet50":
        m = tvm.resnet50(weights=tvm.ResNet50_Weights.IMAGENET1K_V2)
        m.fc = torch.nn.Identity()
        tf = _tf(224, 0)
        dim = 2048
    else:
        raise SystemExit(f"未知骨干 {name}")
    m.eval().to(device)
    return m, tf, dim


def _tf(size: int, crop_pct_pad: int):
    from torchvision import transforms as T

    return T.Compose([
        T.Resize(size + 32),
        T.CenterCrop(size),
        T.ToTensor(),
        T.Normalize(mean=(0.485, 0.456, 0.406), std=(0.229, 0.224, 0.225)),
    ])


def extract(rows, model, tf, dim, device, bs: int):
    import torch
    from PIL import Image

    feats = np.zeros((len(rows), dim), dtype=np.float32)
    ok = np.zeros(len(rows), dtype=bool)
    t0 = time.time()
    with torch.no_grad():
        for i in range(0, len(rows), bs):
            chunk = rows.iloc[i:i + bs]
            batch, idx = [], []
            for j, r in chunk.iterrows():
                try:
                    with Image.open(r["path"]) as im:
                        batch.append(tf(im.convert("RGB")))
                        idx.append(j)
                except Exception:
                    continue
            if not batch:
                continue
            x = torch.stack(batch).to(device)
            y = model(x)
            if isinstance(y, dict):
                y = y.get("x_norm_clstoken", next(iter(y.values())))
            y = torch.nn.functional.normalize(y.float(), dim=1)
            feats[idx] = y.cpu().numpy()
            ok[idx] = True
            if i % (bs * 10) == 0:
                el = time.time() - t0
                print(f"  {i + len(batch)}/{len(rows)} imgs, {el:.0f}s, "
                      f"{(i + len(batch)) / max(el, 1e-6):.1f} img/s", flush=True)
    return feats, ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-class", type=int, default=40)
    ap.add_argument("--backbone", default="dinov2_vits14")
    ap.add_argument("--bs", type=int, default=16)
    ap.add_argument("--tag", default="")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 行（冒烟）")
    args = ap.parse_args()

    import torch
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import accuracy_score, f1_score

    OUT.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("TORCH_HOME", str(CACHE))
    device = "cuda" if torch.cuda.is_available() else "cpu"

    rows = load_rows(args.per_class)
    if args.limit:
        rows = rows.iloc[:args.limit]
    stamp = time.strftime("%Y%m%d_%H%M%S")
    tag = args.tag or f"{args.backbone}_{stamp}"
    print(f"rows={len(rows)} classes={rows['class'].nunique()} backbone={args.backbone} "
          f"device={device}", flush=True)

    model, tf, dim = build_model(args.backbone, device)
    feats, ok = extract(rows, model, tf, dim, device, args.bs)
    rows = rows[ok].reset_index(drop=True)
    feats = feats[ok]

    tr = (rows["split"] == "train").to_numpy()
    te = (rows["split"] == "test").to_numpy()
    y = rows["class"].to_numpy()
    clf = LogisticRegression(max_iter=3000, C=1.0, n_jobs=-1)
    clf.fit(feats[tr], y[tr])
    pred = clf.predict(feats[te])

    acc = float(accuracy_score(y[te], pred))
    mf1 = float(f1_score(y[te], pred, average="macro"))
    per_src = {}
    for src, g in rows[te].assign(_pred=pred).groupby("source"):
        if len(g) < 3:
            continue
        per_src[src] = {
            "n": int(len(g)),
            "acc": round(float(accuracy_score(g["class"], g["_pred"])), 4),
        }
    per_cls = {}
    for cls, g in rows[te].assign(_pred=pred).groupby("class"):
        per_cls[cls] = {"n": int(len(g)),
                        "acc": round(float(accuracy_score(g["class"], g["_pred"])), 4)}

    payload = {
        "experiment": "W1-E1 frozen backbone linear probe",
        "backbone": args.backbone, "device": device,
        "per_class": args.per_class, "rows": int(len(rows)),
        "train_rows": int(tr.sum()), "test_rows": int(te.sum()),
        "classes": int(rows["class"].nunique()),
        "sources": int(rows["source"].nunique()),
        "accuracy": round(acc, 4), "macro_f1": round(mf1, 4),
        "per_source": per_src, "per_class": dict(sorted(per_cls.items())),
        "note": "冻结骨干 + 逻辑回归；特征 L2 归一化。样本按 class×split 分层抽取，"
                "组划分沿用 Pack A 的 group_id，因此 test 不存在同一 group 泄漏。",
    }
    (OUT / f"E1_{tag}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    np.savez_compressed(OUT / f"E1_{tag}_feat.npz", feats=feats.astype(np.float16),
                        y=y, split=rows["split"].to_numpy(),
                        source=rows["source"].to_numpy(),
                        image_id=rows["image_id"].to_numpy())
    print(json.dumps({k: payload[k] for k in ("accuracy", "macro_f1", "train_rows",
                                              "test_rows", "backbone")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
