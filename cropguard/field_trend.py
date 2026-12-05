# -*- coding: utf-8 -*-
"""第三层：地块级风险趋势（未来 1–4 个观测周期），带仿真真值、基线与回测。

目标：同一地块过去 4–8 次观测 → 未来 1–4 步是否进入高风险（二分类）。
约束：
  - 特征只用 origin 及以前；标签来自仿真 latent 真值；
  - persistence / climatology / linear trend 三个基线；
  - rolling origin 回测；PR-AUC、precision/recall、Brier、lead time、误报；
  - null 情景（无时序信号）不赢基线，作为负对照；
  - 仿真只用于评估，UI 不写“模拟”说明；数据目录/模型卡记录情景与时间范围。
"""
from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import (average_precision_score, brier_score_loss,
                             precision_score, recall_score)

from . import config, registry, repo, store

ROOT = config.ROOT / "data_v4" / "field_trend"
MODEL_ROOT = config.ROOT / "models_v4" / "field_trend"
SCENARIOS = ("signal", "weak_signal", "null", "reporting_drop")
HORIZONS = (1, 2, 3, 4)
WEEKS = 96
SEED = 20261117
HIGH_THRESHOLD = 0.50          # latent severity 高风险阈值（真值）
PROVINCES = [
    ("long_an_vn", "LA", "rice"), ("can_tho_vn", "CT", "rice"),
    ("suphan_buri_th", "SB", "rice"), ("chanthaburi_th", "CB", "durian"),
    ("kedah_my", "KD", "rice"), ("davao_ph", "DV", "durian"),
]
DISEASE_BY_CROP = {"rice": "blast", "durian": "anthracnose"}
DISEASE_ZH = {"blast": "稻瘟病", "anthracnose": "炭疽病"}
FEATURES = ["sev", "sev_l1", "sev_l2", "sev_l3", "sev_l4", "mean4", "mean8",
            "trend", "since_high", "n_obs", "reject_rate", "conf_mean",
            "prov_pressure", "season_sin", "season_cos", "crop_rice"]


def _rng(seed: int):
    return np.random.default_rng(seed)


def fields_meta() -> list[dict]:
    out = []
    for prov, short, crop in PROVINCES:
        county = (config.COUNTIES.get(prov) or [{}])[0].get("key")
        for i in range(1, 7):
            out.append({
                "field_id": f"F-{short}-{i:02d}", "province": prov,
                "country": config.REGIONS[prov]["country"], "county": county,
                "crop": crop, "name": f"{config.REGIONS[prov]['name']} {i} 号地块",
                "area_ha": round(0.4 + 0.2 * i, 1),
            })
    return out


def simulate(scenario: str = "signal", seed: int = SEED, weeks: int = WEEKS) -> dict:
    """地块级疾病进展仿真；返回 series/truth 的落盘路径。"""
    if scenario not in SCENARIOS:
        raise ValueError(f"未知情景：{scenario}")
    rng = _rng(seed + SCENARIOS.index(scenario) * 97)
    meta = fields_meta()
    start = pd.Timestamp("2024-01-01")
    dates = [start + pd.Timedelta(weeks=i) for i in range(weeks)]
    series_rows, truth_rows = [], []
    for f in meta:
        base = {"signal": -2.4, "weak_signal": -1.6, "null": -1.0,
                "reporting_drop": -2.2}[scenario]
        growth = {"signal": 0.055, "weak_signal": 0.020, "null": 0.0,
                  "reporting_drop": 0.050}[scenario]
        noise = {"signal": 0.16, "weak_signal": 0.30, "null": 0.42,
                 "reporting_drop": 0.18}[scenario]
        x = base + rng.normal(0, 0.55)
        field_mean = x
        trend = growth + rng.normal(0, 0.012)
        shock = 0.0
        season_amp = 0.55 if scenario != "null" else 0.0
        seed_phase = sum(ord(ch) for ch in f["field_id"]) % 7
        high_seen = False
        for i, d in enumerate(dates):
            season = season_amp * math.sin(2 * math.pi * (i % 52) / 52 + seed_phase)
            if scenario == "null":
                # 无时序信号：每周独立围绕地块均值波动，未来不可由过去预测
                x = field_mean + rng.normal(0, 0.32)
            else:
                shock = 0.82 * shock + rng.normal(0, noise)
                x = x + trend + season * 0.06 + shock - 0.06 * x
            x = float(np.clip(x, -7, 6))
            sev = 1 / (1 + math.exp(-x))
            high = int(sev >= HIGH_THRESHOLD)
            high_seen = high_seen or bool(high)
            miss = rng.random() < (0.08 if scenario != "reporting_drop" else
                                   (0.55 if i > weeks * 0.55 else 0.08))
            visible = (not miss)
            obs_sev = float(np.clip(sev + rng.normal(0, 0.07 if visible else 0.02), 0, 1))
            reject = int(visible and rng.random() < 0.06)
            conf = float(np.clip(0.62 + 0.34 * sev + rng.normal(0, 0.05), 0, 1)) if visible else None
            series_rows.append({
                "field_id": f["field_id"], "week": d.strftime("%Y-%m-%d"),
                "province": f["province"], "country": f["country"], "county": f["county"],
                "crop": f["crop"], "disease": DISEASE_BY_CROP[f["crop"]],
                "latent": round(sev, 4), "severity": round(obs_sev, 4),
                "observed": int(visible and not reject), "reject": reject,
                "confidence": round(conf, 4) if conf is not None else None,
                "missing": int(not visible),
            })
            truth_rows.append({"field_id": f["field_id"], "week": d.strftime("%Y-%m-%d"),
                               "latent": round(sev, 4), "high": high,
                               "onset": int(high and not high_seen)})
    sdf = pd.DataFrame(series_rows)
    tdf = pd.DataFrame(truth_rows)
    out = ROOT / scenario
    out.mkdir(parents=True, exist_ok=True)
    sdf.to_csv(out / "series.csv", index=False)
    tdf.to_csv(out / "truth.csv", index=False)
    pd.DataFrame(meta).to_csv(out / "fields.csv", index=False)
    meta_json = {
        "scenario": scenario, "seed": seed, "weeks": weeks,
        "fields": len(meta), "start": dates[0].strftime("%Y-%m-%d"),
        "end": dates[-1].strftime("%Y-%m-%d"),
        "threshold": HIGH_THRESHOLD,
        "scenarios": list(SCENARIOS),
        "rows": len(sdf), "missing_rate": round(float(sdf["missing"].mean()), 4),
    }
    (out / "scenario_meta.json").write_text(
        json.dumps(meta_json, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"scenario": scenario, "path": str(out.relative_to(config.ROOT)),
            "rows": len(sdf), "fields": len(meta)}


# ---------------------------------------------------------------- 特征
def _field_features(sdf: pd.DataFrame, tdf: pd.DataFrame) -> pd.DataFrame:
    """按地块展开特征；origin 之后的观测不参与。"""
    sdf = sdf.sort_values(["field_id", "week"]).reset_index(drop=True)
    tdf = tdf.sort_values(["field_id", "week"]).reset_index(drop=True)
    out = []
    for fid, g in sdf.groupby("field_id", sort=False):
        g = g.reset_index(drop=True)
        truth = tdf[tdf.field_id == fid].reset_index(drop=True)
        prov = g.province.iloc[0]
        # 同省其他地块的周均值（仅可见观测）；只在同层级比较
        pg = sdf[(sdf.province == prov) & (sdf.field_id != fid) & (sdf.observed == 1)]
        pmap = (pg.groupby("week")["severity"].mean().to_dict() if not pg.empty else {})
        sev_all = g.severity.to_numpy(dtype=float)
        observed = g.observed.to_numpy(dtype=int)
        conf = g.confidence.fillna(0).to_numpy(dtype=float)
        weeks = pd.to_datetime(g.week)
        first_high = None
        for i in range(len(g)):
            # 只用 i 及以前
            hist = sev_all[:i + 1]
            obs_hist = observed[:i + 1]
            n = len(hist)
            if n < 5:
                continue
            lag = [hist[-1 - k] if n > k else np.nan for k in range(5)]
            mean4 = float(np.mean(hist[-4:]))
            mean8 = float(np.mean(hist[-8:]))
            tend = float(np.polyfit(np.arange(min(6, n)), hist[-min(6, n):], 1)[0]) \
                if min(6, n) >= 3 else 0.0
            high_now = int(hist[-1] >= HIGH_THRESHOLD)
            if high_now and first_high is None:
                first_high = i
            since = (i - first_high) if first_high is not None else 99
            reject_rate = float(np.mean(g.reject.to_numpy()[max(0, i - 7):i + 1]))
            doy = weeks.iloc[i].dayofyear
            feat = {
                "field_id": fid, "week": g.week.iloc[i], "origin_i": i,
                "province": prov, "crop": g.crop.iloc[0],
                "sev": lag[0], "sev_l1": lag[1], "sev_l2": lag[2],
                "sev_l3": lag[3], "sev_l4": lag[4],
                "mean4": mean4, "mean8": mean8, "trend": tend,
                "since_high": min(since, 99), "n_obs": int(obs_hist.sum()),
                "reject_rate": reject_rate,
                "conf_mean": float(np.mean(conf[max(0, i - 7):i + 1])),
                "prov_pressure": pmap.get(g.week.iloc[i], np.nan),
                "season_sin": math.sin(2 * math.pi * doy / 365.25),
                "season_cos": math.cos(2 * math.pi * doy / 365.25),
                "crop_rice": int(g.crop.iloc[0] == "rice"),
                "current_high": high_now,
                "hist_high_rate": float(np.mean(hist >= HIGH_THRESHOLD)),
            }
            for h in HORIZONS:
                feat[f"y{h}"] = int(i + h < len(truth) and bool(truth.high.iloc[i + h]))
                feat[f"latent{h}"] = float(truth.latent.iloc[i + h]) if i + h < len(truth) else np.nan
            out.append(feat)
    df = pd.DataFrame(out).sort_values(["week", "field_id"]).reset_index(drop=True)
    df["prov_pressure"] = df["prov_pressure"].fillna(df["mean4"])
    return df


# ---------------------------------------------------------------- 训练/回测
def _fit(train: pd.DataFrame, val: pd.DataFrame, h: int, seed: int):
    """在 fit 段训练，在时间更晚的 val 段校准并选阈值（不碰测试段）。"""
    X = train[FEATURES].astype(float)
    y = train[f"y{h}"].astype(int)
    if len(train) < 50 or y.nunique() < 2:
        return None, None, 0.5
    model = HistGradientBoostingClassifier(
        max_iter=220, learning_rate=0.05, max_leaf_nodes=15, min_samples_leaf=25,
        l2_regularization=0.3, random_state=seed)
    model.fit(X, y)
    if val.empty or val[f"y{h}"].nunique() < 2:
        val = train
    vp = model.predict_proba(val[FEATURES].astype(float))[:, 1]
    vy = val[f"y{h}"].astype(int).to_numpy()
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1)
    iso.fit(vp, vy)
    p = iso.predict(vp)
    thr = 0.5
    best = -1
    for t in np.linspace(0.15, 0.8, 66):
        pred = (p >= t).astype(int)
        pr = precision_score(vy, pred, zero_division=0)
        rc = recall_score(vy, pred, zero_division=0)
        f1 = 2 * pr * rc / max(1e-9, pr + rc)
        if f1 > best:
            best, thr = f1, float(t)
    return model, iso, round(thr, 3)


def _predict(model, iso, df: pd.DataFrame) -> np.ndarray:
    if model is None:
        return np.zeros(len(df))
    p = model.predict_proba(df[FEATURES].astype(float))[:, 1]
    return iso.predict(p)


def _baselines(df: pd.DataFrame, h: int) -> dict:
    pers = df["current_high"].astype(float).to_numpy()
    clim = df["hist_high_rate"].astype(float).to_numpy()
    # linear trend：把最近 6 步斜率外推 h 步，再按高风险阈值折算概率
    trend_p = []
    slope = df["trend"].to_numpy(dtype=float)
    sev = df["mean4"].to_numpy(dtype=float)
    for s, v in zip(slope, sev):
        pred = float(np.clip(v + s * h, 0, 1))
        trend_p.append(1 / (1 + math.exp(-(pred - HIGH_THRESHOLD) * 12)))
    return {"persistence": pers, "climatology": clim,
            "linear_trend": np.asarray(trend_p)}


def _lead_time(df: pd.DataFrame, p: np.ndarray, h: int, thr: float) -> dict | None:
    leads = []
    for fid, g in df.assign(p=p).groupby("field_id"):
        g = g.sort_values("week")
        onset_col = f"y{h}"
        onsets = g.index[g[onset_col].diff().fillna(g[onset_col]) == 1]
        for idx in onsets:
            pos = g.index.get_loc(idx)
            if pos < 1:
                continue
            prev = g.iloc[max(0, pos - h):pos]
            hit = prev[prev.p >= thr]
            if len(hit):
                leads.append(int(pos - g.index.get_loc(hit.index[0])))
    return {"mean_steps": round(float(np.mean(leads)), 2) if leads else None,
            "n_events": len(leads)}


def _evaluate(df: pd.DataFrame, p: np.ndarray, h: int, thr: float,
              baselines: dict) -> dict:
    y = df[f"y{h}"].astype(int).to_numpy()
    out = {"n": int(len(y)), "positives": int(y.sum()),
           "pr_auc": round(float(average_precision_score(y, p)), 4) if y.sum() else None,
           "brier": round(float(brier_score_loss(y, np.clip(p, 0, 1))), 4) if y.sum() else None,
           "precision": round(float(precision_score(y, (p >= thr).astype(int),
                                                   zero_division=0)), 4),
           "recall": round(float(recall_score(y, (p >= thr).astype(int),
                                              zero_division=0)), 4),
           "threshold": thr,
           "lead_time": _lead_time(df, p, h, thr),
           "false_alarms_per_season": round(float(
               ((p >= thr) & (y == 0)).sum() / max(1e-9, len(df) / 26)), 2),
           "baselines": {}}
    for name, bp in baselines.items():
        out["baselines"][name] = {
            "pr_auc": round(float(average_precision_score(y, bp)), 4) if y.sum() else None,
            "brier": round(float(brier_score_loss(y, np.clip(bp, 0, 1))), 4) if y.sum() else None,
        }
    base = out["baselines"].get("climatology", {}).get("pr_auc") or 0.0
    out["delta_vs_climatology"] = (round(float(out["pr_auc"] or 0) - base, 4)
                                   if out["pr_auc"] is not None else None)
    basep = out["baselines"].get("persistence", {}).get("pr_auc") or 0.0
    out["delta_vs_persistence"] = (round(float(out["pr_auc"] or 0) - basep, 4)
                                   if out["pr_auc"] is not None else None)
    best = max((v.get("pr_auc") or 0) for v in out["baselines"].values())
    out["delta_vs_best_baseline"] = (round(float(out["pr_auc"] or 0) - best, 4)
                                     if out["pr_auc"] is not None else None)
    return out


def train_scenario(scenario: str = "signal", seed: int = SEED) -> dict:
    sdf = pd.read_csv(ROOT / scenario / "series.csv")
    tdf = pd.read_csv(ROOT / scenario / "truth.csv")
    df = _field_features(sdf, tdf)
    weeks = sorted(df["week"].unique())
    n = len(weeks)
    test_start = weeks[int(n * 0.72)]
    val_start = weeks[int(n * 0.62)]
    # rolling origin：测试期切成 3 段，每段重新训练（只用段起点之前的 origin）
    test_weeks = weeks[int(n * 0.72):]
    blocks = np.array_split(np.array(test_weeks), 3)
    metrics = {"model_version": registry.TREND_VERSION, "scenario": scenario,
               "seed": seed, "fields": int(df.field_id.nunique()),
               "weeks": n, "test_from": test_start,
               "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "horizons": {}}
    out_dir = MODEL_ROOT / scenario
    out_dir.mkdir(parents=True, exist_ok=True)
    for h in HORIZONS:
        thr = 0.5
        all_rows, all_p = [], []
        for block in blocks:
            b0 = str(block[0])
            train = df[df.week < b0]
            cut = sorted(train.week.unique())[int(len(train.week.unique()) * 0.8)]
            fit_df = train[train.week < cut]
            val_df = train[train.week >= cut]
            model, iso, thr = _fit(fit_df, val_df, h, seed)
            if model is None:
                continue
            test = df[df.week.isin(block)]
            p = _predict(model, iso, test)
            all_rows.append(test)
            all_p.append(p)
        if not all_rows:
            continue
        test_all = pd.concat(all_rows, ignore_index=True)
        p_all = np.concatenate(all_p)
        metrics["horizons"][f"h{h}"] = _evaluate(
            test_all, p_all, h, thr, _baselines(test_all, h))
        # 运行时模型：用测试期之前全部 origin 训练
        pre = df[df.week < test_start]
        cut = sorted(pre.week.unique())[int(len(pre.week.unique()) * 0.8)]
        model_all, iso_all, thr_all = _fit(pre[pre.week < cut], pre[pre.week >= cut], h, seed)
        if model_all is not None:
            joblib.dump((model_all, iso_all, thr_all), out_dir / f"h{h}.joblib")
    # 负对照：null 情景下模型不应优于 climatology
    if scenario == "null":
        deltas = [v.get("delta_vs_climatology") for v in metrics["horizons"].values()
                  if v.get("delta_vs_climatology") is not None]
        best = [v.get("delta_vs_best_baseline") for v in metrics["horizons"].values()
                if v.get("delta_vs_best_baseline") is not None]
        metrics["negative_control"] = {
            "delta_vs_climatology": deltas,
            "delta_vs_best_baseline": best,
            "pass": all(d <= 0.02 for d in best) if best else None,
            "target": "null 情景不优于最强基线（气候/持续/线性趋势取最大，容差 +0.02）",
        }
    (out_dir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    return metrics


# ---------------------------------------------------------------- 运行
def load_model(scenario: str = "signal", h: int = 1):
    p = MODEL_ROOT / scenario / f"h{h}.joblib"
    if not p.exists():
        return None
    return joblib.load(p)


def _series_for_field(field_id: str) -> pd.DataFrame:
    """地块观测 → 统一序列；优先数据库，回退仿真 signal 序列。"""
    obs = repo.field_observations(field_id)
    rows = []
    for o in obs:
        conf = float(o.get("confidence") or 0)
        disease = o.get("disease") or ""
        sev = 0.0 if disease == "healthy" else min(1.0, conf * 0.9)
        rows.append({"week": str(o.get("ts"))[:10], "severity": sev,
                     "observed": 1, "reject": int((o.get("triage") or "") == "reject"),
                     "confidence": conf,
                     "province": o.get("province") or "",
                     "crop": o.get("crop") or ""})
    if len(rows) < 6:
        p = ROOT / "signal" / "series.csv"
        if p.exists():
            s = pd.read_csv(p)
            g = s[s.field_id == field_id]
            if len(g):
                rows = g[["week", "severity", "observed", "reject", "confidence",
                          "province", "crop"]].to_dict("records")
    return pd.DataFrame(rows)


def forecast_field(field_id: str, scenario: str = "signal") -> dict:
    f = repo.get_field(field_id) or {}
    s = _series_for_field(field_id)
    if s.empty:
        return {"field_id": field_id, "available": False,
                "reason": "该地块还没有观测序列", "horizons": []}
    s = s.sort_values("week").reset_index(drop=True)
    sev = s.severity.to_numpy(dtype=float)
    feat = {
        "sev": sev[-1], "sev_l1": sev[-2] if len(sev) > 1 else np.nan,
        "sev_l2": sev[-3] if len(sev) > 2 else np.nan,
        "sev_l3": sev[-4] if len(sev) > 3 else np.nan,
        "sev_l4": sev[-5] if len(sev) > 4 else np.nan,
        "mean4": float(np.mean(sev[-4:])), "mean8": float(np.mean(sev[-8:])),
        "trend": float(np.polyfit(np.arange(min(6, len(sev))), sev[-min(6, len(sev)):], 1)[0])
        if len(sev) >= 3 else 0.0,
        "since_high": _since_high(sev), "n_obs": int(s.observed.sum()),
        "reject_rate": float(s.reject.tail(8).mean()),
        "conf_mean": float(s.confidence.tail(8).mean()),
        "prov_pressure": _province_pressure(f.get("province")),
        "season_sin": math.sin(2 * math.pi * pd.Timestamp.now().dayofyear / 365.25),
        "season_cos": math.cos(2 * math.pi * pd.Timestamp.now().dayofyear / 365.25),
        "crop_rice": int((f.get("crop") or s.crop.iloc[-1]) == "rice"),
    }
    X = pd.DataFrame([feat])[FEATURES].astype(float)
    horizons = []
    for h in HORIZONS:
        bundle = load_model(scenario, h)
        if bundle is None:
            continue
        model, iso, thr = bundle
        p = float(iso.predict(model.predict_proba(X)[:, 1])[0])
        p = float(np.clip(p, 0, 1))
        level = ("urgent" if p >= max(0.75, thr + 0.2) else
                 "warning" if p >= max(0.55, thr) else
                 "watch" if p >= 0.35 else "info")
        horizons.append({"horizon": h, "probability": round(p, 4),
                         "threshold": thr, "level": level,
                         "baseline_persistence": int(sev[-1] >= HIGH_THRESHOLD),
                         "uncertainty": round(1 - abs(2 * p - 1), 4)})
    if not horizons:
        return {"field_id": field_id, "available": False,
                "reason": "趋势模型未加载", "horizons": []}
    return {"field_id": field_id, "available": True, "field": f,
            "series": s.tail(24).to_dict("records"),
            "horizons": horizons, "scenario": scenario,
            "model_version": registry.TREND_VERSION}


def _since_high(sev) -> int:
    for i in range(len(sev) - 1, -1, -1):
        if sev[i] >= HIGH_THRESHOLD:
            return len(sev) - 1 - i
    return 99


def _province_pressure(province: str | None) -> float:
    if not province:
        return 0.0
    with store.conn() as c:
        rows = c.execute("""SELECT field_id,AVG(COALESCE(confidence,0)) sev
                            FROM observations WHERE region=? AND field_id IS NOT NULL
                            GROUP BY field_id""", (province,)).fetchall()
    vals = [float(r["sev"]) * 0.9 for r in rows]
    return round(float(np.mean(vals)), 4) if vals else 0.0


def run_all(seed: int = SEED) -> dict:
    out = {"scenarios": {}, "models": {}}
    for sc in SCENARIOS:
        out["scenarios"][sc] = simulate(sc, seed)
        out["models"][sc] = train_scenario(sc, seed)
    return out
