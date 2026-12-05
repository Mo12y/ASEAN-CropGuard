# -*- coding: utf-8 -*-
"""EW：统一模型留出集评估（独立入口，训练脚本已内置一次测试集评估）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import torch
from torch.utils.data import DataLoader

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from training.ew_dataset import CropGuardDataset, build_transforms  # noqa: E402
from training.ew_model import CropGuardNet  # noqa: E402
from training.ew_train import evaluate  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=str(ROOT / "models_v5" / "unified" / "model.pt"))
    ap.add_argument("--data", default=str(ROOT / "data_v5" / "processed" / "test.parquet"))
    ap.add_argument("--out", default=str(ROOT / "models_v5" / "unified" / "evaluation.json"))
    args = ap.parse_args()
    ck = torch.load(args.model, map_location="cpu", weights_only=False)
    classes = ck["classes"]
    c2i = ck["class_to_idx"]
    model = CropGuardNet(len(classes), pretrained=False)
    model.load_state_dict(ck["state_dict"])
    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model.to(dev).eval()
    ds = CropGuardDataset(args.data, c2i, build_transforms(int(ck.get("img_size", 224)), False))
    dl = DataLoader(ds, batch_size=64, shuffle=False, num_workers=2, pin_memory=True)
    m = evaluate(model, dl, dev, len(classes))
    out = {k: (round(float(v), 4) if isinstance(v, float) else v)
           for k, v in m.items() if k not in ("y", "p", "s", "sp", "m")}
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
