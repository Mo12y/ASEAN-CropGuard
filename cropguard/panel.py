# -*- coding: utf-8 -*-
"""第 3 步的数据侧：把"历史发生记录 + 真实气象"拼成 区域×周×病害 面板。

要点（避免把"当前状态分级"冒充"未来预测"）：
  - 标签是 **下一周** 同一区域同一病害的发生率分级（low/medium/high），不是本周；
  - 特征只用本周及更早的信息（发生率滞后、滚动、气象、置信度），不使用未来信息；
  - 阈值只在训练时段上计算，验证/测试时段沿用，避免标签泄漏；
  - 发生率来自观测流（当前为模拟观测，origin=simulation），气象来自 Open-Meteo 实测再分析。
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

from . import config
from .taxonomy import label_zh

WEATHER_API = "https://archive-api.open-meteo.com/v1/archive"
DAILY_VARS = "temperature_2m_mean,temperature_2m_max,temperature_2m_min,relative_humidity_2m_mean,precipitation_sum"


def fetch_weather(region: str, start: str, end: str, cache_dir: Path) -> pd.DataFrame:
    cache = cache_dir / f"{region}_{start}_{end}.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    if cache.exists():
        raw = json.loads(cache.read_text(encoding="utf-8"))
    else:
        info = config.REGIONS[region]
        q = dict(latitude=info["lat"], longitude=info["lng"], start_date=start, end_date=end,
                 daily=DAILY_VARS, timezone="Asia/Bangkok")
        url = WEATHER_API + "?" + urllib.parse.urlencode(q)
        last = None
        for _ in range(3):
            try:
                with urllib.request.urlopen(url, timeout=40) as r:
                    raw = json.load(r)
                break
            except Exception as e:      # 网络抖动重试一次；仍失败则显式抛出
                last = e
                time.sleep(2)
        else:
            raise RuntimeError(f"气象拉取失败 {region}: {last}")
        cache.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    d = raw["daily"]
    df = pd.DataFrame({
        "date": pd.to_datetime(d["time"]),
        "tmean": d["temperature_2m_mean"], "tmax": d["temperature_2m_max"],
        "tmin": d["temperature_2m_min"], "rh": d["relative_humidity_2m_mean"],
        "rain": d["precipitation_sum"],
    })
    df["region"] = region
    return df


def weekly_weather(start: str, end: str) -> pd.DataFrame:
    frames = [fetch_weather(r, start, end, config.DATA / "weather") for r in config.REGIONS]
    d = pd.concat(frames, ignore_index=True)
    d["week"] = d.date.dt.to_period("W-SUN").dt.start_time      # 周一为一周起点
    g = d.groupby(["region", "week"]).agg(
        tmean=("tmean", "mean"), tmax=("tmax", "mean"), tmin=("tmin", "mean"),
        rh=("rh", "mean"), rain=("rain", "sum"), rain_days=("rain", lambda s: int((s >= 1).sum())),
    ).reset_index()
    g["rain_4w"] = (g.sort_values("week").groupby("region")["rain"]
                    .transform(lambda s: s.rolling(4, min_periods=1).sum()))
    return g


def build_panel(min_pos_total: int = 20) -> dict:
    obs = pd.read_csv(config.OBSERVATIONS_CSV, parse_dates=["observed_at"])
    obs["week"] = obs.observed_at.dt.to_period("W-SUN").dt.start_time
    obs = obs[obs.triage != "reject"]                      # 拒识样本不计入发生率分母
    start = obs.week.min().date().isoformat()
    end_ts = min(obs.week.max() + pd.Timedelta(days=6), pd.Timestamp.today().normalize() - pd.Timedelta(days=1))
    end = end_ts.date().isoformat()

    # 分母：该区域该作物该周的全部有效观测（不按病害拆分，避免跨作物混算）
    tot = obs.groupby(["region", "crop", "week"]).size().rename("n_obs").reset_index()
    dis = (obs[obs.disease != "healthy"]
           .groupby(["region", "crop", "disease", "week"])
           .agg(n_pos=("obs_id", "size"), conf=("conf", "mean"),
                sev_hi=("severity", lambda s: float(s.isin(["moderate", "severe"]).mean())))
           .reset_index())

    keep = obs[obs.disease != "healthy"].groupby("disease").size()
    keep = set(keep[keep >= min_pos_total].index)
    dis = dis[dis.disease.isin(keep)]

    p = dis.merge(tot, on=["region", "crop", "week"], how="left")
    p["rate"] = p.n_pos / p.n_obs
    weather = weekly_weather(start, end)
    p = p.merge(weather, on=["region", "week"], how="left").sort_values(["crop", "disease", "region", "week"])

    # 滞后/滚动特征（只用本周及以前）
    g = p.groupby(["region", "disease"])
    for lag in (1, 2, 3, 4):
        p[f"rate_l{lag}"] = g["rate"].shift(lag)
    p["roll4"] = g["rate"].transform(lambda s: s.rolling(4, min_periods=1).mean())
    p["trend"] = p["rate_l1"] - p["rate_l4"]
    p["conf_l1"] = g["conf"].shift(1)
    p["sev_l1"] = g["sev_hi"].shift(1)
    p["npos_l1"] = g["n_pos"].shift(1)
    p["nobs_l1"] = g["n_obs"].shift(1)
    for lag in (1, 2):
        p[f"rain_l{lag}"] = g["rain"].shift(lag)
        p[f"tmean_l{lag}"] = g["tmean"].shift(lag)

    # 标签：下一周发生率分级（阈值稍后只在训练段计算）
    p["next_rate"] = g["rate"].shift(-1)
    p = p.dropna(subset=["rate_l1", "roll4"]).reset_index(drop=True)

    # 时间切分：最后 4 周 test，前面 4 周 val；最后一周没有"下一周"标签，留作在线推理的 serve 行
    weeks = sorted(p.week.unique())
    label_weeks = weeks[:-1]                     # 最后一周无"下一周"标签，只作在线推理
    test_w, val_w = set(label_weeks[-4:]), set(label_weeks[-8:-4])
    p["period"] = np.where(p.week.isin(test_w), "test", np.where(p.week.isin(val_w), "val", "train"))
    p.loc[p.next_rate.isna(), "period"] = "serve"
    tr = p[p.period == "train"]
    q1, q2 = tr.next_rate.quantile([0.5, 0.8]).tolist()

    def bucket(x):
        return "high" if x >= q2 else ("medium" if x >= q1 else "low")

    p["risk"] = p.next_rate.map(bucket)
    p["week_idx"] = p.week.map({w: i for i, w in enumerate(weeks)})
    p["disease_zh"] = p.disease.map(lambda d: label_zh("rice" if d in _rice_names() else "durian", d))
    p["crop_id"] = (p.crop == "rice").astype(int)
    p["regime"] = p.region

    out = config.DATA / "panel"
    out.mkdir(parents=True, exist_ok=True)
    p.to_csv(out / "panel.csv", index=False, encoding="utf-8-sig")

    meta = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "rows": int(len(p)), "weeks": len(weeks),
        "week_start": str(min(weeks).date()), "week_end": str(max(weeks).date()),
        "label": "下一周该区域该病害发生率分级（low/medium/high）",
        "thresholds": {"low_lt": round(q1, 4), "high_ge": round(q2, 4)},
        "threshold_source": "训练时段 next_rate 的 p50 / p80",
        "split": {k: int((p.period == k).sum()) for k in ("train", "val", "test", "serve")},
        "class_dist": p.risk.value_counts().to_dict(),
        "diseases": sorted(p.disease.unique().tolist()),
        "regions": sorted(p.region.unique().tolist()),
        "weather": "Open-Meteo archive (CC-BY 4.0)",
        "occurrence": "观测流 data/warning/observations.csv（origin=simulation 的模拟历史）",
        "note": "面板可在拿到公开公报(泰国 Rice Dept 周报/菲律宾 PRIME 公报)后，按同名列替换后重训。",
    }
    (out / "panel_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[panel] {len(p)} 行，{len(weeks)} 周，阈值 low<{q1:.3f} / high>={q2:.3f}")
    print(f"[panel] 切分 {meta['split']}  类别 {meta['class_dist']}")
    return meta


def _rice_names():
    from .taxonomy import RICE_CLASSES
    return set(RICE_CLASSES)


if __name__ == "__main__":
    build_panel()
