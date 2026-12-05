# -*- coding: utf-8 -*-
"""W5 导出：TorchScript（logits+features）+ Mahalanobis 统计 + 模型卡 + model_bundle 注册。

用法：
  python training/v9/export.py --activate        # 导出并置 active（旧 active 变 retired）
  python training/v9/export.py --rollback        # 回滚到上一个 retired
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sqlite3
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = ROOT / "models_v9" / "unified"
DB = ROOT / "data_v9" / "app.db"
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
CLASSES = json.loads((MODEL_DIR / "classes.json").read_text(encoding="utf-8"))["class_order"]


class Wrap(nn.Module):
    """TorchScript 导出用：同时返回 logits 与倒数第二层特征（OOD 需要）。"""

    def __init__(self, m: nn.Module) -> None:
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


def build(arch: str) -> nn.Module:
    import torchvision.models as M
    m = M.resnet50(weights=None) if arch == "resnet50" else M.resnet18(weights=None)
    m.fc = nn.Linear(m.fc.in_features, len(CLASSES))
    return m


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--activate", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ap.add_argument("--sample", type=int, default=4000)
    args = ap.parse_args()

    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.executescript((ROOT / "cropguard" / "early2" / "schema.py").read_text(encoding="utf-8")
                      .split('DDL = """')[1].split('"""')[0])

    if args.rollback:
        cur = con.execute("SELECT * FROM model_bundle WHERE status='active'").fetchone()
        prev = con.execute("SELECT * FROM model_bundle WHERE status='retired' "
                           "ORDER BY activated_at DESC LIMIT 1").fetchone()
        if not prev:
            print(json.dumps({"rollback": False, "reason": "没有 retired 版本"}))
            return 1
        con.execute("UPDATE model_bundle SET status='retired' WHERE model_bundle_id=?",
                    (cur["model_bundle_id"],))
        con.execute("UPDATE model_bundle SET status='active', activated_at=? WHERE model_bundle_id=?",
                    (time.strftime("%Y-%m-%dT%H:%M:%S"), prev["model_bundle_id"]))
        con.commit()
        print(json.dumps({"rollback": True, "from": cur["model_bundle_id"],
                          "to": prev["model_bundle_id"]}, ensure_ascii=False))
        return 0

    ck = torch.load(MODEL_DIR / "model.pt", map_location="cpu", weights_only=False)
    model = build(ck["arch"])
    model.load_state_dict(ck["state_dict"])
    model.eval()

    wrap = Wrap(model).eval()
    example = torch.randn(1, 3, 224, 224)
    ts = torch.jit.trace(wrap, example)
    ts.save(str(MODEL_DIR / "model.ts"))
    # 一致性自检
    with torch.no_grad():
        a = torch.softmax(wrap(example)[0], 1)
        b = torch.softmax(ts(example)[0], 1)
    max_diff = float((a - b).abs().max())

    # Mahalanobis：训练集抽样
    from torchvision import transforms as T
    from PIL import Image
    tf = T.Compose([T.Resize(256), T.CenterCrop(224), T.ToTensor(), T.Normalize(MEAN, STD)])
    rows = [r for r in csv.DictReader((ROOT / "data_v9" / "packs" / "A" / "images.csv")
                                      .open(encoding="utf-8"))
            if r["split"] == "train" and r["role"] != "cross_domain"][::7][:args.sample]
    feats, ys = [], []
    with torch.no_grad():
        for i in range(0, len(rows), 64):
            batch = rows[i:i + 64]
            xs = []
            ok = []
            for r in batch:
                try:
                    xs.append(tf(Image.open(r["path"]).convert("RGB")))
                    ok.append(r)
                except Exception:
                    continue
            if not xs:
                continue
            _, f = ts(torch.stack(xs))
            feats.append(f.numpy())
            ys += [CLASSES.index(r["class"]) for r in ok]
    X = np.concatenate(feats)
    y = np.array(ys)
    mu = np.stack([X[y == c].mean(0) if (y == c).sum() else np.zeros(X.shape[1])
                   for c in range(len(CLASSES))])
    resid = X - mu[y]
    cov = np.cov(resid, rowvar=False) + np.eye(resid.shape[1]) * 1e-3
    inv = np.linalg.inv(cov)
    d = np.einsum("ij,jk,ik->i", resid, inv, resid)
    tau = float(np.quantile(d, 0.95))
    np.savez(MODEL_DIR / "ood_stats.npz", mu=mu, inv_cov=inv)

    cal_path = MODEL_DIR / "calibration.json"
    cal = json.loads(cal_path.read_text(encoding="utf-8")) if cal_path.exists() else {}
    cal.update({"ood_tau": tau, "ood_method": "mahalanobis_penultimate",
                "ood_fit_n": int(len(X)), "tau_rule": "p95 of train in-distribution"})
    cal_path.write_text(json.dumps(cal, ensure_ascii=False, indent=2), encoding="utf-8")

    metrics = json.loads((MODEL_DIR / "metrics.json").read_text(encoding="utf-8"))
    card = {
        "model_name": "CropGuard V9 18 类识别",
        "version": metrics["model_version"],
        "architecture": ck["arch"],
        "classes": CLASSES,
        "training_data": {"pack": "pack-A-v9", "n_train": metrics["n_train"],
                          "label_conflict_dropped": metrics.get("label_conflict_dropped"),
                          "note": "跨源标注冲突（label_conflict=1）默认不入训练"},
        "metrics": metrics["test"],
        "per_source": metrics["per_source"],
        "per_country": metrics["per_country"],
        "limitations": [
            "同域测试集按近重复组隔离，但组内是同一片叶的连拍，独立样本量远小于张数",
            "印度/孟加拉数据只用于训练与跨域，不声称东盟田间发病率",
            "严重度不由本模型发布（见 severity 模型与 LAD 标定）",
        ],
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "torchscript_parity_max_abs_diff": max_diff,
    }
    (MODEL_DIR / "model_card.json").write_text(json.dumps(card, ensure_ascii=False, indent=2),
                                               encoding="utf-8")

    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    bid = f"mb-{metrics['model_version']}-{int(time.time())}"
    if args.activate:
        con.execute("UPDATE model_bundle SET status='retired' WHERE status='active'")
    con.execute("""INSERT OR REPLACE INTO model_bundle(model_bundle_id,version,crop,model_type,
        architecture,weights_path,class_mapping_json,preprocessing_json,calibration_json,
        ood_json,metrics_json,model_card_json,status,created_at,activated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (bid, metrics["model_version"], "both", "image_multitask", ck["arch"],
                 str(MODEL_DIR / "model.ts"),
                 json.dumps({"classes": CLASSES}, ensure_ascii=False),
                 json.dumps({"size": 224, "mean": MEAN, "std": STD}, ensure_ascii=False),
                 json.dumps(cal, ensure_ascii=False),
                 json.dumps({"tau": tau, "method": "mahalanobis"}, ensure_ascii=False),
                 json.dumps(metrics["test"], ensure_ascii=False),
                 json.dumps(card, ensure_ascii=False),
                 "active" if args.activate else "candidate", now,
                 now if args.activate else None))
    con.commit()
    print(json.dumps({"model_bundle_id": bid, "status": "active" if args.activate else "candidate",
                      "torchscript_parity": max_diff, "ood_tau": tau,
                      "test": metrics["test"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
