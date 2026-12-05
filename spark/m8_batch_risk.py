# -*- coding: utf-8 -*-
"""M8 Spark 批量风险计算：批次/上传任务级构成、集中度与偏离。

输入：观测 CSV（列同 data/warning/observations.csv，含 batch_id/region/disease/
      triage/severity/observed_at）。
输出：
  batch_composition  批次 × 类别长表（含 healthy，用于构成偏离）
  batch_risk         批次级宽表（HHI/熵/风险构成/基线偏离/风险级别）
  run_meta.json      版本、asof、行数

与 pandas 的对拍：
  python scripts/parity_batch_risk.py --obs ... --spark data/warning/spark_batch

边界：只做离线批量风险计算；在线识别/预警仍走 pandas（红线 4）。
"""
import argparse
import json
import sys
from pathlib import Path

from pyspark.sql import SparkSession, Window, functions as F
from pyspark.sql.types import DoubleType, IntegerType

ROOT = Path(__file__).resolve().parents[1]

MIN_BATCH_OBS = 6
MIN_RISK_OBS = 10
MIN_BATCH_TOTAL = 20
TV_THRESHOLD = 0.30
RATE_RATIO_MEDIUM = 1.8
RATE_RATIO_HIGH = 2.0
HIGH_HAZARD_SHARE = 0.5


def build_spark(master: str = "local[2]", app: str = "m8-batch-risk") -> SparkSession:
    return (SparkSession.builder.master(master).appName(app)
            .config("spark.ui.enabled", "false")
            .config("spark.sql.shuffle.partitions", "4")
            .config("spark.driver.memory", "2g")
            .config("spark.sql.session.timeZone", "Asia/Bangkok")
            .getOrCreate())


def load_obs(spark, path: str):
    return (spark.read.option("header", True).option("inferSchema", True).csv(path)
            .withColumn("observed_at", F.to_timestamp("observed_at"))
            .withColumn("date", F.to_date("observed_at"))
            .withColumn("conf", F.col("conf").cast(DoubleType()))
            .withColumn("ood", F.coalesce(F.col("ood").cast(IntegerType()), F.lit(0)))
            .withColumn("batch_id", F.coalesce(F.col("batch_id"), F.lit("")))
            .withColumn("region", F.coalesce(F.col("region"), F.lit("")))
            .withColumn("is_pos", F.when(F.lower(F.col("disease")) == "healthy", 0).otherwise(1))
            .withColumn("is_auto", F.when(F.col("triage") == "auto", 1).otherwise(0))
            .withColumn("is_review", F.when(F.col("triage") == "review", 1).otherwise(0))
            .withColumn("is_reject", F.when(F.col("triage") == "reject", 1).otherwise(0))
            .withColumn("is_decided", F.when(F.col("triage").isin("auto", "review"), 1).otherwise(0))
            .withColumn("is_severe", F.when(F.lower(F.col("severity")) == "severe", 1).otherwise(0)))


def _hazard_frame(spark, kb_path: str | None = None):
    """危害度维表。kb_path 显式传入：集群上脚本常被拷到 /tmp 跑，ROOT 推导会指错地方。"""
    p = Path(kb_path) if kb_path else (ROOT / "data" / "risk" / "risk_kb.json")
    kb = json.loads(p.read_text(encoding="utf-8"))
    rows = [(crop, disease, str(v.get("level") or ""))
            for crop, ds in (kb.get("hazard") or {}).items()
            for disease, v in ds.items()]
    return spark.createDataFrame(rows, ["crop", "disease", "hazard_level"])


def batch_tables(obs, asof: str, window_days: int = 7, spark=None, kb_path: str | None = None):
    asof_d = F.to_date(F.lit(asof))
    cur = obs.filter((F.col("date") >= F.date_sub(asof_d, window_days - 1))
                     & (F.col("date") <= asof_d) & (F.col("batch_id") != ""))
    base = obs.filter((F.col("date") >= F.date_sub(asof_d, 97))
                      & (F.col("date") <= F.date_sub(asof_d, 8)))

    meta = (cur.groupBy("crop", "region", "batch_id")
            .agg(F.count(F.lit(1)).alias("n_obs"),
                 F.sum("is_auto").alias("n_auto"), F.sum("is_review").alias("n_review"),
                 F.sum("is_reject").alias("n_reject"), F.sum("is_decided").alias("n_decided"),
                 F.sum("is_pos").alias("n_disease"),
                 F.sum(F.col("is_pos") * F.col("is_decided")).alias("n_disease_decided"),
                 (F.count(F.lit(1)) - F.sum("is_pos")).alias("n_healthy"),
                 F.sum(F.col("is_pos") * F.col("is_auto")).alias("n_pos_auto"))
            .filter(F.col("n_disease") >= MIN_BATCH_OBS))
    meta = (meta.withColumn("observed_rate_all",
                            F.round(F.col("n_disease_decided") /
                                    F.greatest(F.col("n_decided"), F.lit(1)), 6))
            .withColumn("observed_rate_auto",
                        F.round(F.col("n_pos_auto") /
                                F.greatest(F.col("n_auto"), F.lit(1)), 6))
            .withColumn("review_rate",
                        F.round(F.col("n_review") / F.greatest(F.col("n_obs"), F.lit(1)), 6))
            .withColumn("reject_rate",
                        F.round(F.col("n_reject") / F.greatest(F.col("n_obs"), F.lit(1)), 6)))

    keep = meta.select("crop", "region", "batch_id")
    sub = cur.join(keep, on=["crop", "region", "batch_id"], how="inner")
    comp = (sub.groupBy("crop", "region", "batch_id", "disease")
            .agg(F.count(F.lit(1)).alias("n"),
                 F.sum("is_auto").alias("n_auto"), F.sum("is_review").alias("n_review"),
                 F.sum("is_reject").alias("n_reject"), F.sum("is_severe").alias("n_severe"))
            .withColumn("is_healthy", F.when(F.lower(F.col("disease")) == "healthy", 1)
                        .otherwise(0))
            .withColumn("batch_total", F.sum("n").over(Window.partitionBy(
                "crop", "region", "batch_id")))
            .withColumn("share", F.col("n") / F.col("batch_total")))

    # ---- 病害内构成：HHI / 归一化熵 / 主导病害 / 风险构成 ----
    dz = (comp.filter(F.col("is_healthy") == 0)
          .join(_hazard_frame(spark, kb_path), on=["crop", "disease"], how="left")
          .withColumn("hazard_high",
                      F.when(F.col("hazard_level") == "high", 1).otherwise(0))
          .withColumn("n_high_hazard", F.col("n") * F.col("hazard_high"))
          .withColumn("d_share", F.col("n") / F.sum("n").over(Window.partitionBy(
              "crop", "region", "batch_id"))))
    agg_dz = (dz.groupBy("crop", "region", "batch_id")
              .agg(F.countDistinct("disease").alias("n_classes"),
                   F.round(F.sum(F.col("d_share") * F.col("d_share")), 6).alias("hhi"),
                   F.sum("n_severe").alias("n_severe"),
                   F.sum("n_high_hazard").alias("n_high_hazard"),
                   F.sum("n").alias("n_disease_dz"),
                   F.sum(F.col("d_share") * F.log(F.col("d_share"))).alias("ent_part"))
              .withColumn("entropy",
                          F.when(F.col("n_classes") < 2, F.lit(0.0))
                          .otherwise(F.round(-F.col("ent_part") /
                                             F.log(F.col("n_classes")), 6)))
              .withColumn("severe_share",
                          F.round(F.col("n_severe") /
                                  F.greatest(F.col("n_disease_dz"), F.lit(1)), 6))
              .withColumn("high_hazard_share",
                          F.round(F.col("n_high_hazard") /
                                  F.greatest(F.col("n_disease_dz"), F.lit(1)), 6))
              .drop("ent_part"))
    top_win = Window.partitionBy("crop", "region", "batch_id").orderBy(
        F.col("n").desc(), F.col("disease").asc())
    top = (dz.withColumn("rn", F.row_number().over(top_win))
           .filter(F.col("rn") == 1)
           .select("crop", "region", "batch_id",
                   F.col("disease").alias("top_disease"),
                   F.round(F.col("d_share"), 6).alias("top_share")))

    # ---- 90 天基线构成与基线率 ----
    base_comp = (base.groupBy("crop", "region", "disease")
                 .agg(F.count(F.lit(1)).alias("base_n")))
    base_comp = (base_comp.withColumn("base_total", F.sum("base_n").over(
        Window.partitionBy("crop", "region")))
                 .withColumn("base_share", F.col("base_n") / F.col("base_total")))
    base_rate = (base.groupBy("crop", "region")
                 .agg(F.count(F.lit(1)).alias("baseline_n"),
                      F.sum("is_pos").alias("base_pos"))
                 .withColumn("baseline_rate",
                             F.round((F.col("base_pos") + 1) /
                                     (F.col("baseline_n") + 20), 6)))

    # ---- 构成偏离 TV：batch × 类别网格（当前 + 基线类别并集） ----
    batches = keep.distinct()
    classes = (comp.select("crop", "region", "disease").distinct()
               .union(base_comp.select("crop", "region", "disease").distinct())
               .distinct())
    grid = batches.join(classes, on=["crop", "region"], how="inner")
    grid = (grid.join(comp.select("crop", "region", "batch_id", "disease", "share"),
                      on=["crop", "region", "batch_id", "disease"], how="left")
            .join(base_comp.select("crop", "region", "disease", "base_share", "base_n"),
                  on=["crop", "region", "disease"], how="left")
            .fillna({"share": 0.0, "base_share": 0.0}))
    tv = (grid.groupBy("crop", "region", "batch_id")
          .agg(F.round(0.5 * F.sum(F.abs(F.col("share") - F.col("base_share"))), 6)
               .alias("baseline_tv"),
               F.max(F.col("base_n")).alias("_base_seen"))
          .withColumn("baseline_available",
                      F.when(F.col("_base_seen").isNotNull(), F.lit(True))
                      .otherwise(F.lit(False)))
          .drop("_base_seen"))

    risk = (meta.join(agg_dz, on=["crop", "region", "batch_id"], how="left")
            .join(top, on=["crop", "region", "batch_id"], how="left")
            .join(tv, on=["crop", "region", "batch_id"], how="left")
            .join(base_rate.select("crop", "region", "baseline_rate", "baseline_n"),
                  on=["crop", "region"], how="left")
            .withColumn("baseline_rate", F.coalesce(F.col("baseline_rate"), F.lit(0.0)))
            .withColumn("rate_ratio",
                        F.round((F.col("observed_rate_all") + 1e-9) /
                                (F.col("baseline_rate") + 1e-9), 4)))
    peer = (risk.groupBy("crop")
            .agg(F.round(F.median("observed_rate_all"), 6)
                 .alias("peer_batch_rate_median")))
    risk = risk.join(peer, on="crop", how="left")
    risk = risk.withColumn("composition_pct", F.round(
        F.percent_rank().over(Window.partitionBy("crop").orderBy("baseline_tv")), 6))

    enough = ((F.col("n_disease") >= MIN_RISK_OBS) & (F.col("n_obs") >= MIN_BATCH_TOTAL)
              & F.col("baseline_available"))
    high = enough & (((F.col("baseline_tv") >= TV_THRESHOLD)
                      & (F.col("high_hazard_share") >= HIGH_HAZARD_SHARE))
                     | ((F.col("rate_ratio") >= RATE_RATIO_HIGH)
                        & (F.col("high_hazard_share") >= HIGH_HAZARD_SHARE)
                        & (F.col("baseline_tv") >= TV_THRESHOLD * 0.67)))
    medium = enough & ((F.col("baseline_tv") >= TV_THRESHOLD)
                       | (F.col("rate_ratio") >= RATE_RATIO_MEDIUM))
    risk = (risk.withColumn("risk_level", F.when(high, "high")
                            .when(medium, "medium").otherwise("low"))
            .withColumn("risk_reason",
                        F.when(high, F.concat(F.lit("构成偏离 TV="),
                                              F.format_number(F.col("baseline_tv"), 3),
                                              F.lit("；高危害度占比 "),
                                              F.format_number(F.col("high_hazard_share") * 100, 0),
                                              F.lit("%")))
                        .when(medium, F.concat(F.lit("构成偏离 TV="),
                                               F.format_number(F.col("baseline_tv"), 3),
                                               F.lit("；阳性率/基线="),
                                               F.format_number(F.col("rate_ratio"), 2)))
                        .otherwise(F.lit("构成与基线差异未达批次风险阈值")))
            .withColumn("window_start",
                        F.date_format(F.date_sub(asof_d, window_days - 1), "yyyy-MM-dd"))
            .withColumn("window_end", F.lit(asof))
            .withColumn("window_days", F.lit(window_days)))

    comp_cols = ["crop", "region", "batch_id", "disease", "n", "n_auto", "n_review",
                 "n_reject", "n_severe", "is_healthy", "batch_total", "share"]
    risk_cols = ["crop", "region", "batch_id", "window_start", "window_end", "window_days",
                 "n_obs", "n_decided", "n_auto", "n_review", "n_reject",
                 "n_disease", "n_disease_decided", "n_healthy", "n_pos_auto",
                 "observed_rate_all", "observed_rate_auto", "review_rate", "reject_rate",
                 "n_classes", "hhi", "entropy", "top_disease", "top_share",
                 "severe_share", "high_hazard_share", "baseline_rate", "baseline_n",
                 "rate_ratio", "baseline_tv", "baseline_available", "composition_pct",
                 "peer_batch_rate_median", "risk_level", "risk_reason"]
    return comp.select(*comp_cols), risk.select(*risk_cols)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--obs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--master", default="local[2]")
    ap.add_argument("--window-days", type=int, default=7)
    ap.add_argument("--asof", default=None)
    ap.add_argument("--format", choices=("local-csv", "parquet"), default="local-csv")
    ap.add_argument("--meta-out", default=None)
    ap.add_argument("--risk-kb", default=None,
                    help="危害度知识库路径（集群上脚本被拷走时需显式指定）")
    args = ap.parse_args(argv)

    spark = build_spark(args.master)
    spark.sparkContext.setLogLevel("WARN")
    try:
        obs = load_obs(spark, args.obs)
        asof = args.asof
        if not asof:
            row = obs.agg(F.max("date").alias("d")).collect()[0]
            asof = str(row["d"])
        comp, risk = batch_tables(obs, asof, args.window_days, spark, kb_path=args.risk_kb)
        tables = {"batch_composition": comp, "batch_risk": risk}
        if args.format == "parquet":
            base = args.out.rstrip("/")
            for name, frame in tables.items():
                frame.write.mode("overwrite").parquet(f"{base}/{name}")
            meta_path = Path(args.meta_out or "/tmp/m8/out/run_meta.json")
            meta_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            for name, frame in tables.items():
                frame.toPandas().to_csv(out / f"{name}.csv", index=False,
                                        encoding="utf-8")
            meta_path = Path(args.meta_out or out / "run_meta.json")
            meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_out = {"spark_version": spark.version, "master": args.master,
                    "asof": asof, "window_days": args.window_days,
                    "n_obs": obs.count(), "n_batches": risk.count(),
                    "n_composition_rows": comp.count(),
                    "app_id": spark.sparkContext.applicationId,
                    "format": args.format, "output": args.out,
                    "thresholds": {"min_batch_obs": MIN_BATCH_OBS,
                                   "min_risk_obs": MIN_RISK_OBS,
                                   "min_batch_total": MIN_BATCH_TOTAL,
                                   "tv": TV_THRESHOLD,
                                   "rate_ratio_medium": RATE_RATIO_MEDIUM,
                                   "rate_ratio_high": RATE_RATIO_HIGH,
                                   "high_hazard_share": HIGH_HAZARD_SHARE}}
        meta_path.write_text(json.dumps(meta_out, ensure_ascii=False, indent=1),
                             encoding="utf-8")
        print(json.dumps(meta_out, ensure_ascii=False))
    finally:
        spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
