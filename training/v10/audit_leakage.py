# -*- coding: utf-8 -*-
"""W5 泄漏审计：判断 30 天越线模型的高分是"真可分"还是"特征与标签同源"。

背景（设计基准 §8.0.1）：`models_v9/risk_gbt/metrics.json` 记录 test PR-AUC 0.99886，
而正例率仅 0.2921。构造事件表由 θ/K/r_d/seed 生成，而这些参数同时出现在特征里，
存在"把生成公式的输入喂给模型"的可能。本脚本用同一份数据做四组对照：

  A0 FULL        现有口径（含 θ/K/r_d）
  A1 NO_PARAMS   去掉生成参数（θ/K/r_d/slow_disease）
  A2 OBS         只用图像可观测 + 气象（s0、w_f_mean、horizon、n_samples、作物/病害/国家）
  A3 OBS_MIN     极简（s0 + w_f_mean + 作物/病害）
  A4 GROUP       用 A2 特征，但按 site_id 分组重切（防同站点泄漏）

输出 `models_v10/eval/leakage_audit.json`，并把结论打印成表。
不用 accuracy：正例不均衡下 accuracy 会掩盖问题。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

ROOT = Path(__file__).resolve().parents[2]
EVENTS = ROOT / "data_v9" / "labels" / "constructed_events_v3.parquet"
OUT = ROOT / "models_v10" / "eval"

CAT = ["crop", "class", "country"]
#: 去掉"类别"这一列：θ/K/r_d 是类别级常量，留着 class 等于把参数又带回来了
CAT_NO_CLASS = ["crop", "country"]
FULL = ["s0", "theta", "K", "r_d", "w_f_mean", "horizon_days", "slow_disease", "n_samples"]
NO_PARAMS = ["s0", "w_f_mean", "horizon_days", "n_samples"]
OBS = ["s0", "w_f_mean", "horizon_days", "n_samples"]
OBS_MIN = ["s0", "w_f_mean"]
NO_S0 = ["theta", "K", "r_d", "w_f_mean", "horizon_days"]


def ece(y: np.ndarray, p: np.ndarray, bins: int = 10) -> float:
    """期望校准误差（等频分箱）。纯函数，便于单测。"""
    order = np.argsort(p)
    y, p = y[order], p[order]
    chunks = np.array_split(np.arange(len(p)), bins)
    total = 0.0
    for idx in chunks:
        if len(idx) == 0:
            continue
        total += abs(y[idx].mean() - p[idx].mean()) * len(idx) / len(p)
    return float(total)


def recall_at_alarm(y: np.ndarray, p: np.ndarray, budget: float = 0.10) -> float:
    """按报警预算（取概率最高的 budget 比例）算召回，对应"每天只能看这么多条"。"""
    k = max(1, int(round(len(p) * budget)))
    top = np.argsort(-p)[:k]
    pos = y.sum()
    return float(y[top].sum() / pos) if pos else float("nan")


def build_xy(df: pd.DataFrame, feats: list[str], cats: list[str] | None = None) -> pd.DataFrame:
    cats = CAT if cats is None else cats
    X = df[feats + cats].copy()
    for c in cats:
        X[c] = X[c].astype("category")
    return X


def fit_eval(tr: pd.DataFrame, va: pd.DataFrame, te: pd.DataFrame, feats: list[str],
             cats: list[str] | None = None) -> dict:
    Xtr, Xva, Xte = (build_xy(d, feats, cats) for d in (tr, va, te))
    ytr, yva, yte = tr["event"].to_numpy(), va["event"].to_numpy(), te["event"].to_numpy()
    clf = HistGradientBoostingClassifier(
        max_depth=4, max_iter=200, learning_rate=0.06, l2_regularization=1.0,
        categorical_features="from_dtype", random_state=13)
    clf.fit(Xtr, ytr)
    p_va = clf.predict_proba(Xva)[:, 1]
    cal = IsotonicRegression(out_of_bounds="clip").fit(p_va, yva)
    p_te = cal.predict(clf.predict_proba(Xte)[:, 1])
    return {
        "n_train": int(len(tr)), "n_test": int(len(te)),
        "pos_rate_test": round(float(yte.mean()), 4),
        "pr_auc": round(float(average_precision_score(yte, p_te)), 4),
        "roc_auc": round(float(roc_auc_score(yte, p_te)), 4),
        "brier": round(float(brier_score_loss(yte, p_te)), 4),
        "ece": round(ece(yte, p_te), 4),
        "recall_alarm10": round(recall_at_alarm(yte, p_te, 0.10), 4),
        "features": feats,
        "cats": list(CAT if cats is None else cats),
    }


def main() -> int:
    if not EVENTS.exists():
        print(f"缺少事件表：{EVENTS}", file=sys.stderr)
        return 2
    df = pd.read_parquet(EVENTS)
    df = df.dropna(subset=["event"])
    tr = df[df["split"] == "train"]
    va = df[df["split"] == "val"]
    te = df[df["split"] == "test"]
    results: dict[str, dict] = {}

    results["A0_FULL"] = fit_eval(tr, va, te, FULL)
    results["A1_NO_PARAMS"] = fit_eval(tr, va, te, NO_PARAMS)
    results["A2_OBS"] = fit_eval(tr, va, te, OBS)
    results["A3_OBS_MIN"] = fit_eval(tr, va, te, OBS_MIN)
    # A5/A6：θ/K/r_d 是类别级常量，留着 class 列等于把参数又带回来。
    # 去掉 class 看"参数是否经类别泄漏"，再去掉 s0 看"标签是否只由 s0 决定"。
    results["A5_NO_CLASS"] = fit_eval(tr, va, te, OBS_MIN, cats=CAT_NO_CLASS)
    results["A6_NO_S0"] = fit_eval(tr, va, te, NO_S0)

    # A4：按 site_id 分组重切（同站点不跨集合），检验是否靠站点记忆
    rng = np.random.default_rng(13)
    sites = df["site_id"].fillna("na").astype(str).unique()
    rng.shuffle(sites)
    cut1, cut2 = int(len(sites) * 0.7), int(len(sites) * 0.85)
    grp = {s: ("train" if i < cut1 else "val" if i < cut2 else "test")
           for i, s in enumerate(sites)}
    g = df["site_id"].fillna("na").astype(str).map(grp)
    results["A4_GROUP"] = fit_eval(df[g == "train"], df[g == "val"], df[g == "test"], OBS)

    # 平凡基线：全预测正例率
    p0 = np.full(len(te), float(tr["event"].mean()))
    results["baseline_prevalence"] = {
        "pr_auc": round(float(average_precision_score(te["event"], p0)), 4),
        "brier": round(float(brier_score_loss(te["event"], p0)), 4),
        "n_test": int(len(te)), "pos_rate_test": round(float(te["event"].mean()), 4)}

    OUT.mkdir(parents=True, exist_ok=True)
    payload = {"events": str(EVENTS.relative_to(ROOT)),
               "rows": int(len(df)), "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
               "metrics": results}
    (OUT / "leakage_audit.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    cols = ["pr_auc", "roc_auc", "brier", "ece", "recall_alarm10"]
    print(f"{'配置':<22}{'PR-AUC':>8}{'ROC-AUC':>9}{'Brier':>8}{'ECE':>8}{'R@10%':>8}")
    for k, v in results.items():
        if k == "baseline_prevalence":
            print(f"{k:<22}{v['pr_auc']:>8.4f}{'—':>9}{v['brier']:>8.4f}{'—':>8}{'—':>8}")
            continue
        print(f"{k:<22}" + "".join(f"{v[c]:>8.4f}" if isinstance(v[c], float) else
                                   f"{v[c]:>8}" for c in cols))
    print(f"\n样例：{len(df)} 行，test 正例率 {results['A0_FULL']['pos_rate_test']}")
    print(f"落盘：{OUT / 'leakage_audit.json'}")
    drop = results["A0_FULL"]["pr_auc"] - results["A2_OBS"]["pr_auc"]
    print(f"\n结论提示：去掉生成参数后 PR-AUC 变化 {drop:+.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
