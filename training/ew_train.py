# -*- coding: utf-8 -*-
"""EW 阶段 2：训练统一 ResNet18（分类 + 严重度双头）。

用法：
  python training/ew_train.py --config training/configs/unified_resnet18.yaml
  python training/ew_train.py --config training/configs/unified_resnet18.yaml --epochs 1 --limit 400
"""
from __future__ import annotations

import argparse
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
import yaml
from sklearn.metrics import confusion_matrix, f1_score, precision_recall_fscore_support
from torch.utils.data import DataLoader

import sys
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from training.ew_dataset import CropGuardDataset, SEVERITY_NAMES, build_transforms  # noqa: E402
from training.ew_model import CropGuardNet  # noqa: E402

VERSION = "unified-resnet18-ew1"


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def class_weights(labels: list[str], classes: list[str]) -> torch.Tensor:
    cnt = Counter(labels)
    w = torch.tensor([math.sqrt(max(cnt.get(c, 1), 1)) for c in classes], dtype=torch.float)
    return w.sum() / (w * len(w))


def sev_weights(sev: list[int]) -> torch.Tensor:
    cnt = Counter(s for s in sev if s >= 0)
    w = torch.tensor([math.sqrt(max(cnt.get(i, 1), 1)) for i in range(4)], dtype=torch.float)
    return w.sum() / (w * len(w))


@torch.no_grad()
def evaluate(model, loader, device, n_class: int) -> dict:
    model.eval()
    ys, ps, ss, sp, masks = [], [], [], [], []
    total_loss, n = 0.0, 0
    ce = nn.CrossEntropyLoss()
    for batch in loader:
        x = batch["image"].to(device, non_blocking=True)
        y = batch["label"].to(device)
        s = batch["severity"].to(device)
        m = batch["severity_mask"].to(device)
        with torch.amp.autocast("cuda", enabled=device.type == "cuda"):
            logits, sev_logits = model(x)
            loss = ce(logits, y) + 0.5 * (nn.functional.cross_entropy(
                sev_logits, s, reduction="none") * m).sum() / max(float(m.sum()), 1.0)
        total_loss += float(loss) * x.size(0)
        n += x.size(0)
        ys.append(y.cpu().numpy())
        ps.append(logits.argmax(1).cpu().numpy())
        ss.append(s.cpu().numpy())
        sp.append(sev_logits.argmax(1).cpu().numpy())
        masks.append(m.cpu().numpy())
    y = np.concatenate(ys); p = np.concatenate(ps)
    s = np.concatenate(ss); sp = np.concatenate(sp); m = np.concatenate(masks) > 0.5
    sev_ok = m & (s >= 0)
    return {
        "loss": total_loss / max(n, 1),
        "cls_acc": float((y == p).mean()),
        "cls_macro_f1": float(f1_score(y, p, average="macro", labels=list(range(n_class)), zero_division=0)),
        "sev_acc": float((s[sev_ok] == sp[sev_ok]).mean()) if sev_ok.any() else 0.0,
        "sev_macro_f1": float(f1_score(s[sev_ok], sp[sev_ok], average="macro", labels=[0, 1, 2, 3], zero_division=0)) if sev_ok.any() else 0.0,
        "sev_n": int(sev_ok.sum()),
        "y": y, "p": p, "s": s, "sp": sp, "m": sev_ok,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "training" / "configs" / "unified_resnet18.yaml"))
    ap.add_argument("--epochs", type=int, default=0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--batch", type=int, default=0)
    ap.add_argument("--workers", type=int, default=-1)
    ap.add_argument("--data-dir", default="")
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args()
    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    if args.epochs:
        cfg["epochs"] = args.epochs
    if args.batch:
        cfg["batch_size"] = args.batch
    if args.workers >= 0:
        cfg["num_workers"] = args.workers
    data_dir = Path(args.data_dir or cfg["data_dir"])
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    out = Path(args.out_dir or cfg["out_dir"])
    if not out.is_absolute():
        out = ROOT / out
    out.mkdir(parents=True, exist_ok=True)

    set_seed(int(cfg["seed"]))
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    if cfg.get("device") == "cuda" and device.type != "cuda":
        raise SystemExit("配置要求 cuda，但当前不可用")
    print(f"[train] device={device} {torch.cuda.get_device_name(0) if device.type == 'cuda' else ''}", flush=True)

    meta = pd.read_parquet(data_dir / "train.parquet")
    classes = sorted(meta["unified_label"].unique().tolist())
    class_to_idx = {c: i for i, c in enumerate(classes)}
    print(f"[train] classes={len(classes)} train={len(meta)}", flush=True)

    ds_tr = CropGuardDataset(data_dir / "train.parquet", class_to_idx, build_transforms(cfg["img_size"], True))
    ds_va = CropGuardDataset(data_dir / "val.parquet", class_to_idx, build_transforms(cfg["img_size"], False))
    if args.limit:
        idx = np.random.RandomState(0).choice(len(ds_tr), min(args.limit, len(ds_tr)), replace=False)
        ds_tr = torch.utils.data.Subset(ds_tr, idx.tolist())
    dl_tr = DataLoader(ds_tr, batch_size=int(cfg["batch_size"]), shuffle=True,
                       num_workers=int(cfg["num_workers"]), pin_memory=True, drop_last=True,
                       persistent_workers=False)
    dl_va = DataLoader(ds_va, batch_size=int(cfg["batch_size"]) * 2, shuffle=False,
                       num_workers=int(cfg["num_workers"]), pin_memory=True)
    dl_te = DataLoader(CropGuardDataset(data_dir / "test.parquet", class_to_idx,
                                        build_transforms(cfg["img_size"], False)),
                       batch_size=int(cfg["batch_size"]) * 2, shuffle=False,
                       num_workers=int(cfg["num_workers"]), pin_memory=True)

    model = CropGuardNet(len(classes), pretrained=True).to(device)
    cw = class_weights(meta["unified_label"].tolist(), classes).to(device)
    tr_sev = meta["severity_label"].dropna().astype(int).tolist()
    sw = sev_weights(tr_sev).to(device)
    ce_cls = nn.CrossEntropyLoss(weight=cw, label_smoothing=0.05)
    ce_sev = nn.CrossEntropyLoss(weight=sw, reduction="none")
    opt = torch.optim.AdamW(model.parameters(), lr=float(cfg["lr"]), weight_decay=float(cfg["weight_decay"]))
    epochs = int(cfg["epochs"])
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(1, epochs))
    scaler = torch.amp.GradScaler("cuda", enabled=device.type == "cuda")
    lam = float(cfg["lambda_severity"])

    best = -1.0
    best_state = None
    hist = []
    patience = int(cfg["early_stopping_patience"])
    stale = 0
    for ep in range(1, epochs + 1):
        model.train()
        t0 = time.time()
        tot, seen = 0.0, 0
        for batch in dl_tr:
            x = batch["image"].to(device, non_blocking=True)
            y = batch["label"].to(device)
            s = batch["severity"].to(device)
            m = batch["severity_mask"].to(device)
            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=device.type == "cuda"):
                logits, sev_logits = model(x)
                loss_sev = (ce_sev(sev_logits, s) * m).sum() / max(float(m.sum()), 1.0)
                loss = ce_cls(logits, y) + lam * loss_sev
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()
            tot += float(loss.detach()) * x.size(0)
            seen += x.size(0)
        sched.step()
        vm = evaluate(model, dl_va, device, len(classes))
        score = vm["cls_macro_f1"] + 0.5 * vm["sev_macro_f1"]
        hist.append({"epoch": ep, "loss": round(tot / max(seen, 1), 4),
                     "val_cls_f1": round(vm["cls_macro_f1"], 4),
                     "val_cls_acc": round(vm["cls_acc"], 4),
                     "val_sev_f1": round(vm["sev_macro_f1"], 4),
                     "val_sev_acc": round(vm["sev_acc"], 4),
                     "seconds": round(time.time() - t0, 1)})
        print(f"[epoch {ep}/{epochs}] loss={hist[-1]['loss']:.4f} cls_f1={vm['cls_macro_f1']:.4f} "
              f"sev_f1={vm['sev_macro_f1']:.4f} {hist[-1]['seconds']}s", flush=True)
        if score > best:
            best, stale = score, 0
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
        else:
            stale += 1
            if stale >= patience:
                print(f"[train] early stop at epoch {ep}", flush=True)
                break

    model.load_state_dict(best_state)
    test = evaluate(model, dl_te, device, len(classes))
    y, p, s, sp, m = test.pop("y"), test.pop("p"), test.pop("s"), test.pop("sp"), test.pop("m")

    per_class = {}
    prec, rec, f1, support = precision_recall_fscore_support(
        y, p, labels=list(range(len(classes))), zero_division=0)
    for i, c in enumerate(classes):
        per_class[c] = {"precision": round(float(prec[i]), 4), "recall": round(float(rec[i]), 4),
                        "f1": round(float(f1[i]), 4), "support": int(support[i])}
    sev_per = {}
    prec2, rec2, f12, sup2 = precision_recall_fscore_support(
        s[m], sp[m], labels=[0, 1, 2, 3], zero_division=0)
    for i, name in enumerate(SEVERITY_NAMES):
        sev_per[str(i)] = {"name": name, "precision": round(float(prec2[i]), 4),
                           "recall": round(float(rec2[i]), 4), "f1": round(float(f12[i]), 4),
                           "support": int(sup2[i])}
    cm = confusion_matrix(y, p, labels=list(range(len(classes)))).tolist()
    cm_sev = confusion_matrix(s[m], sp[m], labels=[0, 1, 2, 3]).tolist()

    torch.save({"state_dict": best_state, "arch": "resnet18", "classes": classes,
                "class_to_idx": class_to_idx, "severity_classes": [str(i) for i in range(4)],
                "img_size": int(cfg["img_size"]), "model_version": VERSION}, out / "model.pt")
    (out / "classes.json").write_text(json.dumps(
        {"class_order": classes, "class_to_idx": class_to_idx,
         "severity_classes": [{"code": str(i), "name": SEVERITY_NAMES[i]} for i in range(4)]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "severity_classes.json").write_text(json.dumps(
        [{"code": str(i), "name": SEVERITY_NAMES[i]} for i in range(4)],
        ensure_ascii=False, indent=2), encoding="utf-8")
    metrics = {
        "model_version": VERSION, "arch": "resnet18", "img_size": int(cfg["img_size"]),
        "classes": len(classes), "n_train": int(len(meta)),
        "n_val": int(len(ds_va)), "n_test": int(len(y)),
        "test": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in test.items()},
        "per_class": per_class, "severity_per_level": sev_per,
        "confusion": cm, "confusion_labels": classes,
        "severity_confusion": cm_sev,
        "history": hist,
        "config": cfg,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "note": "严重度为 HSV 弱标注父集，不是人工金标准；test 为 dHash 组隔离留出集。",
    }
    (out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    card = {
        "model_version": VERSION,
        "dataset_version": "EW-DATA-20261119-1",
        "classes": classes,
        "train/val/test counts": [int(len(meta)), int(len(ds_va)), int(len(y))],
        "classification metrics": metrics["test"],
        "severity metrics": {k: metrics["test"][k] for k in ("sev_acc", "sev_macro_f1", "sev_n")},
        "confusion matrix path": str(out / "metrics.json"),
        "training config": cfg,
        "known limitations": [
            "严重度为 HSV 弱标注，不是人工标注金标准；",
            "Paddy Doctor 为本地 9 类子集，非官方完整 16,225 张；",
            "榴莲弱严重度无 3 级样本，3 级结论只在榴莲上不可信；",
            "跨来源/跨设备泛化未验证。",
        ],
    }
    (out / "model_card.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[train] test cls_f1={test['cls_macro_f1']:.4f} acc={test['cls_acc']:.4f} "
          f"sev_f1={test['sev_macro_f1']:.4f} -> {out}", flush=True)


if __name__ == "__main__":
    main()
