# -*- coding: utf-8 -*-
"""W4/W5 专家严重度 3 类头（healthy / mild / severe）。

用途：LAD 未通过的病种改用本头发布严重度（CRG_V9 §3.4 规则 9 的优先级）。
数据：data_v3/severity_manifest.csv，去 sha 重复、丢同图异标、按 dHash 组重划 70/15/15。
评估：整体 acc / macro-F1；逐病种 mild-vs-severe BA（val 选方法，test 报数）。

用法：
  python training/v9/train_severity.py --epochs 12 --workers 4
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from PIL import Image
from torch.utils.data import DataLoader, Dataset

ROOT = Path(__file__).resolve().parents[2]
MAN = ROOT / "data_v3" / "severity_manifest.csv"
OUT = ROOT / "models_v9" / "severity"
REPORTS = ROOT.parent / "AI_DOCS" / "reports" / "v9"
CLASSES = ["healthy", "mild", "severe"]
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
DISEASES = ["Blast", "Bacterial blight", "Tungro", "Brownspot"]


def load() -> list[dict]:
    rows = list(csv.DictReader(MAN.open(encoding="utf-8-sig")))
    by_sha: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_sha[r["sha256"]].append(r)
    keep = []
    for sha, rs in by_sha.items():
        if len({r["label"] for r in rs}) > 1:
            continue
        r = dict(rs[0])
        r["disease"] = Path(r["path"]).parent.name.replace("Mild ", "").replace("Severe ", "").strip()
        keep.append(r)
    gids = sorted({r["dhash64"] for r in keep})
    rng = np.random.default_rng(20261119)
    perm = rng.permutation(len(gids))
    n_tr, n_va = int(0.70 * len(gids)), int(0.85 * len(gids))
    split_of = {}
    for k, gi in enumerate(perm):
        split_of[gids[gi]] = "train" if k < n_tr else ("val" if k < n_va else "test")
    for r in keep:
        r["split"] = split_of[r["dhash64"]]
    return keep


class DS(Dataset):
    def __init__(self, rows, train: bool, size: int = 224) -> None:
        self.rows = rows
        from torchvision import transforms as T
        self.tf = (T.Compose([T.RandomResizedCrop(size, scale=(0.7, 1.0)), T.RandomHorizontalFlip(),
                              T.RandomRotation(15), T.ColorJitter(0.2, 0.2, 0.15, 0.03),
                              T.ToTensor(), T.Normalize(MEAN, STD)]) if train else
                   T.Compose([T.Resize(int(size * 256 / 224)), T.CenterCrop(size),
                              T.ToTensor(), T.Normalize(MEAN, STD)]))

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, i):
        r = self.rows[i]
        im = Image.open(r["path"]).convert("RGB")
        return self.tf(im), CLASSES.index(r["label"])


@torch.no_grad()
def predict(model, rows, device, bs=64):
    model.eval()
    dl = DataLoader(DS(rows, False), batch_size=bs, num_workers=2)
    out = []
    for x, _ in dl:
        out.append(torch.softmax(model(x.to(device)), 1).cpu().numpy())
    return np.concatenate(out)


def ba_mild_severe(y: np.ndarray, p: np.ndarray) -> float:
    """只在 mild/severe 上算两类 BA。"""
    vals = []
    for lab in (1, 2):
        m = y == lab
        if m.sum():
            vals.append(float((p[m] == lab).mean()))
    return float(np.mean(vals)) if vals else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=12)
    ap.add_argument("--bs", type=int, default=32)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    torch.manual_seed(20261119)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    rows = load()
    tr = [r for r in rows if r["split"] == "train"]
    va = [r for r in rows if r["split"] == "val"]
    te = [r for r in rows if r["split"] == "test"]
    print(json.dumps({"train": len(tr), "val": len(va), "test": len(te),
                      "dist": dict(Counter(r["label"] for r in rows))}), flush=True)

    import torchvision.models as M
    model = M.resnet18(weights=M.ResNet18_Weights.IMAGENET1K_V1)
    model.fc = nn.Linear(model.fc.in_features, 3)
    model = model.to(device)
    cnt = Counter(CLASSES.index(r["label"]) for r in tr)
    w = torch.tensor([math.sqrt(sum(cnt.values()) / (3 * max(cnt[i], 1))) for i in range(3)],
                     dtype=torch.float32, device=device)
    crit = nn.CrossEntropyLoss(weight=w)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    dl = DataLoader(DS(tr, True), batch_size=args.bs, shuffle=True, num_workers=args.workers,
                    drop_last=True, persistent_workers=args.workers > 0)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=len(dl) * args.epochs)
    scaler = torch.amp.GradScaler("cuda", enabled=device == "cuda")

    best, hist = -1.0, []
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    for ep in range(1, args.epochs + 1):
        model.train()
        run, seen = 0.0, 0
        for x, y in dl:
            x, y = x.to(device), y.to(device)
            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=device == "cuda"):
                loss = crit(model(x), y)
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()
            sched.step()
            run += float(loss) * y.size(0)
            seen += y.size(0)
        pv = predict(model, va, device).argmax(1)
        yv = np.array([CLASSES.index(r["label"]) for r in va])
        f1 = ba_mild_severe(yv, pv)
        hist.append({"epoch": ep, "loss": round(run / seen, 4),
                     "val_ba_mild_severe": round(f1, 4), "sec": round(time.time() - t0, 1)})
        print(json.dumps(hist[-1]), flush=True)
        if f1 > best:
            best = f1
            torch.save({"state_dict": model.state_dict(), "classes": CLASSES,
                        "val_ba": f1, "epoch": ep}, OUT / "model.pt")

    ck = torch.load(OUT / "model.pt", map_location=device, weights_only=False)
    model.load_state_dict(ck["state_dict"])
    pt = predict(model, te, device).argmax(1)
    yt = np.array([CLASSES.index(r["label"]) for r in te])
    acc = float((pt == yt).mean())
    per = {}
    for d in DISEASES + ["Healthy"]:
        idx = [i for i, r in enumerate(te) if r["disease"] == d]
        if not idx:
            continue
        yy, pp = yt[idx], pt[idx]
        per[d] = {"n": len(idx), "acc": round(float((pp == yy).mean()), 4),
                  "ba_mild_severe": round(ba_mild_severe(yy, pp), 4) if d != "Healthy" else None}
    metrics = {"model": "resnet18-severity-3cls", "classes": CLASSES,
               "n_train": len(tr), "n_val": len(va), "n_test": len(te),
               "val_ba_best": round(best, 4), "test_acc": round(acc, 4),
               "per_disease": per, "history": hist,
               "elapsed_s": round(time.time() - t0, 1),
               "note": "专家轻/重标注；healthy/mild/severe 三档，无 0–3 四档"}
    (OUT / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    (REPORTS / "w4_severity_head.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2),
                                                   encoding="utf-8")

    # 给全 pack 打分（只对 4 个病 + healthy）：纯推理，不经过 Dataset（DS 需要 label 字段）
    from torchvision import transforms as T
    import pyarrow as pa
    import pyarrow.parquet as pq
    params = torch.load(OUT / "model.pt", map_location=device, weights_only=False)
    model.load_state_dict(params["state_dict"])
    model.eval()
    tf = T.Compose([T.Resize(256), T.CenterCrop(224), T.ToTensor(), T.Normalize(MEAN, STD)])
    feats = list(csv.DictReader((ROOT / "data_v9" / "features" / "dwd_image_features.csv")
                                .open(encoding="utf-8")))
    path_of = {r["image_id"]: r["path"] for r in
               csv.DictReader((ROOT / "data_v9" / "packs" / "A" / "images.csv")
                              .open(encoding="utf-8"))}
    targets = {"rice_blast", "rice_bacterial_leaf_blight", "rice_tungro",
               "rice_brown_spot", "rice_healthy"}
    sub = [r for r in feats if r["class"] in targets and path_of.get(r["image_id"])]
    ids, pred, probs = [], [], []
    with torch.no_grad():
        for k in range(0, len(sub), 64):
            batch = sub[k:k + 64]
            xs, ok = [], []
            for r in batch:
                try:
                    xs.append(tf(Image.open(path_of[r["image_id"]]).convert("RGB")))
                    ok.append(r["image_id"])
                except Exception:
                    continue
            if not xs:
                continue
            pr = torch.softmax(model(torch.stack(xs).to(device)), 1).cpu().numpy()
            ids += ok
            probs.append(pr)
            pred += pr.argmax(1).tolist()
    P = np.concatenate(probs) if probs else np.zeros((0, 3))
    pq.write_table(pa.table({
        "image_id": ids,
        "sev_pred": pa.array(np.array(pred, dtype="int8")),
        "sev_conf": pa.array(P.max(1).astype("float32")),
        "p_healthy": pa.array(P[:, 0].astype("float32")),
        "p_mild": pa.array(P[:, 1].astype("float32")),
        "p_severe": pa.array(P[:, 2].astype("float32")),
    }), ROOT / "data_v9" / "severity" / "severity_pred.parquet")
    print(json.dumps({"test_acc": round(acc, 4), "per_disease": per,
                      "scored": len(ids)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
