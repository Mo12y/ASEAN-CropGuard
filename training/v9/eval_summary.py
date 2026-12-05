# -*- coding: utf-8 -*-
"""Print the headline test metrics of the trained v9 recognition model.

The training run prints them but deliberately writes no metrics.json; this
script re-derives the same numbers from the saved checkpoint so they can be
quoted (and re-checked) without retraining.

Run: D:/DSH/thesis/.venv_gpu/Scripts/python.exe training/v9/eval_summary.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "training" / "v9"))
from train_unified import DS, build_cache, build_model, ece, features_of, infer  # noqa: E402

LABELS = ROOT / "data_v9" / "labels"


def main() -> int:
    out = ROOT / "models_v9" / "unified_v2"
    ck = torch.load(out / "model.pt", map_location="cpu", weights_only=False)
    classes = ck["classes"]
    cal = json.loads((out / "calibration.json").read_text(encoding="utf-8"))
    T = float(cal["temperature"])
    model = build_model(ck.get("arch", "resnet18"), len(classes))
    model.load_state_dict(ck["state_dict"])
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model.to(device).eval()

    lab = pd.read_parquet(LABELS / "final_labels.parquet")
    lab = lab[lab["split"].isin(["train", "val", "test"])]
    test = lab[lab["split"] == "test"].reset_index(drop=True)
    xd = test[test["class"].str.startswith("xd_")].reset_index(drop=True)
    test = test[~test["class"].str.startswith("xd_")].reset_index(drop=True)
    paths = build_cache(pd.concat([test, xd]), 256, 4)
    from torch.utils.data import DataLoader
    tl = DataLoader(DS(test, paths, classes, False, 192), batch_size=256,
                    shuffle=False, num_workers=4)
    logits, ys, feats = infer(model, tl, device, want_feat=True)
    probs = torch.softmax(logits / T, 1).numpy()
    y = ys.numpy()
    p = probs.argmax(1)
    acc = float((p == y).mean())
    f1s = []
    for c in range(len(classes)):
        tp = int(((y == c) & (p == c)).sum())
        fp = int(((y != c) & (p == c)).sum())
        fn = int(((y == c) & (p != c)).sum())
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * pr * rc / (pr + rc) if pr + rc else 0.0)
    macro_f1 = float(np.mean(f1s))

    tau = float(cal.get("ood_tau", 1e9))
    ood_path = out / "ood.npz"
    triage = {"auto": 0, "review": 0, "reject": 0}
    if ood_path.exists():
        z = np.load(ood_path)
        mu, inv, tau = z["mu"], z["inv"], float(z["tau"])
        r = feats.numpy() - mu[p]
        dist = np.einsum("ij,jk,ik->i", r, inv, r)
        for i in range(len(y)):
            conf = float(probs[i].max())
            if conf >= 0.80 and dist[i] <= tau:
                triage["auto"] += 1
            elif conf >= 0.50:
                triage["review"] += 1
            else:
                triage["reject"] += 1
        ood_rate = float((dist > tau).mean())
    else:
        ood_rate = None
        for i in range(len(y)):
            conf = float(probs[i].max())
            triage["auto" if conf >= 0.8 else "review" if conf >= 0.5 else "reject"] += 1

    xd_stats = None
    if len(xd):
        ol = DataLoader(DS(xd, paths, classes, False, 192), batch_size=256,
                        shuffle=False, num_workers=4)
        olog, _, ofeat = infer(model, ol, device, want_feat=True)
        oprobs = torch.softmax(olog / T, 1).numpy()
        if ood_path.exists():
            r = ofeat.numpy() - mu[oprobs.argmax(1)]
            od = np.einsum("ij,jk,ik->i", r, inv, r)
            rate = float((od > tau).mean())
        else:
            rate = None
        xd_stats = {"n": len(xd), "ood_reject_rate": rate,
                    "mean_max_prob": round(float(oprobs.max(1).mean()), 4)}

    print(json.dumps({
        "classes": len(classes), "test_rows": len(test),
        "test_acc": round(acc, 4), "test_macro_f1": round(macro_f1, 4),
        "ece_raw": cal.get("ece_raw"), "ece_calibrated": cal.get("ece_calibrated"),
        "temperature": T, "best_epoch": ck.get("epoch"),
        "val_macro_f1_at_save": ck.get("val_macro_f1"),
        "ood_tau": round(tau, 3), "ood_rate_test": None if ood_rate is None else round(ood_rate, 4),
        "triage": triage, "cross_domain": xd_stats,
        "worst_classes": sorted(
            [(classes[i], round(f1s[i], 3)) for i in range(len(classes))
             if (y == i).sum() >= 5], key=lambda t: t[1])[:8],
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
