# -*- coding: utf-8 -*-
"""S1 元数据补齐：给阶段一各实验 metrics.json 加上版本/配置字段（只加键，不改数值）。"""
from __future__ import annotations

import json
from pathlib import Path

from . import config

ROOT = config.ROOT / "models_v3"
DATA_V = "v2.0-20261114"
MODEL_V = {"durian": "T1_durian_v2_20261114", "rice": "T1_rice_v2_20261114"}
RISK_V = "RF150_v2_20261114"

FILES = {
    "calib/durian/metrics.json": {"stage": "S1-2", "crop": "durian", "config": {"loss": "CE", "arch": "resnet18", "T_fit": "val"}},
    "calib/rice/metrics.json": {"stage": "S1-2", "crop": "rice", "config": {"loss": "CE", "arch": "resnet18", "T_fit": "val"}},
    "ood/durian/metrics.json": {"stage": "S1-3", "crop": "durian", "config": {"quantile": 99.0, "normalize": "auto"}},
    "ood/rice/metrics.json": {"stage": "S1-3", "crop": "rice", "config": {"quantile": 99.0, "train_cap": 8000}},
    "triage/durian/metrics.json": {"stage": "S1-4", "crop": "durian", "config": {"min_auto_acc": 0.98, "max_reject": 0.10}},
    "triage/rice/metrics.json": {"stage": "S1-4", "crop": "rice", "config": {"min_auto_acc": 0.98, "max_reject": 0.10}},
    "risk_experiments/metrics.json": {"stage": "S1-5", "config": {"models": "LR/RF/GBDT/SparkRF + baselines"}},
    "risk_clim/metrics.json": {"stage": "S1-5b", "config": {"add_feature": "clim_rate", "trees": 150, "depth": 6}},
    "eval_service/durian/metrics.json": {"stage": "S1-1", "crop": "durian", "config": {"pipeline": "origin"}},
    "eval_service/rice/metrics.json": {"stage": "S1-1", "crop": "rice", "config": {"pipeline": "origin"}},
    "arch_compare/durian/eval/metrics.json": {"stage": "S1-7", "crop": "durian", "config": {"arch": "resnet50", "epochs": 5, "batch": 64}},
    "loss_compare/durian/eval/metrics.json": {"stage": "S1-7", "crop": "durian", "config": {"loss": "focal", "gamma": 2.0, "epochs": 8}},
    "spark_parity/metrics.json": {"stage": "S1-4", "config": {"reruns": 2, "seed": 42}},
}


def main():
    for rel, extra in FILES.items():
        p = ROOT / rel
        if not p.exists():
            print("missing", rel)
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        crop = extra.get("crop")
        d.setdefault("experiment_id", rel.split("/")[0] + ":" + extra["stage"])
        d.setdefault("data_version", DATA_V)
        d.setdefault("model_version", MODEL_V.get(crop, RISK_V))
        d.setdefault("config", extra["config"])
        d.setdefault("baseline_reference", "artifacts/baseline_v2_20261114/BASELINE.md")
        p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        print("annotated", rel)
    print("[meta] done")


if __name__ == "__main__":
    main()
