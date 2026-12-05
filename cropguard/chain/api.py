# -*- coding: utf-8 -*-
"""全链路 API：数据包 / 运行 / 资源 / 场景 / 评估 / 预测 / 决策 / 任务 / 追溯。

约定：
  - 只做编排与读取，业务规则在 chain.* 模块里；
  - 环境参数统一 `environment`（scenario/staging/operational），默认不含 scenario；
  - 发布类写操作要求 admin/analyst，场景永不发布。
"""
from __future__ import annotations

import json
import shutil
import tempfile
import zipfile
from pathlib import Path

from fastapi import APIRouter, Cookie, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from urllib.parse import urlencode

from .. import config, packs, repo, store
from . import packio, resources, runctx, scenario_engine


class JsonFormRoute(APIRoute):
    """允许前端用 JSON 调 Form 接口：进入依赖解析前把 JSON 转成 urlencoded。

    这样同一套接口既支持 `data=`（表单/测试）也支持 `json=`（SPA），
    不改变任何业务参数语义。
    """

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            if request.method in ("POST", "PUT", "PATCH"):
                ctype = request.headers.get("content-type", "")
                if ctype.startswith("application/json"):
                    raw = await request.body()
                    try:
                        data = json.loads(raw or b"{}")
                    except Exception:
                        data = {}
                    if isinstance(data, dict):
                        flat = {}
                        for k, v in data.items():
                            if isinstance(v, bool):
                                flat[k] = "true" if v else "false"
                            elif isinstance(v, (dict, list)):
                                flat[k] = json.dumps(v, ensure_ascii=False)
                            elif v is not None:
                                flat[k] = v
                        encoded = urlencode(flat).encode()
                        request._body = encoded
                        request.scope["headers"] = [
                            (b"content-type", b"application/x-www-form-urlencoded")
                        ] + [(k, v) for k, v in request.scope["headers"]
                             if k.lower() != b"content-type"]
                        request._form = None
            return await original(request)

        return handler


class JsonToFormMiddleware:
    """把指定前缀的 JSON 请求体转成 urlencoded，供 Form 接口直接复用。

    在路由之前执行（纯 ASGI），因此不依赖 Request 内部缓存；
    只转换列出的前缀，登录/管理/诊断等原有 JSON 接口不受影响。
    """

    PREFIXES = ("/api/packs", "/api/runs", "/api/resources", "/api/scenarios/engine",
                "/api/predictions", "/api/pipelines", "/api/tasks", "/api/processing",
                "/api/decisions", "/api/assessments/run", "/api/chain/",
                "/api/dispositions")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        # 只转换新增接口；旧接口（如 /api/warnings/{id}/verify）仍按原 JSON 契约
        is_transition = path.startswith("/api/warnings/") and path.endswith("/transitions")
        if not is_transition and not any(path.startswith(p) for p in self.PREFIXES):
            return await self.app(scope, receive, send)
        headers = {k.lower(): v for k, v in scope.get("headers") or []}
        if not headers.get(b"content-type", b"").startswith(b"application/json"):
            return await self.app(scope, receive, send)
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        try:
            data = json.loads(body or b"{}")
        except Exception:
            data = {}
        if not isinstance(data, dict):
            return await self.app(scope, receive, send)
        flat = {}
        for k, v in data.items():
            if isinstance(v, bool):
                flat[k] = "true" if v else "false"
            elif isinstance(v, (dict, list)):
                flat[k] = json.dumps(v, ensure_ascii=False)
            elif v is not None:
                flat[k] = v
        encoded = urlencode(flat).encode()
        new_headers = [(b"content-type", b"application/x-www-form-urlencoded")]
        new_headers += [(k, v) for k, v in scope["headers"] if k.lower() != b"content-type"]
        new_scope = {**scope, "headers": new_headers}
        sent = {"done": False}

        async def replay():
            if not sent["done"]:
                sent["done"] = True
                return {"type": "http.request", "body": encoded, "more_body": False}
            return {"type": "http.disconnect"}

        return await self.app(new_scope, replay, send)


router = APIRouter(route_class=JsonFormRoute)


# ---------------------------------------------------------------- 鉴权（与 app_v4 同口径）
def _user(token: str | None) -> str:
    u = store.whoami(token or "")
    if not u:
        raise HTTPException(401, "未登录")
    info = repo.user_info(u)
    if not info or info["status"] != "active":
        raise HTTPException(401, "账号不可用")
    return u


def _require(token: str | None, *roles: str) -> tuple[str, str]:
    u = _user(token)
    role = repo.user_info(u)["role"]
    if roles and role not in roles:
        raise HTTPException(403, "权限不足")
    return u, role


# ---------------------------------------------------------------- DataPack
@router.post("/api/packs")
async def create_pack(path: str = Form(""), file: UploadFile | None = File(None),
                      actor_note: str = Form(""),
                      cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin")
    staging = None
    try:
        if file is not None:
            staging = Path(tempfile.mkdtemp(prefix="pack_", dir=str(config.ROOT / "data_v4")))
            dest = staging / "pack.zip"
            dest.write_bytes(await file.read())
            with zipfile.ZipFile(dest) as zf:
                zf.extractall(staging / "unzipped")
            root = staging / "unzipped"
            # 兼容 zip 内再套一层目录
            if not (root / "manifest.json").exists():
                subs = [p for p in root.iterdir() if (p / "manifest.json").exists()]
                if len(subs) == 1:
                    root = subs[0]
        else:
            if not path:
                raise HTTPException(400, "需要 path 或 zip 文件")
            root = Path(path)
            if not root.is_absolute():
                root = config.ROOT / root
            if not root.exists():
                raise HTTPException(400, "pack 路径不存在")
            if not (root / "manifest.json").exists():
                raise HTTPException(400, "目录里没有 manifest.json")
        try:
            out = packio.import_pack(root, actor=u)
        except packs.PackError as exc:
            raise HTTPException(400, str(exc))
        out["actor_note"] = actor_note
        return out
    finally:
        if staging:
            shutil.rmtree(staging, ignore_errors=True)


@router.get("/api/packs")
def list_packs(limit: int = 100, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return {"items": packs.list_packs(limit)}


@router.get("/api/packs/{pack_id}")
def get_pack(pack_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    p = packs.get_pack(pack_id)
    if not p:
        raise HTTPException(404, "pack 不存在")
    p["runs"] = runctx.runs_for_pack(pack_id)[:10]
    return p


@router.post("/api/packs/{pack_id}/validate")
def validate_pack(pack_id: str, cg_token: str | None = Cookie(None)):
    _require(cg_token, "admin", "analyst")
    p = packs.get_pack(pack_id)
    if not p:
        raise HTTPException(404, "pack 不存在")
    q = p.get("quality") or {}
    return {"pack_id": pack_id, "status": p["status"],
            "errors": q.get("errors") or [], "warnings": q.get("warnings") or [],
            "counts": q.get("counts") or {}}


@router.get("/api/packs/{pack_id}/quality")
def pack_quality(pack_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    try:
        return packio.pack_quality(pack_id)
    except packs.PackError as exc:
        raise HTTPException(404, str(exc))


@router.post("/api/packs/{pack_id}/activate")
def activate_pack(pack_id: str, cg_token: str | None = Cookie(None)):
    _require(cg_token, "admin")
    try:
        p = packio.activate_pack(pack_id)
    except packs.PackError as exc:
        raise HTTPException(400, str(exc))
    store.log_event(_user(cg_token), "pack.activate", pack_id, {})
    return p


@router.post("/api/packs/{pack_id}/deactivate")
def deactivate_pack(pack_id: str, cg_token: str | None = Cookie(None)):
    _require(cg_token, "admin")
    return packio.deactivate_pack(pack_id)


# ---------------------------------------------------------------- Runs
@router.post("/api/runs")
def create_run(pack_id: str = Form(...), execution_scope: str = Form("scenario"),
               execution_type: str = Form("full"), meta: str = Form(""),
               cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst")
    try:
        extra = json.loads(meta) if meta else {}
    except Exception:
        raise HTTPException(400, "meta 不是合法 JSON")
    try:
        return runctx.open_run(pack_id, execution_scope, execution_type, actor=u, meta=extra)
    except packs.PackError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/runs")
def list_runs(pack_id: str | None = None, environment: str | None = None,
              limit: int = 100, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return {"items": runctx.list_runs(pack_id, environment, min(max(limit, 1), 500))}


@router.get("/api/runs/{run_id}")
def get_run(run_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    r = runctx.get_run(run_id)
    if not r:
        raise HTTPException(404, "run 不存在")
    from . import orchestrator
    r["tasks"] = orchestrator.list_tasks(run_id=run_id, limit=100)
    return r


@router.get("/api/runs/{run_id}/tasks")
def run_tasks(run_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    from . import orchestrator
    if not runctx.get_run(run_id):
        raise HTTPException(404, "run 不存在")
    return {"items": orchestrator.list_tasks(run_id=run_id, limit=200)}


@router.post("/api/runs/{run_id}/finish")
def finish_run(run_id: str, status: str = Form("succeeded"), meta: str = Form(""),
               cg_token: str | None = Cookie(None)):
    _require(cg_token, "admin", "analyst")
    try:
        extra = json.loads(meta) if meta else {}
        return runctx.finish_run(run_id, status, extra)
    except packs.PackError as exc:
        raise HTTPException(400, str(exc))


# ---------------------------------------------------------------- 资源
@router.get("/api/resources/models")
def list_models(model_type: str | None = None, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return {"items": resources.list_model_bundles(model_type),
            "active": {t: resources.active_model_bundle(t) for t in resources.MODEL_TYPES}}


@router.post("/api/resources/models")
def register_model(model_type: str = Form(...), crop_id: str = Form(""),
                   architecture: str = Form(""), weights_path: str = Form(""),
                   metrics: str = Form("{}"), class_mapping: str = Form("{}"),
                   preprocessing: str = Form("{}"), calibration: str = Form("{}"),
                   cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst")
    try:
        return resources.register_model_bundle({
            "model_type": model_type, "crop_id": crop_id or None,
            "architecture": architecture, "weights_path": weights_path,
            "metrics": json.loads(metrics or "{}"),
            "class_mapping": json.loads(class_mapping or "{}"),
            "preprocessing": json.loads(preprocessing or "{}"),
            "calibration": json.loads(calibration or "{}"),
        }, actor=u)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/resources/models/{bundle_id}/activate")
def activate_model(bundle_id: str, cg_token: str | None = Cookie(None)):
    _require(cg_token, "admin")
    try:
        return resources.activate_model_bundle(bundle_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/resources/rules")
def list_rules(rule_type: str | None = None, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return {"items": resources.list_rule_bundles(rule_type),
            "active": resources.active_rules(),
            "version": resources.rule_bundle_version(resources.active_rules())}


@router.get("/api/resources/runtime")
def get_runtime(cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return resources.active_runtime_config()


# ---------------------------------------------------------------- 场景引擎
@router.get("/api/scenario-engine")
def list_engine_scenarios(cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return {"items": scenario_engine.list_scenarios()}


@router.post("/api/scenarios/engine")
def create_engine_scenario(name: str = Form(""), province: str = Form("long_an_vn"),
                           county: str = Form(""), crop: str = Form("rice"),
                           pest_id: str = Form(""), start_date: str = Form(""),
                           end_date: str = Form(""), n_fields: int = Form(6),
                           weather_regime: str = Form("hot_humid"), seed: int = Form(20261119),
                           sample_every_days: int = Form(7), miss_rate: float = Form(0.15),
                           delay_days: int = Form(2), pack_id: str = Form(""),
                           cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst")
    try:
        return scenario_engine.create_definition({
            "name": name or None, "province": province, "county": county or None,
            "crop": crop, "pest_id": pest_id or None, "start_date": start_date or None,
            "end_date": end_date or None, "n_fields": n_fields,
            "weather_regime": weather_regime, "seed": seed,
            "sample_every_days": sample_every_days, "miss_rate": miss_rate,
            "delay_days": delay_days, "pack_id": pack_id or None,
        }, actor=u)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/scenarios/{scenario_id}/generate")
def generate_scenario(scenario_id: str, run_id: str = Form(""),
                      force: bool = Form(False), cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst")
    if not scenario_id.startswith("SCN-"):
        raise HTTPException(400, "该接口只处理场景引擎定义（SCN- 前缀）；v4 气象场景用 /api/scenarios/spark")
    try:
        if not run_id:
            sc = scenario_engine.get_scenario(scenario_id)
            if not sc or not sc.get("pack_id"):
                raise HTTPException(400, "需要 run_id，或场景定义里绑定 pack_id")
            run = runctx.open_run(sc["pack_id"], "scenario", "scenario", actor=u,
                                  meta={"scenario_id": scenario_id})
            run_id = run["run_id"]
        out = scenario_engine.generate(scenario_id, run_id=run_id, actor=u, force=force)
        out["summary"] = scenario_engine.summary(scenario_id)
        return out
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/scenario-engine/{scenario_id}")
def engine_summary(scenario_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    try:
        sc = scenario_engine.get_scenario(scenario_id)
        if not sc:
            raise HTTPException(404, "场景不存在")
        return {**sc, "summary": scenario_engine.summary(scenario_id)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.delete("/api/scenario-engine/{scenario_id}")
def delete_engine_scenario(scenario_id: str, cg_token: str | None = Cookie(None)):
    _require(cg_token, "admin")
    return scenario_engine.delete_definition(scenario_id)


# ---------------------------------------------------------------- 评估 / 预测 / 决策
@router.post("/api/assessments/run")
def run_assessments(kind: str = Form("current"), run_id: str = Form(...),
                    cutoff: str = Form(""), horizon_days: int = Form(3),
                    batch_id: str = Form(""), snapshot_id: str = Form(""),
                    cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst")
    from . import assessment
    try:
        if kind == "current":
            return assessment.assess_current(run_id, cutoff or None, actor=u,
                                             snapshot_id=snapshot_id or None)
        if kind == "weather":
            return assessment.assess_weather(run_id, horizon_days=horizon_days,
                                            actor=u, cutoff=cutoff or None)
        if kind == "batch":
            if not batch_id:
                raise HTTPException(400, "batch 评估需要 batch_id")
            return assessment.assess_batch(run_id, batch_id, actor=u)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    raise HTTPException(400, f"未知评估类型：{kind}")


@router.get("/api/chain/assessments")
def list_chain_assessments(run_id: str | None = None, assessment_type: str | None = None,
                           environment: str | None = None, limit: int = 100,
                           cg_token: str | None = Cookie(None)):
    _user(cg_token)
    from . import assessment
    items = assessment.list_assessments(run_id, assessment_type, environment,
                                        min(max(limit, 1), 500))
    for a in items:
        try:
            a["evidence"] = json.loads(a.get("evidence_json") or "{}")
            a["reason_codes"] = json.loads(a.get("reason_codes_json") or "[]")
            a["evidence_refs"] = json.loads(a.get("evidence_refs_json") or "{}")
        except Exception:
            pass
    return {"items": items}


@router.post("/api/decisions/run")
def run_decisions(run_id: str = Form(...), assessment_id: str = Form(""),
                  cg_token: str | None = Cookie(None)):
    u, role = _require(cg_token, "admin", "analyst")
    from . import decision
    try:
        if assessment_id:
            return decision.apply(assessment_id, u, role)
        return decision.decide_pending(run_id, u)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/predictions/train")
def train_prediction(run_id: str = Form(...), start: str = Form(""), end: str = Form(""),
                     step_days: int = Form(7), target_days: int = Form(7),
                     cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst")
    from . import prediction
    try:
        return prediction.train(run_id, start or None, end or None, step_days,
                                target_days, actor=u)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/predictions/run")
def run_prediction(run_id: str = Form(...), cutoff: str = Form(""),
                   bundle_id: str = Form(""), target_days: int = Form(0),
                   decide: bool = Form(True), cg_token: str | None = Cookie(None)):
    u, role = _require(cg_token, "admin", "analyst")
    from . import prediction
    try:
        return prediction.predict(run_id, cutoff or None, bundle_id or None, actor=u,
                                  target_days=target_days or None, decide=decide)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/chain/predictions")
def list_chain_predictions(run_id: str | None = None, field_id: str | None = None,
                           environment: str | None = None, limit: int = 100,
                           cg_token: str | None = Cookie(None)):
    _user(cg_token)
    from . import prediction
    items = prediction.list_predictions(run_id, field_id, environment, limit)
    for p in items:
        try:
            p["explanation"] = json.loads(p.get("explanation_json") or "{}")
        except Exception:
            p["explanation"] = {}
    return {"items": items}


# ---------------------------------------------------------------- 生命周期 / 观察 / 处置
@router.get("/api/warnings/{wid}/lifecycle")
def warning_lifecycle(wid: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    from . import lifecycle
    w = repo.get_warning(wid)
    if not w:
        raise HTTPException(404, "预警不存在")
    return {"warning_id": wid, "state": lifecycle.current_state(w),
            "status": w.get("status"), "allowed_next": lifecycle.allowed(w),
            "formal": bool(w.get("formal")),
            "environment": w.get("execution_scope"),
            "history": lifecycle.history(wid)}


@router.post("/api/warnings/{wid}/transitions")
def warning_transition(wid: str, state: str = Form(...), note: str = Form(""),
                       outcome: str = Form(""), cg_token: str | None = Cookie(None)):
    u, role = _require(cg_token, "admin", "analyst", "field")
    from . import lifecycle
    try:
        return lifecycle.transition(wid, state, u, note or None, outcome or None, role)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/chain/observations")
def chain_observation(run_id: str = Form(""), field_id: str = Form(...),
                      crop: str = Form(...), disease: str = Form(...),
                      severity: str = Form(...), observed_at: str = Form(""),
                      note: str = Form(""), reassess: bool = Form(True),
                      cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst", "field")
    from . import lifecycle
    try:
        obs = lifecycle.record_observation(run_id or None, field_id, crop, disease,
                                          severity, u, observed_at or None, note)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    out = {"observation": obs}
    if reassess and run_id:
        out["reassessment"] = lifecycle.reassess_after_observation(
            {**obs, "run_id": run_id}, u)
    return out


@router.post("/api/dispositions")
def create_disposition(warning_id: str = Form(...), action: str = Form(...),
                       outcome: str = Form(""), note: str = Form(""),
                       assessment_id: str = Form(""),
                       cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst", "field")
    from . import lifecycle
    try:
        return lifecycle.add_disposition(warning_id, action, outcome or None, u, note,
                                         assessment_id or None)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/dispositions/{did}")
def get_disposition(did: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    with store.conn() as c:
        row = c.execute("SELECT * FROM dispositions WHERE id=?", (did,)).fetchone()
    if not row:
        raise HTTPException(404, "处置记录不存在")
    return dict(row)


# ---------------------------------------------------------------- 追溯
@router.get("/api/trace/full")
def trace_full(warning_id: str = "", run_id: str = "", field_id: str = "",
               cg_token: str | None = Cookie(None)):
    _user(cg_token)
    from . import trace
    try:
        if warning_id:
            return trace.trace_warning(warning_id)
        if run_id:
            return trace.trace_run(run_id)
        if field_id:
            return trace.trace_field(field_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    raise HTTPException(400, "需要 warning_id / run_id / field_id")


# ---------------------------------------------------------------- Spark 作业
@router.post("/api/processing/jobs")
def start_processing_job(run_id: str = Form(...), cutoff: str = Form(""),
                         master: str = Form("local[1]"),
                         cg_token: str | None = Cookie(None)):
    _require(cg_token, "admin", "analyst")
    from . import jobs
    try:
        return jobs.run_spark(run_id, cutoff or None, master=master)
    except jobs.JobError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/processing/jobs/{run_id}")
def get_processing_job(run_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    r = runctx.get_run(run_id)
    if not r:
        raise HTTPException(404, "run 不存在")
    with store.conn() as c:
        rows = [dict(x) for x in c.execute(
            "SELECT artifact_id,kind,path,rows,sha256,created_at FROM artifacts "
            "WHERE run_id=? ORDER BY created_at", (run_id,))]
    return {"run_id": run_id, "spark": (r.get("meta") or {}).get("spark"),
            "artifacts": rows}


@router.get("/api/processing/jobs/{run_id}/outputs")
def processing_outputs(run_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    with store.conn() as c:
        rows = [dict(x) for x in c.execute(
            "SELECT kind,path,rows FROM artifacts WHERE run_id=?", (run_id,))]
    return {"items": rows}


@router.post("/api/processing/jobs/{run_id}/consume")
def processing_consume(run_id: str, cutoff: str = Form(""), target_days: int = Form(7),
                       include_target: bool = Form(False),
                       cg_token: str | None = Cookie(None)):
    _require(cg_token, "admin", "analyst")
    from . import jobs
    try:
        return jobs.consume(run_id, cutoff or None, target_days, include_target)
    except jobs.JobError as exc:
        raise HTTPException(400, str(exc))


# ---------------------------------------------------------------- 编排 / 任务
@router.post("/api/pipelines")
def create_and_run_pipeline(run_id: str = Form(...), steps: str = Form(""),
                            cutoff: str = Form(""), train_prediction: bool = Form(False),
                            sync: bool = Form(True), cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst")
    from . import orchestrator
    wanted = [s.strip() for s in steps.split(",") if s.strip()] or None
    if wanted:
        bad = [s for s in wanted if s not in orchestrator.DEFAULT_STEPS + ["generate"]]
        if bad:
            raise HTTPException(400, f"未知步骤：{bad}")
    try:
        return orchestrator.run_pipeline(run_id, u, wanted, cutoff or None,
                                         train_prediction)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/pipelines")
def list_pipelines(run_id: str | None = None, limit: int = 50,
                   cg_token: str | None = Cookie(None)):
    _user(cg_token)
    from . import orchestrator
    return {"items": orchestrator.list_pipelines(run_id, limit)}


@router.get("/api/pipelines/{pipeline_id}")
def get_pipeline(pipeline_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    from . import orchestrator
    p = orchestrator.get_pipeline(pipeline_id)
    if not p:
        raise HTTPException(404, "pipeline 不存在")
    return p


@router.post("/api/pipelines/{pipeline_id}/resume")
def resume_pipeline(pipeline_id: str, cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst")
    from . import orchestrator
    try:
        return orchestrator.resume_pipeline(pipeline_id, u)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/pipelines/{pipeline_id}/cancel")
def cancel_pipeline(pipeline_id: str, cg_token: str | None = Cookie(None)):
    _require(cg_token, "admin", "analyst")
    from . import orchestrator
    return orchestrator.cancel_pipeline(pipeline_id)


@router.get("/api/tasks")
def list_all_tasks(run_id: str | None = None, pipeline_id: str | None = None,
                   status: str | None = None, limit: int = 200,
                   cg_token: str | None = Cookie(None)):
    _user(cg_token)
    from . import orchestrator
    return {"items": orchestrator.list_tasks(run_id, pipeline_id, status, limit)}


@router.get("/api/tasks/{task_id}")
def get_task(task_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    from . import orchestrator
    t = orchestrator.get_task(task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    with store.conn() as c:
        ev = [dict(r) for r in c.execute(
            "SELECT ts,from_status,to_status,detail_json FROM task_events "
            "WHERE task_id=? ORDER BY id", (task_id,))]
    t["events"] = ev
    return t


@router.post("/api/tasks/{task_id}/retry")
def retry_task(task_id: str, cg_token: str | None = Cookie(None)):
    u, _ = _require(cg_token, "admin", "analyst")
    from . import orchestrator
    try:
        return orchestrator.retry_task(task_id, u)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
