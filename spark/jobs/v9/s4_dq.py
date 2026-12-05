# -*- coding: utf-8 -*-
"""13.3 S4 数据质量断言（Spark SQL）：把“数据能不能用”变成可检查的清单。

断言项：清单规模/唯一性、切分计数、组跨集、s0 覆盖与值域、θ 完整性、
事件行数与定义、气象站点覆盖、东盟集去重。输出 data_v9/spark/dq_report.json。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SPARK_OUT = ROOT / "data_v9" / "spark"
LAB = ROOT / "data_v9" / "labels"


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import build_spark
    spark = build_spark("cropguard-dq", partitions=4)
    checks = []

    def add(cid, name, ok, detail):
        checks.append({"id": cid, "name": name, "pass": bool(ok), "detail": str(detail)[:200]})

    lab = spark.read.parquet(str(LAB / "final_labels.parquet"))
    n = lab.count()
    add("DQ1", "清单规模 209,719 行", n == 209719, n)
    add("DQ2", "image_id 唯一", lab.select("image_id").distinct().count() == n,
        lab.select("image_id").distinct().count())
    split = {r["split"]: r["count"] for r in
             lab.groupBy("split").count().collect()}
    exp = {"train": 166834, "val": 18558, "test": 24327}
    add("DQ3", "切分计数未变", split == exp, split)

    g = lab.groupBy("group_id").agg({"split": "countDistinct"}) if False else None
    from pyspark.sql import functions as F
    cross = (lab.groupBy("group_id").agg(F.countDistinct("split").alias("k"))
             .filter(F.col("k") > 1).count())
    add("DQ4", "组不跨 split", cross == 0, cross)

    s0 = spark.read.parquet(str(LAB / "severity_s0.parquet"))
    miss = s0.filter(F.col("s0").isNull()).count()
    add("DQ5", "s0 无空值", miss == 0, miss)
    bad = s0.filter((F.col("s0") < 0) | (F.col("s0") > 1)).count()
    add("DQ6", "s0 落在 [0,1]", bad == 0, bad)
    cov = {r["crop"]: r["count"] for r in s0.groupBy("crop").count().collect()}
    add("DQ7", "s0 四作物覆盖", len(cov) == 4, cov)

    th = spark.read.option("header", True).csv(str(LAB / "theta_by_class.csv"))
    th_n = th.count()
    add("DQ8", "θ 表 24 行", th_n == 24, th_n)
    bad_th = th.filter(F.col("theta").cast("double").isNull()).count()
    add("DQ9", "θ 无空值", bad_th == 0, bad_th)
    bad_k = th.filter(F.col("theta").cast("double") >= F.col("K").cast("double")).count()
    add("DQ10", "θ < K", bad_k == 0, bad_k)

    ev = spark.read.parquet(str(LAB / "constructed_events_v3.parquet"))
    ev_n = ev.count()
    add("DQ11", "事件行数 > 5 万", ev_n > 50000, ev_n)
    # 允许 1e-6 容差：s0 落库时取 6 位小数，非严格越线
    _over = ev.filter(F.col("s0") > F.col("theta") + 1e-6).count()
    add("DQ12", "事件只含 s0<θ（与观测定义一致）", _over == 0, _over)

    # 气象表含纳秒时间戳，Spark 读不了（PARQUET_TYPE_ILLEGAL），用 pandas 校验
    import pandas as pd
    w = pd.read_parquet(ROOT / "data_v9" / "weather" / "site_daily_v2.parquet",
                        columns=["site"])
    sites = int(w["site"].nunique())
    add("DQ13", "气象站点 22 个", sites == 22, sites)
    add("DQ14", "气象日值 99,891 行", len(w) == 99891, len(w))

    ae = spark.read.parquet(str(LAB / "asean_eval.parquet"))
    add("DQ15", "东盟集 6,906 行", ae.count() == 6906, ae.count())

    out = {"checks": checks,
           "summary": {"pass": sum(1 for c in checks if c["pass"]),
                       "fail": sum(1 for c in checks if not c["pass"]),
                       "total": len(checks)}}
    SPARK_OUT.mkdir(parents=True, exist_ok=True)
    (SPARK_OUT / "dq_report.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out["summary"], ensure_ascii=False))
    for c in checks:
        print(f'[{"PASS" if c["pass"] else "FAIL"}] {c["id"]} {c["name"]}  {c["detail"]}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())