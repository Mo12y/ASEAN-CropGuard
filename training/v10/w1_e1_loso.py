# -*- coding: utf-8 -*-
"""W1-E1b：跨来源泛化（leave-one-source-out）。

复用 E1 缓存的特征（models_v10/w1/E1_*_feat.npz），不再做前向。
对每个来源 S：用其余全部来源训练线性分类器，在 S 上测试；
同时给出"同源"基线（用 S 自己的 train 划分训练、test 划分测试），
两者之差就是该来源的域偏移代价（domain gap）。

评估只在"其余来源有 >=20 个样本"的类上做：否则低分来自类缺失（例如榴莲只出现在
durian_v5），不能算作域偏移。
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
    ap.add_argument("--min-n", type=int, default=30)
    ap.add_argument("--min-class-train", type=int, default=20)
    args = ap.parse_args()

    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import accuracy_score, f1_score

    z = np.load(OUT / args.feat, allow_pickle=True)
    X = z["feats"].astype(np.float32)
    y = z["y"]
    src = z["source"]
    split = z["split"]

    rows = []
    for s in sorted(set(src)):
        m = src == s
        n = int(m.sum())
        if n < args.min_n:
            continue
        tr, te = ~m, m
        cnt = {}
        for c in y[tr]:
            cnt[c] = cnt.get(c, 0) + 1
        keep = {c for c, k in cnt.items() if k >= args.min_class_train}
        mask = np.array([yy in keep for yy in y[te]])
        clf = LogisticRegression(max_iter=3000, C=1.0)
        clf.fit(X[tr], y[tr])
        pred = clf.predict(X[te])
        if mask.sum() >= 10:
            ood_acc = float(accuracy_score(y[te][mask], pred[mask]))
            ood_f1 = float(f1_score(y[te][mask], pred[mask], average="macro"))
        else:
            ood_acc = ood_f1 = float("nan")

        tr_in = m & (split == "train")
        te_in = m & (split == "test")
        in_acc = in_f1 = float("nan")
        if tr_in.sum() >= 20 and te_in.sum() >= 10:
            clf2 = LogisticRegression(max_iter=3000, C=1.0)
            clf2.fit(X[tr_in], y[tr_in])
            p2 = clf2.predict(X[te_in])
            in_acc = float(accuracy_score(y[te_in], p2))
            in_f1 = float(f1_score(y[te_in], p2, average="macro"))

        rows.append({
            "source": str(s), "n": n, "n_eval_ood": int(mask.sum()),
            "out_of_domain_acc": None if np.isnan(ood_acc) else round(ood_acc, 4),
            "out_of_domain_macro_f1": None if np.isnan(ood_f1) else round(ood_f1, 4),
            "in_domain_acc": None if np.isnan(in_acc) else round(in_acc, 4),
            "in_domain_macro_f1": None if np.isnan(in_f1) else round(in_f1, 4),
            "domain_gap_acc": None if (np.isnan(in_acc) or np.isnan(ood_acc))
            else round(in_acc - ood_acc, 4),
        })
        print(f"{s:<20} n={n:<5} ood={ood_acc:.3f} ind={in_acc:.3f}", flush=True)

    def mean(key):
        v = [r[key] for r in rows if r[key] is not None]
        return round(float(np.mean(v)), 4) if v else None

    payload = {
        "experiment": "W1-E1b leave-one-source-out",
        "feature_file": args.feat,
        "sources_evaluated": len(rows),
        "mean_out_of_domain_acc": mean("out_of_domain_acc"),
        "worst_out_of_domain_acc": None if not [r for r in rows if r["out_of_domain_acc"] is not None]
        else round(float(min(r["out_of_domain_acc"] for r in rows if r["out_of_domain_acc"] is not None)), 4),
        "mean_in_domain_acc": mean("in_domain_acc"),
        "mean_domain_gap_acc": mean("domain_gap_acc"),
        "per_source": rows,
        "note": "域外：其余来源全量训练，只评估其余来源样本数>=%d 的类（排除类缺失）；"
                "同源：本来源 train→test。" % args.min_class_train,
    }
    (OUT / "E1_LOSO.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    print(json.dumps({k: payload[k] for k in ("mean_out_of_domain_acc", "mean_in_domain_acc",
                                              "mean_domain_gap_acc")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
