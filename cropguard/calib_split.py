# -*- coding: utf-8 -*-
"""阶段一 S1-1 配套：把 val 按近重复组分半，量化"用选型 val 拟合温度"的乐观偏差。

输入：models_v3/calib/<crop>/logits_val.npz（与 manifest 的 val 行顺序一致）
输出：models_v3/calib_half/<crop>/metrics.json

做法：
  - val 组按 group id 排序后交替分到 A/B 两半（组级隔离，不拆组）；
  - T_A 在 A 上拟合、T_B 在 B 上拟合、T_full 在全 val 上拟合；
  - 分别用三者校准 test，比较 ECE/NLL/Brier，差值即"选型集复用"的偏差量级。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import config
from .calibration import ece, fit_temperature, nll, brier, softmax

OUT = config.ROOT / "models_v3" / "calib_half"


def metrics(probs, y):
    pred = probs.argmax(1)
    return {
        "n": int(len(y)), "acc": round(float((pred == y).mean()), 4),
        "ece15": round(ece(probs, y, 15), 4), "ece10": round(ece(probs, y, 10), 4),
        "nll": round(nll(probs, y), 4), "brier": round(brier(probs, y), 4),
    }


def run(crop: str):
    man = pd.read_csv(config.DATA / "manifest.csv")
    df = man[(man.crop == crop) & (man.split == "val")].reset_index(drop=True)
    if crop == "durian":
        df = df[~df.label.isin({"leaf_rot", "root_disease"})].reset_index(drop=True)
    zv = np.load(config.ROOT / "models_v3" / "calib" / crop / "logits_val.npz")
    zt = np.load(config.ROOT / "models_v3" / "calib" / crop / "logits_test.npz")
    Zv, yv = zv["logits"], zv["y"]
    Zt, yt = zt["logits"], zt["y"]
    if len(df) != len(yv):
        raise RuntimeError(f"行数不一致: manifest {len(df)} vs logits {len(yv)}")

    groups = sorted(df["group"].unique())
    half = set(groups[::2])                       # 交替分组，组不拆
    mask = df["group"].isin(half).to_numpy()
    print(f"[{crop}] val {len(df)} 行，{len(groups)} 组；A={mask.sum()} 行 / B={(~mask).sum()} 行")

    T_full = fit_temperature(Zv, yv)
    T_a = fit_temperature(Zv[mask], yv[mask])
    T_b = fit_temperature(Zv[~mask], yv[~mask])
    res = {
        "crop": crop,
        "n_val": int(len(yv)), "n_test": int(len(yt)),
        "n_groups": int(len(groups)),
        "split_rows": {"A": int(mask.sum()), "B": int((~mask).sum())},
        "temperature": {"full_val": round(T_full, 6), "A": round(T_a, 6), "B": round(T_b, 6)},
        "val": {"raw": metrics(softmax(Zv), yv),
                "calibrated_full": metrics(softmax(Zv / T_full), yv),
                "A_on_A": metrics(softmax(Zv[mask] / T_a), yv[mask]),
                "B_on_B": metrics(softmax(Zv[~mask] / T_b), yv[~mask])},
        "test": {"raw": metrics(softmax(Zt), yt),
                 "with_full_val_T": metrics(softmax(Zt / T_full), yt),
                 "with_A_T": metrics(softmax(Zt / T_a), yt),
                 "with_B_T": metrics(softmax(Zt / T_b), yt)},
        "note": "原图管线 logits；A/B 为组级交替划分；T 差异与 test ECE 差异反映选型集复用的敏感度。",
    }
    d = OUT / crop
    d.mkdir(parents=True, exist_ok=True)
    (d / "metrics.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res["temperature"], ensure_ascii=False))
    print(json.dumps(res["test"], ensure_ascii=False, indent=1))
    return res


if __name__ == "__main__":
    import sys
    run(sys.argv[1] if len(sys.argv) > 1 else "durian")
