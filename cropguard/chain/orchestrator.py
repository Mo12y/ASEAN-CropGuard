# -*- coding: utf-8 -*-
"""Pipeline Orchestrator：一次运行内的任务 DAG、状态、重试与断点续跑。

DAG（基线 §10.1）：
    import → validate → recognize/batch → spark → features
    → assess → predict → decide → warnings → observe/dispose → trace

实现边界：
  - 任务是持久化的（tasks / task_events），服务重启后按 DB 恢复；
  - 幂等键 run_id + task_type + target：重复执行返回同一个任务，不产生半成品；
  - 失败保留 stage/error/input/output，可单独重试；
  - 识别与 Spark 可并行，但本实现按依赖顺序执行（正确性优先），并行留待扩展。
"""
from __future__ import annotations

import csv
import hashlib
import json
import time
import uuid
from pathlib import Path

from .. import config, packs, store
from . import (assessment, decision, features, inference, jobs, prediction, runctx,
               scenario_engine, trace)

TASK_STATUS = ("queued", "running", "succeeded", "partial", "failed", "cancelled",
               "skipped")
TERMINAL = ("succeeded", "partial", "failed", "cancelled", "skipped")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _json(v) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)


# ---------------------------------------------------------------- 任务
def create_task(pipeline_id: str, run_id: str, task_type: str, target: str = "",
                payload: dict | None = None) -> dict:
    key = f"{run_id}:{task_type}:{target}"
    with store.conn() as c:
        r = c.execute("SELECT * FROM tasks WHERE idempotency_key=?", (key,)).fetchone()
        if r:
            return get_task(dict(r)["task_id"]) or {}
        tid = "task_" + uuid.uuid4().hex[:12]
        c.execute("""INSERT INTO tasks(task_id,pipeline_id,run_id,task_type,target,status,
                     progress,stage,attempt,input_json,idempotency_key,created_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (tid, pipeline_id, run_id, task_type, target or None, "queued", 0.0,
                   None, 0, _json(payload or {}), key, _now()))
        _event(c, tid, None, "queued", {"payload": payload or {}})
    return get_task(tid) or {}


def _event(c, task_id: str, frm: str | None, to: str, detail: dict | None = None) -> None:
    c.execute("""INSERT INTO task_events(task_id,ts,from_status,to_status,detail_json)
                 VALUES(?,?,?,?,?)""",
              (task_id, _now(), frm, to, _json(detail or {})))


def get_task(task_id: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    if not r:
        return None
    out = dict(r)
    for k in ("input", "output"):
        try:
            out[k] = json.loads(out.pop(k + "_json") or "{}")
        except Exception:
            out[k] = {}
    return out


def list_tasks(run_id: str | None = None, pipeline_id: str | None = None,
               status: str | None = None, limit: int = 200) -> list[dict]:
    where, args = ["1=1"], []
    if run_id:
        where.append("run_id=?")
        args.append(run_id)
    if pipeline_id:
        where.append("pipeline_id=?")
        args.append(pipeline_id)
    if status:
        where.append("status=?")
        args.append(status)
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            f"SELECT task_id FROM tasks WHERE {' AND '.join(where)} "
            f"ORDER BY created_at, rowid LIMIT ?", args + [limit])]
    return [get_task(r["task_id"]) or {} for r in rows]


def _set(task_id: str, status: str, progress: float | None = None,
         stage: str | None = None, error: str | None = None,
         output: dict | None = None, attempt_delta: int = 0) -> dict:
    cur = get_task(task_id) or {}
    with store.conn() as c:
        c.execute("""UPDATE tasks SET status=?, progress=?, stage=?, error=?,
                     output_json=?, attempt=attempt+?,
                     started_at=COALESCE(started_at, CASE WHEN ?='running' THEN ? END),
                     finished_at=CASE WHEN ? IN ('succeeded','partial','failed',
                                                 'cancelled','skipped') THEN ? END
                     WHERE task_id=?""",
                  (status, progress if progress is not None else (cur.get("progress") or 0),
                   stage or cur.get("stage"), error,
                   _json(output) if output is not None else _json(cur.get("output") or {}),
                   attempt_delta, status, _now(), status, _now(), task_id))
        _event(c, task_id, cur.get("status"), status,
               {"error": error, "stage": stage})
    return get_task(task_id) or {}


# ---------------------------------------------------------------- 运行
def create_pipeline(run_id: str, name: str = "fullchain", spec: dict | None = None,
                    actor: str = "system") -> dict:
    run = runctx.require_run(run_id)
    pid = "pipe_" + uuid.uuid4().hex[:12]
    with store.conn() as c:
        c.execute("""INSERT INTO pipeline_runs(pipeline_id,run_id,name,status,spec_json,
                     created_at,started_at) VALUES(?,?,?,?,?,?,?)""",
                  (pid, run_id, name, "queued",
                   _json(spec or {"steps": DEFAULT_STEPS, "pack_id": run.get("pack_id"),
                                  "actor": actor}), _now(), None))
    return get_pipeline(pid) or {}


def get_pipeline(pipeline_id: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM pipeline_runs WHERE pipeline_id=?",
                      (pipeline_id,)).fetchone()
    if not r:
        return None
    out = dict(r)
    try:
        out["spec"] = json.loads(out.pop("spec_json") or "{}")
    except Exception:
        out["spec"] = {}
    out["tasks"] = list_tasks(pipeline_id=pipeline_id)
    return out


def list_pipelines(run_id: str | None = None, limit: int = 50) -> list[dict]:
    where, args = "", []
    if run_id:
        where, args = " WHERE run_id=?", [run_id]
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            f"SELECT * FROM pipeline_runs{where} ORDER BY created_at DESC LIMIT ?",
            args + [limit])]
    return rows


DEFAULT_STEPS = ["validate", "recognize", "spark", "features", "assess", "weather",
                 "predict", "decide", "trace"]


def _step_fn(kind: str, run: dict, payload: dict, actor: str):
    run_id = run["run_id"]
    cutoff = payload.get("cutoff") or (run.get("meta") or {}).get("cutoff") \
        or time.strftime("%Y-%m-%d")
    if kind == "validate":
        p = packs.get_pack(run["pack_id"]) or {}
        errs = (p.get("quality") or {}).get("errors") or []
        if not p:
            raise RuntimeError("数据包不存在")
        if errs:
            raise RuntimeError(f"数据包存在关键错误：{errs[:2]}")
        return {"pack_id": p["pack_id"], "status": p["status"],
                "counts": (p.get("quality") or {}).get("counts")}
    if kind == "generate":
        sid = payload.get("scenario_id") or (run.get("meta") or {}).get("scenario_id")
        if not sid:
            return {"skipped": True, "reason": "run 未绑定场景"}
        if scenario_engine.summary(sid)["fields"] > 0:
            return {"scenario_id": sid, "reused": True,
                    "summary": scenario_engine.summary(sid)}
        return scenario_engine.generate(sid, run_id=run_id, actor=actor)
    if kind == "recognize":
        p = packs.get_pack(run["pack_id"]) or {}
        if not (p.get("capabilities") or {}).get("image_recognition"):
            return {"skipped": True, "reason": "数据包未声明 image_recognition"}
        root = Path(((p.get("quality") or {}).get("source_dir") or "")).resolve()
        manifest = root / "images.csv"
        if not manifest.exists():
            return {"skipped": True, "reason": "缺少 images.csv"}
        from PIL import Image, ImageOps
        from .. import assessments as assess_mod, repo
        n_ok = n_skip = 0
        with manifest.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                rel = (row.get("relative_path") or "").strip()
                path = (root / rel).resolve()
                if not rel or not path.exists():
                    n_skip += 1
                    continue
                try:
                    raw = path.read_bytes()
                    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
                except Exception:
                    n_skip += 1
                    continue
                declared = row.get("crop") or (p.get("crop_scope") or [None])[0]
                out = inference.infer(img=img, declared=declared,
                                      image_path=str(path.relative_to(config.ROOT)).replace("\\", "/")
                                      if str(path).startswith(str(config.ROOT)) else str(path),
                                      sha256=hashlib.sha256(raw).hexdigest(),
                                      actor=actor, run_id=run_id,
                                      pack_id=run["pack_id"],
                                      execution_scope=run["execution_scope"],
                                      region=row.get("province") or None,
                                      county=row.get("county") or None,
                                      field_id=row.get("field_id") or None,
                                      ts=row.get("captured_at") or None,
                                      provenance="pack")
                rec = out["recognition"]
                if repo.store.get_recognition(rec["id"]):
                    n_skip += 1
                    continue
                repo.add_recognition(rec)
                assess_mod.assess_recognition(
                    rec, out["gate"], actor=actor, emit_warning=False,
                    severity=out["severity"], run_id=run_id,
                    pack_id=run["pack_id"],
                    execution_scope=run["execution_scope"],
                    evidence_extra={"run_id": run_id, "pack_id": run["pack_id"],
                                    "image_id": row.get("image_id")})
                n_ok += 1
        return {"recognized": n_ok, "skipped": n_skip}
    if kind == "spark":
        try:
            meta = jobs.run_spark(run_id, cutoff)
            return {"job_id": meta["job_id"], "parity": meta["parity"]["pass"],
                    "rows": meta["stages"]["ads"]["rows"]}
        except jobs.JobError as exc:
            if "pyspark" in str(exc):
                return {"skipped": True, "reason": str(exc)}
            raise
    if kind == "features":
        snap = features.build_snapshot(run_id, cutoff)
        return {"snapshot_id": snap["snapshot_id"], "rows": snap["rows"],
                "cutoff": snap["cutoff"]}
    if kind == "assess":
        return assessment.assess_current(run_id, cutoff, actor=actor)
    if kind == "weather":
        return assessment.assess_weather(run_id, actor=actor, cutoff=cutoff)
    if kind == "predict":
        if payload.get("train_prediction"):
            tr = prediction.train(run_id, actor=actor)
            if tr.get("status") != "trained":
                return {"skipped": True, "reason": tr.get("message") or tr.get("status")}
        try:
            out = prediction.predict(run_id, cutoff, actor=actor, decide=False)
            return {"n": out["n"], "snapshot_id": out["snapshot_id"]}
        except ValueError as exc:
            return {"skipped": True, "reason": str(exc)}
    if kind == "decide":
        return decision.decide_pending(run_id, actor)
    if kind == "trace":
        t = trace.trace_run(run_id)
        return {"counts": t["counts"]}
    raise ValueError(f"未知任务类型：{kind}")


def run_pipeline(run_id: str, actor: str = "system", steps: list[str] | None = None,
                 cutoff: str | None = None, train_prediction: bool = False,
                 pipeline_id: str | None = None) -> dict:
    steps = steps or list(DEFAULT_STEPS)
    pipe = get_pipeline(pipeline_id) if pipeline_id else create_pipeline(
        run_id, spec={"steps": steps, "cutoff": cutoff, "actor": actor})
    if not pipe:
        raise ValueError("pipeline 不存在")
    pid = pipe["pipeline_id"]
    run = runctx.require_run(run_id)
    with store.conn() as c:
        c.execute("UPDATE pipeline_runs SET status='running', started_at=? WHERE pipeline_id=?",
                  (_now(), pid))
    results = []
    for kind in steps:
        task = create_task(pid, run_id, kind,
                          payload={"cutoff": cutoff, "train_prediction": train_prediction})
        if task["status"] == "succeeded":
            results.append({"task": kind, "reused": True, "output": task["output"]})
            continue
        _set(task["task_id"], "running", progress=0.1, stage=kind, attempt_delta=1)
        try:
            out = _step_fn(kind, run, task.get("input") or {}, actor)
            if isinstance(out, dict) and out.get("skipped"):
                _set(task["task_id"], "skipped", progress=1.0, stage=kind,
                     output={"reason": out.get("reason")})
                results.append({"task": kind, "skipped": True,
                                "reason": out.get("reason")})
            else:
                _set(task["task_id"], "succeeded", progress=1.0, stage=kind, output=out)
                results.append({"task": kind, "ok": True, "output": out})
        except Exception as exc:  # 单个任务失败不掩盖其它结论
            _set(task["task_id"], "failed", progress=1.0, stage=kind,
                 error=f"{type(exc).__name__}: {exc}")
            results.append({"task": kind, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
    statuses = {r["task"]: r for r in results}
    n_fail = sum(1 for r in results if r.get("ok") is False)
    status = "succeeded" if not n_fail else ("failed" if n_fail == len(results) else "partial")
    with store.conn() as c:
        c.execute("UPDATE pipeline_runs SET status=?, finished_at=? WHERE pipeline_id=?",
                  (status, _now(), pid))
    # 运行状态与编排状态一致：partial/failed 如实记录，不冒充成功
    try:
        runctx.finish_run(run_id, status if status in ("succeeded", "partial", "failed")
                          else "partial", {"pipeline_id": pid})
    except Exception:
        pass
    return {"pipeline_id": pid, "run_id": run_id, "status": status,
            "steps": results, "tasks": list_tasks(pipeline_id=pid)}


def retry_task(task_id: str, actor: str = "system") -> dict:
    t = get_task(task_id)
    if not t:
        raise ValueError("任务不存在")
    if t["status"] not in ("failed", "cancelled", "partial"):
        raise ValueError(f"任务状态 {t['status']} 不需要重试")
    run = runctx.require_run(t["run_id"])
    _set(task_id, "running", progress=0.1, stage=t["task_type"], error=None,
         attempt_delta=1)
    try:
        out = _step_fn(t["task_type"], run, t.get("input") or {}, actor)
        if isinstance(out, dict) and out.get("skipped"):
            return _set(task_id, "skipped", progress=1.0,
                        output={"reason": out.get("reason")})
        return _set(task_id, "succeeded", progress=1.0, output=out)
    except Exception as exc:
        return _set(task_id, "failed", progress=1.0,
                    error=f"{type(exc).__name__}: {exc}")


def resume_pipeline(pipeline_id: str, actor: str = "system") -> dict:
    pipe = get_pipeline(pipeline_id)
    if not pipe:
        raise ValueError("pipeline 不存在")
    if pipe["status"] == "cancelled":
        raise ValueError("pipeline 已取消，不能续跑")
    run = runctx.require_run(pipe["run_id"])
    out = []
    for t in pipe["tasks"]:
        if t["status"] in ("failed", "cancelled", "queued"):
            out.append(retry_task(t["task_id"], actor))
    status = "succeeded" if all(t["status"] in ("succeeded", "skipped")
                                for t in list_tasks(pipeline_id=pipeline_id)) else "partial"
    with store.conn() as c:
        c.execute("UPDATE pipeline_runs SET status=?, finished_at=? WHERE pipeline_id=?",
                  (status, _now(), pipeline_id))
    return {"pipeline_id": pipeline_id, "status": status, "retried": out}


def cancel_pipeline(pipeline_id: str) -> dict:
    with store.conn() as c:
        c.execute("UPDATE pipeline_runs SET status='cancelled', finished_at=? "
                  "WHERE pipeline_id=?", (_now(), pipeline_id))
        c.execute("""UPDATE tasks SET status='cancelled', finished_at=?
                     WHERE pipeline_id=? AND status IN ('queued','running')""",
                  (_now(), pipeline_id))
    return get_pipeline(pipeline_id) or {}
