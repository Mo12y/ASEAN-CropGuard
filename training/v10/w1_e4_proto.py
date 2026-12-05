# -*- coding: utf-8 -*-
"""W1-E4b：原型/kNN 分类（支撑"新类注册不重训"）。

用训练特征的类均值当原型，测试样本按余弦相似度取最近原型；
同时给 1-NN 结果作对照。与线性头相比，这类方法加一个新类只需注册一个原型向量。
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
    args = ap.parse_args()

    from sklearn.metrics import accuracy_score, f1_score

    z = np.load(OUT / args.feat, allow_pickle=True)
    X = z["feats"].astype(np.float32)
    y = z["y"]
    split = z["split"]
    tr = split == "train"
    te = split == "test"
    classes = sorted(set(y[tr]))
    Xtr, ytr = X[tr], y[tr]

    # 类原型（L2 归一化后取均值再归一化）
    protos = np.stack([Xtr[ytr == c].mean(0) for c in classes])
    protos /= np.linalg.norm(protos, axis=1, keepdims=True) + 1e-9
    sim = X[te] @ protos.T
    pred_p = np.array(classes)[sim.argmax(1)]

    # 1-NN（10k 训练 × 4.6k 测试，分块算余弦）
    best = np.full(te.sum(), -1.0)
    best_i = np.zeros(te.sum(), dtype=int)
    Xte = X[te]
    for i in range(0, len(Xtr), 2048):
        s = Xte @ Xtr[i:i + 2048].T
        j = s.argmax(1)
        v = s[np.arange(len(Xte)), j]
        upd = v > best
        best[upd] = v[upd]
        best_i[upd] = i + j[upd]
    pred_nn = ytr[best_i]

    out = {
        "experiment": "W1-E4b prototype / 1-NN on frozen features",
        "feature_file": args.feat,
        "test_rows": int(te.sum()),
        "prototype": {"accuracy": round(float(accuracy_score(y[te], pred_p)), 4),
                      "macro_f1": round(float(f1_score(y[te], pred_p, average="macro")), 4)},
        "one_nn": {"accuracy": round(float(accuracy_score(y[te], pred_nn)), 4),
                   "macro_f1": round(float(f1_score(y[te], pred_nn, average="macro")), 4)},
        "note": "原型 = 类内特征均值再 L2 归一化；1-NN 用余弦相似度全量检索。",
    }
    (OUT / "E4_PROTOTYPE.json").write_text(json.dumps(out, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
