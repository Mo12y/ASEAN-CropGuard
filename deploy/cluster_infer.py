#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""§6.1 集群推理服务：只用标准库 + pyspark，常驻四个 MLlib PipelineModel。

    nohup /home/hadoop/venv_forecast/bin/python deploy/cluster_infer.py \
        > /var/log/cropguard_infer.log 2>&1 &

接口：
    GET  /health   → {ok, models:{h3..h30}, feature_version, loaded_at, n_features}
    POST /predict  → {"features": {<特征名>: <值>, ...}}
                   → {ok, p3, p7, p14, p30, fallback:false, model_version, latency_ms}

特征顺序只从 features_schema.json 读，不在服务里写死；缺特征按训练中位数补，
并在响应里给出 imputed 列表，避免"静默补值"。
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("CROPGUARD_INFER_PORT", "8010"))
MODELS_ROOT = os.environ.get("CROPGUARD_MODELS", "hdfs:///cropguard/models/risk")
REGISTRY_PATH = os.environ.get(
    "CROPGUARD_REGISTRY", "hdfs:///cropguard/models/compare/registry.json")
FEATURES_PATH = os.environ.get(
    "CROPGUARD_FEATURES", "hdfs:///cropguard/models/compare/features.json")
SCHEMA_PATH = os.environ.get("CROPGUARD_SCHEMA",
                             "hdfs:///cropguard/forecast/features_schema.json")
HORIZONS = (3, 7, 14, 30)

STATE: dict = {"models": {}, "features": [], "medians": {}, "loaded_at": None,
               "registry": {}}


def _read_text(path: str) -> str:
    """用 Hadoop FS 读文件：pyspark 自带 hadoop client，不额外装依赖。"""
    jvm = STATE["sc"]._jvm
    hconf = STATE["sc"]._jsc.hadoopConfiguration()
    fs = jvm.org.apache.hadoop.fs.FileSystem.get(jvm.java.net.URI(path), hconf)
    stream = fs.open(jvm.org.apache.hadoop.fs.Path(path))
    try:
        data = stream.readAllBytes()
        return bytes(data).decode("utf-8")
    finally:
        stream.close()


def _read_dir_text(path: str) -> str:
    """读 Spark text 输出目录里的 part 文件（XGBoost JSON 模型用）。"""
    jvm = STATE["sc"]._jvm
    hconf = STATE["sc"]._jsc.hadoopConfiguration()
    fs = jvm.org.apache.hadoop.fs.FileSystem.get(jvm.java.net.URI(path), hconf)
    statuses = fs.listStatus(jvm.org.apache.hadoop.fs.Path(path))
    buf = []
    for st in statuses:
        name = st.getPath().getName()
        if name.startswith("part-"):
            stream = fs.open(st.getPath())
            try:
                buf.append(bytes(stream.readAllBytes()).decode("utf-8"))
            finally:
                stream.close()
    return "".join(buf)


def _load_model(entry: dict, h: int):
    """按 registry 的 format 决定加载方式：MLlib Pipeline / XGBoost / LightGBM。"""
    from pyspark.ml import PipelineModel

    path = entry.get("path") or f"{MODELS_ROOT}/h{h}"
    fmt = entry.get("format")
    if fmt == "xgboost_json":
        import xgboost as xgb

        booster = xgb.Booster()
        booster.load_model(bytearray(_read_dir_text(path).encode("utf-8")))
        return booster, path
    if fmt == "lightgbm_txt":
        import lightgbm as lgb

        booster = lgb.Booster(model_str=_read_dir_text(path))
        return booster, path
    return PipelineModel.load(path), path


def boot() -> None:
    from pyspark.ml import PipelineModel
    from pyspark.sql import SparkSession

    t0 = time.time()
    spark = (SparkSession.builder.appName("cropguard-cluster-infer")
             .master(os.environ.get("CROPGUARD_SPARK_MASTER", "local[4]"))
             .config("spark.ui.enabled", "false")
             .config("spark.sql.shuffle.partitions", "4")
             .config("spark.pyspark.python", os.environ.get("PYSPARK_PYTHON", sys.executable))
             .config("spark.pyspark.driver.python", sys.executable)
             .getOrCreate())
    spark.sparkContext.setLogLevel("WARN")
    STATE["sc"] = spark

    # 特征与中位数：优先读 s23 产出的 features.json（与训练表同一批特征），
    # 读不到再退回旧的 features_schema.json，避免服务与训练特征口径漂移
    try:
        feats_doc = json.loads(_read_text(FEATURES_PATH))
        STATE["features"] = feats_doc["features"]
        STATE["feature_version"] = feats_doc.get("feature_version", "features_v10_no_fc")
        STATE["medians"] = {c: float(feats_doc.get("median", {}).get(c) or 0.0)
                            for c in STATE["features"]}
    except Exception as exc:  # noqa: BLE001
        print(f"[infer] features.json 不可用（{type(exc).__name__}），退回 schema", flush=True)
        schema = json.loads(_read_text(SCHEMA_PATH))
        STATE["features"] = schema["features"]
        STATE["feature_version"] = schema.get("feature_version", "unknown")
        STATE["medians"] = {c: float(schema.get("median", {}).get(c, 0.0))
                            for c in STATE["features"]}

    # 每个 horizon 用哪个模型由 registry 决定：换模型只改 registry.json，不改代码
    registry = {}
    try:
        registry = json.loads(_read_text(REGISTRY_PATH))
        STATE["registry"] = registry
        print(f"[infer] registry: { {k: v.get('model') for k, v in registry.items()} }",
              flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[infer] registry 不可用（{type(exc).__name__}），用旧路径 {MODELS_ROOT}", flush=True)

    for h in HORIZONS:
        entry = registry.get(f"event_{h}") or {}
        model, path = _load_model(entry, h)
        STATE["models"][h] = model
        STATE["model_kind"] = STATE.get("model_kind", {})
        STATE["model_kind"][h] = {"model": entry.get("model", "legacy"),
                                  "format": entry.get("format", "spark_mllib"),
                                  "path": path}
    STATE["loaded_at"] = datetime.now(timezone.utc).isoformat()
    STATE["boot_seconds"] = round(time.time() - t0, 1)
    print(f"[infer] loaded {len(STATE['models'])} models, "
          f"{len(STATE['features'])} features in {STATE['boot_seconds']}s", flush=True)


def predict(features: dict) -> dict:
    t0 = time.time()
    missing = [c for c in STATE["features"] if c not in features
               or features.get(c) is None]
    # Pipeline 的第一段是 VectorAssembler(feats)，所以必须给 72 个具名列，不能直接给稠密向量
    import pandas as pd

    values = {c: float(features.get(c, STATE["medians"][c]) or 0.0)
              for c in STATE["features"]}
    pdf = pd.DataFrame([values], columns=STATE["features"])
    row = STATE["sc"].createDataFrame(pdf)
    out = {}
    import numpy as np

    xgb_matrix = None
    for h, model in STATE["models"].items():
        kind = STATE["model_kind"][h].get("format", "spark_mllib")
        if kind in ("xgboost_json", "lightgbm_txt"):
            # 树模型用 features.json 的顺序建矩阵，NaN 由模型原生处理
            if xgb_matrix is None:
                xgb_matrix = np.asarray([[values[c] for c in STATE["features"]]],
                                        dtype=np.float32)
            if kind == "xgboost_json":
                import xgboost as xgb

                p = float(model.predict(xgb.DMatrix(xgb_matrix))[0])
            else:
                p = float(model.predict(xgb_matrix)[0])
        else:
            p = float(model.transform(row).select("probability").first()[0][1])
        out[f"p{h}"] = round(p, 6)
    out.update({
        "ok": True, "fallback": False,
        "forecast_source": "learned_warm",
        "model_version": f"risk_ml_v10_{STATE['feature_version']}",
        "n_features": len(STATE["features"]),
        "imputed": missing[:20],
        "n_imputed": len(missing),
        "latency_ms": round((time.time() - t0) * 1000, 1),
    })
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/health"):
            self._send(200, {
                "ok": bool(STATE["models"]),
                "models": sorted(STATE["models"]),
                "model_kind": STATE.get("model_kind", {}),
                "feature_version": STATE.get("feature_version"),
                "n_features": len(STATE["features"]),
                "loaded_at": STATE["loaded_at"],
                "boot_seconds": STATE.get("boot_seconds"),
            })
        else:
            self._send(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self.path.startswith("/predict"):
            self._send(404, {"ok": False, "error": "not_found"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            feats = body.get("features") or body
            self._send(200, predict(feats))
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send(500, {"ok": False, "error": type(exc).__name__, "detail": str(exc)})

    def log_message(self, fmt: str, *a) -> None:
        sys.stderr.write("%s [infer] %s\n" % (self.log_date_time_string(), fmt % a))


def main() -> int:
    boot()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[infer] listening on 0.0.0.0:{PORT}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
