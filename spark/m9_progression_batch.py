# -*- coding: utf-8 -*-
"""spark/m9_progression_batch.py —— 病情趋势推演（R1）的 Spark 离线批量版。

定位（红线）：
  · **只做离线批量推演/对拍**，不接在线识别/预警（在线链路走 pandas 单条 project）；
  · 输入是带坐标/严重度/环境的一条条识别结果（模拟或历史批算），不是实时流；
  · 输出只含风险等级/趋势/窗口/置信度 + 模型内部状态（state_d*，仅对拍/验证用，
    不是病叶率/发病率）。

实现：
  · 与 agri/warning/progression.py 的标量公式逐项一致（温度梯形响应、RH 线性、
    降雨封顶修正、逻辑斯蒂离散步、虫害积温），不做近似；
  · 批量输入每条记录只有一套环境（temp/rh/rain），7 天按同一环境重复——这是批量
    模拟的显式简化，报告里必须写；在线单条可用逐日预报；
  · 分区按 region（无 region 则随机），分区数可配，记录在 meta。

用法（本机）：
  python spark/m9_progression_batch.py --input data/warning/bench/prog_10k.csv \
      --out data/warning/bench/spark_10k.csv --master "local[2]" --partitions 8 --collect
用法（集群）：
  spark-submit --master spark://master:7077 spark/m9_progression_batch.py \
      --input hdfs:///user/hadoop/m9/in/prog_500k.csv \
      --out hdfs:///user/hadoop/m9/out_500k --format parquet --partitions 8
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path

from pyspark.sql import SparkSession, functions as F

ROOT = Path(__file__).resolve().parents[1]
PARAMS_PATH = ROOT / "data" / "warning" / "progression_params.json"


def _args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--input", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--master", default=os.environ.get("AGRI_SPARK_MASTER", "local[2]"))
    p.add_argument("--partitions", type=int, default=8)
    p.add_argument("--format", default="parquet", choices=["parquet", "csv"])
    p.add_argument("--collect", action="store_true",
                   help="把结果收回到 driver 写成单文件 CSV（本机无 winutils 时用）")
    p.add_argument("--meta-out", default="")
    p.add_argument("--params", default=str(PARAMS_PATH))
    p.add_argument("--app-name", default="agri-progression-batch")
    return p.parse_args()


def _profile_frame(spark: SparkSession, params: dict):
    rows = []
    for key, prof in (params.get("profiles") or {}).items():
        crop, disease = key.split("|", 1)
        th = params["thermal_profiles"].get(prof.get("thermal") or "") or {}
        rows.append((crop, disease, prof["family"],
                     float(th["tmin"]) if th else None,
                     float(th["topt_lo"]) if th else None,
                     float(th["topt_hi"]) if th else None,
                     float(th["tmax"]) if th else None))
    schema = ["crop", "disease", "family", "tmin", "topt_lo", "topt_hi", "tmax"]
    return spark.createDataFrame(rows, schema)


def _seed_frame(spark: SparkSession, params: dict):
    seeds = params["params"]["severity_seed"]["value"]
    rows = [(k, float(v)) for k, v in seeds.items()]
    return spark.createDataFrame(rows, ["sev_key", "seed"])


def main() -> int:
    a = _args()
    t0 = time.perf_counter()
    params = json.loads(Path(a.params).read_text(encoding="utf-8"))
    p = {k: v["value"] for k, v in params["params"].items()}

    spark = (SparkSession.builder
             .appName(a.app_name)
             .master(a.master)
             .config("spark.sql.shuffle.partitions", str(a.partitions))
             .config("spark.driver.memory", os.environ.get("AGRI_SPARK_DRIVER_MEM", "2g"))
             .config("spark.executor.memory", os.environ.get("AGRI_SPARK_EXEC_MEM", "2g"))
             .getOrCreate())
    spark.sparkContext.setLogLevel("WARN")

    df = spark.read.option("header", True).option("inferSchema", True).csv(a.input)
    if "row_id" not in df.columns:
        df = df.withColumn("row_id", F.monotonically_increasing_id().cast("string"))
    for c in ("crop", "disease", "severity", "stage", "region"):
        if c not in df.columns:
            df = df.withColumn(c, F.lit(""))
    for c in ("temp", "rh", "rain", "conf"):
        if c not in df.columns:
            df = df.withColumn(c, F.lit(None).cast("double"))

    n_rows = df.count()
    n_parts = a.partitions
    df = df.repartition(n_parts, F.col("region")) if "region" in df.columns \
        else df.repartition(n_parts)

    prof = _profile_frame(spark, params)
    seeds = _seed_frame(spark, params)
    df = (df.withColumn("_sev", F.lower(F.trim(F.col("severity"))))
          .withColumn("_sev", F.when(F.col("_sev") == "moderate_heavy", F.lit("moderate"))
                      .otherwise(F.col("_sev")))
          .join(seeds, F.col("_sev") == F.col("sev_key"), "left")
          .drop("sev_key")
          .join(prof, ["crop", "disease"], "left"))

    temp_raw = F.col("temp").cast("double")
    rh_raw = F.col("rh").cast("double")
    rain = F.coalesce(F.col("rain").cast("double"), F.lit(0.0))
    conf = F.col("conf").cast("double")
    temp = F.when(temp_raw.isNull(), F.lit(26.0)).otherwise(temp_raw)
    rh = F.when(rh_raw.isNull(), F.lit(88.0)).otherwise(rh_raw)
    weather_ok = temp_raw.isNotNull() & rh_raw.isNotNull()

    available = (F.col("family").isNotNull() & F.col("seed").isNotNull()
                 & ~F.col("_sev").isin("healthy", "none", ""))

    # 温度梯形响应（与标量 _temp_factor 一致）
    tf = (F.when((temp > F.col("tmin")) & (temp < F.col("tmax")),
                 F.when(temp < F.col("topt_lo"),
                        (temp - F.col("tmin")) / (F.col("topt_lo") - F.col("tmin")))
                 .when(temp <= F.col("topt_hi"), F.lit(1.0))
                 .otherwise((F.col("tmax") - temp) / (F.col("tmax") - F.col("topt_hi"))))
          .otherwise(F.lit(0.0)))
    rhf = F.least(F.greatest((rh - F.lit(float(p["rh_min_pct"]))) /
                             F.lit(float(p["rh_opt_pct"]) - float(p["rh_min_pct"])),
                             F.lit(0.0)), F.lit(1.0))
    rb = (F.when(rain > F.lit(float(p["rain_wet_mm"])),
                 F.least(F.lit(float(p["rain_boost_max"])),
                         F.lit(float(p["rain_boost_per_wet_day"])) *
                         (rain - F.lit(float(p["rain_wet_mm"]))) /
                         F.lit(float(p["rain_wet_mm"]))))
          .otherwise(F.lit(0.0)))
    stage_f = (F.when(F.lower(F.trim(F.col("stage"))) == "seedling", F.lit(1.10))
               .when(F.lower(F.trim(F.col("stage"))) == "heading", F.lit(1.15))
               .when(F.lower(F.trim(F.col("stage"))) == "flowering", F.lit(1.15))
               .when(F.lower(F.trim(F.col("stage"))) == "fruiting", F.lit(1.10))
               .otherwise(F.lit(1.0)))
    r0 = (F.lit(float(p["r_base_day"])) * tf * rhf * stage_f * (F.lit(1.0) + rb))
    r_f = F.when((tf <= 0) | (rhf <= 0), F.lit(-float(p["decline_rate_day"]))).otherwise(r0)
    dev = (F.when((temp <= F.lit(float(p["pest_base_temp_c"]))) |
                  (temp >= F.lit(float(p["pest_upper_c"]))), F.lit(0.0))
           .otherwise((temp - F.lit(float(p["pest_base_temp_c"]))) /
                      F.lit(float(p["pest_dd_per_generation"]))))

    # 物化为列：后续 SQL 临时视图只能引用已存在的列
    df = df.withColumn("r_f", r_f).withColumn("dev", dev) \
           .withColumn("_weather_ok", weather_ok) \
           .withColumn("_available", available)
    available = F.col("_available")
    weather_ok = F.col("_weather_ok")

    light_max = float(p["risk_bands"]["light_max"])
    medium_max = float(p["risk_bands"]["medium_max"])
    best_max = float(p["window_bands"]["best_max"])
    sub_max = float(p["window_bands"]["suboptimal_max"])
    crit_max = float(p["window_bands"]["critical_max"])
    band = float(p["trend_band"])

    def grade(c):
        return (F.when(c < F.lit(light_max), F.lit("light"))
                .when(c < F.lit(medium_max), F.lit("medium"))
                .otherwise(F.lit("severe")))

    def wlevel(c):
        return (F.when(c <= F.lit(best_max), F.lit("best"))
                .when(c <= F.lit(sub_max), F.lit("suboptimal"))
                .when(c <= F.lit(crit_max), F.lit("critical"))
                .otherwise(F.lit("past")))

    # 基准列：risk_d0 / win_d0 + 逐日所需的环境修正（只算一次）
    df = df.withColumn("risk_d0", grade(F.col("seed").cast("double"))) \
           .withColumn("win_d0", wlevel(F.col("seed").cast("double")))
    df.createOrReplaceTempView("prog_base")

    # 逐日推进用 Spark SQL 临时视图，而不是 Python Column 表达式树：
    #   · Column 表达式每天把前一天复制两次（n + r*n*(1-n)），7 天后计划树指数膨胀，
    #     实测 1 万行在 driver 端 java.lang.OutOfMemoryError；
    #   · SQL 视图每天只引用上一视图的 state 列，计划保持线性，且仍是原生 Spark 分布式执行。
    prev_view, prev_state = "prog_base", "seed"
    for i in range(1, 8):
        nxt = prev_state
        state_expr = (
            f"CASE WHEN {nxt} IS NULL THEN CAST(NULL AS DOUBLE) "
            f"WHEN family IN ('fungal','borrowed') THEN "
            f"LEAST(GREATEST({nxt} + r_f*{nxt}*(1-{nxt}), 0.0), 1.0) "
            f"WHEN family = 'pest' THEN "
            f"LEAST({nxt}*(1 + {float(p['pest_growth_per_generation'])}*dev), 1.0) "
            f"ELSE {nxt} END")
        sql = f"""
            SELECT *,
              {state_expr} AS state_d{i},
              CASE WHEN ({state_expr}) < {light_max} THEN 'light'
                   WHEN ({state_expr}) < {medium_max} THEN 'medium'
                   ELSE 'severe' END AS risk_d{i},
              CASE WHEN ({state_expr}) <= {best_max} THEN 'best'
                   WHEN ({state_expr}) <= {sub_max} THEN 'suboptimal'
                   WHEN ({state_expr}) <= {crit_max} THEN 'critical'
                   ELSE 'past' END AS win_d{i}
            FROM {prev_view}
        """
        # 每个 state_expr 在 SQL 里出现 3 次，但都是同一列引用，不会复制整棵表达式树
        dfi = spark.sql(sql)
        dfi.createOrReplaceTempView(f"prog_{i}")
        prev_view, prev_state = f"prog_{i}", f"state_d{i}"

    df = spark.sql(f"SELECT * FROM {prev_view}")

    # 主窗口：从 day0 起连续同级
    w0 = F.col("win_d0")
    same = F.lit(True)
    end = F.lit(0)
    for i in range(1, 8):
        same = same & (F.col(f"win_d{i}") == w0)
        end = F.when(same, F.lit(i)).otherwise(end)

    seed = F.col("seed").cast("double")
    rel = (F.col("state_d7") - seed) / seed
    trend = (F.when(rel > F.lit(band), F.lit("rising"))
             .when(rel < F.lit(-band), F.lit("declining"))
             .otherwise(F.lit("stable")))

    wq = F.when(weather_ok, F.lit(1)).otherwise(F.lit(0))
    stage_q = F.when(~F.lower(F.trim(F.col("stage"))).isin("", "none", "unknown")
                     & F.col("stage").isNotNull(), F.lit(1)).otherwise(F.lit(0))
    conf_q = (F.when(conf.isNull(), F.lit(1))
              .when(conf >= F.lit(float(p["confidence_auto_pct"])), F.lit(2))
              .when(conf >= F.lit(float(p["confidence_low_pct"])), F.lit(1))
              .otherwise(F.lit(0)))
    total_q = wq + stage_q + conf_q
    confidence = (F.when(F.col("family") == "borrowed",
                         F.when(total_q >= 2, F.lit("medium")).otherwise(F.lit("low")))
                  .otherwise(F.when(total_q >= 5, F.lit("high"))
                             .when(total_q >= 2, F.lit("medium")).otherwise(F.lit("low"))))

    r3, r5, r7 = F.col("risk_d3"), F.col("risk_d5"), F.col("risk_d7")
    rising = trend == "rising"
    score = (F.when((r7 == "severe") & rising, F.lit(3))
             .when((r7 == "severe") | ((r5 == "medium") & rising) |
                   ((r7 == "medium") & rising), F.lit(2))
             .when((r3 == "medium") | rising, F.lit(1)).otherwise(F.lit(0)))
    score = (F.when(confidence == "low", F.least(score, F.lit(1)))
             .when(confidence == "medium", F.least(score, F.lit(2))).otherwise(score))
    score = F.when(available, score).otherwise(F.lit(0))

    reason = (F.when(available, F.lit(""))
              .when(F.col("family").isNull(), F.lit("disease_not_in_progression_profiles"))
              .when(F.col("_sev").isin("healthy", "none", ""), F.lit("healthy_or_no_seed"))
              .otherwise(F.lit("severity_unknown")))

    out = df.select(
        F.col("row_id").cast("string").alias("row_id"),
        available.cast("int").alias("available"),
        F.when(available, F.col("family")).otherwise(F.lit("none")).alias("model_family"),
        F.coalesce(seed, F.lit(0.0)).alias("seed"),
        F.when(available, F.col("risk_d0")).otherwise(F.lit("none")).alias("risk_now"),
        F.when(available, r3).otherwise(F.lit("none")).alias("risk_3d"),
        F.when(available, r5).otherwise(F.lit("none")).alias("risk_5d"),
        F.when(available, r7).otherwise(F.lit("none")).alias("risk_7d"),
        F.when(available, trend).otherwise(F.lit("not_applicable")).alias("trend"),
        F.when(available, w0).otherwise(F.lit("none")).alias("window_level"),
        F.lit(0).alias("window_start_day"),
        F.when(available, end).otherwise(F.lit(0)).alias("window_end_day"),
        F.when(available, end + 1).otherwise(F.lit(0)).alias("window_days"),
        F.when(available, confidence).otherwise(F.lit("low")).alias("confidence"),
        score.alias("signal_score"),
        reason.alias("reason"),
        *[F.col(f"state_d{i}").alias(f"state_d{i}") for i in range(1, 8)],
    )

    # 计算计时：cache + count 触发全部推演；写盘单独计时
    t_compute0 = time.perf_counter()
    out = out.cache()
    n_out = out.count()
    t_compute = time.perf_counter() - t_compute0

    t_write0 = time.perf_counter()
    if a.collect:
        pdf = out.toPandas()
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        pdf.to_csv(a.out, index=False, encoding="utf-8")
    else:
        (out.write.mode("overwrite").option("header", True)
         .format(a.format).save(a.out))
    t_write = time.perf_counter() - t_write0

    conf = spark.sparkContext.getConf()
    meta = {
        "script": "spark/m9_progression_batch.py",
        "app_name": a.app_name,
        "app_id": spark.sparkContext.applicationId,
        "master": a.master,
        "input": a.input,
        "output": a.out,
        "output_format": ("csv_collect" if a.collect else a.format),
        "rows_in": int(n_rows),
        "rows_out": int(n_out),
        "partitions": int(n_parts),
        "default_parallelism": int(spark.sparkContext.defaultParallelism),
        "driver_memory": conf.get("spark.driver.memory", ""),
        "executor_memory": conf.get("spark.executor.memory", ""),
        "compute_seconds": round(t_compute, 3),
        "write_seconds": round(t_write, 3),
        "total_seconds": round(time.perf_counter() - t0, 3),
        "throughput_rows_per_s_compute": round(n_out / max(t_compute, 1e-9), 1),
        "spark_version": spark.version,
        "params_version": params.get("version"),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "note": "批量输入每条只有一套环境、7 天重复；内部状态 state_d* 仅用于对拍/验证",
    }
    if a.meta_out:
        Path(a.meta_out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.meta_out).write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=1))
    spark.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
