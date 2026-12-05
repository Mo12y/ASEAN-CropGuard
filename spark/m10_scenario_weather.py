# -*- coding: utf-8 -*-
"""M10 场景化气象链路：RAW → ODS → DWD → DWS → ADS。

输入（RAW，由 cropguard.scenario.export_raw 落盘）
  scenarios.csv  场景配置（模拟地点/时间）
  samples.csv    真实公开图片样本 + 原始类别标签 + 场景分配
  weather.csv    模拟气象（逐小时，source=synthetic）
  assoc.csv      样本→场景→气象窗口关联

输出（ADS/DWS）
  ods_weather.csv        清洗后逐小时气象（合法范围、去重）
  dwd_weather.csv        逐小时明细 + 场景维度
  dwd_samples.csv        样本明细 + 场景 + 标签
  dwd_scenarios.csv      场景明细 + 记录数
  dws_features.csv       样本 × 窗口（3/7/14 天）气象特征
  ads_training.csv       训练表（特征 + 标签 + 分组键）
  run_meta.json          计数、耗时、版本、run_id

Windows 说明
------------
本机无 winutils.exe，Spark 直接写文件会在 setPermission 处失败；因此所有
join/窗口/聚合仍在 Spark 执行，结果 `collect()` 回 driver 后用 pandas 落 CSV。
这是本项目既有做法（见 spark/m7、m9 与 docs/DEMO.md），不改变"由 Spark 计算"的事实。

口径
----
窗口 = 事件前 window_days 天（含首尾）。
high_humidity_hours = RH ≥ 90 的小时数；high_humidity_days = 当天 ≥12 个这样的小时。
th_combo_hours = 20–28°C 且 RH ≥ 90 的小时数。
consecutive_rain_days = 窗口内最长连续有雨天数（日雨量 > 0）。
missing_rate = 1 − 实际小时数 / (window_days × 24)。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from pyspark.sql import SparkSession, Window, functions as F
from pyspark.sql.types import DoubleType, IntegerType

ROOT = Path(__file__).resolve().parents[1]

TEMP_LO, TEMP_HI, RH_HI = 20.0, 28.0, 90.0
HIGH_HUMID_HOURS_DAY = 12
FEATURE_VERSION = "wxfeat-v1.0"
RULE_VERSION = "wxsim-v1.0"


def build_spark(master: str = "local[1]", app: str = "m10-scenario-weather") -> SparkSession:
    return (SparkSession.builder.master(master).appName(app)
            .config("spark.ui.enabled", "false")
            .config("spark.sql.shuffle.partitions", "4")
            .config("spark.driver.memory", "2g")
            .config("spark.sql.session.timeZone", "Asia/Bangkok")
            .getOrCreate())


def _read(spark, path: Path, name: str):
    p = path / name
    if not p.exists():
        raise FileNotFoundError(f"缺少 RAW 输入：{p}")
    if p.stat().st_size <= 2:            # 只有表头/空文件
        return None
    return (spark.read.option("header", True).option("inferSchema", True)
            .csv(str(p)))


def build(spark, raw: Path) -> dict:
    t0 = time.time()
    stages: dict[str, dict] = {}

    # ------------------------------------------------------------ RAW
    scen_raw = _read(spark, raw, "scenarios.csv")
    samp_raw = _read(spark, raw, "samples.csv")
    wx_raw = _read(spark, raw, "weather.csv")
    assoc_raw = _read(spark, raw, "assoc.csv")
    if wx_raw is None or assoc_raw is None or samp_raw is None:
        raise ValueError("RAW 层缺少 weather/samples/assoc")
    stages["raw"] = {
        "scenarios": scen_raw.count() if scen_raw is not None else 0,
        "samples": samp_raw.count(), "weather": wx_raw.count(),
        "assoc": assoc_raw.count(),
    }

    # ------------------------------------------------------------ ODS：清洗 + 去重
    wx = (wx_raw
          .withColumn("hour", F.col("hour").cast(IntegerType()))
          .withColumn("temp_c", F.col("temp_c").cast(DoubleType()))
          .withColumn("rh_pct", F.col("rh_pct").cast(DoubleType()))
          .withColumn("rain_mm", F.coalesce(F.col("rain_mm").cast(DoubleType()), F.lit(0.0)))
          .withColumn("wind_ms", F.col("wind_ms").cast(DoubleType()))
          .withColumn("date", F.to_date("date"))
          .dropDuplicates(["id"]))
    n_dedup = wx.count()
    valid = (F.col("temp_c").isNotNull() & F.col("rh_pct").isNotNull()
             & (F.col("temp_c") >= -5) & (F.col("temp_c") <= 45)
             & (F.col("rh_pct") >= 20) & (F.col("rh_pct") <= 100)
             & (F.col("rain_mm") >= 0))
    ods = wx.filter(valid)
    n_bad = n_dedup - ods.count()
    stages["ods"] = {"weather_in": stages["raw"]["weather"], "weather_dedup": n_dedup,
                     "weather_valid": ods.count(), "rejected_out_of_range": n_bad,
                     "duplicates_removed": stages["raw"]["weather"] - n_dedup}

    # ------------------------------------------------------------ DWD：明细 + 维度
    scen = (scen_raw.select("scenario_id", "scenario_name", "crop", "disease",
                            "location_country", "location_province", "county",
                            "latitude", "longitude", "assumed_start_date",
                            "assumed_end_date", "dataset_id", "weather_regime",
                            "label_mode", "qualification"))
    dwd_weather = (ods.alias("w").join(scen.alias("s"), "scenario_id", "left")
                   .select("w.id", "w.scenario_id", "w.ts", "w.date", "w.hour",
                           "w.temp_c", "w.rh_pct", "w.rain_mm", "w.wind_ms",
                           "w.regime", "w.source", "w.data_status",
                           F.col("s.crop"), F.col("s.disease"),
                           F.col("s.weather_regime").alias("scenario_regime")))
    samp = (samp_raw.select("sample_id", "dataset_id", "scenario_id", "crop", "disease",
                            "image_label", "label", "label_source",
                            "sim_label", "sim_label_source")
            .withColumn("label", F.col("label").cast(IntegerType()))
            .withColumn("sim_label", F.col("sim_label").cast(IntegerType())))
    dwd_samples = samp.join(scen.select("scenario_id", "weather_regime"), "scenario_id", "left")
    dwd_scenarios = (scen.join(ods.groupBy("scenario_id").agg(
        F.count("*").alias("n_hours"),
        F.countDistinct("date").alias("n_days"),
        F.min("date").alias("data_start"), F.max("date").alias("data_end")),
        "scenario_id", "left"))
    assoc = (assoc_raw.select("sample_id", "dataset_id", "scenario_id", "crop", "disease",
                              "image_label", "assumed_event_start", "window_days",
                              "weather_window_start", "weather_window_end",
                              "association_method")
             .withColumn("window_days", F.col("window_days").cast(IntegerType()))
             .withColumn("weather_window_start", F.to_date("weather_window_start"))
             .withColumn("weather_window_end", F.to_date("weather_window_end"))
             .dropDuplicates(["sample_id", "window_days"]))
    stages["dwd"] = {"weather": dwd_weather.count(), "samples": dwd_samples.count(),
                     "scenarios": dwd_scenarios.count(), "assoc": assoc.count()}

    # ------------------------------------------------------------ DWS：样本 × 窗口特征
    joined = (assoc.alias("a").join(
        ods.alias("w"),
        (F.col("a.scenario_id") == F.col("w.scenario_id"))
        & (F.col("w.date") >= F.col("a.weather_window_start"))
        & (F.col("w.date") <= F.col("a.weather_window_end")), "inner")
        .select("a.sample_id", "a.scenario_id", "a.crop", "a.disease",
                "a.window_days", "a.weather_window_start", "a.weather_window_end",
                "w.date", "w.temp_c", "w.rh_pct", "w.rain_mm"))

    hourly = joined.withColumn(
        "suitable", ((F.col("temp_c") >= TEMP_LO) & (F.col("temp_c") <= TEMP_HI)
                     & (F.col("rh_pct") >= RH_HI)).cast("int")
    ).withColumn("humid", (F.col("rh_pct") >= RH_HI).cast("int"))

    agg = hourly.groupBy("sample_id", "scenario_id", "crop", "disease", "window_days",
                         "weather_window_start", "weather_window_end").agg(
        F.round(F.avg("temp_c"), 2).alias("tmean_c"),
        F.round(F.max("temp_c"), 1).alias("tmax_c"),
        F.round(F.min("temp_c"), 1).alias("tmin_c"),
        F.round(F.avg("rh_pct"), 1).alias("rh_mean"),
        F.sum("humid").alias("high_humidity_hours"),
        F.sum("suitable").alias("th_combo_hours"),
        F.round(F.sum("rain_mm"), 1).alias("rain_sum_mm"),
        F.count("*").alias("n_hours"),
        F.countDistinct("date").alias("n_days"))

    daily = hourly.groupBy("sample_id", "window_days", "date").agg(
        F.round(F.sum("rain_mm"), 2).alias("day_rain"),
        F.sum("humid").alias("day_humid_hours"))

    daily2 = (daily.withColumn("rain_day", (F.col("day_rain") > 0).cast("int"))
              .withColumn("humid_day",
                          (F.col("day_humid_hours") >= HIGH_HUMID_HOURS_DAY).cast("int")))
    w_all = Window.partitionBy("sample_id", "window_days").orderBy("date")
    w_rain = Window.partitionBy("sample_id", "window_days", "rain_day").orderBy("date")
    islands = (daily2.withColumn("rn", F.row_number().over(w_all))
               .withColumn("rn2", F.row_number().over(w_rain))
               .withColumn("grp", F.col("rn") - F.col("rn2")))
    runs = (islands.filter(F.col("rain_day") == 1)
            .groupBy("sample_id", "window_days", "grp").agg(F.count("*").alias("run_len")))
    max_run = (runs.groupBy("sample_id", "window_days")
               .agg(F.max("run_len").alias("consecutive_rain_days")))
    day_agg = daily2.groupBy("sample_id", "window_days").agg(
        F.sum("rain_day").alias("rain_days"),
        F.sum("humid_day").alias("high_humidity_days"))

    features = (agg.join(max_run, ["sample_id", "window_days"], "left")
                .join(day_agg, ["sample_id", "window_days"], "left")
                .fillna({"consecutive_rain_days": 0, "rain_days": 0,
                         "high_humidity_days": 0})
                .withColumn("missing_rate",
                            F.round(F.greatest(F.lit(0.0),
                                               F.lit(1.0) - F.col("n_hours") /
                                               (F.col("window_days") * 24.0)), 4))
                .withColumn("feature_version", F.lit(FEATURE_VERSION))
                .withColumn("rule_version", F.lit(RULE_VERSION))
                .withColumn("source", F.lit("synthetic")))
    n_feat = features.count()
    stages["dws"] = {"features": n_feat, "windows": [3, 7, 14]}

    # ------------------------------------------------------------ ADS：训练表
    train = (features.alias("f").join(
        dwd_samples.alias("s"),
        (F.col("f.sample_id") == F.col("s.sample_id"))
        & (F.col("f.scenario_id") == F.col("s.scenario_id")), "inner")
        .select("f.sample_id", "f.scenario_id", "f.crop", "f.disease", "f.window_days",
                "f.tmean_c", "f.tmax_c", "f.tmin_c", "f.rh_mean",
                "f.high_humidity_hours", "f.high_humidity_days", "f.rain_sum_mm",
                "f.rain_days", "f.consecutive_rain_days", "f.th_combo_hours",
                "f.missing_rate", "f.n_hours", "f.n_days",
                "f.feature_version", "f.rule_version",
                F.col("s.image_label"), F.col("s.label").alias("observed_label"),
                F.col("s.sim_label").alias("simulated_label"),
                F.col("s.label_source"), F.col("s.sim_label_source"),
                F.col("s.weather_regime")))
    n_train = train.count()
    stages["ads"] = {"training_rows": n_train,
                     "positive_observed": train.filter(F.col("observed_label") == 1).count(),
                     "positive_simulated": train.filter(F.col("simulated_label") == 1).count()}

    # 场景级特征（前端总览用：每个场景 × 窗口一条）
    scen_feat = (hourly.groupBy("scenario_id", "window_days").agg(
        F.round(F.avg("temp_c"), 2).alias("tmean_c"),
        F.round(F.avg("rh_pct"), 1).alias("rh_mean"),
        F.round(F.sum("rain_mm"), 1).alias("rain_sum_mm"),
        F.sum("suitable").alias("th_combo_hours"),
        F.count("*").alias("n_hours"),
        F.countDistinct("date").alias("n_days"))
        .withColumn("feature_version", F.lit(FEATURE_VERSION)))
    stages["dws"]["scenario_features"] = scen_feat.count()

    elapsed = round(time.time() - t0, 2)
    return {"ods_weather": ods, "dwd_weather": dwd_weather, "dwd_samples": dwd_samples,
            "dwd_scenarios": dwd_scenarios, "dws_features": features,
            "dws_scenario_features": scen_feat, "ads_training": train,
            "stages": stages, "elapsed_s": elapsed,
            "spark_version": spark.version,
            "app_id": spark.sparkContext.applicationId}


def _write(df, path: Path, name: str) -> int:
    """collect 到 driver 写单文件 CSV（本机无 winutils 时的既有做法）。"""
    rows = [r.asDict() for r in df.collect()]
    path.mkdir(parents=True, exist_ok=True)
    import csv as _csv
    p = path / f"{name}.csv"
    cols = list(rows[0].keys()) if rows else [f.name for f in df.schema.fields]
    with p.open("w", encoding="utf-8", newline="") as fh:
        w = _csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return len(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", default=str(Path(ROOT) / "data_v4" / "raw" / "scenario_weather"))
    ap.add_argument("--out", default=str(Path(ROOT) / "data_v4" / "ads" / "scenario_weather"))
    ap.add_argument("--dwd", default=str(Path(ROOT) / "data_v4" / "dwd" / "scenario_weather"))
    ap.add_argument("--dws", default=str(Path(ROOT) / "data_v4" / "dws_spark" / "scenario_weather"))
    ap.add_argument("--master", default=os.environ.get("AGRI_SPARK_MASTER", "local[1]"))
    ap.add_argument("--run-id", default="")
    args = ap.parse_args()

    raw, out = Path(args.raw), Path(args.out)
    dwd, dws = Path(args.dwd), Path(args.dws)
    spark = build_spark(args.master)
    try:
        res = build(spark, raw)
        n = {}
        n["ods_weather"] = _write(res["ods_weather"], out / "ods", "ods_weather")
        n["dwd_weather"] = _write(res["dwd_weather"], dwd, "dwd_weather")
        n["dwd_samples"] = _write(res["dwd_samples"], dwd, "dwd_samples")
        n["dwd_scenarios"] = _write(res["dwd_scenarios"], dwd, "dwd_scenarios")
        n["dws_features"] = _write(res["dws_features"], dws, "dws_features")
        n["dws_scenario_features"] = _write(res["dws_scenario_features"], dws,
                                            "dws_scenario_features")
        n["ads_training"] = _write(res["ads_training"], out, "ads_training")
        meta = {"run_id": args.run_id or ("M10-" + time.strftime("%Y%m%d%H%M%S")),
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "master": args.master, "spark_version": res["spark_version"],
                "app_id": res["app_id"], "elapsed_s": res["elapsed_s"],
                "feature_version": FEATURE_VERSION, "rule_version": RULE_VERSION,
                "stages": res["stages"], "outputs": n,
                "write_mode": "collect_to_driver_csv",
                "raw_dir": str(raw), "out_dir": str(out)}
        (out).mkdir(parents=True, exist_ok=True)
        (out / "run_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(meta, ensure_ascii=False))
    finally:
        spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
