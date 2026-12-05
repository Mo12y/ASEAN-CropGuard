# -*- coding: utf-8 -*-
"""W1-E3：开集拒识（leave-one-class-out），两种打分对比。

1) energy：线性分类器 logits 的 -logsumexp（常见基线，但对线性头偏乐观）；
2) Mahalanobis：在训练特征上按类估计均值、共享协方差，取到最近类中心的马氏距离。

每次留出一个类当"未知病害"，其余 17 类训练；AUROC 衡量未知 vs 已知的可分性。
随机猜 0.5。特征冻结，因此这是开集能力的下限。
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
    ap.add_argument("--feat", default="E1_dinov2_p300_feat.npz")
    args = ap.parse_args()

    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score

    z = np.load(OUT / args.feat, allow_pickle=True)
    X = z["feats"].astype(np.float32)
    y = z["y"]
    split = z["split"]
    tr_all = split == "train"

    rows = []
    for cls in sorted(set(y)):
        tr = tr_all & (y != cls)
        te_known = (~tr_all) & (y != cls)
        te_unknown = y == cls

        clf = LogisticRegression(max_iter=3000, C=1.0)
        clf.fit(X[tr], y[tr])
        ek = -np.logaddexp.reduce(clf.decision_function(X[te_known]), axis=1)
        eu = -np.logaddexp.reduce(clf.decision_function(X[te_unknown]), axis=1)
        auroc_e = float(roc_auc_score([0] * len(ek) + [1] * len(eu), list(ek) + list(eu)))

        # Mahalanobis：共享协方差（收缩），类中心取训练均值
        classes = sorted(set(y[tr]))
        mus = np.stack([X[tr & (y == c)].mean(0) for c in classes])
        d = X[tr] - mus[[classes.index(c) for c in y[tr]]]
        cov = np.cov(d, rowvar=False) + 1e-3 * np.eye(X.shape[1])
        prec = np.linalg.inv(cov)

        def min_dist(xb: np.ndarray) -> np.ndarray:
            out = np.empty(len(xb))
            for i, x in enumerate(xb):
                diff = mus - x
                out[i] = np.min(np.einsum("ij,jk,ik->i", diff, prec, diff))
            return out

        dk = min_dist(X[te_known])
        du = min_dist(X[te_unknown])
        # 距离越小越"已知"，AUROC 用 -d
        auroc_m = float(roc_auc_score([0] * len(dk) + [1] * len(du), list(-dk) + list(-du)))

        rows.append({"held_out_class": str(cls), "n_known": int(len(dk)),
                     "n_unknown": int(len(du)),
                     "auroc_energy": round(auroc_e, 4),
                     "auroc_mahalanobis": round(auroc_m, 4)})
        print(f"{cls:<40} energy={auroc_e:.3f} mahal={auroc_m:.3f}", flush=True)

    e = [r["auroc_energy"] for r in rows]
    m = [r["auroc_mahalanobis"] for r in rows]
    payload = {
        "experiment": "W1-E3 open-set leave-one-class-out",
        "feature_file": args.feat,
        "mean_auroc_energy": round(float(np.mean(e)), 4),
        "mean_auroc_mahalanobis": round(float(np.mean(m)), 4),
        "min_auroc_energy": round(float(np.min(e)), 4),
        "min_auroc_mahalanobis": round(float(np.min(m)), 4),
        "classes": len(rows),
        "per_class": rows,
        "note": "17 类训练、第 18 类不可见；特征冻结。Mahalanobis 用共享协方差 + 1e-3 收缩。",
    }
    (OUT / "E3_OPEN_SET.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    print(json.dumps({k: payload[k] for k in ("mean_auroc_energy", "mean_auroc_mahalanobis")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
