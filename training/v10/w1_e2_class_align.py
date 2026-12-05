# -*- coding: utf-8 -*-
"""W1-E2 v2：类条件均值对齐（pseudo-label class-conditional mean alignment）。

比全局 CORAL 更弱的假设：只要求"同一类在源域和目标域的类中心一致"，
不改变协方差、不做全秩重着色。伪标签来自源域分类器的高置信预测（默认 p>=0.7）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "models_v10" / "w1"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--feat", default="E1_dinov2_p800_feat.npz")
    ap.add_argument("--min-n", type=int, default=30)
    ap.add_argument("--min-class-train", type=int, default=20)
    ap.add_argument("--conf", type=float, default=0.7)
    ap.add_argument("--min-pseudo", type=int, default=5)
    args = ap.parse_args()

    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import accuracy_score

    z = np.load(OUT / args.feat, allow_pickle=True)
    X = z["feats"].astype(np.float32)
    y = z["y"]
    src = z["source"]

    rows = []
    for s in sorted(set(src)):
        m = src == s
        if m.sum() < args.min_n:
            continue
        tr, te = ~m, m
        cnt = {}
        for c in y[tr]:
            cnt[c] = cnt.get(c, 0) + 1
        keep = {c for c, k in cnt.items() if k >= args.min_class_train}
        mask = np.array([yy in keep for yy in y[te]])
        if mask.sum() < 10:
            continue

        clf = LogisticRegression(max_iter=3000, C=1.0)
        clf.fit(X[tr], y[tr])
        before = float(accuracy_score(y[te][mask], clf.predict(X[te])[mask]))

        prob = clf.predict_proba(X[te])
        pseudo = clf.classes_[prob.argmax(1)]
        conf = prob.max(1)
        Xt = X[te].copy()
        moved = 0
        for c in clf.classes_:
            sel = (pseudo == c) & (conf >= args.conf)
            if sel.sum() < args.min_pseudo:
                continue
            mu_s = X[tr][y[tr] == c].mean(0)
            mu_t = Xt[sel].mean(0)
            Xt[sel] += (mu_s - mu_t)
            moved += int(sel.sum())
        after = float(accuracy_score(y[te][mask], clf.predict(Xt)[mask]))
        rows.append({"source": str(s), "n_eval": int(mask.sum()), "pseudo_moved": moved,
                     "acc_before": round(before, 4), "acc_after": round(after, 4),
                     "delta": round(after - before, 4)})
        print(f"{s:<18} n={int(mask.sum()):<5} pseudo={moved:<5} "
              f"{before:.3f} -> {after:.3f} ({after - before:+.3f})", flush=True)

    b = [r["acc_before"] for r in rows]
    a = [r["acc_after"] for r in rows]
    payload = {
        "experiment": "W1-E2v2 class-conditional mean alignment",
        "feature_file": args.feat, "conf": args.conf,
        "mean_before": round(float(np.mean(b)), 4),
        "mean_after": round(float(np.mean(a)), 4),
        "mean_delta": round(float(np.mean(a) - np.mean(b)), 4),
        "improved_sources": int(sum(1 for r in rows if r["delta"] > 0)),
        "per_source": rows,
    }
    (OUT / "E2_CLASS_ALIGN.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                             encoding="utf-8")
    print(json.dumps({k: payload[k] for k in ("mean_before", "mean_after", "mean_delta",
                                              "improved_sources")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
