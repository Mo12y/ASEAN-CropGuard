# -*- coding: utf-8 -*-
"""S1-5b 数据准备：在面板上补 `clim_rate`（past-only 的区域×病害滚动均值）。

只用本周及以前的发生率，避免把未来信息带进特征：
  clim_rate(t) = mean(rate(1..t-1))，按 (region, disease) 分组；首周为空 → 0。
输出 data_v3/panel.csv，原 data_v2/panel/panel.csv 不动。
"""
from __future__ import annotations

import json

import pandas as pd

from . import config


def build():
    p = pd.read_csv(config.DATA / "panel" / "panel.csv", parse_dates=["week"])
    p = p.sort_values(["region", "disease", "week"]).reset_index(drop=True)
    g = p.groupby(["region", "disease"])["rate"]
    p["clim_rate"] = g.transform(lambda s: s.shift(1).expanding().mean()).fillna(0.0)
    out = config.ROOT / "data_v3"
    out.mkdir(parents=True, exist_ok=True)
    p.to_csv(out / "panel.csv", index=False, encoding="utf-8-sig")
    meta = json.loads((config.DATA / "panel" / "panel_meta.json").read_text(encoding="utf-8"))
    meta["clim_rate"] = "past-only expanding mean of rate, shifted 1 week; first week=0"
    meta["source_panel"] = str(config.DATA / "panel" / "panel.csv")
    (out / "panel_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[panel_v3] {len(p)} 行 -> {out/'panel.csv'}；clim_rate 均值 {p.clim_rate.mean():.4f}")
    return p


if __name__ == "__main__":
    build()
