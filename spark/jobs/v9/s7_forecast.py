# -*- coding: utf-8 -*-
"""S7 预测 v2：GBT 回归（future_lad）+ GBT 分类（deteriorate）+ 三组消融 + 基线。

定义（执行补充 V9-PROG-1 §P1.3）：
  特征：crop, disease, current_severity, current_lad, forecast_days,
        lesion_count, mean_lesion_area, color_contrast, progression_score
  标签：future_lad_{3,5,7}、deteriorate_{3,5,7}（δ=0.10），全部 synthetic
  基线：B0 future=current_lad；B1 current_lad + r_d*days（线性，无饱和，仅作劣质对照）；
        B2 logistic 规则（current_lad + r_d + K_d，不看病斑特征，公平基线）
  消融：A1 current_lad+days；A2 +disease；A3 +病斑特征
  硬指标：A3 MAE 比 B2 低 ≥5% 且配对 bootstrap 95% CI 不含 0

产出：models_v9/forecast_v2/{regressor,classifier,pipeline,metrics.json,feature_schema.json}
运行：python spark/jobs/v9/s7_forecast.py --partitions 4
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ROOT, build_spark, write_meta  # noqa: E402

FEAT = ROOT / "data_v9" / "features" / "dwd_image_features.parquet"
PROG = ROOT / "data_v9" / "prediction" / "dwd_progression_v2.parquet"
CFG = ROOT / "data_v9" / "config" / "progression_rate.csv"
OUT = ROOT / "models_v9" / "forecast_v2"
REPORTS = ROOT.parent / "AI_DOCS" / "reports" / "v9"


def ece_binary(p: np.ndarray, y: np.ndarray, bins: int = 15) -> float:
    edges = np.linspace(0, 1, bins + 1)
    e = 0.0
    for i in range(bins):
        m = (p >= edges[i]) & (p < edges[i + 1] if i < bins - 1 else p <= 1.0)
        if m.sum():
            e += m.mean() * abs(y[m].mean() - p[m].mean())
    return float(e)


def auc_roc(score: np.ndarray, y: np.ndarray) -> float:
    pos, neg = score[y == 1], score[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return float("nan")
    order = np.argsort(score)
    ranks = np.empty(len(score), dtype=float)
    ranks[order] = np.arange(1, len(score) + 1)
    ss = score[order]
    i = 0
    while i < len(ss):
        j = i
        while j + 1 < len(ss) and ss[j + 1] == ss[i]:
            j += 1
        if j > i:
            ranks[order[i:j + 1]] = ranks[order[i:j + 1]].mean()
        i = j + 1
    return float((ranks[y == 1].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def pr_auc(score: np.ndarray, y: np.ndarray) -> float:
    order = np.argsort(-score)
    y = y[order]
    tp = np.cumsum(y)
    prec = tp / np.arange(1, len(y) + 1)
    rec = tp / max(y.sum(), 1)
    return float(np.trapezoid(prec, rec)) if y.sum() else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--partitions", type=int, default=4)
    ap.add_argument("--max-iter", type=int, default=60)
    ap.add_argument("--depth", type=int, default=5)
    ap.add_argument("--step", type=float, default=0.1)
    args = ap.parse_args()

    from pyspark.ml import Pipeline
    from pyspark.ml.classification import GBTClassifier
    from pyspark.ml.evaluation import BinaryClassificationEvaluator, RegressionEvaluator
    from pyspark.ml.feature import OneHotEncoder, StringIndexer, VectorAssembler
    from pyspark.ml.regression import GBTRegressor
    from pyspark.sql import functions as F

    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    spark = build_spark("cropguard-v9-s7-forecast", partitions=args.partitions)

    cfg = {}
    with CFG.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            cfg[r["disease"]] = (float(r["rate"]), float(r["k_saturation"]))
    b = spark.sparkContext.broadcast(cfg)

    feat = spark.read.parquet(str(FEAT)).select(
        "image_id", "class", "split", "lad", "lesion_count", "mean_lesion_area",
        "color_contrast", "progression_score")
    prog = spark.read.parquet(str(PROG)).filter(F.col("t") == 0).select(
        "image_id", "crop",
        "future_lad_3d", "future_lad_5d", "future_lad_7d",
        "deteriorate_3d", "deteriorate_5d", "deteriorate_7d")
    base = (feat.join(prog, on="image_id", how="inner")
            .withColumnRenamed("class", "disease")).cache()
    n_base = base.count()

    # 长表：每图 × 3 个 horizon
    rows = []
    for h in (3, 5, 7):
        d = (base.withColumn("forecast_days", F.lit(h))
             .withColumn("future_lad", F.col(f"future_lad_{h}d"))
             .withColumn("deteriorate", F.col(f"deteriorate_{h}d"))
             .withColumn("current_lad", F.col("lad")))
        rows.append(d.select("image_id", "crop", "disease", "split", "forecast_days",
                             "current_lad", "lesion_count", "mean_lesion_area",
                             "color_contrast", "progression_score", "future_lad", "deteriorate"))
    long = rows[0]
    for d in rows[1:]:
        long = long.unionByName(d)
    long = long.withColumn("current_severity",
                           F.when(F.col("current_lad") >= 0.50, 3)
                           .when(F.col("current_lad") >= 0.25, 2)
                           .when(F.col("current_lad") > 0.01, 1).otherwise(0)).cache()
    n_long = long.count()
    print(f"base {n_base} long {n_long}", flush=True)

    train, val, test = [long.filter(F.col("split") == s).cache() for s in ("train", "val", "test")]

    def build(feats: list[str], label: str, kind: str):
        idx = [StringIndexer(inputCol=c, outputCol=f"{c}_i", handleInvalid="keep")
               for c in ("crop", "disease") if c in feats]
        enc = [OneHotEncoder(inputCol=f"{c}_i", outputCol=f"{c}_o") for c in ("crop", "disease")
               if c in feats]
        cols = [f"{c}_o" for c in ("crop", "disease") if c in feats]
        cols += [f for f in feats if f not in ("crop", "disease")]
        asm = VectorAssembler(inputCols=cols, outputCol="features")
        m = (GBTRegressor(featuresCol="features", labelCol=label, maxIter=args.max_iter,
                          maxDepth=args.depth, stepSize=args.step, seed=20261119)
             if kind == "reg" else
             GBTClassifier(featuresCol="features", labelCol=label, maxIter=args.max_iter,
                           maxDepth=args.depth, stepSize=args.step, seed=20261119))
        return Pipeline(stages=idx + enc + [asm, m])

    ALL = ["crop", "disease", "current_severity", "current_lad", "forecast_days",
           "lesion_count", "mean_lesion_area", "color_contrast", "progression_score"]
    A1 = ["current_lad", "forecast_days"]
    A2 = A1 + ["disease"]
    A3 = ALL

    results = {}
    preds = {}
    for name, feats in (("A1", A1), ("A2", A2), ("A3", A3)):
        p = build(feats, "future_lad", "reg").fit(train)
        pr = p.transform(test).select("image_id", "forecast_days", "future_lad",
                                      "prediction", "current_lad")
        ev = RegressionEvaluator(labelCol="future_lad", predictionCol="prediction")
        mae = ev.setMetricName("mae").evaluate(pr)
        rmse = ev.setMetricName("rmse").evaluate(pr)
        r2 = ev.setMetricName("r2").evaluate(pr)
        results[f"reg_{name}"] = {"mae": round(mae, 5), "rmse": round(rmse, 5),
                                  "r2": round(r2, 5), "features": feats}
        preds[name] = {(r["image_id"], r["forecast_days"]): (r["future_lad"], r["prediction"],
                                                             r["current_lad"])
                       for r in pr.collect()}
        print(f"reg {name} mae {mae:.5f}", flush=True)

    # 分类（A3）
    pc = build(A3, "deteriorate", "clf").fit(train)
    tp = pc.transform(test).select("image_id", "forecast_days", "deteriorate", "probability")
    prob = {(r["image_id"], r["forecast_days"]): float(r["probability"][1]) for r in tp.collect()}
    y = np.array([r["deteriorate"] for r in
                  test.select("deteriorate").collect()]).astype(int)
    keys = [(r["image_id"], r["forecast_days"]) for r in
            test.select("image_id", "forecast_days").collect()]
    p = np.array([prob.get(k, 0.0) for k in keys])
    results["clf_A3"] = {"auroc": round(auc_roc(p, y), 4), "pr_auc": round(pr_auc(p, y), 4),
                         "brier": round(float(np.mean((p - y) ** 2)), 4),
                         "ece": round(ece_binary(p, y), 4), "n": int(len(y)),
                         "pos_rate": round(float(y.mean()), 4),
                         "features": A3}
    print("clf A3", results["clf_A3"], flush=True)

    # 基线（同一 test 键）
    def logistic(cur: float, rate: float, k: float, days: int) -> float:
        """规则轨迹：K/(1+((K-s0)/s0)e^{-r t})；不看任何图像特征。"""
        if cur <= 0:
            return 0.0
        s0 = min(max(cur, 1e-6), k * 0.999)
        return float(min(1.0, k / (1.0 + ((k - s0) / s0) * math.exp(-rate * days))))

    dmap = {(r["image_id"], r["forecast_days"]): r["disease"]
            for r in long.select("image_id", "forecast_days", "disease").collect()}
    keys = [k for k in keys if k in preds["A3"]]
    b0, b1, b2 = [], [], []
    for (iid, h) in keys:
        lab, _pred, cur = preds["A3"][(iid, h)]
        rate, k = b.value.get(dmap.get((iid, h), ""), (0.08, 0.90))
        b0.append(abs(cur - lab))
        b1.append(abs(min(1.0, cur + rate * h) - lab))
        b2.append(abs(logistic(cur, rate, k, h) - lab))
    results["baseline_B0_mae"] = round(float(np.mean(b0)), 5)
    results["baseline_B1_mae"] = round(float(np.mean(b1)), 5)
    results["baseline_B2_mae"] = round(float(np.mean(b2)), 5)

    a3 = np.array([abs(preds["A3"][k][1] - preds["A3"][k][0]) for k in keys])
    b0a = np.array([abs(preds["A3"][k][2] - preds["A3"][k][0]) for k in keys])
    b1a = np.array([abs(min(1.0, preds["A3"][k][2]
                           + b.value.get(dmap.get(k, ""), (0.08, 0.90))[0] * k[1])
                        - preds["A3"][k][0]) for k in keys])
    b2a = np.array([abs(logistic(preds["A3"][k][2],
                                 b.value.get(dmap.get(k, ""), (0.08, 0.90))[0],
                                 b.value.get(dmap.get(k, ""), (0.08, 0.90))[1], k[1])
                        - preds["A3"][k][0]) for k in keys])

    def compare(base: np.ndarray) -> dict:
        diff = base - a3          # >0 表示 A3 更优
        rng = np.random.default_rng(20261119)
        boots = [float(diff[rng.integers(0, len(diff), len(diff))].mean()) for _ in range(1000)]
        lo, hi = float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))
        rel = float((np.mean(base) - np.mean(a3)) / np.mean(base))
        return {"mae_a3": round(float(a3.mean()), 5),
                "mae_base": round(float(base.mean()), 5),
                "relative_gain": round(rel, 4),
                "ci95": [round(lo, 5), round(hi, 5)],
                "ci_excludes_zero": bool(lo > 0 or hi < 0),
                "pass": bool(rel >= 0.05 and lo > 0)}

    results["A3_vs_B0"] = compare(b0a)
    results["A3_vs_B1"] = compare(b1a)
    results["A3_vs_B2"] = compare(b2a)

    # 80% 区间：残差分位数（按 disease×days）
    resid = {}
    for k in keys:
        lab, prd, _c = preds["A3"][k]
        resid.setdefault((dmap.get(k, ""), k[1]), []).append(lab - prd)
    cover, width = [], []
    for k in keys:
        lab, prd, _c = preds["A3"][k]
        q = np.quantile(resid[(dmap.get(k, ""), k[1])], [0.1, 0.9])
        lo_i, hi_i = prd + q[0], prd + q[1]
        cover.append(int(lo_i <= lab <= hi_i))
        width.append(hi_i - lo_i)
    results["interval_80"] = {"coverage": round(float(np.mean(cover)), 4),
                              "mean_width": round(float(np.mean(width)), 4)}

    # lead_time：首次 ≥ 0.25 / 0.50
    lead_mid, lead_sev = [], []
    by_key = {}
    for k in keys:
        by_key.setdefault(k[0], []).append((k[1], preds["A3"][k][1]))
    for iid, lst in by_key.items():
        lst.sort()
        for thr, acc in ((0.25, lead_mid), (0.50, lead_sev)):
            first = next((h for h, v in lst if v >= thr), None)
            acc.append(first if first else 8)
    results["lead_time"] = {
        "to_moderate_0.25": {"median_days": float(np.median(lead_mid)),
                             "share_within_3d": round(float(np.mean([x <= 3 for x in lead_mid])), 4),
                             "share_within_7d": round(float(np.mean([x <= 7 for x in lead_mid])), 4)},
        "to_severe_0.50": {"median_days": float(np.median(lead_sev)),
                           "share_within_3d": round(float(np.mean([x <= 3 for x in lead_sev])), 4),
                           "share_within_7d": round(float(np.mean([x <= 7 for x in lead_sev])), 4)},
    }

    # 保存 pipeline（A3 回归 + 分类）
    build(A3, "future_lad", "reg").fit(train).write().overwrite().save(str(OUT / "regressor"))
    pc.write().overwrite().save(str(OUT / "classifier"))
    (OUT / "feature_schema.json").write_text(json.dumps(
        {"features": A3, "categorical": ["crop", "disease"], "label": "future_lad",
         "label_status": "synthetic", "delta": 0.10}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    (OUT / "metrics.json").write_text(json.dumps(
        {"version": "forecast-v2", "label_status": "synthetic", "n_base": n_base,
         "n_long": n_long, "results": results,
         "note": "构造轨迹任务；不代表真实田间预测"}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    write_meta("s7_forecast", {"n_base": n_base, "n_long": n_long, "results": results,
                               "elapsed_s": round(time.time() - t0, 1)})
    print(json.dumps({k: results[k] for k in ("baseline_B0_mae", "baseline_B1_mae",
                                              "baseline_B2_mae", "A3_vs_B0", "A3_vs_B2",
                                              "clf_A3", "interval_80")},
                     ensure_ascii=False))
    spark.stop()
    return 0 if results["A3_vs_B2"]["pass"] else 4


if __name__ == "__main__":
    sys.exit(main())
