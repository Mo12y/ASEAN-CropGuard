# -*- coding: utf-8 -*-
"""12.8 作物判别器：rice / durian / coffee / banana / unknown。

unknown 负类由训练集作物图做重度模糊、暗化、边角裁剪与压缩得到（不引入新数据集）。
输出：models_v9/crop_clf/{model.pt,model.ts,classes.json,calibration.json,metrics.json}
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from PIL import Image, ImageEnhance, ImageFilter
from torch.utils.data import DataLoader, Dataset

ROOT = Path(__file__).resolve().parents[2]
LABELS = ROOT / "data_v9" / "labels" / "final_labels.parquet"
CACHE = ROOT / "data_v9" / "cache" / "v2_256"
UNK = ROOT / "data_v9" / "unknown_v1"
OUT = ROOT / "models_v9" / "crop_clf"
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
CROPS = ["rice", "durian", "coffee", "banana"]
CLASSES = CROPS + ["unknown"]


def cache_name(image_id: str) -> str:
    return hashlib.sha1(image_id.encode()).hexdigest()[:20] + ".jpg"


def make_unknown(n_src: int = 700) -> pd.DataFrame:
    UNK.mkdir(parents=True, exist_ok=True)
    df = pd.read_parquet(LABELS, columns=["image_id", "crop", "path", "split", "group_id"])
    src = df[(df["split"] == "train") & df["crop"].isin(CROPS)].sample(
        n=min(n_src, len(df)), random_state=7)
    rows = []
    for i, r in enumerate(src.itertuples(index=False)):
        p = CACHE / cache_name(r.image_id)
        try:
            im = Image.open(p if p.exists() else r.path).convert("RGB")
        except Exception:  # noqa: BLE001
            continue
        w, h = im.size
        variants = [
            ("blur", im.filter(ImageFilter.GaussianBlur(radius=6))),
            ("dark", ImageEnhance.Brightness(im).enhance(0.25)),
            ("corner", im.crop((0, 0, max(1, w // 3), max(1, h // 3))).resize((256, 256))),
        ]
        for tag, v in variants:
            oid = f"unk_{i:05d}_{tag}"
            op = UNK / f"{oid}.jpg"
            if not op.exists():
                v.save(op, "JPEG", quality=55)
            hsh = int(hashlib.md5(str(r.group_id).encode()).hexdigest()[:8], 16) % 10
            split = "train" if hsh < 8 else ("val" if hsh == 8 else "test")
            rows.append({"image_id": oid, "crop": "unknown", "path": str(op),
                         "split": split, "group_id": f"unk_{r.group_id}"})
    return pd.DataFrame(rows)


class DS(Dataset):
    def __init__(self, df: pd.DataFrame, train: bool, size: int):
        self.df = df.reset_index(drop=True)
        self.train = train
        self.size = size
        from torchvision import transforms as T
        if train:
            self.tf = T.Compose([
                T.RandomResizedCrop(size, scale=(0.6, 1.0), ratio=(0.75, 1.33)),
                T.RandomHorizontalFlip(), T.RandomRotation(12),
                T.ColorJitter(0.2, 0.2, 0.2, 0.05),
                T.ToTensor(), T.Normalize(MEAN, STD),
            ])
        else:
            self.tf = T.Compose([T.Resize(int(size * 256 / 224)), T.CenterCrop(size),
                                 T.ToTensor(), T.Normalize(MEAN, STD)])

    def __len__(self):
        return len(self.df)

    def __getitem__(self, i):
        r = self.df.iloc[i]
        try:
            im = Image.open(r.path).convert("RGB")
        except Exception:  # noqa: BLE001
            im = Image.new("RGB", (self.size, self.size), (128, 128, 128))
        return self.tf(im), CLASSES.index(r.crop)


def build_model(n_cls: int) -> nn.Module:
    import torchvision.models as M
    m = M.resnet18(weights=M.ResNet18_Weights.IMAGENET1K_V1)
    m.fc = nn.Linear(m.fc.in_features, n_cls)
    return m


@torch.no_grad()
def infer(model, loader, device):
    model.eval()
    logits, ys = [], []
    for x, y in loader:
        logits.append(model(x.to(device)).float().cpu())
        ys.append(y)
    return torch.cat(logits), torch.cat(ys)


def ece(probs, y, bins=15):
    conf, pred = probs.max(1), probs.argmax(1)
    acc = (pred == y).astype(float)
    e = 0.0
    edges = np.linspace(0, 1, bins + 1)
    for i in range(bins):
        m = (conf >= edges[i]) & (conf < edges[i + 1] if i < bins - 1 else conf <= 1.0)
        if m.sum():
            e += m.mean() * abs(acc[m].mean() - conf[m].mean())
    return float(e)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=4)
    ap.add_argument("--bs", type=int, default=128)
    ap.add_argument("--size", type=int, default=160)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--extra-train", default="",
                    help="东盟补充集 parquet（逗号分隔），只并入训练，按 crop 列标注")
    args = ap.parse_args()

    random.seed(20261124); np.random.seed(20261124); torch.manual_seed(20261124)
    torch.cuda.manual_seed_all(20261124)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    OUT.mkdir(parents=True, exist_ok=True)

    lab = pd.read_parquet(LABELS, columns=["image_id", "crop", "path", "split", "group_id"])
    lab = lab[lab["crop"].isin(CROPS) & lab["split"].isin(["train", "val", "test"])].copy()
    lab["path"] = [str(CACHE / cache_name(i)) if (CACHE / cache_name(i)).exists() else p
                   for i, p in zip(lab["image_id"], lab["path"])]
    extra = pd.DataFrame(columns=["image_id", "crop", "path", "split", "group_id"])
    if args.extra_train:
        parts = []
        for p in args.extra_train.split(","):
            e = pd.read_parquet(p)
            e = e[(e["split"] == "train") & e["crop"].isin(CROPS)]
            parts.append(e[["image_id", "crop", "path", "split", "group_id"]])
        if parts:
            extra = pd.concat(parts, ignore_index=True)
            extra["path"] = [
                str(CACHE / cache_name(i)) if (CACHE / cache_name(i)).exists() else p
                for i, p in zip(extra["image_id"], extra["path"])]
            print(json.dumps({"extra_train_rows": len(extra),
                              "extra_by_crop": extra["crop"].value_counts().to_dict()}),
                  flush=True)
    unk = make_unknown()
    df = pd.concat([lab[["image_id", "crop", "path", "split", "group_id"]],
                    extra, unk], ignore_index=True)
    tr = df[df["split"] == "train"]
    va = df[df["split"] == "val"]
    te = df[df["split"] == "test"]
    print(json.dumps({"train": len(tr), "val": len(va), "test": len(te),
                      "unknown_train": int((tr.crop == "unknown").sum())}), flush=True)

    trl = DataLoader(DS(tr, True, args.size), batch_size=args.bs, shuffle=True,
                     num_workers=args.workers, pin_memory=True, drop_last=True,
                     persistent_workers=args.workers > 0)
    val = DataLoader(DS(va, False, args.size), batch_size=256, shuffle=False,
                     num_workers=max(2, args.workers // 2), pin_memory=True)
    tel = DataLoader(DS(te, False, args.size), batch_size=256, shuffle=False,
                     num_workers=max(2, args.workers // 2), pin_memory=True)

    model = build_model(len(CLASSES)).to(device)
    cnt = Counter(CLASSES.index(c) for c in tr.crop)
    w = torch.tensor([math.sqrt(len(tr) / (len(CLASSES) * max(cnt[i], 1)))
                      for i in range(len(CLASSES))], dtype=torch.float32, device=device)
    crit = nn.CrossEntropyLoss(weight=w)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    steps = max(1, len(trl)) * args.epochs
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=steps)
    scaler = torch.amp.GradScaler("cuda", enabled=device == "cuda")

    best, best_ep = -1.0, 0
    for ep in range(1, args.epochs + 1):
        model.train()
        run, seen, corr = 0.0, 0, 0
        for x, y in trl:
            x, y = x.to(device, non_blocking=True), y.to(device, non_blocking=True)
            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=device == "cuda"):
                o = model(x)
                loss = crit(o, y)
            scaler.scale(loss).backward(); scaler.step(opt); scaler.update(); sched.step()
            run += float(loss.item()) * y.size(0); seen += y.size(0)
            corr += int((o.argmax(1) == y).sum())
        vl, vy = infer(model, val, device)
        vp = vl.argmax(1).numpy(); vyy = vy.numpy()
        acc = float((vp == vyy).mean())
        f1s = []
        for c in range(len(CLASSES)):
            tp = int(((vyy == c) & (vp == c)).sum())
            fp = int(((vyy != c) & (vp == c)).sum())
            fn = int(((vyy == c) & (vp != c)).sum())
            pr = tp / (tp + fp) if tp + fp else 0.0
            rc = tp / (tp + fn) if tp + fn else 0.0
            f1s.append(2 * pr * rc / (pr + rc) if pr + rc else 0.0)
        f1 = float(np.mean(f1s))
        print(json.dumps({"epoch": ep, "loss": round(run / seen, 4),
                          "val_acc": round(acc, 4), "val_macro_f1": round(f1, 4)}), flush=True)
        if f1 > best:
            best, best_ep = f1, ep
            torch.save({"state_dict": model.state_dict(), "classes": CLASSES,
                        "epoch": ep, "val_macro_f1": f1}, OUT / "model.pt")

    ck = torch.load(OUT / "model.pt", map_location=device, weights_only=False)
    model.load_state_dict(ck["state_dict"])
    tl, ty = infer(model, tel, device)
    probs = torch.softmax(tl, 1).numpy(); y = ty.numpy(); p = probs.argmax(1)
    acc = float((p == y).mean())
    cm = np.zeros((len(CLASSES), len(CLASSES)), dtype=int)
    for t, q in zip(y, p):
        cm[t, q] += 1
    per_class = {}
    for i, c in enumerate(CLASSES):
        tp = cm[i, i]; fn = cm[i].sum() - tp; fp = cm[:, i].sum() - tp
        per_class[c] = {"n": int(cm[i].sum()),
                        "recall": round(float(tp / max(cm[i].sum(), 1)), 4),
                        "precision": round(float(tp / max(tp + fp, 1)), 4)}
    # 四作物口径的 macro-F1（不含 unknown），写进指标供审计与论文引用
    _cm = cm.astype("float64")
    _crops = [i for i, c in enumerate(CLASSES) if c != "unknown"]
    _f1 = []
    for _i in _crops:
        _tp = _cm[_i, _i]
        _fp = _cm[:, _i].sum() - _tp
        _fn = _cm[_i, :].sum() - _tp
        _f1.append(2 * _tp / (2 * _tp + _fp + _fn) if (2 * _tp + _fp + _fn) else 0.0)
    crop_macro_f1 = round(float(np.mean(_f1)), 4)
    unk_idx = CLASSES.index("unknown")
    unk_total = int(cm[unk_idx].sum())
    false_reject = int(cm[:4, unk_idx].sum())
    crop_total = int(cm[:4].sum())
    vl, vy = infer(model, val, device)
    best_T, best_nll = 1.0, 1e9
    for T in np.arange(0.5, 3.01, 0.05):
        lp = torch.log_softmax(vl / float(T), 1)
        nll = float(-lp[torch.arange(len(vy)), vy].mean())
        if nll < best_nll:
            best_nll, best_T = nll, float(T)
    probs_c = torch.softmax(tl / best_T, 1).numpy()
    metrics = {
        "classes": CLASSES, "n_train": len(tr), "n_val": len(va), "n_test": len(te),
        "best_epoch": best_ep, "test_acc": round(acc, 4),
        "test_macro_f1": crop_macro_f1, "test_macro_f1_scope": "四作物（不含 unknown）",
        "unknown_rejection_rate": round(float(cm[unk_idx, unk_idx] / max(unk_total, 1)), 4),
        "unknown_false_reject_rate": round(float(false_reject / max(crop_total, 1)), 4),
        "per_class": per_class, "confusion_matrix": cm.tolist(),
        "ece_raw": round(ece(probs, y), 4),
        "ece_calibrated": round(ece(probs_c, y), 4),
        "temperature": round(best_T, 3),
        "unknown_source": "blur/dark/corner variants of train crop images",
    }
    (OUT / "classes.json").write_text(json.dumps({"classes": CLASSES}, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    (OUT / "calibration.json").write_text(json.dumps(
        {"temperature": round(best_T, 3), "ece_raw": metrics["ece_raw"],
         "ece_calibrated": metrics["ece_calibrated"]}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    (OUT / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    model.eval()
    torch.jit.trace(model, torch.randn(1, 3, args.size, args.size, device=device)).save(
        str(OUT / "model.ts"))
    print(json.dumps(metrics, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
