# -*- coding: utf-8 -*-
"""WP5 Spark 参数表化：按类计算 θ=P75(train s0)、K=P95(train s0) 与样本统计。

输入：data_v9/labels/severity_s0.parquet
      data_v9/labels/split_assignments.parquet
      data_v9/labels/constructed_events_v3.parquet（提供可预警类集合）
      data_v9/labels/disease_params.csv（evidence 来源）
输出：data_v9/spark/param_table.parquet
      data_v9/labels/theta_by_class.csv（在线读取，旧文件先备份 .bak）
      data_v9/labels/param_meta.json（theta_version / 生成时间 / 行数 / 输入哈希）

列顺序固定：class,crop,theta,K,n_train,n_train_s0,n_total,n_s0,
            s0_median,s0_p75,s0_sd,s0_min,s0_max,s0_source,evidence
"""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
L = ROOT / "data_v9" / "labels"
S = ROOT / "data_v9" / "spark"
S0 = L / "severity_s0.parquet"
SPLITS = L / "split_assignments.parquet"
EVENTS = L / "constructed_events_v3.parquet"
PARAMS = L / "disease_params.csv"
OUT_PARQUET = S / "param_table.parquet"
OUT_CSV = L / "theta_by_class.csv"
META = L / "param_meta.json"

COLUMNS = ["class", "crop", "theta", "K", "n_train", "n_train_s0", "n_total", "n_s0",
           "s0_median", "s0_p75", "s0_sd", "s0_min", "s0_max", "s0_source", "evidence"]


def sha_of(p: Path) -> str:
    h = hashlib.sha256()
    if p.is_dir():
        for f in sorted(x for x in p.rglob("*") if x.is_file()):
            h.update(f.relative_to(p).as_posix().encode())
            h.update(f.read_bytes())
    elif p.exists():
        h.update(p.read_bytes())
    return h.hexdigest()


def main() -> int:
    import sys
    import time as _time
    t_start = _time.time()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import build_spark

    S.mkdir(parents=True, exist_ok=True)
    old = pd.read_csv(OUT_CSV) if OUT_CSV.exists() else None
    if OUT_CSV.exists():
        shutil.copy2(OUT_CSV, OUT_CSV.with_suffix(".csv.bak"))

    spark = build_spark("cropguard-params", partitions=4)
    from pyspark.sql import functions as F

    s0 = spark.read.parquet(str(S0)).drop("split")
    sa = spark.read.parquet(str(SPLITS)).select("image_id", "split")
    df = s0.join(sa, on="image_id", how="left")
    df = df.filter(F.col("split").isin("train", "val", "test"))
    train = df.filter(F.col("split") == "train")

    agg = (train.groupBy("class", "crop").agg(
        F.count("*").alias("n_train"),
        F.count("s0").alias("n_train_s0"),
        F.percentile("s0", 0.75).alias("s0_p75"),
        F.percentile("s0", 0.95).alias("K"),
        F.median("s0").alias("s0_median"),
        F.stddev("s0").alias("s0_sd"),
        F.min("s0").alias("s0_min"),
        F.max("s0").alias("s0_max"),
        F.first("s0_source", ignorenulls=True).alias("s0_source"),
    ))
    tot = df.groupBy("class").agg(F.count("*").alias("n_total"),
                                  F.count("s0").alias("n_s0"))
    ev_classes = spark.read.parquet(str(EVENTS)).select("class").distinct()
    params = spark.read.option("header", True).option("encoding", "UTF-8").csv(str(PARAMS))
    params = params.select("class", "evidence")

    out = (agg.join(tot, on="class", how="inner")
              .join(ev_classes, on="class", how="inner")
              .join(params, on="class", how="left")
              .withColumn("theta", F.round(F.col("s0_p75"), 6))
              .withColumn("K", F.round(F.col("K"), 6))
              .withColumn("s0_median", F.round(F.col("s0_median"), 6))
              .withColumn("s0_p75", F.round(F.col("s0_p75"), 6))
              .withColumn("s0_sd", F.round(F.col("s0_sd"), 6))
              .withColumn("s0_min", F.round(F.col("s0_min"), 6))
              .withColumn("s0_max", F.round(F.col("s0_max"), 6))
              .select(*COLUMNS)
              .orderBy("crop", "class"))
    out.write.mode("overwrite").parquet(str(OUT_PARQUET))

    pdf = out.toPandas()[COLUMNS]
    pdf["evidence"] = pdf["evidence"].fillna("unknown")
    pdf.to_csv(OUT_CSV, index=False, encoding="utf-8-sig")

    if old is not None:
        m = old.merge(pdf, on="class", suffixes=("_old", "_new"))
        d_theta = float((m["theta_old"] - m["theta_new"]).abs().max())
        d_k = float((m["K_old"] - m["K_new"]).abs().max())
    else:
        d_theta = d_k = 0.0

    version = "theta-" + time.strftime("%Y%m%d-%H%M%S") + "-" + sha_of(OUT_CSV)[:8]
    meta = {
        "theta_version": version, "param_version": version,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "rows": int(len(pdf)),
        "produced_by": "spark/jobs/v9/s5_params.py",
        "elapsed_s": round(_time.time() - t_start, 2),
        "inputs": {str(p.relative_to(ROOT)): sha_of(p) for p in (S0, SPLITS, EVENTS, PARAMS)},
        "parquet": str(OUT_PARQUET.relative_to(ROOT)),
        "csv": str(OUT_CSV.relative_to(ROOT)),
        "columns": COLUMNS,
    }
    META.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    print(json.dumps({
        "rows": len(pdf), "theta_version": version,
        "max_diff_theta_vs_old": d_theta, "max_diff_K_vs_old": d_k,
        "parquet": str(OUT_PARQUET), "csv": str(OUT_CSV),
    }, ensure_ascii=False, indent=1))
    if d_theta >= 1e-6 or d_k >= 1e-6:
        print("FAIL: 新旧 θ/K 差异超过 1e-6")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
