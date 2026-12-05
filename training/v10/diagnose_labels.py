# -*- coding: utf-8 -*-
"""W5 标签口径诊断：解释"观测子集 PR-AUC 只有 0.17–0.24"到底是模型问题还是标签问题。

设计基准 §8.5 要求：换模型之前先查标签（观测序列长度、采样间隔、阈值口径）。
本脚本只读数据、不训练模型，输出可复核的数字：

  A. 预测窗口口径：`time_to_event` 是"步"还是"天"？与 `horizon_days` 是否同一尺度？
  B. 严重度尺度：theta 与 severity 是否同一量纲（是否存在 0–9 与 0–1 混用）。
  C. 采样结构：每个对象多少观测点、间隔多久、日历跨度多大。
  D. 平凡基线：单列特征（斜率、gap、当前值/阈值）在观测测试集上的 PR-AUC。
  E. 切分检查：测试集对象是否在训练集出现（按对象切分的实际效果）。

输出：
  models_v10/eval/label_diagnosis.json   （数字，供论文引用）
  控制台打印同一份结论
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "data_v9" / "warning" / "ew_dataset.parquet"
OUT = ROOT / "models_v10" / "eval" / "label_diagnosis.json"


def pr_auc(y, s) -> float:
    s = pd.to_numeric(s, errors="coerce").replace([np.inf, -np.inf], np.nan)
    m = s.notna() & y.notna()
    if m.sum() < 50 or y[m].nunique() < 2:
        return float("nan")
    return float(average_precision_score(y[m], s[m]))


def main() -> int:
    df = pd.read_parquet(SRC)
    obs = df[df["case_type"] == "observed"].copy()
    con = df[df["case_type"] == "constructed"].copy()
    obs["date"] = pd.to_datetime(obs["date"], errors="coerce")

    res: dict = {"source": str(SRC.relative_to(ROOT)), "rows": int(len(df))}

    # A. 窗口口径 -------------------------------------------------------
    tte = obs["time_to_event"]
    res["window"] = {
        "time_to_event_min": float(tte.min()), "time_to_event_median": float(tte.median()),
        "time_to_event_max": float(tte.max()),
        "horizon_days_values": {str(k): int(v) for k, v in
                                obs["horizon_days"].value_counts().items()},
        # 若 time_to_event 是天，它应当能超过 30/90；实际最大值只有 4 → 单位不是天
        "share_tte_gt_horizon": float((tte > obs["horizon_days"]).mean()),
        "event_equals_tte_within_horizon": float(
            (obs["event"] == (tte <= obs["horizon_days"]).astype(int)).mean()),
    }

    # A2. 直接验证 time_to_event 的单位：对每个对象按时间排序，算"下一次跨过 θ 需要几步"，
    #     与表里的 time_to_event 对照。若按步对齐，说明标签窗口是"未来若干次观测"，
    #     而不是 horizon_days 天。
    step_match = []
    for _, g in obs.sort_values(["object_id", "date", "time_index"]).groupby("object_id"):
        sev = g["current_severity"].to_numpy(dtype=float)
        thr = g["theta"].to_numpy(dtype=float)
        tte = g["time_to_event"].to_numpy(dtype=float)
        ev = g["event"].to_numpy(dtype=int)
        crosses = sev >= thr
        for i in np.flatnonzero(ev == 1):
            fut = np.flatnonzero(crosses[i + 1:])
            if len(fut) == 0:
                continue
            step_match.append((int(fut[0] + 1), int(tte[i])))
    if step_match:
        arr = np.array(step_match)
        res["window"]["step_offset_matches_tte_share"] = float((arr[:, 0] == arr[:, 1]).mean())
        res["window"]["step_offset_rows"] = int(len(arr))

    # B. 量纲 -----------------------------------------------------------
    big = obs[obs["theta"] > 1]
    res["scale"] = {
        "rows_theta_gt_1": int(len(big)),
        "share_theta_gt_1": float(len(big) / len(obs)),
        "theta_gt_1_classes": {k: int(v) for k, v in big["class"].value_counts().items()},
        "theta_max": float(obs["theta"].max()),
        "current_severity_max": float(obs["current_severity"].max()),
        "note": "banana_sigatoka 的 theta=5 是计数型严重度；其余病害 theta≈0.05–0.4 是比例型",
    }

    # C. 采样结构 -------------------------------------------------------
    per_obj = obs.groupby("object_id").agg(
        n=("time_index", "size"), dmin=("date", "min"), dmax=("date", "max"))
    span = (per_obj["dmax"] - per_obj["dmin"]).dt.days
    gaps = (obs.sort_values(["object_id", "date"])
               .groupby("object_id")["date"].diff().dt.days.dropna())
    res["sampling"] = {
        "objects": int(len(per_obj)),
        "points_per_object": {k: float(per_obj["n"].describe()[k])
                              for k in ("min", "50%", "max")},
        "calendar_span_days": {k: float(span.describe()[k]) for k in ("min", "50%", "max")},
        "gap_days": {"median": float(gaps.median()), "p90": float(gaps.quantile(0.9))},
        "share_objects_span_le_30d": float((span <= 30).mean()),
    }

    # D. 平凡基线（观测测试集） -----------------------------------------
    te = obs[obs["split"] == "test"].copy()
    y = te["event"]
    res["test"] = {"n": int(len(te)), "pos_rate": float(y.mean()),
                   "pos_rate_train": float(obs[obs["split"] == "train"]["event"].mean())}
    theta = te["theta"].replace(0, np.nan)
    res["baselines"] = {
        "random_expectation": res["test"]["pos_rate"],
        "severity_over_theta": pr_auc(y, te["current_severity"] / theta),
        "one_minus_gap_ratio": pr_auc(y, 1 - te["gap_ratio"]),
        "seq_max_over_theta": pr_auc(y, te["seq_sev_max"] / theta),
        "sev_slope": pr_auc(y, te["sev_slope"]),
        "w_f_mean": pr_auc(y, te["w_f_mean"]),
    }
    # 单列基线的最强者：模型若不显著超过它，说明没学到时序信息
    best = max(((k, v) for k, v in res["baselines"].items()
                if k != "random_expectation" and np.isfinite(v)), key=lambda kv: kv[1])
    res["baselines"]["best_single_feature"] = {"name": best[0], "pr_auc": best[1]}

    # E. 切分检查 -------------------------------------------------------
    tr_obj = set(obs[obs["split"] == "train"]["object_id"])
    te_obj = set(te["object_id"])
    res["split"] = {
        "observed_objects_train": len(tr_obj),
        "observed_objects_test": len(te_obj),
        "test_objects_seen_in_train": len(te_obj & tr_obj),
    }

    # 构造侧对照：同口径下最强单列 vs 三模型（0.99x）
    cte = con[con["split"] == "test"]
    ctheta = cte["theta"].replace(0, np.nan)
    res["constructed_test"] = {
        "n": int(len(cte)), "pos_rate": float(cte["event"].mean()),
        "severity_over_theta": pr_auc(cte["event"], cte["current_severity"] / ctheta),
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"rows={res['rows']}  observed={len(obs)}  constructed={len(con)}")
    print("\nA 窗口口径")
    w = res["window"]
    print(f"  time_to_event: min={w['time_to_event_min']:.0f} "
          f"median={w['time_to_event_median']:.0f} max={w['time_to_event_max']:.0f}")
    print(f"  horizon_days 取值: {w['horizon_days_values']}")
    print(f"  event == (time_to_event<=horizon) 的比例: {w['event_equals_tte_within_horizon']:.4f}"
          "  ← 恒真，说明窗口没有被 horizon_days 真正约束")
    print("\nB 量纲")
    s = res["scale"]
    print(f"  theta>1 的行: {s['rows_theta_gt_1']} ({s['share_theta_gt_1']:.1%})，"
          f"全部为 {list(s['theta_gt_1_classes'])}")
    print("\nC 采样")
    sm = res["sampling"]
    print(f"  对象 {sm['objects']}，每对象点数中位数 {sm['points_per_object']['50%']:.0f}，"
          f"日历跨度中位数 {sm['calendar_span_days']['50%']:.0f} 天，"
          f"间隔中位数 {sm['gap_days']['median']:.0f} 天")
    print("\nD 观测测试集平凡基线")
    print(f"  正例率 {res['test']['pos_rate']:.4f}（随机期望同值）")
    for k, v in res["baselines"].items():
        if k == "best_single_feature":
            print(f"  最强单列: {v['name']} = {v['pr_auc']:.4f}")
        else:
            print(f"  {k:22s} {v:.4f}")
    print("\nE 切分")
    print(f"  测试对象 {res['split']['observed_objects_test']}，"
          f"其中训练集也出现过 {res['split']['test_objects_seen_in_train']} 个")
    print(f"\n结果已写入 {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
