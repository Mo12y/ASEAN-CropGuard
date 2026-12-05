# -*- coding: utf-8 -*-
"""Spark 作业 0：共用会话与配置。"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def get_spark(app_name: str = "cropguard-ew", master: str | None = None):
    from pyspark.sql import SparkSession

    master = master or os.environ.get("CG_SPARK_MASTER", "local[2]")
    spark = (SparkSession.builder
             .appName(app_name)
             .master(master)
             .config("spark.sql.shuffle.partitions", os.environ.get("CG_SPARK_SHUFFLE", "4"))
             .config("spark.driver.memory", os.environ.get("CG_SPARK_DRIVER_MEM", "2g"))
             .config("spark.ui.enabled", "false")
             .getOrCreate())
    spark.sparkContext.setLogLevel("WARN")
    return spark


def write_json(path: Path, obj: dict) -> None:
    import json
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def spark_meta(spark, t0: float) -> dict:
    import time
    sc = spark.sparkContext
    return {
        "spark_version": spark.version,
        "master": sc.master,
        "app_name": sc.appName,
        "default_parallelism": sc.defaultParallelism,
        "elapsed_s": round(time.time() - t0, 2),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
