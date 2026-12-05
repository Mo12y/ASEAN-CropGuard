# -*- coding: utf-8 -*-
"""S2 数据闭环：把“人工确认”的识别记录回流成区域×周×病害发生率（候选面板）。

规则（与 v3 Prompt §3 对齐）：
  - 只用 `confirm_status='confirmed'` 的记录（模型来源 record_type 保留为 model）；
  - 分母 = 同区域同作物同周的全部确认记录数（不跨作物/病害混算）；
  - 每个（区域, 作物, 周）至少 MIN_CONF 条确认才产出该周计数，避免一条图当一次发生；
  - 产出不等于替换：仅生成 `data_v3/panel_confirmed.csv` 与覆盖报告，周数不足时明确拒绝替换。

用法：python -m cropguard.panel_v4
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from . import config, store

MIN_CONF = 5
MIN_WEEKS = 8
OUT = config.ROOT / "data_v3" / "panel_confirmed.csv"


def build() -> dict:
    store.init()
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id, ts, region, crop, label FROM recognitions WHERE confirm_status='confirmed'")]
    if not rows:
        res = {"confirmed_records": 0, "status": "empty",
               "note": "尚无人工确认记录；先在前端记录页确认，或调用 /api/records/{id}/confirm"}
        (config.ROOT / "data_v3" / "panel_confirmed_meta.json").write_text(
            json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return res

    d = pd.DataFrame(rows)
    d["ts"] = pd.to_datetime(d["ts"])
    d["week"] = d["ts"].dt.to_period("W-SUN").dt.start_time
    # 分母：该区域该作物该周全部有效确认观测（不跨作物混算）
    g = (d.groupby(["region", "crop", "week"]).agg(n_conf=("id", "size")).reset_index())
    per = (d.groupby(["region", "crop", "week", "label"]).size()
             .reset_index(name="n_pos"))
    out = per.merge(g, on=["region", "crop", "week"])
    out = out[out.n_conf >= MIN_CONF].copy()
    out["rate"] = (out.n_pos / out.n_conf).round(4)
    out = out.sort_values(["region", "week", "label"])
    out.to_csv(OUT, index=False, encoding="utf-8-sig")

    weeks = int(out.week.nunique()) if len(out) else 0
    res = {
        "confirmed_records": int(len(d)),
        "region_weeks_with_min_conf": int(out[["region", "week"]].drop_duplicates().shape[0]) if len(out) else 0,
        "weeks": weeks,
        "rows": int(len(out)),
        "min_conf_per_region_week": MIN_CONF,
        "can_replace_panel": bool(weeks >= MIN_WEEKS),
        "status": "ok" if weeks >= MIN_WEEKS else "insufficient_coverage",
        "output": str(OUT),
        "note": "周数 < 8 时不替换模拟面板；仅作为回流通道的覆盖度报告。",
    }
    (config.ROOT / "data_v3" / "panel_confirmed_meta.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return res


if __name__ == "__main__":
    build()
