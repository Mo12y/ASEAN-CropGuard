# -*- coding: utf-8 -*-
"""Spark 运行器：把场景化气象链路交给 spark/m10_scenario_weather.py 真跑。

为什么用子进程
--------------
Spark 会拉起 JVM 并把 driver 内存固定在数百 MB；放进 uvicorn 进程会让整个
Web 服务跟着变重、且在 Windows 上留下僵尸 JVM。因此这里只做三件事：
  1. 导出 RAW CSV；
  2. 起子进程跑 Spark 作业（真实执行 join/窗口/聚合）；
  3. 读回 run_meta.json 写入 run_registry，供前端与追溯页展示。

不伪造：子进程失败就返回 failed + stderr 摘要，不返回"成功但没产物"。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from . import config, registry, scenario, store

SCRIPT = Path(config.ROOT) / "spark" / "m10_scenario_weather.py"
ADS = Path(config.ROOT) / "data_v4" / "ads" / "scenario_weather"
META = ADS / "run_meta.json"
TIMEOUT_S = 420

ARTIFACTS = {
    "ods": ADS / "ods" / "ods_weather.csv",
    "dwd_weather": Path(config.ROOT) / "data_v4" / "dwd" / "scenario_weather" / "dwd_weather.csv",
    "dwd_samples": Path(config.ROOT) / "data_v4" / "dwd" / "scenario_weather" / "dwd_samples.csv",
    "dws_features": Path(config.ROOT) / "data_v4" / "dws_spark" / "scenario_weather" / "dws_features.csv",
    "dws_scenario_features": Path(config.ROOT) / "data_v4" / "dws_spark" / "scenario_weather" / "dws_scenario_features.csv",
    "ads_training": ADS / "ads_training.csv",
}


def read_meta() -> dict | None:
    if not META.exists():
        return None
    try:
        return json.loads(META.read_text(encoding="utf-8"))
    except Exception:
        return None


def artifacts_status() -> dict:
    out = {}
    for k, p in ARTIFACTS.items():
        out[k] = {"path": str(p), "exists": p.exists(),
                  "rows": _rows(p), "bytes": p.stat().st_size if p.exists() else 0}
    return out


def _rows(p: Path) -> int:
    if not p.exists():
        return 0
    try:
        with p.open("r", encoding="utf-8", errors="ignore") as fh:
            return max(0, sum(1 for _ in fh) - 1)
    except OSError:
        return 0


def run(actor: str = "system", master: str = "local[1]") -> dict:
    """导出 RAW → 跑 Spark → 记录 run_registry。返回可直接展示的结果。"""
    run_id = "M10-" + time.strftime("%Y%m%d%H%M%S")
    t0 = time.time()
    exported = scenario.export_raw()
    if not SCRIPT.exists():
        return {"ok": False, "error": f"缺少 Spark 作业：{SCRIPT}", "run_id": run_id}
    cmd = [sys.executable, str(SCRIPT), "--master", master, "--run-id", run_id]
    try:
        cp = subprocess.run(cmd, cwd=str(config.ROOT), capture_output=True,
                            text=True, encoding="utf-8", errors="ignore",
                            timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return _record_failure(run_id, actor, "Spark 作业超时", exported, time.time() - t0)
    if cp.returncode != 0:
        tail = (cp.stderr or cp.stdout or "")[-1200:]
        return _record_failure(run_id, actor, f"Spark 退出码 {cp.returncode}：{tail}",
                               exported, time.time() - t0)
    meta = read_meta() or {}
    elapsed = round(time.time() - t0, 2)
    out = {
        "ok": True, "run_id": meta.get("run_id") or run_id,
        "spark_version": meta.get("spark_version"), "master": meta.get("master"),
        "elapsed_s": meta.get("elapsed_s"), "wall_s": elapsed,
        "stages": meta.get("stages") or {}, "outputs": meta.get("outputs") or {},
        "write_mode": meta.get("write_mode"),
        "exported": exported, "artifacts": artifacts_status(),
    }
    # 登记 run：失败要让调用方看见，不能悄悄当成成功
    try:
        registry.register_run(
            out["run_id"], "m10_scenario_weather",
            {"master": master, "feature_version": meta.get("feature_version"),
             "rule_version": meta.get("rule_version"), "raw": exported.get("dir"),
             "stages": meta.get("stages")},
            42, [str(p) for p in ARTIFACTS.values()], "ok")
    except Exception as exc:
        out["registry_error"] = f"{type(exc).__name__}: {exc}"[:300]
    return out


def _record_failure(run_id: str, actor: str, error: str, exported: dict, wall: float) -> dict:
    reg_err = None
    try:
        registry.register_run(run_id, "m10_scenario_weather",
                              {"error": error[:400], "actor": actor}, 42, [], "failed")
    except Exception as exc:
        reg_err = f"{type(exc).__name__}: {exc}"[:300]
    out = {"ok": False, "run_id": run_id, "error": error,
           "wall_s": round(wall, 2), "exported": exported}
    if reg_err:
        out["registry_error"] = reg_err
    return out


def list_runs(limit: int = 10) -> list[dict]:
    with store.conn() as c:
        return [dict(r) for r in c.execute(
            """SELECT run_id,ts,pipeline,status,config_json,artifacts_json
               FROM run_registry WHERE pipeline='m10_scenario_weather'
               ORDER BY ts DESC LIMIT ?""", (limit,))]
