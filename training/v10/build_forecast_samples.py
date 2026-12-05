# -*- coding: utf-8 -*-
"""W5：构造统一的 `forecast_samples` 样本表（设计基准 §8.1 / §6.3）。

任务定义（一句话）：
    给定对象 i 在 t 时刻的严重度、气象与病种参数，预测未来 H 天内是否越过阈值 θ_i。

为什么要单独建这张表：
  1. GBT / LSTM / TFT 必须吃同一份样本、同一个标签、同一种切分，否则指标不可比；
  2. 现在数据来自构造事件，必须在表里显式标 `label_source=constructed`，
     不能让"构造"冒充"真实田间观测"；
  3. 切分要按对象分组（同对象不跨集合），并额外给一套按时间切分，用于检验时间外推。

输出：
  data_v10/forecast/forecast_samples.parquet
  data_v10/forecast/forecast_samples.meta.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "data_v9" / "labels" / "constructed_events_v3.parquet"
OUT_DIR = ROOT / "data_v10" / "forecast"

HORIZON = 30
HISTORY_DAYS = 14
SEED = 13

#: 第一阶段覆盖的东盟六国（设计基准 §4.4）。构造事件表里混有南亚/南美来源，
#: 这些行可以用于算法实验，但不能算作"东盟覆盖"，必须显式标出来。
ASEAN6 = ("Thailand", "Vietnam", "Cambodia", "Malaysia", "Indonesia", "Philippines")


def build(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame({
        "sample_id": df["image_id"].astype(str) + "|" + df["t0"].astype(str),
        "entity_id": df["site_id"].astype(str) + "|" + df["class"].astype(str),
        "origin_time": pd.to_datetime(df["t0"], errors="coerce"),
        "history_days": HISTORY_DAYS,
        "horizon": df["horizon_days"].fillna(HORIZON).astype(int),
        # 观测数据的 `time_to_event` 是"观测步"不是天（各病害采样间隔不同：周/月/dpi），
        # 构造数据由日尺度生成器产出，所以这里步=天。两个字段进表，避免下游再猜。
        "horizon_steps": df["horizon_days"].fillna(HORIZON).astype(int),
        "horizon_unit": "day",
        "in_asean6": df["country"].isin(ASEAN6),
        "crop": df["crop"], "disease": df["class"], "country": df["country"],
        "site_id": df["site_id"].astype(str), "source": df["source"],
        # 特征侧（可观测 + 病种参数，参数列单独标出来便于做消融）
        "s0": df["s0"], "w_f_mean": df["w_f_mean"], "weather_gap_days": df["weather_gap_days"],
        "slow_disease": df["slow_disease"], "n_samples": df["n_samples"],
        "theta": df["theta"], "K": df["K"], "r_d": df["r_d"],
        # 标签与血缘
        "label": df["event"].astype(int),
        "time_to_event": df["time_to_event"], "censor": df["censor"],
        "label_source": "constructed",          # 真实观测将来用 observed，不混写
        "generator_version": df["generator_version"], "param_set": df["param_set"],
        "seed": df["seed"],
        "threshold_version": "th-bootstrap-v9",
        "feature_version": "fs-v10-a",
    })
    return out


def split_entity(df: pd.DataFrame) -> pd.Series:
    """按对象分组切分：同一 entity 只会落在一个集合里。"""
    ents = np.array(sorted(df["entity_id"].unique()))
    rng = np.random.default_rng(SEED)
    rng.shuffle(ents)
    n = len(ents)
    cut1, cut2 = int(n * 0.7), int(n * 0.85)
    m = {e: ("train" if i < cut1 else "val" if i < cut2 else "test")
         for i, e in enumerate(ents)}
    return df["entity_id"].map(m)


def split_time(df: pd.DataFrame) -> pd.Series:
    """按时间切分：训练最早 70%、验证中间 15%、测试最后 15%（检验时间外推）。"""
    q = df["origin_time"].quantile([0.70, 0.85])
    out = pd.Series("train", index=df.index)
    out[df["origin_time"] > q.loc[0.70]] = "val"
    out[df["origin_time"] > q.loc[0.85]] = "test"
    return out


def audit(df: pd.DataFrame, col: str) -> dict:
    g = df.groupby(col)
    ent = g["entity_id"].nunique().to_dict()
    pos = g["label"].mean().round(4).to_dict()
    span = g["origin_time"].agg(["min", "max"]).astype(str).to_dict("index")
    # 泄漏判定：对象是否跨集合
    cross = int(df.groupby("entity_id")[col].nunique().gt(1).sum())
    return {"rows": {k: int(v) for k, v in g.size().to_dict().items()},
            "entities": ent, "pos_rate": pos,
            "time_span": {k: {kk: vv[:10] for kk, vv in v.items()} for k, v in span.items()},
            "entities_crossing_splits": cross}


def main() -> int:
    if not SRC.exists():
        print(f"缺少事件表：{SRC}", file=sys.stderr)
        return 2
    raw = pd.read_parquet(SRC)
    samples = build(raw)
    samples["split_entity"] = split_entity(samples)
    samples["split_time"] = split_time(samples)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / "forecast_samples.parquet"
    samples.to_parquet(path, index=False)
    meta = {
        "source": str(SRC.relative_to(ROOT)),
        "rows": int(len(samples)),
        "entities": int(samples["entity_id"].nunique()),
        "diseases": int(samples["disease"].nunique()),
        "countries": sorted(samples["country"].dropna().unique().tolist()),
        "horizon": int(samples["horizon"].mode().iloc[0]),
        "horizon_unit": "day",
        "label_source": "constructed",
        "task": "H 天内严重度是否越过 θ_i（二分类）",
        "asean6_rows": int(samples["in_asean6"].sum()),
        "non_asean6_rows": int((~samples["in_asean6"]).sum()),
        "non_asean6_countries": sorted(
            samples.loc[~samples["in_asean6"], "country"].dropna().unique().tolist()),
        "splits": {"split_entity": audit(samples, "split_entity"),
                   "split_time": audit(samples, "split_time")},
        "columns": list(samples.columns),
    }
    (OUT_DIR / "forecast_samples.meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    se, st = meta["splits"]["split_entity"], meta["splits"]["split_time"]
    print(f"样本 {meta['rows']:,} 行 / {meta['entities']} 个对象 / {meta['diseases']} 类病害")
    print(f"按对象切分：{se['rows']}，跨集合对象 {se['entities_crossing_splits']}（应为 0）")
    print(f"按时间切分：{st['rows']}，跨集合对象 {st['entities_crossing_splits']}（可 >0，用于时间外推）")
    print(f"正例率：entity-split test {se['pos_rate'].get('test')} / time-split test {st['pos_rate'].get('test')}")
    print(f"落盘：{path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
