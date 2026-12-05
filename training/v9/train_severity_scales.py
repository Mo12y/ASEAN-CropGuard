# -*- coding: utf-8 -*-
"""Severity heads, one per annotation scale (never merged into one target).

  rice_expert_0_1_3   2,576 expert rice leaves   levels 0 / 1 / 3
  bracol_0_4          1,360 BRACOL coffee leaves levels 0..4
  rocole_rust_1_4       602 RoCoLe rust leaves    levels 1..4

Banana and durian have no published severity scale in this corpus and stay
not_assessable -- no head is trained for them and nothing is imputed.

Metrics per head: balanced accuracy (macro recall), macro-F1, per-level recall,
confusion matrix, ECE before/after temperature scaling.

Outputs: models_v9/severity_v2/<scale>/model.pt | classes.json | calibration.json
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from torch.utils.data import DataLoader

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "training" / "v9"))
from train_unified import DS, build_cache, build_model, ece, infer  # noqa: E402

LABELS = ROOT / "data_v9" / "labels"
OUT = ROOT / "models_v9" / "severity_v2"
SCALES = ["rice_expert_0_1_3", "bracol_0_4", "rocole_rust_1_4"]


def run_scale(scale: str, df: pd.DataFrame, paths: dict, args, device: str) -> dict:
    levels = sorted(df["severity"].dropna().unique())
    classes = [f"level_{int(v)}" for v in levels]
    l2i = {float(v): i for i, v in enumerate(levels)}
    df = df.copy()
    df["y"] = df["severity"].map(l2i)
    tr_df = df[df["split"] == "train"]
    va_df = df[df["split"] == "val"]
    te_df = df[df["split"] == "test"]
    if min(len(tr_df), len(va_df), len(te_df)) == 0:
        raise RuntimeError(f"{scale}: empty split "
                           f"({len(tr_df)}/{len(va_df)}/{len(te_df)})")

    tr = DataLoader(DS(tr_df, paths, classes, True, args.size, label_col="y"),
                    batch_size=args.bs,
                    shuffle=True, num_workers=args.workers, pin_memory=True, drop_last=False)
    va = DataLoader(DS(va_df, paths, classes, False, args.size, label_col="y"),
                    batch_size=128,
                    shuffle=False, num_workers=args.workers)
    te = DataLoader(DS(te_df, paths, classes, False, args.size, label_col="y"),
                    batch_size=128,
                    shuffle=False, num_workers=args.workers)

    model = build_model("resnet18", len(classes)).to(device)
    cnt = Counter(tr_df["y"])
    w = torch.tensor([math.sqrt(max(len(tr_df), 1) / (len(classes) * max(cnt.get(i, 1), 1)))
                      for i in range(len(classes))], dtype=torch.float32, device=device)
    crit = nn.CrossEntropyLoss(weight=w)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    steps = max(1, len(tr)) * args.epochs
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=steps)
    scaler = torch.amp.GradScaler("cuda", enabled=device == "cuda")

    out = OUT / scale
    out.mkdir(parents=True, exist_ok=True)
    best, best_ep, bad, step = -1.0, 0, 0, 0

    def evaluate(loader):
        logits, ys, _ = infer(model, loader, device)
        p = logits.argmax(1).numpy()
        y = ys.numpy()
        recs = [float((p[y == c] == c).mean()) if (y == c).any() else float("nan")
                for c in range(len(classes))]
        f1s = []
        for c in range(len(classes)):
            tp = int(((y == c) & (p == c)).sum())
            fp = int(((y != c) & (p == c)).sum())
            fn = int(((y == c) & (p != c)).sum())
            pr = tp / (tp + fp) if tp + fp else 0.0
            rc = tp / (tp + fn) if tp + fn else 0.0
            f1s.append(2 * pr * rc / (pr + rc) if pr + rc else 0.0)
        ba = float(np.nanmean(recs))
        return logits, ys, p, y, recs, f1s, ba, float(np.mean(f1s))

    for ep in range(1, args.epochs + 1):
        model.train()
        run, seen = 0.0, 0
        for x, y in tr:
            x, y = x.to(device), y.to(device)
            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=device == "cuda"):
                loss = crit(model(x), y)
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()
            if step < steps:
                sched.step()
            step += 1
            run += float(loss.item()) * y.size(0)
            seen += y.size(0)
        _, _, _, _, _, _, ba_v, f1_v = evaluate(va)
        print(f"[{scale}] ep{ep} loss {run/seen:.4f} val_BA {ba_v:.4f} val_F1 {f1_v:.4f}",
              flush=True)
        if ba_v > best:
            best, best_ep, bad = ba_v, ep, 0
            torch.save({"state_dict": model.state_dict(), "classes": classes,
                        "levels": [float(v) for v in levels], "epoch": ep,
                        "val_ba": ba_v, "size": args.size}, out / "model.pt")
        else:
            bad += 1
            if args.patience > 0 and bad >= args.patience:
                break

    ck = torch.load(out / "model.pt", map_location=device, weights_only=False)
    model.load_state_dict(ck["state_dict"])
    logits, ys, p, y, recs, f1s, ba, mf1 = evaluate(te)
    probs = torch.softmax(logits, 1).numpy()
    ece_raw = ece(probs, y)
    best_T, best_nll = 1.0, 1e9
    vlog, vys, _ = infer(model, va, device)
    for T in np.arange(0.5, 4.01, 0.05):
        lp = torch.log_softmax(vlog / float(T), 1)
        nll = float(-lp[torch.arange(len(vys)), vys].mean())
        if nll < best_nll:
            best_nll, best_T = nll, float(T)
    ece_cal = ece(torch.softmax(logits / best_T, 1).numpy(), y)
    cm = pd.crosstab(pd.Series([classes[i] for i in y], name="true"),
                     pd.Series([classes[i] for i in p], name="pred"))

    (out / "classes.json").write_text(json.dumps(
        {"classes": classes, "levels": [float(v) for v in levels],
         "scale": scale, "n_train": len(tr_df), "n_val": len(va_df),
         "n_test": len(te_df)}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "calibration.json").write_text(json.dumps(
        {"temperature": round(best_T, 3), "ece_raw": round(ece_raw, 4),
         "ece_calibrated": round(ece_cal, 4)}, ensure_ascii=False, indent=2),
        encoding="utf-8")

    # torchscript for the service
    model.eval()
    torch.jit.trace(model, torch.randn(1, 3, args.size, args.size, device=device)).save(
        str(out / "model.ts"))

    res = {"scale": scale, "n_train": len(tr_df), "n_val": len(va_df),
           "n_test": len(te_df), "best_epoch": best_ep,
           "balanced_acc": round(ba, 4), "macro_f1": round(mf1, 4),
           "ece_raw": round(ece_raw, 4), "ece_cal": round(ece_cal, 4),
           "temperature": round(best_T, 3),
           "per_level_recall": {classes[i]: (None if np.isnan(recs[i]) else round(recs[i], 4))
                                for i in range(len(classes))},
           "support": {classes[i]: int((y == i).sum()) for i in range(len(classes))}}
    print("RESULT " + json.dumps(res, ensure_ascii=False), flush=True)
    print(cm.to_string(), flush=True)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=15)
    ap.add_argument("--bs", type=int, default=64)
    ap.add_argument("--size", type=int, default=192)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--patience", type=int, default=3,
                    help="连续多少个 epoch 验证 BA 不升就停；<=0 表示不早停")
    args = ap.parse_args()
    torch.manual_seed(20261122)
    device = "cuda" if torch.cuda.is_available() else "cpu"

    lab = pd.read_parquet(LABELS / "final_labels.parquet")
    sev = lab[(lab["severity_status"] == "assessed") & lab["severity_scale"].notna()].copy()
    sev["severity"] = pd.to_numeric(sev["severity"], errors="coerce")
    paths = build_cache(sev, 256, args.workers)
    t0 = time.time()
    results = [run_scale(s, sev[sev["severity_scale"] == s], paths, args, device)
               for s in SCALES]
    print("=" * 70)
    print(pd.DataFrame(results).to_string(index=False))
    print(f"elapsed {time.time()-t0:.0f}s device={device}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
