# -*- coding: utf-8 -*-
"""W1-E2：目标域无监督适配（CORAL）在冻结特征上的第一版验证。

设定：源域 = 其余全部来源，目标域 = 留出的那个来源。
只用目标域的**无标签特征**估计均值/协方差（transductive UDA），不碰标签。
对齐后再用源域训练的线性分类器预测，比较对齐前后的准确率。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "models_v10" / "w1"


def sqrtm_psd(c: np.ndarray) -> np.ndarray:
    w, v = np.linalg.eigh(c)
    w = np.clip(w, 1e-8, None)
    return (v * np.sqrt(w)) @ v.T


def invsqrtm_psd(c: np.ndarray) -> np.ndarray:
    w, v = np.linalg.eigh(c)
    w = np.clip(w, 1e-8, None)
    return (v * (1.0 / np.sqrt(w))) @ v.T


def coral(xs: np.ndarray, xt: np.ndarray) -> np.ndarray:
    ms, mt = xs.mean(0), xt.mean(0)
    cs = np.cov(xs, rowvar=False) + 1e-6 * np.eye(xs.shape[1])
    ct = np.cov(xt, rowvar=False) + 1e-6 * np.eye(xt.shape[1])
    return ((xt - mt) @ invsqrtm_psd(ct) @ sqrtm_psd(cs)) + ms


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--feat", default="E1_dinov2_p300_feat.npz")
    ap.add_argument("--min-n", type=int, default=30)
    ap.add_argument("--min-class-train", type=int, default=20)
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
        xt = coral(X[tr], X[te])
        after = float(accuracy_score(y[te][mask], clf.predict(xt)[mask]))
        rows.append({"source": str(s), "n_eval": int(mask.sum()),
                     "acc_before": round(before, 4), "acc_after": round(after, 4),
                     "delta": round(after - before, 4)})
        print(f"{s:<20} n={int(mask.sum()):<5} before={before:.3f} after={after:.3f} "
              f"delta={after - before:+.3f}", flush=True)

    b = [r["acc_before"] for r in rows]
    a = [r["acc_after"] for r in rows]
    payload = {
        "experiment": "W1-E2 CORAL on frozen DINOv2 features",
        "feature_file": args.feat,
        "method": "CORAL：目标域特征白化后用源域协方差重着色，并平移到源域均值；"
                  "只用目标域无标签特征。",
        "mean_before": round(float(np.mean(b)), 4),
        "mean_after": round(float(np.mean(a)), 4),
        "mean_delta": round(float(np.mean(a) - np.mean(b)), 4),
        "improved_sources": int(sum(1 for r in rows if r["delta"] > 0)),
        "per_source": rows,
    }
    (OUT / "E2_CORAL.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    print(json.dumps({k: payload[k] for k in ("mean_before", "mean_after", "mean_delta",
                                              "improved_sources")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
