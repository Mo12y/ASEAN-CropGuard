# -*- coding: utf-8 -*-
"""阶段一 S1-4：auto / review / reject 分诊阈值重定。

输入（全部来自服务管线）：
  - models_v3/calib/<crop>/logits_{val,test}.npz（已落盘，含标签）
  - models_v3/calib/<crop>/temperature.json（T）
  - models_v3/ood/<crop>/distances.npz（val/test/ood 的 Mahalanobis 距离）

规则：
  reject  if dist > ood_thr  or  conf < reject_conf
  review  if not reject and conf < auto_conf
  auto    otherwise

选阈值：在 val 上最大化 auto 覆盖率，约束 auto 准确率 ≥ 0.98、总拒识率 ≤ 0.10。
产物：models_v3/triage/<crop>/thresholds.json + metrics.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from . import config
from .calibration import softmax

OUT = config.ROOT / "models_v3" / "triage"
QGRID = [95.0, 97.0, 98.0, 99.0, 99.5]
RG = np.round(np.arange(0.20, 0.71, 0.02), 2)
AG = np.round(np.arange(0.50, 0.99, 0.02), 2)


def run(crop: str, min_auto_acc: float = 0.98, max_reject: float = 0.10):
    cal = config.ROOT / "models_v3" / "calib" / crop
    T = json.loads((cal / "temperature.json").read_text(encoding="utf-8"))["temperature"]
    zv = np.load(cal / "logits_val.npz"); zt = np.load(cal / "logits_test.npz")
    dv = np.load(config.ROOT / "models_v3" / "ood" / crop / "distances.npz")
    pv, yv = softmax(zv["logits"] / T), zv["y"]
    pt, yt = softmax(zt["logits"] / T), zt["y"]
    cv, ct = pv.max(1), pt.max(1)
    dist_v, dist_t, dist_o = dv["val"], dv["test"], dv["ood"]

    best = None
    for q in QGRID:
        thr = float(np.percentile(dist_v, q))
        for rc in RG:
            for ac in AG:
                if ac <= rc:
                    continue
                rej_v = (dist_v > thr) | (cv < rc)
                auto_v = (~rej_v) & (cv >= ac)
                if auto_v.sum() < 200:
                    continue
                auto_acc = float((pv.argmax(1)[auto_v] == yv[auto_v]).mean())
                rej_rate = float(rej_v.mean())
                crowd = float(auto_v.mean())
                if auto_acc < min_auto_acc or rej_rate > max_reject:
                    continue
                if best is None or crowd > best["auto_coverage"]:
                    best = {"ood_q": q, "ood_thr": thr, "reject_conf": float(rc), "auto_conf": float(ac),
                            "auto_coverage": round(crowd, 4), "auto_acc": round(auto_acc, 4),
                            "reject_rate": round(rej_rate, 4)}
    if best is None:      # 约束太紧时退化为“max auto acc”
        best = {"ood_q": 99.0, "ood_thr": float(np.percentile(dist_v, 99)),
                "reject_conf": 0.3, "auto_conf": 0.8, "auto_coverage": 0.0, "auto_acc": 0.0,
                "reject_rate": 1.0, "fallback": True}

    def report(p, c, dist, y):
        rej = (dist > best["ood_thr"]) | (c < best["reject_conf"])
        auto = (~rej) & (c >= best["auto_conf"])
        rev = (~rej) & (~auto)
        out = {"n": int(len(y)), "reject_rate": round(float(rej.mean()), 4),
               "review_rate": round(float(rev.mean()), 4), "auto_rate": round(float(auto.mean()), 4)}
        for k, m in (("auto", auto), ("review", rev), ("reject", rej)):
            out[f"{k}_acc"] = round(float((p.argmax(1)[m] == y[m]).mean()), 4) if m.sum() else None
        return out

    res = {
        "crop": crop, "temperature": T, "grid": {"ood_q": QGRID, "reject": [float(RG[0]), float(RG[-1])],
                                                 "auto": [float(AG[0]), float(AG[-1])]},
        "constraints": {"min_auto_acc": min_auto_acc, "max_reject": max_reject},
        "selected": best,
        "val": report(pv, cv, dist_v, yv),
        "test": report(pt, ct, dist_t, yt),
        "ood_at_selected": {"n": int(len(dist_o)), "recall": round(float((dist_o > best["ood_thr"]).mean()), 4)},
        "note": "conf 为温度校准后的 top-1 概率；dist 为服务管线提取特征的 Mahalanobis 距离。",
    }
    d = OUT / crop
    d.mkdir(parents=True, exist_ok=True)
    (d / "thresholds.json").write_text(json.dumps(
        {"crop": crop, "auto_conf": best["auto_conf"], "reject_conf": best["reject_conf"],
         "ood_threshold": best["ood_thr"], "temperature": T}, ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "metrics.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return res


if __name__ == "__main__":
    import sys
    run(sys.argv[1] if len(sys.argv) > 1 else "durian")
