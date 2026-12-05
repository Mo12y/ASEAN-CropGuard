# -*- coding: utf-8 -*-
"""W5 标签窗口校验：`event` 是否真的等于"未来 horizon 天内首次越过 θ"。

为什么必须做这件事
------------------
`ew_dataset.parquet` 只存"决策点 + 前 8 步历史"，未来并不在表里；因此
在它上面重算标签必然全部为 0（我第一版就是这么错的）。要校验标签，只能用
上游的 `final_event_labels.parquet`（含完整时间轴 `time_value/time_unit`）。

口径
----
- week  → 7 天；month → 30.44 天；dpi（接种后天数）本身就是天，但没有日历日期，
  只能按 dpi 数值比较，`time_assumption` 里记录了"映射到固定参照起点"的假设。
- 序列键 = (case_id, object_id, theta)：同一地块同一阈值才是一条序列。
- 未来窗口 = 0 < Δt ≤ horizon_days；窗口内任一 future severity ≥ theta → event 应为 1。
- event 为空的行是上游 `censor=1`（窗口不完整）的行，builder 已剔除，这里单独计数。

输出：models_v10/eval/label_verification.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "data_v9" / "labels" / "final_event_labels.parquet"
OUT = ROOT / "models_v10" / "eval" / "label_verification.json"

UNIT_DAYS = {"week": 7.0, "month": 30.44}


def to_days(g: pd.DataFrame) -> np.ndarray | None:
    """把一行的时轴折算成"天"。dpi 直接当数值天，其余按日历差。"""
    unit = str(g["time_unit"].iloc[0])
    if unit in UNIT_DAYS:
        t = pd.to_datetime(g["time_value"], errors="coerce")
        if t.isna().any():
            return None
        return (t - t.iloc[0]).dt.days.to_numpy(float)
    if unit == "dpi":
        v = pd.to_numeric(g["time_value"], errors="coerce")
        if v.isna().any():
            return None
        return v.to_numpy(float)
    return None


def main() -> int:
    df = pd.read_parquet(SRC)
    obs = df[df["case_type"] == "observed"].copy()
    out: dict = {"source": str(SRC.relative_to(ROOT)), "observed_rows": int(len(obs)),
                 "censored_rows_dropped": int(obs["event"].isna().sum()),
                 "by_class": {}}
    tally = {"match": 0, "mismatch": 0, "unverifiable": 0, "no_time_axis": 0}
    examples: list[dict] = []

    for (cid, oid, th), g in obs.groupby(["case_id", "object_id", "theta"], dropna=False):
        g = g.sort_values("time_index")
        days = to_days(g)
        if days is None:
            tally["no_time_axis"] += len(g)
            continue
        order = np.argsort(days, kind="stable")
        days, sev = days[order], g["current_severity"].to_numpy(float)[order]
        ev = g["event"].to_numpy()[order]
        hor = g["horizon_days"].to_numpy(float)[order]
        for i in range(len(g)):
            if pd.isna(ev[i]):
                continue
            delta = days - days[i]
            fut = np.flatnonzero((delta > 0) & (delta <= hor[i]))
            if len(fut) == 0:
                tally["unverifiable"] += 1
                continue
            crossed = bool(np.any(sev[fut] >= th))
            if crossed == bool(ev[i]):
                tally["match"] += 1
            else:
                tally["mismatch"] += 1
                if len(examples) < 5:
                    examples.append({"case_id": str(cid), "object_id": str(oid),
                                     "theta": float(th), "horizon_days": float(hor[i]),
                                     "event": int(ev[i]), "future_max": float(sev[fut].max()),
                                     "current": float(sev[i])})

    out["tally"] = tally
    checked = tally["match"] + tally["mismatch"]
    out["match_rate"] = round(tally["match"] / checked, 4) if checked else None
    out["mismatch_examples"] = examples

    by_cls = {}
    for cls, g in obs.groupby("class"):
        ev = g["event"].dropna()
        by_cls[str(cls)] = {"rows": int(len(g)), "censored": int(g["event"].isna().sum()),
                            "event_rate": round(float(ev.mean()), 4) if len(ev) else None,
                            "time_unit": str(g["time_unit"].iloc[0]),
                            "horizon_days": sorted({float(x) for x in g["horizon_days"]})}
    out["by_class"] = by_cls

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"observed rows {len(obs)}  censored(dropped upstream) {out['censored_rows_dropped']}")
    print(f"match {tally['match']}  mismatch {tally['mismatch']}  "
          f"unverifiable {tally['unverifiable']}  no_time_axis {tally['no_time_axis']}")
    print(f"match rate {out['match_rate']}")
    for k, v in by_cls.items():
        print(f"  {k:18s} rows={v['rows']:6d} censored={v['censored']:5d} "
              f"event={v['event_rate']} unit={v['time_unit']} horizon={v['horizon_days']}")
    if examples:
        print("mismatch examples:")
        for e in examples:
            print(" ", e)
    print(f"\n已写入 {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
