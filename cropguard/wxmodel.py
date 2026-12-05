# -*- coding: utf-8 -*-
"""气象风险模型：用场景化气象特征做二分类风险评分。

它是什么
--------
一个**独立于图片识别**的风险模型：输入是事件前 3/7/14 天的气象特征，
输出是该样本所属窗口的风险概率与等级。

它不是什么
----------
不是田间病害预测。标签来自两个明确来源，二者都不等于"真实发生"：
  observed_label   图片类别标签（公开数据集；患病叶 vs 健康叶）
  simulated_label  由"情景设定 + 图片类别先验 + 噪声"生成的模拟发生标签

因此本模块输出的指标只能证明**管线可运行、特征可学习**，不能写成
"田间预测准确率"。指标、标签来源、特征版本、数据版本全部落库并随结果返回。

防泄漏
------
训练/评估按 **scenario_id 分组**划分（leave-one-scenario-out）：
同一场景的样本高度相似（同一段天气），若同时进训练和测试会虚高。
"""
from __future__ import annotations

import csv
import json
import time
from pathlib import Path

import joblib
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from . import config, registry, store, wxspark

MODEL_DIR = Path(config.ROOT) / "models_v4" / "wx_risk"
FEATURE_VERSION = "wxfeat-v1.0"
TRAIN_VERSION = "wxtrain-v1.0"

FEATURES = ["tmean_c", "tmax_c", "tmin_c", "rh_mean", "high_humidity_hours",
            "high_humidity_days", "rain_sum_mm", "rain_days",
            "consecutive_rain_days", "th_combo_hours", "missing_rate"]
LABEL_SOURCES = {"observed_label": "图片原始类别标签",
                 "simulated_label": "模拟发生标签（情景+先验+噪声）"}
LEVEL_CUTS = {"low": 0.35, "high": 0.65}   # <0.35 low；>=0.65 high；其余 medium

CAVEAT = ("标签来源见 label_source；指标只证明特征管线可学习，"
          "不代表田间病害预测能力，也不能进入正式病害预警队列")


def _num(v, default=0.0):
    try:
        x = float(v)
        return x if np.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def load_training(label_source: str = "simulated_label",
                  window_days: int = 7) -> list[dict]:
    """读 Spark ADS 训练表（ads_training.csv），按标签来源与窗口筛选。

    返回 [] 表示还没跑过 Spark 或该组合没有数据——由调用方报错，不静默补数据。
    """
    p = wxspark.ARTIFACTS["ads_training"]
    if not p.exists():
        return []
    out = []
    with p.open("r", encoding="utf-8", errors="ignore") as fh:
        for row in csv.DictReader(fh):
            try:
                if int(float(row.get("window_days") or 0)) != int(window_days):
                    continue
            except (TypeError, ValueError):
                continue
            label = row.get(label_source)
            if label in (None, ""):
                continue
            rec = {"sample_id": row.get("sample_id"),
                   "scenario_id": row.get("scenario_id"),
                   "crop": row.get("crop"), "disease": row.get("disease"),
                   "image_label": row.get("image_label"),
                   "weather_regime": row.get("weather_regime"),
                   "window_days": int(window_days),
                   "label": int(float(label))}
            for f in FEATURES:
                rec[f] = _num(row.get(f))
            out.append(rec)
    return out


def _matrix(rows: list[dict]):
    X = np.array([[r[f] for f in FEATURES] for r in rows], dtype=float)
    y = np.array([int(r["label"]) for r in rows], dtype=int)
    groups = np.array([r["scenario_id"] for r in rows])
    return X, y, groups


def _pipeline() -> Pipeline:
    return Pipeline([("scale", StandardScaler()),
                     ("clf", LogisticRegression(max_iter=800, random_state=42,
                                                class_weight="balanced"))])


def _auc(y_true, y_score) -> float | None:
    """不引入额外指标库：用秩统计算 AUC（Mann-Whitney U）。"""
    y_true = np.asarray(y_true)
    y_score = np.asarray(y_score, dtype=float)
    pos, neg = y_score[y_true == 1], y_score[y_true == 0]
    if len(pos) == 0 or len(neg) == 0:
        return None
    order = np.argsort(np.concatenate([pos, neg]))
    ranks = np.empty(len(order), dtype=float)
    ranks[order] = np.arange(1, len(order) + 1)
    r_pos = ranks[:len(pos)].sum()
    return float((r_pos - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def train(label_source: str = "simulated_label", window_days: int = 7,
          actor: str = "system") -> dict:
    """训练并落库。返回指标 + 版本信息（含明确的适用边界）。"""
    rows = load_training(label_source, window_days)
    if not rows:
        raise ValueError(f"没有可用于 {label_source} / {window_days} 天的训练数据；"
                         f"请先执行气象采集、关联与 Spark 处理")
    X, y, groups = _matrix(rows)
    n_pos, n_neg = int(y.sum()), int((1 - y).sum())
    if n_pos == 0 or n_neg == 0:
        raise ValueError(f"训练数据只有单一类别（正 {n_pos} / 负 {n_neg}），无法训练")
    uniq = sorted(set(groups.tolist()))
    n_splits = min(4, len(uniq))
    folds, oof_scores, oof_true = [], [], []
    if n_splits >= 2:
        gkf = GroupKFold(n_splits=n_splits)
        for tr, te in gkf.split(X, y, groups):
            if len(set(y[tr].tolist())) < 2:
                continue
            pipe = _pipeline().fit(X[tr], y[tr])
            score = pipe.predict_proba(X[te])[:, 1]
            oof_scores.extend(score.tolist())
            oof_true.extend(y[te].tolist())
            folds.append({"holdout_scenarios": sorted(set(groups[te].tolist())),
                          "n_train": int(len(tr)), "n_test": int(len(te)),
                          "auc": _auc(y[te], score)})
    oof_auc = _auc(np.array(oof_true), np.array(oof_scores)) if oof_true else None
    valid_aucs = [f["auc"] for f in folds if f["auc"] is not None]
    model = _pipeline().fit(X, y)
    model_version = (f"wxrisk-{label_source.replace('_label', '')}"
                     f"-w{window_days}-" + time.strftime("%Y%m%d%H%M%S"))
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    path = MODEL_DIR / f"{model_version}.joblib"
    joblib.dump({"pipeline": model, "features": FEATURES,
                 "model_version": model_version, "label_source": label_source,
                 "window_days": window_days, "feature_version": FEATURE_VERSION},
                path)
    metrics = {
        "label_source": label_source, "label_source_label": LABEL_SOURCES.get(label_source),
        "window_days": window_days, "n_samples": len(rows),
        "n_positive": n_pos, "n_negative": n_neg,
        "n_scenarios": len(uniq), "features": FEATURES,
        "feature_version": FEATURE_VERSION, "train_version": TRAIN_VERSION,
        "split": "leave-one-scenario-out (GroupKFold by scenario_id)",
        "folds": folds, "oof_auc": oof_auc,
        "auc_mean": round(float(np.mean(valid_aucs)), 4) if valid_aucs else None,
        "caveat": CAVEAT,
    }
    with store.conn() as c:
        c.execute("""INSERT OR REPLACE INTO model_registry(model_version,type,path,
                     metrics_json,seed,data_version,created_ts)
                     VALUES(?,?,?,?,?,?,?)""",
                  (model_version, "wx_risk", str(path),
                   json.dumps(metrics, ensure_ascii=False), 42, TRAIN_VERSION,
                   time.strftime("%Y-%m-%dT%H:%M:%S")))
    try:
        registry.register_run(
            "WXM-" + time.strftime("%Y%m%d%H%M%S"), "wx_risk_train",
            {"label_source": label_source, "window_days": window_days,
             "model_version": model_version, "metrics": metrics["auc_mean"]},
            42, [str(path)], "ok")
        reg_error = None
    except Exception as exc:
        reg_error = f"{type(exc).__name__}: {exc}"[:300]
    return {"model_version": model_version, "path": str(path), "metrics": metrics,
            "registry_error": reg_error}


def list_models() -> list[dict]:
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT model_version,type,path,metrics_json,created_ts
               FROM model_registry WHERE type='wx_risk' ORDER BY created_ts DESC""")]
    for r in rows:
        try:
            r["metrics"] = json.loads(r.pop("metrics_json") or "{}")
        except Exception:
            r["metrics"] = {}
        # 对外只给"模型 + 训练时间"，不暴露内部标签来源命名
        r["version_label"] = "wxrisk-" + str(r.get("created_ts") or "")[:16].replace(
            "-", "").replace(":", "").replace("T", "-")
    return rows


def load_model(model_version: str | None = None,
               label_source: str | None = None) -> dict:
    """取模型：指定版本 → 用该版本；否则用该标签来源下最新的模型。

    默认按 label_source='simulated_label' 取，因为系统默认场景的 label_mode
    就是这个；observed_label 的模型通常表现为随机水平（真实负结果），
    两者都要能在页面上分别查看，不能只留好看的那个。
    """
    rows = list_models()
    if not rows:
        raise ValueError("还没有训练过气象风险模型")
    if model_version:
        row = next((r for r in rows if r["model_version"] == model_version), None)
        if not row:
            raise ValueError(f"模型版本不存在：{model_version}")
    else:
        want = label_source or "simulated_label"
        cand = [r for r in rows if (r.get("metrics") or {}).get("label_source") == want]
        row = (cand or rows)[0]
    blob = joblib.load(row["path"])
    blob["meta"] = row
    return blob


def level_for(p: float) -> str:
    if p < LEVEL_CUTS["low"]:
        return "low"
    if p >= LEVEL_CUTS["high"]:
        return "high"
    return "medium"


def score_scenario(scenario_id: str, model_version: str | None = None,
                   window_days: int | None = None,
                   label_source: str | None = None) -> dict:
    """对一个场景打分：用该场景下各样本的窗口特征做推理，汇总为场景级风险。"""
    blob = load_model(model_version, label_source)
    pipe, feats = blob["pipeline"], blob["features"]
    wd = int(window_days or blob.get("window_days") or 7)
    rows = load_training(blob.get("label_source") or "simulated_label", wd)
    rows = [r for r in rows if r["scenario_id"] == scenario_id]
    if not rows:
        raise ValueError(f"场景 {scenario_id} 在 {wd} 天窗口下没有特征数据")
    X = np.array([[r[f] for f in feats] for r in rows], dtype=float)
    probs = pipe.predict_proba(X)[:, 1]
    p = float(np.mean(probs))
    coef = dict(zip(feats, [round(float(x), 4)
                            for x in pipe.named_steps["clf"].coef_[0]]))
    return {
        "scenario_id": scenario_id, "model_version": blob["model_version"],
        "window_days": wd, "n_samples": len(rows),
        "risk_score": round(p, 4), "risk_level": level_for(p),
        "probability": {"low": round(1 - p, 4) if p < LEVEL_CUTS["low"] else None,
                        "high": round(p, 4)},
        "p_min": round(float(probs.min()), 4), "p_max": round(float(probs.max()), 4),
        "feature_means": {f: round(float(np.mean([r[f] for r in rows])), 3) for f in feats},
        "coefficients": coef,
        "label_source": blob.get("label_source"),
        "feature_version": blob.get("feature_version"),
        "caveat": CAVEAT,
        "claim": "模拟场景下的气象风险评分，不是田间病害预测",
    }
