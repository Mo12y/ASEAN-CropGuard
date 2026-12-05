# -*- coding: utf-8 -*-
"""第 3 步：Spark MLlib 随机森林训练风险模型（低/中/高），并导出可移植树模型。

为什么用 Spark：链路上的"大数据层"就是这里——区域×周×病害面板的并行训练/批量预测。
在线单条推理不依赖 Spark：训练后把树结构 + 叶子类别分布导出成 JSON，
服务端用 numpy 走树即可（见 risk_runtime.py），口径与 Spark 一致（见 metrics.agreement）。

用法：python -m cropguard.spark_rf --master "local[*]"
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import config
from .features import feature_names, matrix

CLASSES = ["low", "medium", "high"]


# ------------------------------------------------------------------ 树导出
def parse_tree(text: str) -> list[dict]:
    """把 Spark 的 toDebugString 文本树解析成节点数组（f/t 为分裂，leaf 为叶）。"""
    lines = text.splitlines()[1:]
    nodes: list[dict] = []
    stack: list[list] = []          # [indent, node_id, pending_side]
    for line in lines:
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        s = line.strip()
        m = re.match(r"If \(feature (\d+) <= ([-\d.eE+]+)\)", s)
        if m:
            while stack and stack[-1][0] >= indent:      # 回到父层
                stack.pop()
            nid = len(nodes)
            nodes.append({"f": int(m.group(1)), "t": float(m.group(2)), "l": -1, "r": -1})
            if stack:
                parent = stack[-1][1]
                nodes[parent][stack[-1][2]] = nid
            stack.append([indent, nid, "l"])
            continue
        if s.startswith("Else"):
            while stack and stack[-1][0] > indent:       # Else 与对应 If 同缩进
                stack.pop()
            if not stack:
                raise ValueError("Else without If")
            stack[-1][2] = "r"
            continue
        m = re.match(r"Predict: ([-\d.eE+]+)", s)
        if m:
            nid = len(nodes)
            nodes.append({"f": -1, "t": 0.0, "l": -1, "r": -1, "pred": float(m.group(1))})
            if stack:
                parent = stack[-1][1]
                nodes[parent][stack[-1][2]] = nid
            continue
    return nodes


def leaf_of(nodes: list[dict], x: np.ndarray) -> int:
    i = 0
    while nodes[i]["f"] >= 0:
        i = nodes[i]["l"] if x[nodes[i]["f"]] <= nodes[i]["t"] else nodes[i]["r"]
    return i


def export_model(rf, feats: list[str], X_train: np.ndarray, y_train: np.ndarray) -> dict:
    trees = []
    for t in rf.trees:
        s = t.toDebugString
        nodes = parse_tree(s() if callable(s) else s)
        dist: dict[str, list[int]] = {}
        for x, y in zip(X_train, y_train):
            lid = leaf_of(nodes, x)
            d = dist.setdefault(str(lid), [0, 0, 0])
            d[int(y)] += 1
        trees.append({"nodes": nodes, "leaf_dist": dist})
    return {"classes": CLASSES, "features": feats, "trees": trees}


def predict_proba(exported: dict, X: np.ndarray) -> np.ndarray:
    out = np.zeros((len(X), len(exported["classes"])), dtype=float)
    for tree in exported["trees"]:
        nodes = tree["nodes"]
        for i, x in enumerate(X):
            lid = leaf_of(nodes, x)
            d = tree["leaf_dist"].get(str(lid))
            if d:
                s = sum(d)
                out[i] += np.asarray(d, dtype=float) / s
    return out / max(len(exported["trees"]), 1)


# ------------------------------------------------------------------ 指标
def metrics(y: np.ndarray, p: np.ndarray) -> dict:
    acc = float((y == p).mean())
    f1s = []
    for c in range(3):
        tp = int(((p == c) & (y == c)).sum()); fp = int(((p == c) & (y != c)).sum()); fn = int(((p != c) & (y == c)).sum())
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * prec * rec / (prec + rec) if prec + rec else 0.0)
    conf = np.zeros((3, 3), dtype=int)
    for t, q in zip(y, p):
        conf[t, q] += 1
    return {"n": int(len(y)), "acc": round(acc, 4), "macro_f1": round(float(np.mean(f1s)), 4),
            "per_class_f1": [round(x, 4) for x in f1s], "confusion": conf.tolist()}


def run(master: str, num_trees: int, depth: int):
    from pyspark.ml.classification import RandomForestClassifier
    from pyspark.ml.feature import VectorAssembler
    from pyspark.sql import SparkSession

    meta = json.loads((config.DATA / "panel" / "panel_meta.json").read_text(encoding="utf-8"))
    panel = pd.read_csv(config.DATA / "panel" / "panel.csv")
    regions, diseases = meta["regions"], meta["diseases"]
    feats = feature_names(regions, diseases)
    X = matrix(panel, regions, diseases).to_numpy(dtype=float)
    y = panel["risk"].map({c: i for i, c in enumerate(CLASSES)}).to_numpy(dtype=int)
    period = panel["period"].to_numpy()

    spark = (SparkSession.builder.master(master).appName("cropguard-risk-rf")
             .config("spark.ui.enabled", "false").config("spark.sql.shuffle.partitions", "8")
             .config("spark.driver.memory", "2g").getOrCreate())
    spark.sparkContext.setLogLevel("ERROR")

    rows = [tuple(map(float, X[i])) + (float(y[i]), str(period[i])) for i in range(len(X))]
    data = spark.createDataFrame(rows, feats + ["label", "period"])
    va = VectorAssembler(inputCols=feats, outputCol="features")
    data = va.transform(data)

    tr_df = data.filter(data.period == "train")
    va_df = data.filter(data.period == "val")
    te_df = data.filter(data.period == "test")

    rf = RandomForestClassifier(numTrees=num_trees, maxDepth=depth, minInstancesPerNode=8,
                                featureSubsetStrategy="sqrt", subsamplingRate=0.9,
                                seed=42, labelCol="label", featuresCol="features")
    t0 = time.time()
    model = rf.fit(tr_df)
    fit_s = round(time.time() - t0, 1)

    def collect(dfp):
        pdf = model.transform(dfp).select("features", "label", "prediction").toPandas()
        Xp = np.vstack(pdf["features"].map(lambda v: np.array(v.toArray())).values)
        return Xp, pdf["label"].to_numpy(dtype=int), pdf["prediction"].to_numpy(dtype=int)

    Xtr, ytr, _ = collect(tr_df)
    Xva, yva, pva = collect(va_df)
    Xte, yte, pte = collect(te_df)

    exported = export_model(model, feats, Xtr, ytr)
    # 导出模型自检：与 Spark prediction 的一致率
    agree_va = float((predict_proba(exported, Xva).argmax(1) == pva).mean())
    agree_te = float((predict_proba(exported, Xte).argmax(1) == pte).mean())

    out = config.MODELS / "risk"
    out.mkdir(parents=True, exist_ok=True)
    try:
        model.write().overwrite().save(str(out / "spark_model"))
    except Exception as e:      # Windows 无 winutils 时 Spark 模型落盘会失败；JSON 导出已足够可移植
        print(f"[rf] 跳过 Spark 原生模型落盘（{type(e).__name__}），以 rf_trees.json 为准")
    (out / "rf_trees.json").write_text(json.dumps(exported, ensure_ascii=False), encoding="utf-8")
    res = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "spark_master": master, "num_trees": num_trees, "max_depth": depth,
        "n_features": len(feats), "n_train": int(len(ytr)), "n_val": int(len(yva)), "n_test": int(len(yte)),
        "fit_seconds": fit_s,
        "val": metrics(yva, pva), "test": metrics(yte, pte),
        "baseline_majority": {
            "val": round(float((yva == np.bincount(ytr).argmax()).mean()), 4),
            "test": round(float((yte == np.bincount(ytr).argmax()).mean()), 4),
        },
        "export_agreement": {"val": round(agree_va, 4), "test": round(agree_te, 4)},
        "features": feats, "classes": CLASSES,
        "thresholds": meta["thresholds"], "label": meta["label"],
        "split": meta["split"],
    }
    (out / "metrics.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[rf] fit {fit_s}s  val acc={res['val']['acc']} f1={res['val']['macro_f1']}  "
          f"test acc={res['test']['acc']} f1={res['test']['macro_f1']}  agreement={agree_te:.3f}")
    spark.stop()
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--master", default="local[*]")
    ap.add_argument("--trees", type=int, default=150)
    ap.add_argument("--depth", type=int, default=6)
    a = ap.parse_args()
    run(a.master, a.trees, a.depth)


if __name__ == "__main__":
    main()
