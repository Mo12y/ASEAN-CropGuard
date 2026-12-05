# -*- coding: utf-8 -*-
"""机理冷启动（§14.3）：观测不足 2 次时用生成器 + 蒙特卡洛给未来，不训第二个模型。

    out = mechanistic_forecast(image_id=..., s0=..., theta=..., k=..., r_d=...,
                                incubation_days=..., beta=..., f=..., t0_pos=...)

输出与学习模型同一套五项，另加 path 字段（mechanistic_cold / learned_warm），
概率 = 蒙特卡洛中越线轨迹的占比，曲线给 10/50/90 分位，区间宽度随采样数变化。
"""
from __future__ import annotations

import zlib

import numpy as np

from . import forecast_sim as fs

DEFAULT_SAMPLES = 200


def _seed(image_id: str, i: int) -> int:
    return (zlib.crc32(f"{image_id}|mc|{i}".encode("utf-8")) & 0xFFFFFFFF)


def mechanistic_forecast(*, image_id: str, s0: float, theta: float, k: float,
                         r_d: float, incubation_days: int, beta: float,
                         f: np.ndarray, t0_pos: int,
                         days: int = fs.LABEL_TAIL_DAYS,
                         n_samples: int = DEFAULT_SAMPLES) -> dict:
    curves = np.empty((n_samples, days + 1), dtype=float)
    for i in range(n_samples):
        curve, _ = fs.simulate_image_curve(
            image_id=image_id, s0=s0, theta=theta, k=k, r_d=r_d,
            incubation_days=incubation_days, beta=beta, f=f, t0_pos=t0_pos,
            days=days, seed=_seed(image_id, i))
        curves[i] = curve
    crossed = curves[:, 1:] >= theta
    probs = {}
    for h in fs.HORIZONS:
        probs[f"p{h}"] = float(crossed[:, :h].any(axis=1).mean())
    first = np.where(crossed.any(axis=1),
                     crossed.argmax(axis=1) + 1, np.nan)
    lead = None if np.all(np.isnan(first)) else float(np.nanmedian(first))
    q = np.percentile(curves, [10, 50, 90], axis=0)
    # 与学习路径同一套曲线口径：逐日"已越线概率"（0..1）+ 分组建模的经验带，
    # 不能把严重度中位线当概率喂给页面日历条/扇形
    cum = np.maximum.accumulate(curves >= theta, axis=1)
    prob_by_day = cum.mean(axis=0)
    groups = np.array_split(cum, 10)
    gmean = np.array([g.mean(axis=0) for g in groups])
    return {
        "p3": probs["p3"], "p7": probs["p7"], "p14": probs["p14"], "p30": probs["p30"],
        "lead_days": lead,
        "curve": [round(float(x), 6) for x in q[1]],
        "curve_p10": [round(float(x), 6) for x in q[0]],
        "curve_p90": [round(float(x), 6) for x in q[2]],
        "curve_prob": [round(float(x), 6) for x in prob_by_day],
        "curve_prob_p10": [round(float(x), 6) for x in np.percentile(gmean, 10, axis=0)],
        "curve_prob_p90": [round(float(x), 6) for x in np.percentile(gmean, 90, axis=0)],
        "path": "mechanistic_cold",
        "n_samples": int(n_samples),
        "uncertain": True,
        "note": "基于当前状态与气象推演，建议补充复查",
    }
