# -*- coding: utf-8 -*-
"""M7 Spark 分析层：多对象聚合 + 参照系计数 + 气象滚动特征。

边界（红线 4）：
  · 只做离线聚合/特征/对拍；在线推理与预警不走 Spark；
  · 输入是观测 CSV 与小时天气 CSV，输出 parquet/CSV，不直连业务 SQLite。

与 pandas 的对拍：
  python scripts/parity_warning_features.py --obs ... --weather ... 

运行（本机）：
  C:\\...\\Python313\\python.exe spark/m7_warning_features.py \
      --obs data/warning/observations.csv --weather data/warning/weather_hourly.csv \
      --out data/warning/spark --master "local[2]"
"""
import argparse
import json
import sys
from pathlib import Path

from pyspark.sql import SparkSession, functions as F, Window
from pyspark.sql.types import DoubleType, IntegerType

ROOT = Path(__file__).resolve().parents[1]


def _interp_case(col, table: list[list[float]], default: float, dtype=DoubleType()):
    """生成与 Python _interp 等价的 CASE 表达式（分段线性，两端取边界）。"""
    pts = sorted((float(a), float(b)) for a, b in table)
    expr = F.lit(float(pts[-1][1]))
    # 从右到左嵌套：x <= x0 -> y0; x < x1 -> 线性
    for i in range(len(pts) - 2, -1, -1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        slope = (y1 - y0) / (x1 - x0)
        seg = F.lit(y0) + F.lit(slope) * (col - F.lit(x0))
        expr = F.when(col <= F.lit(x0), F.lit(y0)).otherwise(
            F.when(col < F.lit(x1), seg).otherwise(expr))
    return expr.cast(dtype)


def build_spark(master: str = "local[2]", app: str = "m7-warning-features") -> SparkSession:
    return (SparkSession.builder.master(master).appName(app)
            .config("spark.ui.enabled", "false")
            .config("spark.sql.shuffle.partitions", "4")
            .config("spark.driver.memory", "2g")
            .config("spark.sql.session.timeZone", "Asia/Bangkok")
            .getOrCreate())


def load_obs(spark, path: str):
    df = (spark.read.option("header", True).option("inferSchema", True).csv(path)
          .withColumn("observed_at", F.to_timestamp("observed_at"))
          .withColumn("date", F.to_date("observed_at"))
          .withColumn("conf", F.col("conf").cast(DoubleType()))
          .withColumn("ood", F.coalesce(F.col("ood").cast(IntegerType()), F.lit(0)))
          .withColumn("batch_id", F.coalesce(F.col("batch_id"), F.lit("")))
          .withColumn("region", F.coalesce(F.col("region"), F.lit("")))
          .withColumn("is_pos", F.when(F.lower(F.col("disease")) == "healthy", 0).otherwise(1))
          .withColumn("is_auto", F.when(F.col("triage") == "auto", 1).otherwise(0))
          .withColumn("is_review", F.when(F.col("triage") == "review", 1).otherwise(0))
          .withColumn("is_reject", F.when(F.col("triage") == "reject", 1).otherwise(0)))
    return df


def daily_counts(df):
    return (df.groupBy("crop", "disease", "region", "date")
            .agg(F.count(F.lit(1)).alias("n"), F.sum("is_pos").alias("pos"),
                 F.sum("is_auto").alias("n_auto"), F.sum("is_review").alias("n_review"),
                 F.sum("is_reject").alias("n_reject"), F.sum("ood").alias("n_ood"),
                 F.avg("conf").alias("conf_mean"))
            .orderBy("crop", "disease", "region", "date"))


def object_windows(df, window_days: int, asof: str, min_obs: int = 8, min_obs_batch: int = 6):
    asof_d = F.to_date(F.lit(asof))
    cur = df.filter((F.col("date") >= F.date_sub(asof_d, window_days - 1))
                    & (F.col("date") <= asof_d))
    scope_r = (cur.groupBy("crop", "region")
               .agg(F.count(F.lit(1)).alias("n_obs"), F.sum("is_auto").alias("n_scope_auto"),
                    F.sum("is_review").alias("n_scope_review"),
                    F.sum("is_reject").alias("n_scope_reject"),
                    (F.sum("is_auto") + F.sum("is_review")).alias("n_scope_decided"),
                    F.sum("ood").alias("ood_scope"), F.avg("conf").alias("conf_scope"),
                    F.countDistinct(F.when(F.col("batch_id") != "", F.col("batch_id"))).alias("n_batches")))
    dz = cur.filter(F.lower(F.col("disease")) != "healthy")
    g_r = (dz.groupBy("crop", "disease", "region")
           .agg(F.count(F.lit(1)).alias("n_disease"), F.sum("is_pos").alias("n_pos"),
                F.sum("is_auto").alias("n_auto"), F.sum("is_review").alias("n_review"),
                F.sum("is_reject").alias("n_reject"),
                F.sum(F.when(F.col("is_auto") == 1, F.col("is_pos")).otherwise(0)).alias("n_pos_auto"))
           .filter(F.col("n_disease") >= min_obs)
           .join(scope_r, on=["crop", "region"], how="left"))

    scope_b = (cur.groupBy("crop", "batch_id")
               .agg(F.count(F.lit(1)).alias("n_obs"), F.sum("is_auto").alias("n_scope_auto"),
                    F.sum("is_review").alias("n_scope_review"),
                    F.sum("is_reject").alias("n_scope_reject"),
                    (F.sum("is_auto") + F.sum("is_review")).alias("n_scope_decided"),
                    F.sum("ood").alias("ood_scope"), F.avg("conf").alias("conf_scope")))
    g_b = (dz.filter(F.col("batch_id") != "")
           .groupBy("crop", "disease", "region", "batch_id")
           .agg(F.count(F.lit(1)).alias("n_disease"), F.sum("is_pos").alias("n_pos"),
                F.sum("is_auto").alias("n_auto"), F.sum("is_review").alias("n_review"),
                F.sum("is_reject").alias("n_reject"),
                F.sum(F.when(F.col("is_auto") == 1, F.col("is_pos")).otherwise(0)).alias("n_pos_auto"))
           .filter(F.col("n_disease") >= min_obs_batch)
           .join(scope_b, on=["crop", "batch_id"], how="left")
           .withColumn("n_batches", F.lit(1)))

    # 90 天参照系（与 pandas reference_table 同口径）：分母=区域全部观测，分子=目标病害
    # 与 pandas reference_table 一致：end=asof-8，向前 90 天 → start=asof-97
    base = df.filter((F.col("date") >= F.date_sub(asof_d, 97))
                     & (F.col("date") <= F.date_sub(asof_d, 8)))
    scope_base = base.groupBy("crop", "region").agg(
        F.count(F.lit(1)).alias("baseline_n"))
    pos_base = (base.filter(F.lower(F.col("disease")) != "healthy")
                .groupBy("crop", "disease", "region")
                .agg(F.count(F.lit(1)).alias("baseline_pos")))
    ref = (pos_base.join(scope_base, on=["crop", "region"], how="left")
           .withColumn("baseline_rate",
                       F.round((F.col("baseline_pos") + 1) / (F.col("baseline_n") + 20), 6)))
    g_r = g_r.join(ref, on=["crop", "disease", "region"], how="left")
    g_b = g_b.join(ref, on=["crop", "disease", "region"], how="left")

    def finish(g, gran: str, has_batch: bool):
        w0 = F.lit(asof).cast("string")
        start = F.date_format(F.date_sub(asof_d, window_days - 1), "yyyy-MM-dd")
        g = (g.withColumn("observed_rate_auto",
                         F.round(F.col("n_auto"), 6) / F.greatest(F.col("n_scope_auto"), F.lit(1)))
             .withColumn("review_rate", F.round(F.col("n_scope_review"), 6) /
                         F.greatest(F.col("n_obs"), F.lit(1)))
             .withColumn("reject_rate", F.round(F.col("n_scope_reject"), 6) /
                         F.greatest(F.col("n_obs"), F.lit(1)))
             .withColumn("ood_rate", F.round(F.col("ood_scope"), 6) /
                         F.greatest(F.col("n_obs"), F.lit(1)))
             .withColumn("conf_mean", F.round(F.col("conf_scope"), 6)))
        # observed_rate_all = 目标病害的 decided 行数 / scope decided 行数
        g = g.withColumn("observed_rate_all",
                         F.round(F.col("n_auto") + F.col("n_review"), 6) /
                         F.greatest(F.col("n_scope_decided"), F.lit(1)))
        g = g.withColumn("expected", F.round(
            F.col("baseline_rate") * F.col("n_scope_decided"), 6))
        g = g.withColumn("anomaly_z", F.round(
            (F.col("n_auto") + F.col("n_review") - F.col("expected")) /
            F.sqrt(F.greatest(F.col("expected"), F.lit(1.0))), 3))
        g = g.withColumn("anomaly_flag",
                         F.when(F.col("anomaly_z") >= 2.0, 1).otherwise(0))
        g = g.withColumn("object_type", F.lit("crop_disease_region_window" if gran == "region"
                                              else "crop_disease_batch_region_window"))
        g = g.withColumn("granularity", F.lit(gran))
        if not has_batch:
            g = g.withColumn("batch_id", F.lit(""))
        g = (g.withColumn("window_start", F.date_format(F.date_sub(asof_d, window_days - 1), "yyyy-MM-dd"))
             .withColumn("window_end", F.lit(asof))
             .withColumn("window_days", F.lit(window_days)))
        g = g.withColumn("object_key", F.concat_ws(
            "|", F.col("crop"), F.col("disease"), F.col("region"),
            F.when(F.col("batch_id") == "", F.lit("*")).otherwise(F.col("batch_id")),
            F.concat(F.col("window_start"), F.lit(".."), F.col("window_end"))))
        return g.select("object_type", "object_key", "granularity", "crop", "disease", "region",
                        "batch_id", "window_start", "window_end", "window_days",
                        "n_obs", "n_disease", "n_auto", "n_review", "n_reject",
                        "n_pos", "n_pos_auto", "observed_rate_all", "observed_rate_auto",
                        "review_rate", "reject_rate", "ood_rate", "conf_mean", "n_batches",
                        "baseline_n", "baseline_pos", "baseline_rate", "expected",
                        "anomaly_z", "anomaly_flag")

    return finish(g_r, "region", False).unionByName(finish(g_b, "batch", True))


def weather_daily(wx, params: dict):
    p = params["params"]
    rain_wet = float(p["rain_wet_mm"]["value"])
    rh_dew = float(p["rh_dew_pct"]["value"])
    dep_max = float(p["dewpoint_depression_c"]["value"])
    rh_high = float(p["rh_high_pct"]["value"])
    dry_rad = float(p["dry_radiation_wm2"]["value"])
    dry_wind = float(p["dry_wind_ms"]["value"])
    tmin = float(p["temp_min_c"]["value"])
    tmax = float(p["temp_max_c"]["value"])
    decay = float(p["accum_decay"]["value"])
    cut = p["grade_cut"]["value"]

    w = (wx.withColumn("time", F.to_timestamp("time"))
         .withColumn("temp", F.col("temp").cast(DoubleType()))
         .withColumn("rh", F.col("rh").cast(DoubleType()))
         .withColumn("precip", F.col("precip").cast(DoubleType()))
         .withColumn("dewpoint", F.col("dewpoint").cast(DoubleType()))
         .withColumn("wind", F.col("wind").cast(DoubleType()))
         .withColumn("radiation", F.col("radiation").cast(DoubleType())))
    rain = F.col("precip") >= rain_wet
    dew = (F.col("rh") >= rh_dew) & ((F.abs(F.col("temp") - F.col("dewpoint")) <= dep_max) |
                                     F.col("dewpoint").isNull())
    humid = F.col("rh") >= rh_high
    dry = ((F.coalesce(F.col("radiation"), F.lit(0)) >= dry_rad) &
           (F.coalesce(F.col("wind"), F.lit(0)) >= dry_wind) & (F.col("precip") < 0.1))
    w = w.withColumn("wet", F.when((rain | dew | humid) & ~dry, 1).otherwise(0))

    ww = Window.partitionBy("region").orderBy("time")
    w = w.withColumn("prev_wet", F.lag("wet", 1, 0).over(ww))
    w = w.withColumn("new_run", F.when((F.col("wet") == 1) & (F.col("prev_wet") == 0), 1).otherwise(0))
    w = w.withColumn("run_id", F.sum("new_run").over(ww.rowsBetween(Window.unboundedPreceding, 0)))
    runs = (w.filter(F.col("wet") == 1).groupBy("region", "run_id")
            .agg(F.min("time").alias("start_time"), F.count(F.lit(1)).alias("hours"),
                 F.avg("temp").alias("run_temp")))
    runs = runs.withColumn("date", F.to_date("start_time"))
    pick = Window.partitionBy("region", "date").orderBy(F.col("hours").desc())
    best = (runs.withColumn("rn", F.row_number().over(pick)).filter(F.col("rn") == 1)
            .select("region", "date", "hours", "run_temp"))

    bounds = wx.groupBy("region").agg(F.min(F.to_date("time")).alias("d0"),
                                      F.max(F.to_date("time")).alias("d1"))
    cal = bounds.select("region", F.explode(F.sequence("d0", "d1", F.expr("interval 1 day"))).alias("date"))
    d = (cal.join(best, on=["region", "date"], how="left")
         .withColumn("wet_hours", F.coalesce(F.col("hours"), F.lit(0)))
         .withColumn("wet_mean_temp", F.col("run_temp"))
         .withColumn("threshold_h", F.when(F.col("wet_mean_temp").isNull(), F.lit(99.0))
                     .otherwise(_interp_case(F.col("wet_mean_temp"),
                                             p["wet_hours_threshold_c"]["value"], 10.0)))
         .withColumn("temp_weight", F.when(F.col("wet_mean_temp").isNull(), F.lit(0.0))
                     .otherwise(F.when(F.col("wet_mean_temp") <= tmin, F.lit(0.0))
                                .when(F.col("wet_mean_temp") >= tmax, F.lit(0.0))
                                .when(F.col("wet_mean_temp") <= float(p["temp_opt_c"]["value"]),
                                      (F.col("wet_mean_temp") - tmin) /
                                      (float(p["temp_opt_c"]["value"]) - tmin))
                                .otherwise((tmax - F.col("wet_mean_temp")) /
                                           (tmax - float(p["temp_opt_c"]["value"]))))))
    d = d.withColumn("suitable", F.when((F.col("wet_mean_temp").isNotNull()) &
                                        (F.col("wet_mean_temp") >= tmin) &
                                        (F.col("wet_mean_temp") < tmax) &
                                        (F.col("wet_hours") >= F.col("threshold_h")) &
                                        (F.col("temp_weight") > 0), 1).otherwise(0))
    d = d.withColumn("infection_index",
                     F.when(F.col("suitable") == 1,
                            F.col("wet_hours") / F.col("threshold_h") * F.col("temp_weight"))
                     .otherwise(F.lit(0.0)))
    # 递推累计 acc_t = acc_{t-1}*d + x_t：用 Spark 高阶函数 aggregate 在有序数组上折叠，
    # 与 pandas 的逐行递推完全等价（O(n²) 但天气行数 1e4 级，可接受）。
    wdw = Window.partitionBy("region").orderBy("date").rowsBetween(Window.unboundedPreceding, 0)
    d = d.withColumn("acc_index_arr", F.collect_list("infection_index").over(wdw))
    d = d.withColumn("accum_index", F.round(
        F.aggregate(F.col("acc_index_arr"), F.lit(0.0),
                    lambda acc, x: acc * F.lit(decay) + x), 6))
    d = d.withColumn("grade", F.when(F.col("accum_index") >= cut["high"], "high")
                     .when(F.col("accum_index") >= cut["low"], "medium").otherwise("low"))
    return d.drop("acc_index_arr")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--obs", required=True)
    ap.add_argument("--weather", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--master", default="local[2]")
    ap.add_argument("--window-days", type=int, default=7)
    ap.add_argument("--asof", default=None)
    ap.add_argument("--format", choices=("local-csv", "parquet"), default="local-csv",
                    help="local-csv=driver 收 CSV（Windows 本机）；parquet=Spark 原生写 HDFS/本地")
    ap.add_argument("--meta-out", default=None, help="run_meta.json 的本地落盘路径")
    args = ap.parse_args(argv)

    params = json.loads((ROOT / "data" / "warning" / "suitability_params.json").read_text(encoding="utf-8"))
    spark = build_spark(args.master)
    spark.sparkContext.setLogLevel("WARN")
    try:
        obs = load_obs(spark, args.obs)
        asof = args.asof
        if not asof:
            row = obs.agg(F.max("date").alias("d")).collect()[0]
            asof = str(row["d"])
        dc = daily_counts(obs)
        ow = object_windows(obs, args.window_days, asof)

        wx = spark.read.option("header", True).option("inferSchema", True).csv(args.weather)
        wd = weather_daily(wx, params)
        # 补齐 temp_mean/rain_sum（日聚合，与 pandas 一致）
        meta = (wx.withColumn("time", F.to_timestamp("time"))
                .groupBy("region", F.to_date("time").alias("date"))
                .agg(F.avg(F.col("temp").cast(DoubleType())).alias("temp_mean"),
                     F.sum(F.col("precip").cast(DoubleType())).alias("rain_sum")))
        wd = wd.join(meta, on=["region", "date"], how="left")
        wd = wd.withColumn("date", F.col("date").cast("string"))
        w = Window.partitionBy("region").orderBy("date").rowsBetween(-6, 0)
        wd = (wd.withColumn("roll7_suitable_days", F.sum("suitable").over(w))
              .withColumn("roll7_wet_hours", F.sum("wet_hours").over(w))
              .withColumn("roll7_infection", F.round(F.sum("infection_index").over(w), 6)))

        tables = {"daily_counts": dc, "object_windows": ow, "weather_daily": wd}
        if args.format == "parquet":
            # 集群模式：Spark 原生写 parquet；--out 可为 hdfs:///... 或本地目录
            base = args.out.rstrip("/")
            for name, frame in tables.items():
                frame.write.mode("overwrite").parquet(f"{base}/{name}")
            meta_path = Path(args.meta_out or "/tmp/m7/out/run_meta.json")
            meta_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            # Windows 本机没有 winutils.exe，Spark 直接写本地 CSV 会在 setPermission 处失败；
            # 本机对拍改为 collect 后写 CSV（数据量 1e4 级，driver 可承受）。
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            for name, frame in tables.items():
                frame.toPandas().to_csv(out / f"{name}.csv", index=False, encoding="utf-8")
            meta_path = Path(args.meta_out or out / "run_meta.json")
            meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_out = {"spark_version": spark.version, "master": args.master,
                    "asof": asof, "window_days": args.window_days,
                    "n_obs": obs.count(), "n_objects": ow.count(),
                    "n_weather_days": wd.count(), "params_version": params.get("version"),
                    "app_id": spark.sparkContext.applicationId,
                    "format": args.format, "output": args.out}
        meta_path.write_text(json.dumps(meta_out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(meta_out, ensure_ascii=False))
    finally:
        spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
