# -*- coding: utf-8 -*-
"""§6.2 预测概率的在线入口：集群 /predict 优先，本地 joblib 兜底，两者都不可用则明确失败。

三级行为（不许有第四级）：
1. 集群 192.168.88.201:8010 返回四概率            → fallback=False, source="cluster"
2. 集群不可用（超时/连不上/500），本地 joblib 命中  → fallback=True,  source="local_joblib"
3. 两者都不可用                                    → 抛 ForecastUnavailable，由调用方
   退回 rules.py 并在结果里标 fallback_rules=True（绝不静默用规则冒充模型）
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCAL_MODEL = ROOT / "models_v10" / "forecast" / "risk_gbt.joblib"
# 8010 推理服务：可给逗号分隔的多个端点，按顺序试。
# 默认 master(.201) 优先、slave1(.202) 兜底——.202 已由 systemd 托管。
CLUSTER_URLS = [u.strip().rstrip("/") for u in os.environ.get(
    "CROPGUARD_INFER_URL",
    "http://192.168.88.201:8010,http://192.168.88.202:8010").split(",") if u.strip()]
CLUSTER_URL = CLUSTER_URLS[0]
TIMEOUT_SECONDS = float(os.environ.get("CROPGUARD_INFER_TIMEOUT", "2.0"))
# 推理来源：local（默认，只读本地 joblib）/ cluster（只读集群）/ auto（本地失败再集群）
MODE = (os.environ.get("CROPGUARD_INFER_MODE") or "local").strip().lower()
HORIZONS = (3, 7, 14, 30)

_BANDS = [(0.8, "high"), (0.5, "attention"), (0.2, "low")]


class ForecastUnavailable(RuntimeError):
    """集群与本地模型都不可用。调用方必须显式降级到规则并打标。"""


def band_of(prob: float) -> str:
    """概率分档：<0.2 低、0.2–0.5 关注、0.5–0.8 较高、>=0.8 高（RUNBOOK §4.3 口径）。"""
    return next((b for t, b in _BANDS if prob >= t), "low")


_LOCAL = {"pack": None, "loaded": False}


def _local_pack():
    if not _LOCAL["loaded"]:
        _LOCAL["loaded"] = True
        if LOCAL_MODEL.exists():
            import joblib
            _LOCAL["pack"] = joblib.load(LOCAL_MODEL)
    return _LOCAL["pack"]


def reset_local() -> None:
    _LOCAL["pack"] = None
    _LOCAL["loaded"] = False


def local_available() -> bool:
    """本地 joblib 是否真的存在且能加载。

    用来区分两种失败：模型文件缺失（→ NO_MODEL，不拿机理推演掩盖）与
    运行时失败（→ 机理冷启动，标 model_basis=mechanistic）。
    """
    return bool(_local_pack())


def _cluster_predict(feats: dict) -> dict:
    body = json.dumps({"features": feats}, default=float).encode("utf-8")
    last: Exception | None = None
    for url in CLUSTER_URLS:
        try:
            req = urllib.request.Request(f"{url}/predict", data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
                payload = json.loads(resp.read())
            if not payload.get("ok"):
                raise ForecastUnavailable(f"cluster_not_ok:{payload.get('error')}")
            payload.setdefault("endpoint", url)
            return payload
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
                ForecastUnavailable, json.JSONDecodeError, KeyError) as exc:
            last = exc
            continue
    raise last if last else ForecastUnavailable("no_cluster_endpoint")


def _local_predict(feats: dict) -> dict:
    pack = _local_pack()
    if not pack:
        raise ForecastUnavailable("no_local_model")
    import pandas as pd

    cols = pack["features"]
    row = pd.DataFrame([{c: feats.get(c, pack["medians"].get(c, 0.0)) for c in cols}],
                       columns=cols).astype(float)
    out = {}
    for h in HORIZONS:
        clf = pack["models"].get(h)
        if clf is None:
            raise ForecastUnavailable(f"no_local_model_h{h}")
        out[f"p{h}"] = round(float(clf.predict_proba(row)[0, 1]), 6)
    return out


def predict_probs(feats: dict) -> dict:
    """四个 horizon 的越线概率 + 来源标记。feats 为 v10 特征字典。

    按 CROPGUARD_INFER_MODE 决定走哪条：local（默认）只读本地 joblib，
    cluster 只读集群，auto 本地失败再集群。都不行就抛 ForecastUnavailable，
    由调用方显式降级——绝不静默用规则分冒充模型概率。
    """
    t0 = time.perf_counter()

    def _local() -> dict:
        t1 = time.perf_counter()
        local = _local_predict(feats)
        local.update({"fallback": MODE != "local", "source": "local_joblib",
                      "forecast_source": "learned_warm", "reason": None,
                      "model_version": _local_pack().get("version"),
                      "endpoint": None,
                      "latency_ms": round((time.perf_counter() - t1) * 1000, 1)})
        return local

    if MODE == "local":
        return _local()
    if MODE == "auto":
        # auto：先本地，失败再集群（设计 §5.5 的顺序）
        try:
            return _local()
        except ForecastUnavailable as exc:
            reason = f"local_unavailable:{exc}"
    else:
        reason = None
    try:
        payload = _cluster_predict(feats)
        return {
            "p3": payload["p3"], "p7": payload["p7"],
            "p14": payload["p14"], "p30": payload["p30"],
            "fallback": MODE != "cluster", "source": "cluster",
            "endpoint": payload.get("endpoint"),
            "forecast_source": payload.get("forecast_source", "learned_warm"),
            "reason": reason,
            "model_version": payload.get("model_version"),
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
            ForecastUnavailable, json.JSONDecodeError, KeyError) as exc:
        raise ForecastUnavailable(
            f"no_forecast_backend:{type(exc).__name__}") from exc


def health() -> dict:
    """供诊断页/监控看：当前推理模式与本地模型是否可用；集群只在非 local 模式探测。"""
    pack = _local_pack()
    out = {"ok": (bool(pack) if MODE == "local" else True), "mode": MODE,
           "model": (pack or {}).get("version") or "local_fallback_gbt_v10",
           "features": len((pack or {}).get("features") or []),
           "classes": 53, "local_joblib": bool(pack)}
    if MODE == "local":
        return out
    out.update({"cluster_urls": CLUSTER_URLS, "cluster": False, "endpoints": {}})
    for url in CLUSTER_URLS:
        try:
            # 健康探测给 5 秒：冷启/GC 时 2 秒会误报不可用，预测请求本身仍是 2 秒
            with urllib.request.urlopen(f"{url}/health", timeout=5.0) as r:
                ok = bool(json.loads(r.read()).get("ok"))
            out["endpoints"][url] = "ok" if ok else "not_ok"
            out["cluster"] = out["cluster"] or ok
        except Exception as exc:  # noqa: BLE001
            out["endpoints"][url] = f"{type(exc).__name__}:{str(exc)[:60]}"
    return out


class RiskModel:
    """兼容旧调用面：RiskModel.get().predict(feats) → {prob, band, version}。"""

    _inst = None

    def __init__(self):
        self.version = (_local_pack() or {}).get("version", "unknown")

    @classmethod
    def get(cls):
        if cls._inst is None:
            cls._inst = cls()
        return cls._inst

    @classmethod
    def reset(cls):
        cls._inst = None
        reset_local()

    def predict(self, feats: dict) -> dict:
        p = predict_probs(feats)
        return {"prob": p["p14"], "band": band_of(p["p14"]),
                "version": p.get("model_version") or self.version,
                "fallback": p["fallback"], "source": p["source"]}
