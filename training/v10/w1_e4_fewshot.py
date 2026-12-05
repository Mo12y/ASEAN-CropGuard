# -*- coding: utf-8 -*-
"""W1-E4：少样本/新类注册曲线（用已缓存的冻结特征）。

对每个类只取 k 张训练样本（k = 5/10/20/50/100），训练线性头，在完整测试集上评估。
用途：新病害上线时需要多少标注才能达到可用水平。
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
    ap.add_argument("--shots", default="5,10,20,50,100")
    ap.add_argument("--repeats", type=int, default=3)
    args = ap.parse_args()

    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import accuracy_score, f1_score

    z = np.load(OUT / args.feat, allow_pickle=True)
    X = z["feats"].astype(np.float32)
    y = z["y"]
    split = z["split"]
    tr_all = np.where(split == "train")[0]
    te = np.where(split == "test")[0]
    rng = np.random.default_rng(42)

    curve = []
    for k in [int(s) for s in args.shots.split(",")]:
        accs, f1s = [], []
        for rep in range(args.repeats):
            idx = []
            for c in sorted(set(y)):
                cand = tr_all[y[tr_all] == c]
                if len(cand) == 0:
                    continue
                take = min(k, len(cand))
                idx.extend(rng.choice(cand, size=take, replace=False).tolist())
            idx = np.array(idx)
            clf = LogisticRegression(max_iter=3000, C=1.0)
            clf.fit(X[idx], y[idx])
            pred = clf.predict(X[te])
            accs.append(accuracy_score(y[te], pred))
            f1s.append(f1_score(y[te], pred, average="macro"))
        curve.append({"shots_per_class": k,
                      "train_rows": int(len(set(y)) * k),
                      "accuracy": round(float(np.mean(accs)), 4),
                      "accuracy_std": round(float(np.std(accs)), 4),
                      "macro_f1": round(float(np.mean(f1s)), 4)})
        print(curve[-1], flush=True)

    payload = {"experiment": "W1-E4 few-shot curve (frozen DINOv2 + linear)",
               "feature_file": args.feat, "repeats": args.repeats,
               "test_rows": int(len(te)), "curve": curve,
               "note": "每类 k 张训练，重复 3 次取均值；测试集固定为完整 test 划分。"}
    (OUT / "E4_FEWSHOT.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
