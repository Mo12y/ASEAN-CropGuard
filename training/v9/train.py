# -*- coding: utf-8 -*-
"""W5 18 类识别模型：ResNet18 训练 + 温度缩放 + Mahalanobis OOD + 分诊 + TorchScript。

口径（CRG_V9 §5）：
  - 224、ImageNet 预训练、AdamW 3e-4、cosine、batch 64、早停 5、类别权重 sqrt-inverse、AMP；
  - 单类训练上限 10,000；
  - 默认过滤 label_conflict=1（跨源标注冲突，见 BLOCKERS B-9）；
  - 测试集只用于最终报数，温度 T 在 val 上拟合。

用法：
  python training/v9/train.py --epochs 20 --workers 8
  python training/v9/train.py --bench 300          # 只跑 300 step 测吞吐
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from PIL import Image
from torch.utils.data import DataLoader, Dataset

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "data_v9" / "packs" / "A"
OUT = ROOT / "models_v9" / "unified"
REPORTS = ROOT.parent / "AI_DOCS" / "reports" / "v9"
CLASSES = [
    "rice_healthy", "rice_blast", "rice_brown_spot", "rice_narrow_brown_spot",
    "rice_bacterial_leaf_blight", "rice_bacterial_leaf_streak",
    "rice_bacterial_panicle_blight", "rice_sheath_blight", "rice_leaf_tip_blight",
    "rice_tungro", "rice_hispa", "rice_stem_borer",
    "durian_algal", "durian_blight", "durian_colletotrichum",
    "durian_healthy", "durian_phomopsis", "durian_rhizoctonia",
]
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)


def seed_all(s: int) -> None:
    random.seed(s)
    np.random.seed(s)
    torch.manual_seed(s)
    torch.cuda.manual_seed_all(s)


# ------------------------------------------------------------------ 数据
def load_rows(drop_conflict: bool, cap: int) -> dict[str, list[dict]]:
    out = {"train": [], "val": [], "test": []}
    with (PACK / "images.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["role"] == "cross_domain":
                continue
            if drop_conflict and r["label_conflict"] == "1":
                continue
            out[r["split"]].append(r)
    # 单类训练上限
    by_cls = defaultdict(list)
    for r in out["train"]:
        by_cls[r["class"]].append(r)
    rng = random.Random(20261119)
    capped = []
    for c, rs in by_cls.items():
        if cap and len(rs) > cap:
            rng.shuffle(rs)
            rs = rs[:cap]
        capped.extend(rs)
    out["train"] = capped
    return out


class DS(Dataset):
    def __init__(self, rows: list[dict], train: bool, size: int = 224) -> None:
        self.rows = rows
        self.train = train
        self.size = size
        from torchvision import transforms as T
        if train:
            self.tf = T.Compose([
                T.RandomResizedCrop(size, scale=(0.65, 1.0), ratio=(0.8, 1.25)),
                T.RandomHorizontalFlip(),
                T.RandomRotation(15),
                T.ColorJitter(0.25, 0.25, 0.2, 0.05),
                T.ToTensor(), T.Normalize(MEAN, STD),
            ])
        else:
            self.tf = T.Compose([T.Resize(int(size * 256 / 224)),
                                 T.CenterCrop(size), T.ToTensor(), T.Normalize(MEAN, STD)])

    def __len__(self) -> int:
        return len(self.rows)

    def __getitem__(self, i: int):
        r = self.rows[i]
        try:
            im = Image.open(r["path"]).convert("RGB")
        except Exception:
            im = Image.new("RGB", (self.size, self.size), (128, 128, 128))
        return self.tf(im), CLASSES.index(r["class"])


# ------------------------------------------------------------------ 模型
def build_model(arch: str, n_cls: int) -> nn.Module:
    import torchvision.models as M
    if arch == "resnet50":
        m = M.resnet50(weights=M.ResNet50_Weights.IMAGENET1K_V2)
    else:
        m = M.resnet18(weights=M.ResNet18_Weights.IMAGENET1K_V1)
    m.fc = nn.Linear(m.fc.in_features, n_cls)
    return m


@torch.no_grad()
def infer(model, loader, device, want_feat: bool = False):
    model.eval()
    logits, ys, feats = [], [], []
    for x, y in loader:
        x = x.to(device, non_blocking=True)
        if want_feat:
            f = model.forward_features(x) if hasattr(model, "forward_features") else None
        out = model(x)
        logits.append(out.float().cpu())
        ys.append(y)
        if want_feat and f is not None:
            feats.append(f.float().cpu())
    return (torch.cat(logits), torch.cat(ys),
            torch.cat(feats) if feats else None)


def macro_f1(y: np.ndarray, p: np.ndarray, n_cls: int) -> tuple[float, list[float]]:
    f1s = []
    for c in range(n_cls):
        tp = int(((y == c) & (p == c)).sum())
        fp = int(((y != c) & (p == c)).sum())
        fn = int(((y == c) & (p != c)).sum())
        if tp + fp + fn == 0:
            continue
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * prec * rec / (prec + rec) if prec + rec else 0.0)
    return (float(np.mean(f1s)) if f1s else 0.0), f1s


def ece(probs: np.ndarray, y: np.ndarray, bins: int = 15) -> float:
    conf = probs.max(axis=1)
    pred = probs.argmax(axis=1)
    acc = (pred == y).astype(float)
    edges = np.linspace(0, 1, bins + 1)
    e = 0.0
    for i in range(bins):
        m = (conf >= edges[i]) & (conf < edges[i + 1] if i < bins - 1 else conf <= 1.0)
        if m.sum():
            e += m.mean() * abs(acc[m].mean() - conf[m].mean())
    return float(e)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arch", default="resnet18", choices=["resnet18", "resnet50"])
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--bs", type=int, default=64)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--wd", type=float, default=1e-4)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--cap", type=int, default=10000)
    ap.add_argument("--patience", type=int, default=5)
    ap.add_argument("--keep-conflict", action="store_true")
    ap.add_argument("--bench", type=int, default=0)
    ap.add_argument("--resume", action="store_true", help="从 model.pt 权重续训（优化器重置）")
    ap.add_argument("--eval-only", action="store_true",
                    help="跳过训练，直接用已有 model.pt 做测试报数/校准/导出")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()

    seed_all(20261119)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    rows = load_rows(drop_conflict=not args.keep_conflict, cap=args.cap)
    print(json.dumps({k: len(v) for k, v in rows.items()}), flush=True)

    tr = DataLoader(DS(rows["train"], True), batch_size=args.bs, shuffle=True,
                    num_workers=args.workers, pin_memory=args.workers > 0, drop_last=True,
                    persistent_workers=args.workers > 0)
    va = DataLoader(DS(rows["val"], False), batch_size=128, shuffle=False,
                    num_workers=max(0, args.workers // 2), pin_memory=args.workers > 0)
    te = DataLoader(DS(rows["test"], False), batch_size=128, shuffle=False,
                    num_workers=max(0, args.workers // 2), pin_memory=args.workers > 0)

    model = build_model(args.arch, len(CLASSES)).to(device)
    if args.resume and (Path(args.out) / "model.pt").exists():
        ck0 = torch.load(Path(args.out) / "model.pt", map_location=device, weights_only=False)
        model.load_state_dict(ck0["state_dict"])
        print(f"[resume] 从 epoch {ck0.get('epoch')} 权重继续，val_f1={ck0.get('val_macro_f1')}", flush=True)
    # 供 Mahalanobis 用的倒数第二层特征
    model.forward_features = lambda x: model.avgpool(model.relu(model.layer4(
        model.layer3(model.layer2(model.layer1(model.maxpool(model.relu(model.bn1(
            model.conv1(x)))))))))).flatten(1)

    cnt = Counter(CLASSES.index(r["class"]) for r in rows["train"])
    w = torch.tensor([math.sqrt(sum(cnt.values()) / (len(CLASSES) * max(cnt[i], 1)))
                      for i in range(len(CLASSES))], dtype=torch.float32, device=device)
    crit = nn.CrossEntropyLoss(weight=w)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=args.wd)
    steps = max(1, len(tr)) * args.epochs
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=steps)
    scaler = torch.amp.GradScaler("cuda", enabled=device == "cuda")

    best_f1, best_ep, bad = -1.0, 0, 0
    hist = []
    t0 = time.time()
    step = 0
    if args.eval_only:
        ck0 = torch.load(Path(args.out) / "model.pt", map_location=device, weights_only=False)
        model.load_state_dict(ck0["state_dict"])
        best_ep = int(ck0.get("epoch", 0))
        best_f1 = float(ck0.get("val_macro_f1", 0.0))
        print(f"[eval-only] loaded epoch {best_ep} val_f1 {best_f1:.4f}", flush=True)
    for ep in range(1, (0 if args.eval_only else args.epochs) + 1):
        model.train()
        run, seen, corr = 0.0, 0, 0
        for x, y in tr:
            x, y = x.to(device, non_blocking=True), y.to(device, non_blocking=True)
            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=device == "cuda"):
                out = model(x)
                loss = crit(out, y)
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()
            if step < steps:
                sched.step()
            step += 1
            run += float(loss.item()) * y.size(0)
            seen += y.size(0)
            corr += int((out.argmax(1) == y).sum())
            if args.bench and step >= args.bench:
                dt = time.time() - t0
                print(json.dumps({"bench_steps": step, "sec": round(dt, 1),
                                  "img_per_s": round(seen / dt, 1),
                                  "loss": round(run / max(seen, 1), 4)}))
                return 0
            if step % 50 == 0:
                el = time.time() - t0
                print(f"[ep{ep}] step {step}/{steps} loss {run/seen:.3f} "
                      f"acc {corr/seen:.3f} {seen/el:.0f} img/s", flush=True)
        print(f"[ep{ep}] train done, val start ({len(rows['val'])} imgs)", flush=True)
        logits, ys, _ = infer(model, va, device)
        p = logits.argmax(1).numpy()
        f1, _ = macro_f1(ys.numpy(), p, len(CLASSES))
        acc = float((p == ys.numpy()).mean())
        hist.append({"epoch": ep, "train_loss": round(run / seen, 4),
                     "train_acc": round(corr / seen, 4), "val_acc": round(acc, 4),
                     "val_macro_f1": round(f1, 4), "sec": round(time.time() - t0, 1)})
        print(json.dumps(hist[-1], ensure_ascii=False), flush=True)
        if f1 > best_f1:
            best_f1, best_ep, bad = f1, ep, 0
            torch.save({"state_dict": model.state_dict(), "arch": args.arch,
                        "classes": CLASSES, "epoch": ep, "val_macro_f1": f1},
                       Path(args.out) / "model.pt")
        else:
            bad += 1
            if bad >= args.patience:
                print(f"early stop at ep{ep}", flush=True)
                break

    # ---- 测试集报数（best checkpoint）
    ck = torch.load(Path(args.out) / "model.pt", map_location=device, weights_only=False)
    model.load_state_dict(ck["state_dict"])
    logits, ys, feats = infer(model, te, device, want_feat=True)
    probs = torch.softmax(logits, 1).numpy()
    y = ys.numpy()
    p = probs.argmax(1)
    acc = float((p == y).mean())
    f1, f1s = macro_f1(y, p, len(CLASSES))
    ece_raw = ece(probs, y)

    # 温度缩放（val 拟合）
    vlog, vys, _ = infer(model, va, device)
    vp = torch.softmax(vlog, 1)
    best_T, best_nll = 1.0, 1e9
    for T in np.arange(0.5, 3.01, 0.05):
        lp = torch.log_softmax(vlog / float(T), 1)
        nll = float(-lp[torch.arange(len(vys)), vys].mean())
        if nll < best_nll:
            best_nll, best_T = nll, float(T)
    probs_c = torch.softmax(logits / best_T, 1).numpy()
    ece_cal = ece(probs_c, y)

    # 逐来源 / 逐国家
    per_src = {}
    for s in sorted({r["source"] for r in rows["test"]}):
        idx = [i for i, r in enumerate(rows["test"]) if r["source"] == s]
        if not idx:
            continue
        f, _ = macro_f1(y[idx], p[idx], len(CLASSES))
        per_src[s] = {"n": len(idx), "acc": round(float((p[idx] == y[idx]).mean()), 4),
                      "macro_f1": round(f, 4)}
    per_country = {}
    for c in sorted({r["country"] for r in rows["test"]}):
        idx = [i for i, r in enumerate(rows["test"]) if r["country"] == c]
        if idx:
            per_country[c] = {"n": len(idx),
                              "acc": round(float((p[idx] == y[idx]).mean()), 4)}

    # Mahalanobis（train 特征子集）
    tr_sub = rows["train"][::max(1, len(rows["train"]) // 12000)]
    tl = DataLoader(DS(tr_sub, False), batch_size=128, shuffle=False,
                    num_workers=max(0, args.workers // 2))
    _, tys, tfeat = infer(model, tl, device, want_feat=True)
    mu, cov, counts = [], [], []
    for c in range(len(CLASSES)):
        m = tys.numpy() == c
        counts.append(int(m.sum()))
        mu.append(tfeat[m].mean(0).numpy() if m.sum() else np.zeros(tfeat.shape[1]))
    mu_arr = np.stack(mu)
    resid = tfeat.numpy() - mu_arr[tys.numpy()]
    cov = np.cov(resid, rowvar=False) + np.eye(resid.shape[1]) * 1e-3
    inv = np.linalg.inv(cov)
    # val 上定阈值（95% 保留）
    vf = feats  # placeholder
    vlog2, vys2, vfeat = infer(model, va, device, want_feat=True)
    vres = vfeat.numpy() - mu_arr[vys2.numpy()]
    vdist = np.einsum("ij,jk,ik->i", vres, inv, vres)
    tau = float(np.quantile(vdist, 0.95))
    tres = feats.numpy() - mu_arr[y]
    tdist = np.einsum("ij,jk,ik->i", tres, inv, tres)
    triage = []
    crop_p = {}
    for i in range(len(y)):
        pr = probs_c[i]
        rice = float(sum(pr[j] for j, c in enumerate(CLASSES) if c.startswith("rice_")))
        dur = float(sum(pr[j] for j, c in enumerate(CLASSES) if c.startswith("durian_")))
        margin = abs(rice - dur)
        conf = float(pr.max())
        if conf >= 0.80 and tdist[i] <= tau and margin >= 0.20:
            t = "auto"
        elif conf >= 0.50:
            t = "review"
        else:
            t = "reject"
        triage.append(t)

    metrics = {
        "model_version": f"v9-{args.arch}-18cls",
        "arch": args.arch, "img_size": 224, "classes": len(CLASSES),
        "label_conflict_dropped": not args.keep_conflict,
        "n_train": len(rows["train"]), "n_val": len(rows["val"]), "n_test": len(rows["test"]),
        "best_epoch": best_ep, "epochs_run": len(hist),
        "train_seconds": round(time.time() - t0, 1),
        "test": {"acc": round(acc, 4), "macro_f1": round(f1, 4),
                 "ece_raw": round(ece_raw, 4), "ece_calibrated": round(ece_cal, 4),
                 "temperature": round(best_T, 3)},
        "per_class_f1": {CLASSES[i]: round(f1s[i], 4) for i in range(min(len(f1s), len(CLASSES)))},
        "per_source": per_src, "per_country": per_country,
        "triage": dict(Counter(triage)),
        "ood": {"method": "mahalanobis_penultimate", "tau_val_p95": round(tau, 3),
                "feature_dim": int(tfeat.shape[1])},
        "history": hist,
        "device": device,
        "torch": torch.__version__,
        "gpu": torch.cuda.get_device_name(0) if device == "cuda" else "cpu",
    }
    (Path(args.out) / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2),
                                                 encoding="utf-8")
    (Path(args.out) / "classes.json").write_text(json.dumps(
        {"class_order": CLASSES, "class_to_idx": {c: i for i, c in enumerate(CLASSES)}},
        ensure_ascii=False, indent=2), encoding="utf-8")
    (Path(args.out) / "calibration.json").write_text(json.dumps(
        {"temperature": best_T, "ece_raw": ece_raw, "ece_calibrated": ece_cal,
         "ood_tau": tau, "method": "temperature_scaling"}, ensure_ascii=False, indent=2),
        encoding="utf-8")

    # TorchScript
    model.eval()
    example = torch.randn(1, 3, 224, 224, device=device)
    ts = torch.jit.trace(model, example)
    ts.save(str(Path(args.out) / "model.ts"))

    print(json.dumps({k: metrics[k] for k in ("test", "n_train", "n_test", "best_epoch")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
