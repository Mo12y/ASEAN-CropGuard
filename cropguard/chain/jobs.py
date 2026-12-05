# -*- coding: utf-8 -*-
"""Spark 作业封装：导出输入 → 调 spark/fullchain_weather.py → 校验产物 → 登记 artifact。

业务侧只消费经过 validate 的产物；Spark 不写 Warning。
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from .. import config, store
from . import features, runctx

SCRIPT = Path(config.ROOT) / "spark" / "fullchain_weather.py"
JOB_DIR = Path(config.ROOT) / "data_v4" / "spark"
REQUIRED_ADS = ("field_id", "tmean_c", "rh_mean", "rain_sum_mm", "run_id",
                "feature_cutoff")


class JobError(RuntimeError):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


_PY_CACHE: dict[str, str | None] = {"path": None}


def spark_python() -> str | None:
    """找一个真的能 import pyspark 的解释器；找不到就返回 None（走本地特征）。"""
    if _PY_CACHE["path"] is not None:
        return _PY_CACHE["path"] or None
    cands = [os.environ.get("CG_SPARK_PYTHON") or "", sys.executable,
             shutil.which("python") or "", shutil.which("python3") or ""]
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python"
    if local.exists():
        cands += [str(p) for p in sorted(local.glob("Python3*/python.exe"))]
    for c in cands:
        if not c or not Path(c).exists():
            continue
        try:
            cp = subprocess.run([c, "-c", "import pyspark"], capture_output=True, timeout=25)
            if cp.returncode == 0:
                _PY_CACHE["path"] = c
                return c
        except Exception:
            continue
    _PY_CACHE["path"] = ""
    return None


def available() -> bool:
    return spark_python() is not None


def _write_csv(path: Path, rows: list[dict], cols: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def export_inputs(run_id: str, out_dir: Path) -> dict:
    run = runctx.require_run(run_id)
    with store.conn() as c:
        sql = "SELECT * FROM fields WHERE (execution_scope IS NULL OR execution_scope=?)"
        args: list = [run["execution_scope"]]
        if run.get("pack_id"):
            sql += " AND (pack_id=? OR pack_id IS NULL)"
            args.append(run["pack_id"])
        fields = [dict(r) for r in c.execute(sql, args)]
        fids = [f["field_id"] for f in fields]
        if not fids:
            raise JobError("该运行没有地块")
        marks = ",".join("?" for _ in fids)
        weather = [dict(r) for r in c.execute(
            f"""SELECT weather_id,field_id,event_time,valid_time,issued_at,temp_c,rh_pct,
                       rain_mm,wind_ms,source,data_status FROM scenario_weather
                WHERE field_id IN ({marks}) AND data_status='observed'
                ORDER BY field_id,event_time""", fids)]
        obs = [dict(r) for r in c.execute(
            f"""SELECT id,field_id,crop,disease,ts,observed_at,severity,source
                FROM observations WHERE field_id IN ({marks}) ORDER BY ts""", fids)]
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(out_dir / "weather.csv", weather,
               ["weather_id", "field_id", "event_time", "valid_time", "issued_at",
                "temp_c", "rh_pct", "rain_mm", "wind_ms", "source", "data_status"])
    _write_csv(out_dir / "fields.csv", fields,
               ["field_id", "country", "province", "county", "name", "crop", "lat",
                "lng", "area_ha", "planting_date", "growth_stage"])
    _write_csv(out_dir / "observations.csv", obs,
               ["id", "field_id", "crop", "disease", "ts", "observed_at", "severity",
                "source"])
    return {"fields": len(fields), "weather": len(weather), "observations": len(obs)}


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_spark(run_id: str, cutoff: str | None = None, python: str | None = None,
              master: str = "local[1]", timeout: int = 240) -> dict:
    run = runctx.require_run(run_id)
    cutoff = cutoff or (run.get("meta") or {}).get("cutoff") or \
        time.strftime("%Y-%m-%d")
    job_id = "spj_" + uuid.uuid4().hex[:12]
    work = JOB_DIR / job_id
    raw = work / "raw"
    counts = export_inputs(run_id, raw)
    py = python or spark_python()
    if not py:
        raise JobError("本机没有可用的 pyspark 解释器；请设置 CG_SPARK_PYTHON")
    cmd = [py, str(SCRIPT), "--raw", str(raw), "--out", str(work), "--run-id", run_id,
           "--master", master, "--cutoff", cutoff]
    t0 = time.time()
    # 不能用 PIPE：JVM 子进程会继承句柄，即使 driver 已退出，communicate() 也会
    # 一直等到 java 释放管道（表现为 pytest 里超时、手工运行却 13s 结束）。
    log_path = work / "spark.log"
    tmp = work / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    # Spark 的 spark-class 会把启动输出写到 %TEMP%；pytest 会话里的 TEMP 可能不可用，
    # 统一指到作业目录，避免 "系统找不到 ...spark-class-launcher-output-*.txt"。
    env["TEMP"] = env["TMP"] = str(tmp)
    env["PYSPARK_PYTHON"] = py
    env["PYSPARK_DRIVER_PYTHON"] = py
    with log_path.open("w", encoding="utf-8", errors="ignore") as log:
        cp = subprocess.run(cmd, cwd=str(config.ROOT), stdout=log, stderr=subprocess.STDOUT,
                            env=env, timeout=timeout)
    meta_path = work / "run_meta.json"
    if cp.returncode != 0 or not meta_path.exists():
        tail = log_path.read_text(encoding="utf-8", errors="ignore")[-800:]
        raise JobError(f"Spark 作业失败：{tail}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["job_id"] = job_id
    meta["inputs"] = counts
    meta["wall_seconds"] = round(time.time() - t0, 2)
    meta["python"] = py
    parity = validate_output(work, run_id)
    meta["parity_check"] = parity
    with store.conn() as c:
        for kind, name in (("ods", "ods_weather.csv"), ("dwd", "dwd_weather.csv"),
                           ("dws", "dws_fields.csv"), ("ads", "ads_features.csv"),
                           ("parity", "parity.json"), ("meta", "run_meta.json")):
            p = work / name
            if not p.exists():
                continue
            rows = sum(1 for _ in p.open(encoding="utf-8")) - 1 if name.endswith(".csv") else None
            c.execute("""INSERT INTO artifacts(artifact_id,run_id,task_id,kind,path,sha256,
                         rows,schema_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                      (f"art_{uuid.uuid4().hex[:12]}", run_id, job_id, kind, str(p),
                       _sha(p), rows, "{}", _now()))
            c.execute("""INSERT INTO data_lineage(lineage_id,run_id,from_type,from_id,
                         to_type,to_id,relation,created_at)
                         VALUES(?,?,?,?,?,?,?,?)""",
                      (f"lin_{uuid.uuid4().hex[:12]}", run_id, "run", run_id,
                       "artifact", job_id, kind, _now()))
        cur = runctx.get_run(run_id) or {}
        meta_all = {**(cur.get("meta") or {}), "spark": meta}
        c.execute("UPDATE runs SET meta_json=? WHERE run_id=?",
                  (json.dumps(meta_all, ensure_ascii=False), run_id))
    meta["dir"] = str(work)
    return meta


def validate_output(work: Path, run_id: str) -> dict:
    """消费前校验：文件存在、schema、run_id 一致、行数完整、对拍通过。"""
    ads = work / "ads_features.csv"
    if not ads.exists():
        raise JobError("缺少 ads_features.csv")
    with ads.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
        cols = reader.fieldnames or []
    missing = [c for c in REQUIRED_ADS if c not in cols]
    if missing:
        raise JobError(f"ADS 缺少列：{','.join(missing)}")
    if not rows:
        raise JobError("ADS 没有数据行")
    bad = [r["field_id"] for r in rows if r.get("run_id") != run_id]
    if bad:
        raise JobError(f"ADS {len(bad)} 行 run_id 不一致")
    parity = json.loads((work / "parity.json").read_text(encoding="utf-8"))
    if not parity.get("pass"):
        raise JobError(f"Spark/pandas 对拍未通过：max_abs_diff={parity.get('max_abs_diff')}")
    return {"rows": len(rows), "columns": len(cols), "max_abs_diff": parity["max_abs_diff"]}


def consume(run_id: str, cutoff: str | None = None, target_days: int = 7,
            include_target: bool = False) -> dict:
    """校验 Spark 产物后，按同一 cutoff 生成规范特征快照（业务只认 snapshot_id）。"""
    run = runctx.require_run(run_id)
    spark = (run.get("meta") or {}).get("spark") or {}
    if not spark:
        raise JobError("该运行还没有 Spark 产物，先 POST /api/processing/jobs")
    cutoff = cutoff or spark.get("cutoff")
    snap = features.build_snapshot(run_id, cutoff, target_days=target_days,
                                  include_target=include_target)
    with store.conn() as c:
        c.execute("""INSERT INTO data_lineage(lineage_id,run_id,from_type,from_id,
                     to_type,to_id,relation,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                  (f"lin_{uuid.uuid4().hex[:12]}", run_id, "artifact",
                   spark.get("job_id"), "feature_snapshot", snap["snapshot_id"],
                   "consumed", _now()))
    return snap
