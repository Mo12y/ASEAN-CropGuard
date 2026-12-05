# -*- coding: utf-8 -*-
"""W5 分病种评估：把三模型的 test 分数按 `case_id` 拆开，避免合并口径掩盖差异。

合并口径（观测子集 PR-AUC 0.17–0.24）里 95% 的行是 coffee_rust，月度样方、1 个月窗口；
banana 的周尺度序列能到 0.6–0.8。两者混在一起报，任何单数字都不成立。

输入：models_v10/seq/test_scores.npz（p_gbt/p_lstm/p_tft/p_fuse/y/case_type/case_id）
输出：控制台表格 + models_v10/eval/per_case_metrics.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "models_v10" / "seq" / "test_scores.npz"
OUT = ROOT / "models_v10" / "eval" / "per_case_metrics.json"

MODELS = ("gbt", "lstm", "tft", "fuse")
MIN_ROWS = 20          # 少于 20 行不报指标（小样本噪声）


def main() -> int:
    if not SRC.exists():
        print(f"缺少 {SRC}，先跑 training/ew_train_v2.py", flush=True)
        return 2
    z = np.load(SRC, allow_pickle=True)
    df = pd.DataFrame({"y": z["y"], "case_type": z["case_type"], "case_id": z["case_id"],
                       **{m: z[f"p_{m}"] for m in MODELS}})
    obs = df[df["case_type"] == "observed"]
    rows = []
    for cid, g in obs.groupby("case_id"):
        rec = {"case_id": str(cid), "rows": int(len(g)),
               "pos_rate": round(float(g["y"].mean()), 4)}
        if len(g) < MIN_ROWS or g["y"].nunique() < 2:
            rec["note"] = "样本不足，不报指标"
            rows.append(rec)
            continue
        for m in MODELS:
            rec[m] = round(float(average_precision_score(g["y"], g[m])), 4)
        rows.append(rec)
    rows.sort(key=lambda r: (-r["rows"]))
    out = {"source": str(SRC.relative_to(ROOT)), "min_rows": MIN_ROWS,
           "observed_rows": int(len(obs)), "cases": rows}
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"{'case_id':28s} {'n':>5s} {'pos':>6s} " + " ".join(f"{m:>6s}" for m in MODELS))
    for r in rows:
        if "note" in r:
            print(f"{r['case_id'][:28]:28s} {r['rows']:5d} {r['pos_rate']:6.3f}  ({r['note']})")
            continue
        print(f"{r['case_id'][:28]:28s} {r['rows']:5d} {r['pos_rate']:6.3f} "
              + " ".join(f"{r[m]:6.3f}" for m in MODELS))
    print(f"\n已写入 {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
