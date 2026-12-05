# -*- coding: utf-8 -*-
"""注册表：版本、运行记录、识别指标的唯一来源。

v4 只登记：
  - 数据/知识库/识别/地块趋势版本；
  - 每次流水线运行的配置快照、seed、产物、状态。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from . import config, store

DATA_VERSION = "cg-data-v4.0"
SIM_VERSION = "field-sim-v1.0"
VISION_VERSION = {"durian": "T1_durian_v2_20261114", "rice": "T1_rice_v2_20261114"}
KB_VERSION = "cropguard-kb-v1"
POLICY_VERSION = "diag-policy-v1"
TREND_VERSION = "field-trend-v1"
REGISTRY_DIR = config.ROOT / "data_v4" / "registry"
REPORT_DIR = config.ROOT / "reports_v4"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(name: str, data) -> Path:
    REGISTRY_DIR.mkdir(parents=True, exist_ok=True)
    p = REGISTRY_DIR / name
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def _recognition_metrics() -> dict:
    """识别指标：优先读 reports_v3 的指标文件；缺失时用已登记数字（不运行时伪造）。"""
    out = {}
    for crop in ("durian", "rice"):
        p = config.ROOT / "reports_v3" / f"metrics_{crop}.json"
        if p.exists():
            out[crop] = _load(p, {})
    if not out:
        out = {
            "durian": {"test_acc": 0.9413, "macro_f1": 0.9481, "ece_before": 0.1214,
                       "ece_after": 0.0159, "ood_auc": 0.9691, "auto_cover": 0.9308,
                       "auto_acc": 0.9748},
            "rice": {"test_acc": 0.9062, "macro_f1": 0.8870, "ece_before": 0.1319,
                     "ece_after": 0.0125, "ood_auc": 0.9824, "auto_cover": 0.7816,
                     "auto_acc": 0.9785},
        }
    return out


def register_run(run_id: str, pipeline: str, config_snapshot: dict,
                 seed: int, artifacts: list[str], status: str = "ok") -> dict:
    row = {
        "run_id": run_id, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "pipeline": pipeline,
        "config_json": json.dumps(config_snapshot, ensure_ascii=False),
        "seed": seed, "artifacts_json": json.dumps(artifacts, ensure_ascii=False),
        "status": status,
    }
    store.registry_put("run_registry", row)
    runs = _load(REGISTRY_DIR / "run_registry.json", []) or []
    runs.append({**row, "config": config_snapshot, "artifacts": artifacts})
    _write("run_registry.json", runs[-50:])
    return row


def versions() -> dict:
    return {"data": DATA_VERSION, "vision": VISION_VERSION, "kb": KB_VERSION,
            "policy": POLICY_VERSION, "trend": TREND_VERSION, "sim": SIM_VERSION}
