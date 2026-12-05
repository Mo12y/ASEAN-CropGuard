# -*- coding: utf-8 -*-
"""Prediction：对象 / 训练 / 推理 / 回填。

预测链（基线 §5.8）：
    历史/场景数据 → 特征快照 → 训练/加载 → 推理 → Prediction
    → Assessment(prediction) → Decision Engine → Warning(future)

约束：
  - 特征只用 cutoff 前数据（由 chain.features 保证）；
  - 目标窗明确（target_start/end + horizon）；
  - 训练/验证/测试按时间分组，不随机打乱；
  - 预测不直接写 Warning：先落 Prediction，再由 decision 判定；
  - 预测结果可回填实际观察（backfill_outcome）。
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

from .. import config, registry, repo, store
from . import assessment, features, resources, runctx

MODEL_DIR = Path(config.ROOT) / "models_v4" / "prediction"
METHOD = "logreg-pred-v1"
FEATURES = ["tmean_c", "tmax_c", "tmin_c", "rh_mean", "rain_sum_mm", "rain_days",
            "high_humidity_days", "consecutive_rain_days", "missing_days",
            "obs_count", "obs_max_severity", "days_since_obs", "rec_count",
            "rec_positive", "rec_mean_conf"]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _d(v) -> date:
    return date.fromisoformat(str(v)[:10])


def _matrix(rows: list[dict]) -> list[list[float]]:
    out = []
    for r in rows:
        vec = []
        for k in FEATURES:
            v = r.get(k)
            try:
                vec.append(float(v))
            except (TypeError, ValueError):
                vec.append(0.0 if k not in ("tmean_c", "rh_mean") else 24.0)
        out.append(vec)
    return out


def training_cutoffs(start: str, end: str, step_days: int = 7) -> list[str]:
    a, b = _d(start) + timedelta(days=step_days), _d(end) - timedelta(days=7)
    out = []
    while a <= b:
        out.append(a.isoformat())
        a += timedelta(days=step_days)
    return out


def build_training_data(run_id: str, start: str | None = None, end: str | None = None,
                        step_days: int = 7, target_days: int = 7) -> dict:
    run = runctx.require_run(run_id)
    scenario_id = (run.get("meta") or {}).get("scenario_id")
    if scenario_id:
        from . import scenario_engine
        sc = scenario_engine.get_scenario(scenario_id) or {}
        start = start or sc.get("assumed_start_date")
        end = end or sc.get("assumed_end_date")
    if not start or not end:
        raise ValueError("需要 start/end（或绑定场景定义）")
    cutoffs = training_cutoffs(start, end, step_days)
    if len(cutoffs) < 2:
        raise ValueError("时间窗太短：至少需要 2 个 cutoff 才能按时间切分")
    out_dir = features.FEATURE_DIR / "training" / run_id
    rows: list[dict] = []
    snapshot_ids = []
    for c in cutoffs:
        snap = features.build_snapshot(run_id, c, target_days=target_days,
                                       include_target=True, write_dir=out_dir)
        snapshot_ids.append(snap["snapshot_id"])
        rows.extend(features.load_rows(snap["snapshot_id"]))
    labeled = [r for r in rows if r.get("target_onset") in ("0", "1")]
    return {"rows": rows, "labeled": labeled, "cutoffs": cutoffs,
            "snapshot_ids": snapshot_ids}


def train(run_id: str, start: str | None = None, end: str | None = None,
          step_days: int = 7, target_days: int = 7, actor: str = "system") -> dict:
    data = build_training_data(run_id, start, end, step_days, target_days)
    rows = data["labeled"]
    y = [int(r["target_onset"]) for r in rows]
    if len(set(y)) < 2:
        return {"status": "insufficient_labels", "n": len(rows),
                "positives": sum(y), "message": "目标窗内只有单一类别，暂不训练；不伪造 AUC"}
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler
    import numpy as np
    cut = sorted({r["feature_cutoff"] for r in rows})
    n_test_cut = max(1, int(round(len(cut) * 0.3)))
    test_cut = set(cut[-n_test_cut:])
    train_idx = [i for i, r in enumerate(rows) if r["feature_cutoff"] not in test_cut]
    test_idx = [i for i, r in enumerate(rows) if r["feature_cutoff"] in test_cut]
    if not train_idx or not test_idx:
        return {"status": "insufficient_labels", "n": len(rows)}
    X = _matrix(rows)
    Xtr = [X[i] for i in train_idx]
    ytr = [y[i] for i in train_idx]
    Xte = [X[i] for i in test_idx]
    yte = [y[i] for i in test_idx]
    if len(set(ytr)) < 2 or len(set(yte)) < 2:
        return {"status": "insufficient_labels", "n": len(rows),
                "train_pos": sum(ytr), "test_pos": sum(yte),
                "message": "切分后某一侧只有单一类别；如实不训练"}
    pipe = Pipeline([("scaler", StandardScaler()),
                     ("clf", LogisticRegression(max_iter=500, class_weight="balanced"))])
    pipe.fit(Xtr, ytr)
    proba = pipe.predict_proba(Xte)[:, 1]
    from sklearn.metrics import brier_score_loss, roc_auc_score
    auc = float(roc_auc_score(yte, proba))
    brier = float(brier_score_loss(yte, proba))
    model_id = "pm_" + uuid.uuid4().hex[:12]
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    path = MODEL_DIR / f"{model_id}.pkl"
    import joblib
    joblib.dump({"pipeline": pipe, "features": FEATURES, "method": METHOD,
                 "target_days": target_days}, path)
    metrics = {"auc": round(auc, 4), "brier": round(brier, 4),
               "n": len(rows), "n_train": len(train_idx), "n_test": len(test_idx),
               "positives": int(sum(y)), "test_positives": int(sum(yte)),
               "cutoffs": len(cut), "test_cutoffs": sorted(test_cut),
               "split": "time_based_last_30pct", "target_days": target_days,
               "method": METHOD, "feature_version": features.FEATURE_VERSION,
               "caveat": "场景/历史窗口内的时间切分，不等于跨区域泛化能力"}
    (MODEL_DIR / f"{model_id}.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    bundle = resources.register_model_bundle({
        "model_type": "prediction", "crop_id": None, "architecture": "logreg",
        "weights_path": str(path), "metrics": metrics,
        "preprocessing": {"features": FEATURES, "scaler": "standard"},
        "class_mapping": {"0": "no_onset", "1": "onset"},
    }, actor=actor)
    resources.activate_model_bundle(bundle["bundle_id"])
    return {"status": "trained", "model_id": model_id, "bundle_id": bundle["bundle_id"],
            "metrics": metrics, "path": str(path),
            "snapshots": data["snapshot_ids"]}


def _load_model(bundle_id: str | None = None) -> tuple[dict, dict]:
    b = (resources.get_model_bundle(bundle_id) if bundle_id
         else resources.active_model_bundle("prediction"))
    if not b:
        raise ValueError("没有可用的预测模型；先训练")
    import joblib
    obj = joblib.load(b["weights_path"])
    return b, obj


def predict(run_id: str, cutoff: str | None = None, bundle_id: str | None = None,
            actor: str = "system", target_days: int | None = None,
            decide: bool = True) -> dict:
    run = runctx.require_run(run_id)
    bundle, obj = _load_model(bundle_id)
    target_days = int(target_days or obj.get("target_days") or 7)
    cutoff = cutoff or _now()[:10]
    snap = features.build_snapshot(run_id, cutoff, target_days=target_days)
    rows = features.load_rows(snap["snapshot_id"])
    features.validate_rows(rows, run_id)
    X = _matrix(rows)
    proba = obj["pipeline"].predict_proba(X)[:, 1]
    ids, assessments = [], []
    for row, p in zip(rows, proba):
        target_start = (_d(cutoff) + timedelta(days=1)).isoformat()
        target_end = (_d(cutoff) + timedelta(days=target_days)).isoformat()
        level = "warning" if p >= 0.6 else "watch" if p >= 0.35 else "info"
        pid = "P-" + uuid.uuid4().hex[:14]
        with store.conn() as c:
            c.execute("""INSERT INTO predictions(id,ts,actor,source,region,disease,week,
                         target_week,level,p_low,p_medium,p_high,threshold,model_version,
                         data_version,recognition_id,run_id,pack_id,execution_scope,
                         risk_target_id,crop,pest_id,field_id,issued_at,feature_cutoff_time,
                         target_start,target_end,horizon,predicted_value,probability_new,
                         risk_level,trend,feature_snapshot_id,explanation_json,
                         model_bundle_version,created_ts,province)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                         ?,?,?,?,?,?,?,?,?,?)""",
                      (pid, _now(), actor, "prediction_engine", row.get("province"),
                       "blast", cutoff, target_end, level, None, None, float(p), 0.6,
                       bundle["bundle_id"], features.FEATURE_VERSION, None,
                       run_id, run.get("pack_id"), run["execution_scope"],
                       row["field_id"], row.get("crop"), None, row["field_id"], _now(),
                       cutoff, target_start, target_end, target_days, float(p), float(p),
                       level, None, snap["snapshot_id"],
                       json.dumps({"top_features": _explain(obj, row)}, ensure_ascii=False),
                       bundle["bundle_id"], _now(), row.get("province")))
        ids.append(pid)
        # Prediction → Assessment(prediction)，风险级别沿用概率分档
        aid = repo.add_assessment({
            "ts": _now(), "assessment_type": "prediction_assessment",
            "subject_type": "field", "subject_id": row["field_id"],
            "field_id": row["field_id"], "time_window": f"{target_start}..{target_end}",
            "evidence": {"probability": round(float(p), 4),
                         "target_start": target_start, "target_end": target_end,
                         "horizon_days": target_days,
                         "features": {k: row.get(k) for k in FEATURES}},
            "trust_status": "reliable" if int(row.get("missing_days") or 0) <= 2
            else "review",
            "risk_level": level,
            "decision_reason": "qualified" if level == "warning" else "threshold_not_met",
            "crop": row.get("crop"), "confidence": round(float(p), 4),
            "model_version": bundle["bundle_id"],
            "origin": "live" if run["execution_scope"] == "operational" else "scenario",
            "created_by": actor,
            "qualification": ("simulation" if run["execution_scope"] == "scenario"
                              else "unvalidated"),
            "run_id": run_id, "pack_id": run.get("pack_id"),
            "execution_scope": run["execution_scope"],
            "target_window": f"{target_start}..{target_end}",
            "feature_cutoff": cutoff, "feature_snapshot_id": snap["snapshot_id"],
            "method_type": METHOD, "method_version": METHOD,
            "risk_score": round(float(p), 4),
            "reason_codes": ["prediction_window"],
            "evidence_refs": {"prediction_id": pid, "snapshot_id": snap["snapshot_id"]},
            "prediction_id": pid,
        })
        assessments.append({"assessment_id": aid, "field_id": row["field_id"],
                            "probability": round(float(p), 4), "risk_level": level})
    out = {"run_id": run_id, "cutoff": cutoff, "snapshot_id": snap["snapshot_id"],
           "model_bundle": bundle["bundle_id"], "predictions": ids,
           "assessments": assessments, "n": len(ids)}
    if decide:
        from . import decision
        out["decisions"] = [decision.apply(x["assessment_id"], actor)
                            for x in assessments]
    return out


def _explain(obj: dict, row: dict) -> list[dict]:
    try:
        clf = obj["pipeline"].named_steps["clf"]
        scaler = obj["pipeline"].named_steps["scaler"]
        vec = _matrix([row])[0]
        z = scaler.transform([vec])[0]
        contrib = [(FEATURES[i], float(clf.coef_[0][i] * z[i])) for i in range(len(FEATURES))]
        contrib.sort(key=lambda x: abs(x[1]), reverse=True)
        return [{"feature": k, "contribution": round(v, 4)} for k, v in contrib[:5]]
    except Exception:
        return []


def list_predictions(run_id: str | None = None, field_id: str | None = None,
                     environment: str | None = None, limit: int = 100) -> list[dict]:
    where, args = ["1=1"], []
    if run_id:
        where.append("run_id=?")
        args.append(run_id)
    if field_id:
        where.append("field_id=?")
        args.append(field_id)
    if environment:
        where.append("execution_scope=?")
        args.append(environment)
    else:
        where.append("(execution_scope IS NULL OR execution_scope IN ('operational','staging'))")
    with store.conn() as c:
        return [dict(r) for r in c.execute(
            f"SELECT * FROM predictions WHERE {' AND '.join(where)} "
            f"ORDER BY issued_at DESC LIMIT ?", args + [limit])]


def backfill_outcome(prediction_id: str, observed_onset: bool,
                     observed_at: str | None = None) -> dict:
    """预测结果回填实际观察：只记录命中/未命中，不改历史预测值。"""
    with store.conn() as c:
        p = c.execute("SELECT * FROM predictions WHERE id=?", (prediction_id,)).fetchone()
        if not p:
            raise ValueError("预测不存在")
        pd = dict(p)
        hit = bool(observed_onset) == (pd.get("risk_level") in ("warning", "urgent"))
        c.execute("""UPDATE predictions SET explanation_json=?, trend=? WHERE id=?""",
                  (json.dumps({**json.loads(pd.get("explanation_json") or "{}"),
                               "outcome": {"observed_onset": bool(observed_onset),
                                           "observed_at": observed_at or _now()[:10],
                                           "hit": hit}}, ensure_ascii=False),
                   "hit" if hit else "miss", prediction_id))
    return {"prediction_id": prediction_id, "hit": hit}
