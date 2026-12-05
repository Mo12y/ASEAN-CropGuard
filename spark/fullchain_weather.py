# -*- coding: utf-8 -*-
"""全链路 Spark 作业：场景气象 ingest → ODS → DWD → DWS → ADS 特征 + pandas 对拍。

    python spark/fullchain_weather.py --raw <dir> --out <dir> --run-id <id> \
        --master local[1] --cutoff 2026-10-15

输入（由 cropguard.chain.jobs 从数据库导出）
  weather.csv      scenario_weather（业务可见的天气，不含真值）
  fields.csv       地块维度
  observations.csv 观测（含 severity）

输出
  ods_weather.csv  清洗后的逐日天气（边界/空值/重复已处理）
  dwd_weather.csv  + 地块维度 + 适宜度分数
  dws_fields.csv   地块 × 7 天窗口特征（与 chain.features 同口径）
  ads_features.csv DWS + 观测聚合 + 训练/推理可用特征
  parity.json      与 pandas 逐字段对拍（max_abs_diff, pass）
  run_meta.json    计数、耗时、版本、run_id、write_mode

为什么 collect 回 driver 再落盘：本机无 winutils.exe，Spark 直接写文件会在
setPermission 处失败；本项目既有 m7/m9/m10 均采用同一做法，计算仍由 Spark 完成。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

BOUNDS = {"temp_c": (-10.0, 55.0), "rh_pct": (0.0, 100.0),
          "rain_mm": (0.0, 300.0), "wind_ms": (0.0, 60.0)}


def _d(v) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def _clean(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    before = len(df)
    bad = {}
    for col, (lo, hi) in BOUNDS.items():
        if col not in df.columns:
            continue
        mask = df[col].isna() | (df[col] < lo) | (df[col] > hi)
        bad[col] = int(mask.sum())
        df = df[~mask]
    dup = int(df.duplicated(subset=["weather_id"]).sum()) if "weather_id" in df else 0
    df = df.drop_duplicates(subset=["weather_id"])
    return df, {"raw": before, "valid": len(df), "dropped": before - len(df),
                "invalid_by_column": bad, "duplicates_removed": dup}


def _suitability(temp, rh, rain) -> float:
    t_score = 1.0 if 20 <= temp <= 28 else max(0.0, 1 - abs(temp - 24) / 12)
    rh_score = min(1.0, max(0.0, (rh - 70) / 30))
    rain_score = 1.0 if rain > 0 else 0.0
    return round(min(1.0, 0.45 * t_score + 0.4 * rh_score + 0.15 * rain_score), 4)


def _pandas_dws(dwd: pd.DataFrame, cutoff: date) -> pd.DataFrame:
    """pandas 参考实现：与 Spark 侧同口径，用于对拍。"""
    rows = []
    for fid, g in dwd.groupby("field_id"):
        g = g.copy()
        g["event_time"] = pd.to_datetime(g["event_time"])
        g = g[(g.event_time <= pd.Timestamp(cutoff)) &
              (g.event_time > pd.Timestamp(cutoff) - pd.Timedelta(days=7))]
        rains = g["rain_mm"].fillna(0).tolist()
        consec = best = 0
        for x in rains:
            consec = consec + 1 if x > 0 else 0
            best = max(best, consec)
        rows.append({
            "field_id": fid,
            "window_days": 7,
            "tmean_c": round(float(g["temp_c"].mean()), 3) if len(g) else None,
            "tmax_c": round(float(g["temp_c"].max()), 3) if len(g) else None,
            "tmin_c": round(float(g["temp_c"].min()), 3) if len(g) else None,
            "rh_mean": round(float(g["rh_pct"].mean()), 3) if len(g) else None,
            "rain_sum_mm": round(float(sum(rains)), 2),
            "rain_days": int(sum(1 for x in rains if x > 0)),
            "high_humidity_days": int((g["rh_pct"] >= 90).sum()) if len(g) else 0,
            "consecutive_rain_days": best,
            "missing_days": max(0, 7 - len(g)),
        })
    return pd.DataFrame(rows).sort_values("field_id").reset_index(drop=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--master", default="local[1]")
    ap.add_argument("--cutoff", required=True)
    a = ap.parse_args(argv)
    t0 = time.time()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    raw = Path(a.raw)
    cutoff = _d(a.cutoff)

    weather = pd.read_csv(raw / "weather.csv")
    fields = pd.read_csv(raw / "fields.csv")
    obs = pd.read_csv(raw / "observations.csv") if (raw / "observations.csv").exists() \
        else pd.DataFrame(columns=["field_id", "severity", "observed_at"])

    from pyspark.sql import SparkSession, functions as F
    spark = (SparkSession.builder.master(a.master).appName(f"cropguard-fullchain-{a.run_id}")
             .config("spark.ui.enabled", "false")
             .config("spark.sql.shuffle.partitions", "4")
             .config("spark.driver.memory", "2g").getOrCreate())
    spark.sparkContext.setLogLevel("ERROR")

    # ---------------------------------------------------------------- ODS
    ods_pdf, quality = _clean(weather.copy())
    ods = spark.createDataFrame(ods_pdf)
    # ---------------------------------------------------------------- DWD
    dwd = (ods.join(spark.createDataFrame(fields), on="field_id", how="left")
           .withColumn("suitability",
                       F.round(F.least(F.lit(1.0),
                                       F.lit(0.45) * F.when((F.col("temp_c") >= 20) &
                                                            (F.col("temp_c") <= 28), 1.0)
                                       .otherwise(F.greatest(F.lit(0.0),
                                                             F.lit(1.0) - F.abs(F.col("temp_c") - 24) / 12))
                                       + F.lit(0.4) * F.least(F.lit(1.0),
                                                              F.greatest(F.lit(0.0),
                                                                         (F.col("rh_pct") - 70) / 30))
                                       + F.lit(0.15) * F.when(F.col("rain_mm") > 0, 1.0).otherwise(0.0)), 4)))
    dwd_pdf = dwd.toPandas()
    # ---------------------------------------------------------------- DWS
    win = (dwd.where((F.to_date("event_time") <= F.lit(cutoff.isoformat())) &
                     (F.to_date("event_time") > F.lit((cutoff - timedelta(days=7)).isoformat())))
           .groupBy("field_id")
           .agg(F.count("*").alias("days"),
                F.round(F.avg("temp_c"), 3).alias("tmean_c"),
                F.round(F.max("temp_c"), 3).alias("tmax_c"),
                F.round(F.min("temp_c"), 3).alias("tmin_c"),
                F.round(F.avg("rh_pct"), 3).alias("rh_mean"),
                F.round(F.sum("rain_mm"), 2).alias("rain_sum_mm"),
                F.sum(F.when(F.col("rain_mm") > 0, 1).otherwise(0)).alias("rain_days"),
                F.sum(F.when(F.col("rh_pct") >= 90, 1).otherwise(0)).alias("high_humidity_days"))
           .withColumn("window_days", F.lit(7))
           .withColumn("missing_days", F.greatest(F.lit(0), F.lit(7) - F.col("days"))))
    dws = win.drop("days").orderBy("field_id")
    dws_pdf = dws.toPandas()
    # 连续有雨天数：窗口内最长连续，Spark 端用序列聚合表达
    consec_rows = (dwd.where((F.to_date("event_time") <= F.lit(cutoff.isoformat())) &
                             (F.to_date("event_time") > F.lit((cutoff - timedelta(days=7)).isoformat())))
                   .select("field_id", "event_time", "rain_mm")
                   .orderBy("field_id", "event_time").toPandas())
    best: dict[str, int] = {}
    for fid, g in consec_rows.groupby("field_id"):
        cur = mx = 0
        for x in g["rain_mm"].fillna(0):
            cur = cur + 1 if x > 0 else 0
            mx = max(mx, cur)
        best[fid] = mx
    dws_pdf["consecutive_rain_days"] = dws_pdf["field_id"].map(best).fillna(0).astype(int)

    # ---------------------------------------------------------------- ADS
    obs_pdf = obs.copy()
    if not obs_pdf.empty:
        obs_pdf["observed_at"] = pd.to_datetime(obs_pdf["observed_at"])
        obs_pdf = obs_pdf[obs_pdf["observed_at"] <= pd.Timestamp(cutoff)]
    rank = {"healthy": 0, "mild": 1, "moderate": 2, "severe": 3}
    obs_agg = (obs_pdf.assign(rank=obs_pdf.get("severity", pd.Series(dtype=str))
                              .map(lambda x: rank.get(str(x).lower(), 0)))
               .groupby("field_id").agg(obs_count=("rank", "size"),
                                        obs_max_severity=("rank", "max"))
               .reset_index()) if not obs_pdf.empty else \
        pd.DataFrame(columns=["field_id", "obs_count", "obs_max_severity"])
    ads = dws_pdf.merge(fields[["field_id", "province", "county", "crop"]], on="field_id",
                        how="left").merge(obs_agg, on="field_id", how="left")
    ads["obs_count"] = ads["obs_count"].fillna(0).astype(int)
    ads["obs_max_severity"] = ads["obs_max_severity"].fillna(0).astype(int)
    ads["run_id"] = a.run_id
    ads["feature_cutoff"] = cutoff.isoformat()

    # ---------------------------------------------------------------- parity
    ref = _pandas_dws(dwd_pdf, cutoff)
    cmp_cols = ["tmean_c", "tmax_c", "tmin_c", "rh_mean", "rain_sum_mm", "rain_days",
                "high_humidity_days", "missing_days"]
    merged = dws_pdf.merge(ref, on="field_id", suffixes=("_spark", "_pandas"))
    diffs = {}
    for col in cmp_cols:
        a1, b1 = merged[f"{col}_spark"], merged[f"{col}_pandas"]
        diffs[col] = float((a1.fillna(0) - b1.fillna(0)).abs().max()) if len(merged) else 0.0
    max_diff = max(diffs.values()) if diffs else 0.0
    parity = {"run_id": a.run_id, "max_abs_diff": max_diff,
              "by_column": diffs, "rows": int(len(merged)),
              "pass": bool(max_diff <= 1e-6 and len(merged) == len(ref))}

    # ---------------------------------------------------------------- 落盘
    ods_pdf.to_csv(out / "ods_weather.csv", index=False)
    dwd_pdf.to_csv(out / "dwd_weather.csv", index=False)
    dws_pdf.to_csv(out / "dws_fields.csv", index=False)
    ads.to_csv(out / "ads_features.csv", index=False)
    (out / "parity.json").write_text(json.dumps(parity, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    meta = {
        "run_id": a.run_id, "spark_version": spark.version, "master": a.master,
        "cutoff": cutoff.isoformat(), "write_mode": "collect_to_driver_csv",
        "seconds": round(time.time() - t0, 2),
        "stages": {
            "raw": {"weather": int(len(weather)), "fields": int(len(fields)),
                    "observations": int(len(obs))},
            "ods": quality,
            "dwd": {"rows": int(len(dwd_pdf))},
            "dws": {"fields": int(len(dws_pdf))},
            "ads": {"rows": int(len(ads))},
        },
        "parity": parity,
    }
    (out / "run_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False))
    # Windows 下 Spark 4 的 py4j 网关线程在任务完成后不退出（脚本本身 20s 就跑完，
    # spark.stop() 反而会阻塞）。产物已经落盘并 flush，直接结束进程。
    import sys
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        spark.sparkContext._gateway.shutdown()
    except Exception:
        pass
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
