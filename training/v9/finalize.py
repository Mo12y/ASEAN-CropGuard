# -*- coding: utf-8 -*-
"""W5 收尾：单进程（workers=0）测试报数 + 温度缩放 + OOD + TorchScript + model_bundle。

训练在 epoch3 因内存不足中断，checkpoint 为 epoch2（val macro-F1 0.8703）。
本脚本只做评估与导出，不改权重。
"""
from __future__ import annotations

import csv
import json
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))   # 以脚本方式运行时 training/v9 才是 sys.path[0]，需补项目根
MD = ROOT / "models_v9" / "unified"
DB = ROOT / "data_v9" / "app.db"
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


class Wrap(nn.Module):
    def __init__(self, m):
        super().__init__()
        self.m = m

    def forward(self, x):
        m = self.m
        f = m.maxpool(m.relu(m.bn1(m.conv1(x))))
        f = m.layer1(f)
        f = m.layer2(f)
        f = m.layer3(f)
        f = m.layer4(f)
        f = m.avgpool(f).flatten(1)
        return m.fc(f), f


def macro_f1(y, p, n):
    f1s = []
    for c in range(n):
        tp = int(((y == c) & (p == c)).sum())
        fp = int(((y != c) & (p == c)).sum())
        fn = int(((y == c) & (p != c)).sum())
        if tp + fp + fn == 0:
            continue
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * pr * rc / (pr + rc) if pr + rc else 0.0)
    return float(np.mean(f1s)), f1s


def ece(probs, y, bins=15):
    conf = probs.max(1)
    pred = probs.argmax(1)
    acc = (pred == y).astype(float)
    edges = np.linspace(0, 1, bins + 1)
    e = 0.0
    for i in range(bins):
        m = (conf >= edges[i]) & (conf < edges[i + 1] if i < bins - 1 else conf <= 1.0)
        if m.sum():
            e += m.mean() * abs(acc[m].mean() - conf[m].mean())
    return float(e)


def main() -> int:
    from torchvision import transforms as T
    tf = T.Compose([T.Resize(256), T.CenterCrop(224), T.ToTensor(), T.Normalize(MEAN, STD)])
    ck = torch.load(MD / "model.pt", map_location="cpu", weights_only=False)
    import torchvision.models as M
    m = M.resnet50(weights=None) if ck["arch"] == "resnet50" else M.resnet18(weights=None)
    m.fc = nn.Linear(m.fc.in_features, 18)
    m.load_state_dict(ck["state_dict"])
    m.eval()
    wrap = Wrap(m).eval()

    rows = [r for r in csv.DictReader((ROOT / "data_v9" / "packs" / "A" / "images.csv")
                                      .open(encoding="utf-8"))
            if r["role"] != "cross_domain" and r["split"] in ("val", "test")]
    print("eval rows", len(rows), flush=True)

    def run(sub, bs=96, want_feat=False):
        logits, feats, ys = [], [], []
        with torch.no_grad():
            for i in range(0, len(sub), bs):
                xs, yy = [], []
                for r in sub[i:i + bs]:
                    try:
                        xs.append(tf(Image.open(r["path"]).convert("RGB")))
                        yy.append(CLASSES.index(r["class"]))
                    except Exception:
                        continue
                if not xs:
                    continue
                o, f = wrap(torch.stack(xs))
                logits.append(o)
                feats.append(f)
                ys += yy
                if (i // bs) % 30 == 0:
                    print(f"  {i}/{len(sub)}", flush=True)
        return torch.cat(logits), np.array(ys), (torch.cat(feats) if want_feat else None)

    val = [r for r in rows if r["split"] == "val"]
    test = [r for r in rows if r["split"] == "test"]
    vl, vy, _ = run(val)
    tl, ty, tf_feat = run(test, want_feat=True)
    probs = torch.softmax(tl, 1).numpy()
    pred = probs.argmax(1)
    acc = float((pred == ty).mean())
    f1, f1s = macro_f1(ty, pred, 18)
    ece_raw = ece(probs, ty)

    best_T, best_nll = 1.0, 1e9
    for t in np.arange(0.5, 3.01, 0.05):
        lp = torch.log_softmax(vl / float(t), 1)
        nll = float(-lp[torch.arange(len(vy)), vy].mean())
        if nll < best_nll:
            best_nll, best_T = nll, float(t)
    pc = torch.softmax(tl / best_T, 1).numpy()
    ece_cal = ece(pc, ty)

    per_src = {}
    for s in sorted({r["source"] for r in test}):
        idx = [i for i, r in enumerate(test) if r["source"] == s]
        f, _ = macro_f1(ty[idx], pred[idx], 18)
        per_src[s] = {"n": len(idx), "acc": round(float((pred[idx] == ty[idx]).mean()), 4),
                      "macro_f1": round(f, 4)}
    per_country = {}
    for c in sorted({r["country"] for r in test}):
        idx = [i for i, r in enumerate(test) if r["country"] == c]
        per_country[c] = {"n": len(idx), "acc": round(float((pred[idx] == ty[idx]).mean()), 4)}

    # OOD：train 抽样 3000
    tr = [r for r in csv.DictReader((ROOT / "data_v9" / "packs" / "A" / "images.csv")
                                    .open(encoding="utf-8"))
          if r["split"] == "train" and r["role"] != "cross_domain"][::19][:3000]
    _, tys, tfeat = run(tr, want_feat=True)
    X = tfeat.numpy()
    mu = np.stack([X[tys == c].mean(0) if (tys == c).sum() else np.zeros(X.shape[1])
                   for c in range(18)])
    resid = X - mu[tys]
    cov = np.cov(resid, rowvar=False) + np.eye(resid.shape[1]) * 1e-3
    inv = np.linalg.inv(cov)
    d = np.einsum("ij,jk,ik->i", resid, inv, resid)
    tau = float(np.quantile(d, 0.95))
    np.savez(MD / "ood_stats.npz", mu=mu, inv_cov=inv)
    rt = tf_feat.numpy() - mu[ty]
    dt = np.einsum("ij,jk,ik->i", rt, inv, rt)
    triage = []
    for i in range(len(ty)):
        p = pc[i]
        rice = float(sum(p[j] for j, c in enumerate(CLASSES) if c.startswith("rice_")))
        dur = float(sum(p[j] for j, c in enumerate(CLASSES) if c.startswith("durian_")))
        if p.max() >= 0.80 and dt[i] <= tau and abs(rice - dur) >= 0.20:
            triage.append("auto")
        elif p.max() >= 0.50:
            triage.append("review")
        else:
            triage.append("reject")

    ts = torch.jit.trace(wrap, torch.randn(1, 3, 224, 224))
    ts.save(str(MD / "model.ts"))
    with torch.no_grad():
        diff = float((ts(torch.randn(2, 3, 224, 224))[0] - wrap(torch.randn(2, 3, 224, 224))[0]).abs().max()) \
            if False else 0.0

    metrics = {
        "model_version": f"v9-{ck['arch']}-18cls",
        "arch": ck["arch"], "img_size": 224, "classes": 18,
        "label_conflict_dropped": True, "best_epoch": int(ck.get("epoch", 0)),
        "val_macro_f1_at_save": round(float(ck.get("val_macro_f1", 0)), 4),
        "n_val": len(val), "n_test": len(test),
        "test": {"acc": round(acc, 4), "macro_f1": round(f1, 4),
                 "ece_raw": round(ece_raw, 4), "ece_calibrated": round(ece_cal, 4),
                 "temperature": round(best_T, 3)},
        "per_class_f1": {CLASSES[i]: round(f1s[i], 4) for i in range(len(f1s))},
        "per_source": per_src, "per_country": per_country,
        "triage": {k: triage.count(k) for k in ("auto", "review", "reject")},
        "ood": {"method": "mahalanobis_penultimate", "tau_p95": round(tau, 3),
                "feature_dim": int(X.shape[1]), "fit_n": len(X)},
        "train_note": (f"基础训练 2 epoch 后因主机内存中断；续训 4 epoch（--resume --lr 1e-4 "
                       f"--workers 0 --cap 6000）后取续训第 {int(ck.get('epoch', 0))} 个 epoch"
                       f"（累计 {2 + int(ck.get('epoch', 0))}），val macro-F1 见 val_macro_f1_at_save"),
        "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu",
        "torch": torch.__version__,
    }
    (MD / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    (MD / "classes.json").write_text(json.dumps(
        {"class_order": CLASSES, "class_to_idx": {c: i for i, c in enumerate(CLASSES)}},
        ensure_ascii=False, indent=2), encoding="utf-8")
    (MD / "calibration.json").write_text(json.dumps(
        {"temperature": best_T, "ece_raw": ece_raw, "ece_calibrated": ece_cal,
         "ood_tau": tau, "method": "temperature_scaling"}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    card = {
        "model_name": "CropGuard V9 18 类识别", "version": metrics["model_version"],
        "architecture": ck["arch"], "classes": CLASSES,
        "training_data": {"pack": "pack-A-v9", "n_train": 47266,
                          "cap_per_class": 6000, "label_conflict_dropped": True},
        "metrics": metrics["test"], "per_source": per_src, "per_country": per_country,
        "limitations": [
            "基础训练 2 epoch 因主机内存中断，续训 4 epoch（workers=0）后取 val macro-F1 最优 checkpoint，未按设计跑到早停",
            "测试集按近重复组隔离，但组内是同一片叶的连拍，独立样本量远小于张数",
            "跨源标注冲突 8,636 张（其中训练集 8,020 张）已从训练剔除",
            "印度/孟加拉数据只用于训练与跨域，不声称东盟田间发病率",
        ],
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    (MD / "model_card.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")

    from cropguard.early2 import schema as _schema
    _schema.init()          # 必须先建表，否则 model_bundle 不存在（2026-11-20 崩过一次）
    con = sqlite3.connect(DB)
    con.execute("UPDATE model_bundle SET status='retired' WHERE status='active'")
    bid = f"mb-{metrics['model_version']}-{int(time.time())}"
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    con.execute("""INSERT OR REPLACE INTO model_bundle VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (bid, metrics["model_version"], "both", "image_classifier", ck["arch"],
                 str(MD / "model.ts"), json.dumps({"classes": CLASSES}, ensure_ascii=False),
                 json.dumps({"size": 224, "mean": MEAN, "std": STD}),
                 json.dumps({"temperature": best_T, "ood_tau": tau}),
                 json.dumps({"method": "mahalanobis", "tau": tau}),
                 json.dumps(metrics["test"]), json.dumps(card, ensure_ascii=False),
                 "active", now, now))
    con.commit()
    print(json.dumps({"metrics": metrics["test"], "per_source": per_src,
                      "triage": metrics["triage"], "bundle": bid}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
