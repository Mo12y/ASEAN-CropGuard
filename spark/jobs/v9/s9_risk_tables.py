# -*- coding: utf-8 -*-
"""12.11 Spark 风险三表：批次元数据、区域风险快照、对象级风险。

输入：data_v9/labels/constructed_events_v3.parquet + site_registry.csv
      data_v9/config/aggregation_bands.json（对象聚合分档，仅管理端）
输出：
  data_v9/spark/batch_meta.parquet / .json
  data_v9/spark/region_risk_snapshot.parquet / .json
  data_v9/spark/object_risk.parquet / object_risk.json
  data_v9/spark/parity_diff.csv
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
EVENTS = ROOT / "data_v9" / "labels" / "constructed_events_v3.parquet"
REGISTRY = ROOT / "data_v9" / "weather" / "site_registry.csv"
BANDS = ROOT / "data_v9" / "config" / "aggregation_bands.json"
OUT = ROOT / "data_v9" / "spark"

# 13.1：风险表只保留东盟 10 国站点（country 以 site_registry 为准）
ASEAN = ("Vietnam", "Thailand", "Philippines", "Malaysia", "Indonesia",
         "Cambodia", "Laos", "Myanmar", "Brunei", "Singapore")


def main() -> int:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import build_spark

    OUT.mkdir(parents=True, exist_ok=True)
    spark = build_spark("cropguard-risk-tables", partitions=4)
    ev = spark.read.parquet(str(EVENTS))
    reg = spark.read.option("header", True).option("encoding", "UTF-8").csv(str(REGISTRY))
    reg = reg.select("site_id", "country", "region")
    bands = json.loads(BANDS.read_text(encoding="utf-8"))

    from pyspark.sql import functions as F
    # country 以 site_registry 为准；inner join 同时剔除未登记站点，再按东盟过滤
    ev = ev.drop("country")
    ev = ev.join(reg, on="site_id", how="inner")
    ev = ev.filter(F.col("country").isin(*ASEAN))

    fp_src = "|".join(sorted(ev.select("generator_version", "param_set", "seed")
                             .distinct().toPandas().astype(str).agg("|".join, axis=1).tolist()))
    fingerprint = hashlib.sha256(fp_src.encode()).hexdigest()[:16]
    batch_id = time.strftime("batch_%Y%m%d_%H%M%S")
    started = time.strftime("%Y-%m-%dT%H:%M:%S")

    region = (ev.groupBy("country", "region", "crop", "class")
              .agg(F.count("*").alias("object_count"),
                   F.round(F.avg("p_event"), 4).alias("risk"),
                   F.sum("event").alias("alert_count"),
                   F.round(F.avg("time_to_event"), 2).alias("mean_time_to_event"))
              .withColumnRenamed("country", "region_id"))

    obj = ev.select(
        F.col("image_id").alias("object_id"), "crop", F.col("class").alias("disease"),
        "site_id", F.col("country").alias("region_id"), "p_event", "time_to_event",
        F.when(F.col("p_event") >= float(bands["high"]), "high")
         .when(F.col("p_event") >= float(bands["medium"]), "medium").otherwise("low")
         .alias("band"),
        F.lit(bands["version"]).alias("band_version"),
        "event", "horizon_days")

    batch = spark.createDataFrame([(
        batch_id, started, time.strftime("%Y-%m-%dT%H:%M:%S"), int(ev.count()),
        fingerprint, "success")], ["batch_id", "started_at", "finished_at",
                                   "rows", "param_fingerprint", "status"])

    region.write.mode("overwrite").parquet(str(OUT / "region_risk_snapshot.parquet"))
    obj.write.mode("overwrite").parquet(str(OUT / "object_risk.parquet"))
    batch.write.mode("overwrite").parquet(str(OUT / "batch_meta.parquet"))

    rdf = region.toPandas()
    odf = obj.orderBy(F.desc("p_event")).limit(5000).toPandas()
    bdf = batch.toPandas()
    rdf.to_json(OUT / "region_risk_snapshot.json", orient="records", force_ascii=False, indent=1)
    odf.to_json(OUT / "object_risk.json", orient="records", force_ascii=False, indent=1)
    bdf.to_json(OUT / "batch_meta.json", orient="records", force_ascii=False, indent=1)

    # 单机对拍（与 Spark 同定义：registry 定 country，只保留东盟）
    pdf = pd.read_parquet(EVENTS)
    preg = pd.read_csv(REGISTRY)[["site_id", "country", "region"]]
    pdf = pdf.drop(columns=["country"], errors="ignore")
    pdf = pdf.merge(preg, on="site_id", how="inner")
    pdf = pdf[pdf["country"].isin(ASEAN)]
    pdf["region"] = pdf["region"].fillna("unknown")
    local = (pdf.groupby(["country", "region", "crop", "class"])
             .agg(object_count=("image_id", "size"),
                  risk=("p_event", "mean"), alert_count=("event", "sum"))
             .reset_index().rename(columns={"country": "region_id"}))
    local["risk"] = local["risk"].round(4)
    sp = rdf[["region_id", "region", "crop", "class", "object_count", "risk", "alert_count"]].copy()
    sp["alert_count"] = sp["alert_count"].astype("int64")
    diff = local.merge(sp, on=["region_id", "region", "crop", "class"], how="outer",
                       suffixes=("_local", "_spark"), indicator=True)
    diff["count_diff"] = diff["object_count_spark"].fillna(0) - diff["object_count_local"].fillna(0)
    diff["risk_diff"] = (diff["risk_spark"].fillna(0) - diff["risk_local"].fillna(0)).abs()
    diff["alert_diff"] = diff["alert_count_spark"].fillna(0) - diff["alert_count_local"].fillna(0)
    diff.to_csv(OUT / "parity_diff.csv", index=False, encoding="utf-8-sig")

    print(json.dumps({
        "batch_id": batch_id, "fingerprint": fingerprint, "rows": int(bdf["rows"].iloc[0]),
        "region_rows": len(rdf), "object_preview_rows": len(odf),
        "parity_match_rows": int((diff["_merge"] == "both").sum()),
        "parity_max_count_diff": int(diff["count_diff"].abs().max()),
        "parity_max_risk_diff": round(float(diff["risk_diff"].max()), 6),
        "parity_max_alert_diff": int(diff["alert_diff"].abs().max()),
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
