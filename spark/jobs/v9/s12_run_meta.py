# -*- coding: utf-8 -*-
"""13.3 S12 运行元数据：把每个 Spark 作业的最近产出登记成一张表。

不改造既有作业，只扫描产出文件（行数取 parquet 元数据，不读全表），
写 data_v9/spark/pipeline_run.parquet 与 pipeline_run.json。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "data_v9" / "spark"

JOBS = [
    ("s1_ingest", "data_v9/labels/final_labels.parquet"),
    ("s2_dedup", "data_v9/labels/split_assignments.parquet"),
    ("s6_infer", "data_v9/labels/severity_s0.parquet"),
    # G17：region_risk_snapshot 的实际写者是 s9_risk_tables（不是 s8_stats）
    ("s9_risk_tables", "data_v9/spark/region_risk_snapshot.parquet"),
    ("s9_risk_tables", "data_v9/spark/object_risk.parquet"),
    ("s5_params", "data_v9/labels/theta_by_class.csv"),
    ("fullchain_weather", "data_v9/weather/site_daily_v2.parquet"),
    # T6：把 s7 预测模型产物与 s8 汇总表登记进来，避免"作业跑了但元数据里没有"
    ("s7_forecast", "models_v9/forecast_v2/metrics.json"),
    ("s8_stats", "data_v9/spark/ads_dashboard"),
]


def rows_of(p: Path) -> int | None:
    try:
        return int(pq.ParquetFile(p).metadata.num_rows)
    except Exception:  # noqa: BLE001
        try:
            import pandas as pd
            if p.suffix.lower() == ".csv":
                return int(len(pd.read_csv(p)))
            return int(len(pd.read_parquet(p)))
        except Exception:  # noqa: BLE001
            return None


def main() -> int:
    recs = []
    now = time.time()
    for job, rel in JOBS:
        p = ROOT / rel
        if not p.exists():
            recs.append({"job": job, "output": rel, "rows": None, "bytes": None,
                         "updated_at": None, "age_hours": None, "status": "missing"})
            continue
        st = p.stat()
        age_h = round((now - st.st_mtime) / 3600.0, 1)
        recs.append({"job": job, "output": rel, "rows": rows_of(p),
                     "bytes": int(st.st_size),
                     "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(st.st_mtime)),
                     "age_hours": age_h,
                     "status": "ok" if age_h < 72 else "stale"})
    dq = OUT / "dq_report.json"
    if dq.exists():
        j = json.loads(dq.read_text(encoding="utf-8"))
        recs.append({"job": "s4_dq", "output": "data_v9/spark/dq_report.json",
                     "rows": j["summary"]["total"],
                     "bytes": int(dq.stat().st_size),
                     "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S",
                                                  time.localtime(dq.stat().st_mtime)),
                     "age_hours": round((now - dq.stat().st_mtime) / 3600.0, 1),
                     "status": "ok" if j["summary"]["fail"] == 0 else "failed"})
    OUT.mkdir(parents=True, exist_ok=True)
    import pandas as pd
    df = pd.DataFrame(recs)
    df.to_parquet(OUT / "pipeline_run.parquet", index=False)
    (OUT / "pipeline_run.json").write_text(
        json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"jobs": len(recs),
                      "ok": sum(1 for r in recs if r["status"] == "ok")},
                     ensure_ascii=False))
    for r in recs:
        print(f'  {r["job"]:18s} {r["status"]:8s} rows={r["rows"]} age={r["age_hours"]}h')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())