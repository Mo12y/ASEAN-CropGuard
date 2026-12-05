# -*- coding: utf-8 -*-
"""端到端验收：一张图 → 识别 → 风险 → 告警，产出可复核的 JSON/Markdown。

不启动 Web 服务，直接调模型与风险引擎，确保"链路本身"可跑；
服务端（service.py）复用同一套 Vision/RiskModel。

用法：python -m cropguard.chain --n 3
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pandas as pd
import torch
from PIL import Image
from torchvision import transforms

from . import config
from .risk_runtime import RiskModel
from .taxonomy import label_zh

TF = transforms.Compose([
    transforms.Resize(240), transforms.CenterCrop(224), transforms.ToTensor(),
    transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
])


def load_vision(crop: str, device):
    d = config.MODELS / crop
    m = torch.jit.load(str(d / "model_ts.pt"), map_location=device).eval()
    meta = json.loads((d / "classes.json").read_text(encoding="utf-8"))
    return m, meta


@torch.no_grad()
def infer(model, meta, path: str, device):
    with Image.open(path) as im:
        x = TF(im.convert("RGB")).unsqueeze(0).to(device)
    p = model(x).softmax(1)[0].cpu()
    k = int(p.argmax())
    return meta["class_order"][k], float(p[k])


def run(n_per_crop: int = 2):
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    risk = RiskModel()
    man = pd.read_csv(config.DATA / "manifest.csv")
    results = []
    for crop in ("durian", "rice"):
        model, meta = load_vision(crop, device)
        test = man[(man.crop == crop) & (man.split == "test")].sample(n_per_crop, random_state=7)
        for _, r in test.iterrows():
            t0 = time.time()
            label, conf = infer(model, meta, r.path, device)
            region = "long_an_vn" if crop == "rice" else "can_tho_vn"
            target = label if label in risk.diseases else risk.top_disease(region)
            pred = risk.predict(region, target, det_conf=conf, suppress_alert=label == "healthy")
            results.append({
                "crop": crop, "image": r.path, "true_label": r.label,
                "pred_label": label, "pred_zh": label_zh(crop, label), "conf": round(conf, 4),
                "correct": bool(label == r.label),
                "region": region, "risk_disease": target, "risk_level": pred["level"],
                "risk_probs": pred["probs"], "alert": pred["alert"],
                "evidence": pred["evidence"], "elapsed_ms": int((time.time() - t0) * 1000),
            })

    out_dir = config.REPORTS
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M")
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "device": str(device),
        "vision": {c: json.loads((config.MODELS / c / "metrics.json").read_text(encoding="utf-8"))["test"]
                   for c in ("durian", "rice")},
        "risk": json.loads((config.MODELS / "risk" / "metrics.json").read_text(encoding="utf-8"))["test"],
        "items": results,
    }
    (out_dir / f"E2E_CHAIN_{stamp}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                                     encoding="utf-8")
    lines = ["# 端到端链路验收（采集 → 训练 → 识图 → 预警）", "",
             f"- 时间：{payload['generated_at']}　设备：{payload['device']}",
             f"- 榴莲识别 test：macro-F1 {payload['vision']['durian']['macro_f1']} / acc {payload['vision']['durian']['acc']}",
             f"- 水稻识别 test：macro-F1 {payload['vision']['rice']['macro_f1']} / acc {payload['vision']['rice']['acc']}",
             f"- 风险模型 test：macro-F1 {payload['risk']['macro_f1']} / acc {payload['risk']['acc']}",
             "", "| 作物 | 真值 | 识别 | 置信度 | 风险等级 | 告警 |", "|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['crop']} | {r['true_label']} | {r['pred_label']} | {r['conf']:.3f} | "
                     f"{r['risk_level']} | {'是' if r['alert'] else '否'} |")
    (out_dir / f"E2E_CHAIN_{stamp}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return payload


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=2)
    a = ap.parse_args()
    run(a.n)


if __name__ == "__main__":
    main()
