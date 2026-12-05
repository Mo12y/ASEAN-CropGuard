# -*- coding: utf-8 -*-
"""阶段三（起步）：公开公报数据的统一表结构、校验与导入。

设计目的：先把“公报 → 区域×周×病害面板”的入口定死，等拿到泰国 Rice Department 周报
或菲律宾 PRIME/BPI 公报的数字化结果，只需按本 schema 落 CSV，不用改模型代码。

schema（一行 = 一个来源在某区域某周对某病害的一次记录）：
  source        来源标识（TH_RICE_DEPT / PH_PRIME / PH_BPI / ...）
  date          观测日期（YYYY-MM-DD）；周面板取该日期所在 ISO 周
  region        区域 key（须在 config.REGIONS 中）
  crop          durian / rice
  disease       与 taxonomy 对齐的病害 key；未知写 raw:<原文>
  record_type   official_bulletin / field_survey / model / simulation
  credibility   high / medium / low（来源可信度，人工标注）
  metric        affected_area / incidence_rate / count / severity_index
  value         数值
  unit          ha / % / count / index
  note          备注（原文页码、链接等）

纪律：
  - 公报 ≠ 真实发病率；“未报道”≠“未发生”（缺失周不补 0）；
  - 行政区域与气象网格需另行匹配，本模块不做空间插值；
  - 导入只做格式与口径校验，不修改原文件。
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from . import config

SCHEMA = ["source", "date", "region", "crop", "disease", "record_type",
          "credibility", "metric", "value", "unit", "note"]
RECORD_TYPES = {"official_bulletin", "field_survey", "model", "simulation"}
CRED = {"high", "medium", "low"}
METRICS = {"affected_area", "incidence_rate", "count", "severity_index"}
OUT = config.ROOT / "data_v3" / "bulletin_clean.csv"


def validate(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    errs: list[str] = []
    miss = [c for c in SCHEMA if c not in df.columns]
    if miss:
        return df, [f"缺少列: {miss}"]
    d = df.copy()
    d["date"] = pd.to_datetime(d["date"], errors="coerce")
    bad = d[d.date.isna()]
    if len(bad):
        errs.append(f"{len(bad)} 行日期无法解析")
    bad = d[~d.region.isin(config.REGIONS)]
    if len(bad):
        errs.append(f"{len(bad)} 行 region 不在 config.REGIONS: {sorted(bad.region.unique())[:5]}")
    bad = d[~d.record_type.isin(RECORD_TYPES)]
    if len(bad):
        errs.append(f"{len(bad)} 行 record_type 非法: {sorted(bad.record_type.unique())}")
    bad = d[~d.credibility.isin(CRED)]
    if len(bad):
        errs.append(f"{len(bad)} 行 credibility 非法")
    bad = d[~d.metric.isin(METRICS)]
    if len(bad):
        errs.append(f"{len(bad)} 行 metric 非法")
    bad = d[d.value.isna()]
    if len(bad):
        errs.append(f"{len(bad)} 行 value 为空")
    d["week"] = d.date.dt.to_period("W-SUN").dt.start_time
    return d, errs


def ingest(csv_path: str | Path, dry_run: bool = False) -> dict:
    df = pd.read_csv(csv_path, encoding="utf-8-sig", dtype=str)
    d, errs = validate(df)
    res = {"input": str(csv_path), "rows": int(len(df)), "errors": errs,
           "by_source": d.groupby("source").size().to_dict() if "source" in d else {},
           "weeks": int(d.week.nunique()) if "week" in d and len(d) else 0}
    if errs:
        res["status"] = "rejected"
        return res
    if not dry_run:
        d.to_csv(OUT, index=False, encoding="utf-8-sig")
        res["status"] = "written"
        res["output"] = str(OUT)
    else:
        res["status"] = "dry_run_ok"
    return res


def to_panel_rates(min_weeks: int = 8) -> pd.DataFrame:
    """把 affected_area / incidence_rate 转成区域×周×病害的 rate 表（供 panel 合并用）。

    仅接受 official_bulletin / field_survey 且 credibility=high；缺失周不补零。
    """
    if not OUT.exists():
        raise FileNotFoundError("先导入公报数据（bulletin_clean.csv 不存在）")
    d = pd.read_csv(OUT, encoding="utf-8-sig", parse_dates=["date", "week"])
    d = d[(d.record_type.isin(["official_bulletin", "field_survey"])) & (d.credibility == "high")]
    d = d[d.metric.isin(["affected_area", "incidence_rate"])]
    if d.empty:
        raise ValueError("没有可用的高可信度公报记录")
    g = d.groupby(["region", "crop", "disease", "week"]).agg(
        n_pos=("value", "sum"), n_obs=("value", "size")).reset_index()
    g["rate"] = g.n_pos / g.n_obs
    if g.week.nunique() < min_weeks:
        raise ValueError(f"可用周数 {g.week.nunique()} < {min_weeks}，不足以替换面板")
    return g


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    import json
    print(json.dumps(ingest(a.csv, a.dry_run), ensure_ascii=False, indent=1))
