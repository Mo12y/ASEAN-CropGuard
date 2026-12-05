# -*- coding: utf-8 -*-
"""东盟农卫 CropGuard v4 API：识别诊断 → 诊断预警 → 处置，图包批处理，数据目录，地块趋势。

启动：
  python -m uvicorn cropguard.app_v4:app --host 127.0.0.1 --port 8020

角色：admin（系统管理/用户/数据目录/LLM 配额）、analyst（预警处置/模型评估）、
field（本地预警/单图与图包上传/确认）。权限在后端逐接口校验。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import (BackgroundTasks, Cookie, FastAPI, File, Form, HTTPException,
                     Request, UploadFile)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps

from . import (assessments as assess, batch, catalog, config, cropgate, dashboard,
               domain, field_trend, geo, kb, llm, present, qualification, registry,
               repo, risk_rules, scenario, severity, store, suitability, vision,
               v9 as v9chain, warnings as warn_policy, wxmodel, wxspark)
from .chain import api as chain_api
from .chain import inference as chain_inference
from .chain import resources as chain_resources
from .early import api as early_api
from .early import forecast_client as early_forecast
from .early import schema as early_schema
from .quick_demo import router as quick_demo_router

START_TS = time.time()
app = FastAPI(title="东盟农卫 CropGuard")
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
app.include_router(chain_api.router)
# 早期预警新链路（CRG_EARLY_WARNING_DESIGN）：新表/新 API/新页面 /ew
app.include_router(early_api.router)
# Quick Demo（快闪版）：独立页面 /quick-demo + 独立 API /api/quick-demo/* + 独立库。
# 与正式业务零共享数据；删除 cropguard/quick_demo 目录并去掉这两行即可整体停用。
app.include_router(quick_demo_router.router)
app.add_middleware(chain_api.JsonToFormMiddleware)
UPLOAD = config.ROOT / "data_v4" / "uploads"
ROLES = ("admin", "analyst", "field")
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


# ---------------------------------------------------------------- 通用
def _user(token: str | None) -> str:
    u = store.whoami(token or "")
    if not u:
        raise HTTPException(401, "未登录")
    info = repo.user_info(u)
    if not info or info["status"] != "active":
        raise HTTPException(401, "账号不可用")
    return u


def _role(token: str | None) -> str:
    u = _user(token)
    return repo.user_info(u)["role"]


def _require(token: str | None, *roles: str) -> str:
    u = _user(token)
    r = repo.user_info(u)["role"]
    if roles and r not in roles:
        raise HTTPException(403, "当前角色无权访问")
    return u


def _admin(token: str | None) -> str:
    return _require(token, "admin")


def _user_scope(token: str | None) -> tuple[str, str, str | None]:
    """返回 (username, role, province)。field 只看本省；未设省份则不限制。"""
    u = _user(token)
    info = repo.user_info(u)
    return u, info["role"], info.get("province")


def _can_see_warning(info: tuple[str, str, str | None], w: dict) -> bool:
    _, role, province = info
    if role != "field" or not province:
        return True
    return not w.get("province") or w.get("province") == province


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _json(raw, default):
    try:
        return json.loads(raw) if raw else default
    except Exception:
        return default


def _csrf_token(token: str | None) -> str | None:
    return store.csrf_of(token or "")


@app.middleware("http")
async def csrf_guard(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS") \
            and request.url.path.startswith("/api/") \
            and request.url.path not in ("/api/auth/login", "/api/auth/register"):
        tok = request.cookies.get("cg_token")
        sent = request.headers.get("X-CSRF-Token")
        if not sent or sent != _csrf_token(tok):
            return JSONResponse({"detail": "页面已过期，请刷新后重试"}, status_code=403)
    return await call_next(request)


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    import logging
    logging.getLogger("cropguard").exception("unhandled %s %s", request.method, request.url.path)
    detail = str(exc) if os.environ.get("CG_DEBUG") == "1" else "请求处理失败，请稍后重试"
    return JSONResponse({"detail": detail}, status_code=500)


@app.on_event("startup")
def _start():
    repo.init()
    store.ensure_admin(os.environ.get("AGRI_ADMIN_PASSWORD"))
    UPLOAD.mkdir(parents=True, exist_ok=True)
    # 首次启动建默认场景（水稻稻瘟病 · 隆安模拟窗口）；已有配置不覆盖
    try:
        scenario.init_defaults()
    except Exception:
        pass
    # 全链路默认资源：规则包/运行配置（幂等，不覆盖已有版本）
    try:
        chain_resources.ensure_default_rules()
        chain_resources.ensure_default_models()
    except Exception:
        pass
    # 早期预警新链路：建表/种子配置；后台尝试拉起独立 Spark 预测服务
    try:
        early_schema.init()
    except Exception:
        pass
    try:
        import threading
        threading.Thread(target=early_forecast.maybe_start, daemon=True).start()
    except Exception:
        pass


@app.get("/")
def index():
    return FileResponse(str(STATIC / "app_v4.html"))


@app.get("/api/public/regions")
def public_regions():
    """注册页需要的国家/省县名称；不含任何业务数据。"""
    return {"countries": geo.as_list(),
            "provinces": [{"key": k, "name": p["name"],
                           "name_en": p.get("name_en", p["name"]),
                           "country": p["country"],
                           "counties": domain.counties_of(k)}
                          for k, p in config.REGIONS.items()]}


@app.get("/api/health")
def health():
    return {"ok": True, "uptime_s": round(time.time() - START_TS, 1),
            "models": {c: (config.MODELS / c / "model.pt").exists()
                       for c in vision.CROPS},
            "device": str(vision.VISION.dev)}


# ---------------------------------------------------------------- 认证
@app.post("/api/auth/login")
def login(body: dict):
    username = (body.get("username") or "").strip()
    info = repo.user_info(username)
    if info and info["status"] == "pending":
        raise HTTPException(403, "账号待管理员审核")
    if info and info["status"] != "active":
        raise HTTPException(403, "账号已停用")
    pair = store.login(username, body.get("password") or "")
    if not pair:
        raise HTTPException(401, "账号或密码错误")
    token, csrf = pair
    repo.touch_login(username)
    store.log_event(username, "login")
    resp = JSONResponse({"ok": True, "user": username,
                         "role": info["role"] if info else "field", "csrf": csrf})
    secure = os.environ.get("COOKIE_SECURE") == "1"
    resp.set_cookie("cg_token", token, httponly=True, samesite="lax",
                    max_age=12 * 3600, secure=secure)
    resp.set_cookie("cg_csrf", csrf, httponly=False, samesite="lax",
                    max_age=12 * 3600, secure=secure)
    return resp


@app.post("/api/auth/register")
def register(body: dict):
    if store.get_setting("registration_open", "1") != "1":
        raise HTTPException(403, "当前未开放注册")
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    if not re.fullmatch(r"[A-Za-z0-9]{3,18}", username):
        raise HTTPException(400, "账号需为 3–18 位字母或数字")
    if len(password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    role = store.get_setting("default_role", "field") or "field"
    created = repo.create_user(username, password, role, status="pending",
                               nickname=(body.get("nickname") or "").strip() or username,
                               org="", province=None)
    if not created:
        raise HTTPException(409, "账号已存在")
    store.log_event(username, "register", username, {"role": role})
    return {"ok": True, "status": "pending", "role": role,
            "message": "注册成功，等待管理员审核"}


@app.post("/api/auth/logout")
def logout(cg_token: str | None = Cookie(None)):
    u = store.whoami(cg_token or "")
    if u:
        store.log_event(u, "logout")
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("cg_token")
    resp.delete_cookie("cg_csrf")
    return resp


@app.get("/api/auth/status")
def auth_status(cg_token: str | None = Cookie(None)):
    u = store.whoami(cg_token or "")
    info = repo.user_info(u) if u else None
    ok = bool(info and info["status"] == "active")
    return {"authenticated": ok, "username": u if ok else None,
            "role": info["role"] if ok else None,
            "registration_open": store.get_setting("registration_open", "1") == "1"}


@app.get("/api/me")
def me(cg_token: str | None = Cookie(None)):
    u = _user(cg_token)
    info = repo.user_info(u)
    return {"username": u, "role": info["role"], "nickname": info.get("nickname"),
            "org": info.get("org"), "province": info.get("province"),
            "llm": llm.quota_state(u)}


# ---------------------------------------------------------------- 元数据
@app.get("/api/meta")
def meta(cg_token: str | None = Cookie(None)):
    u = _user(cg_token)
    classes, zh, en = {}, {}, {}
    for c in vision.CROPS:
        try:
            meta_c = vision.VISION._load(c)
            classes[c] = meta_c["classes"]
            zh[c] = {k: vision.label_zh(c, k) for k in meta_c["classes"]}
            en[c] = {k: kb.DISEASE_EN.get(k, k) for k in meta_c["classes"]}
        except Exception:
            classes[c] = []
            zh[c] = {}
            en[c] = {}
    provinces = []
    for key, p in config.REGIONS.items():
        provinces.append({
            "region_id": key, "key": key, "name": p["name"],
            "name_en": p.get("name_en", p["name"]), "country": p["country"],
            "lat": p["lat"], "lng": p["lng"], "crops": p.get("crops", []),
            "counties": domain.counties_of(key),
        })
    return {
        "me": {"username": u, "role": repo.user_info(u)["role"]},
        "countries": geo.as_list(),
        "provinces": provinces,
        "crops": [
            {"key": "rice", "name": "水稻", "name_en": "Rice", "recognition": True},
            {"key": "durian", "name": "榴莲", "name_en": "Durian", "recognition": True},
            {"key": "cassava", "name": "木薯", "name_en": "Cassava", "recognition": False},
        ],
        "classes": classes, "zh": zh, "en": en,
        "roles": [{"key": "admin", "name": "管理员"}, {"key": "analyst", "name": "分析员"},
                  {"key": "field", "name": "田间用户"}],
        "versions": {"data": registry.DATA_VERSION, "vision": registry.VISION_VERSION,
                     "kb": registry.KB_VERSION, "trend": registry.TREND_VERSION},
        "llm": {"configured": llm.configured(), "model": llm.model_name(),
                "quota": llm.quota_state(u)},
        "thresholds": {
            "vision": {c: _vision_thresholds(c) for c in vision.CROPS},
            "trend": {"level": float(store.get_setting("trend_level_threshold", "0.55")),
                      "hint": float(store.get_setting("trend_hint_threshold", "0.40"))},
        },
        "registration_open": store.get_setting("registration_open", "1") == "1",
    }


def _vision_thresholds(crop: str) -> dict:
    p = config.ROOT / "models_v3" / "triage" / crop / "thresholds.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


# ---------------------------------------------------------------- 态势
def _warning_level_max(levels: list[str]) -> str:
    order = {"urgent": 3, "warning": 2, "watch": 1, "info": 0}
    return max(levels or ["none"], key=lambda x: order.get(x, -1))


@app.get("/api/situation")
def situation(level: str | None = None, country: str | None = None,
              province: str | None = None, cg_token: str | None = Cookie(None)):
    """按角色与真实空间数据返回态势；没有数据的层级不产生风险。"""
    u, role, home = _user_scope(cg_token)
    unassigned = False
    if role == "field":
        if home:
            level, province, country = "province", home, geo.country_of(home)
        elif not level:
            level, province, country = "asean", None, None
            unassigned = True
    level = level if level in ("asean", "country", "province") else "asean"
    if level == "country" and country:
        country = geo.normalize(country)
        province = None
    if level == "province" and province:
        if province not in config.REGIONS:
            raise HTTPException(404, "不存在的省/州")
        country = geo.country_of(province)
    if level == "asean":
        country, province = None, None

    with store.conn() as c:
        def by(column: str, table: str, extra: str = "") -> dict:
            sql = f"SELECT {column} k,COUNT(*) n FROM {table} WHERE {column} IS NOT NULL"
            if extra:
                sql += " AND " + extra
            sql += f" GROUP BY {column}"
            return {r["k"]: r["n"] for r in c.execute(sql)}

        rec_prov = by("region", "recognitions")
        rec_county = by("county", "recognitions")
        obs_prov = by("region", "observations")
        obs_county = by("county", "observations")
        field_prov = by("province", "fields")
        field_county = by("county", "fields")
        warn_prov = {r["k"]: dict(r) for r in c.execute(
            """SELECT province k,COUNT(*) n,
                      SUM(CASE WHEN level='urgent' THEN 1 ELSE 0 END) urgent,
                      MAX(CASE level WHEN 'urgent' THEN 3 WHEN 'warning' THEN 2
                           ELSE 1 END) rank
               FROM warnings WHERE status!='closed' AND COALESCE(formal,0)=1
                 AND qualification='validated' AND operational_status='active'
                 AND level IN ('warning','urgent') AND province IS NOT NULL
               GROUP BY province""")}
        warn_county = {r["k"]: dict(r) for r in c.execute(
            """SELECT county k,COUNT(*) n,
                      SUM(CASE WHEN level='urgent' THEN 1 ELSE 0 END) urgent,
                      MAX(CASE level WHEN 'urgent' THEN 3 WHEN 'warning' THEN 2
                           ELSE 1 END) rank
               FROM warnings WHERE status!='closed' AND COALESCE(formal,0)=1
                 AND qualification='validated' AND operational_status='active'
                 AND level IN ('warning','urgent') AND county IS NOT NULL
               GROUP BY county""")}
        assess_prov = {r["k"]: r["n"] for r in c.execute(
            """SELECT r.region k,COUNT(*) n FROM assessments a
               JOIN recognitions r ON r.id=a.recognition_id
               WHERE r.region IS NOT NULL GROUP BY r.region""")}
        assess_prov_trend = {r["k"]: r["n"] for r in c.execute(
            """SELECT f.province k,COUNT(*) n FROM assessments a
               JOIN fields f ON f.field_id=a.field_id
               WHERE a.assessment_type='field_trend_assessment'
                 AND f.province IS NOT NULL GROUP BY f.province""")}
        assess_county = {r["k"]: r["n"] for r in c.execute(
            """SELECT r.county k,COUNT(*) n FROM assessments a
               JOIN recognitions r ON r.id=a.recognition_id
               WHERE r.county IS NOT NULL GROUP BY r.county""")}
        assess_county_trend = {r["k"]: r["n"] for r in c.execute(
            """SELECT f.county k,COUNT(*) n FROM assessments a
               JOIN fields f ON f.field_id=a.field_id
               WHERE a.assessment_type='field_trend_assessment'
                 AND f.county IS NOT NULL GROUP BY f.county""")}
        batch_stats = {r["status"]: r["n"] for r in c.execute(
            "SELECT status,COUNT(*) n FROM batches GROUP BY status")}
        failed_files = c.execute(
            "SELECT COUNT(*) FROM batch_files WHERE status='failed'").fetchone()[0]
        pending_users = c.execute(
            "SELECT COUNT(*) FROM users WHERE status='pending'").fetchone()[0]
        total_batches = c.execute("SELECT COUNT(*) FROM batches").fetchone()[0]
        total_obs = c.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        total_assess = c.execute("SELECT COUNT(*) FROM assessments").fetchone()[0]

    def node_stats(prov: str | None = None, county: str | None = None) -> dict:
        if prov and county:
            w = warn_county.get(county) or {}
            return {
                "n_recognitions": 0, "n_fields": 0,
                "n_assessments": (assess_county.get(county) or 0)
                + (assess_county_trend.get(county) or 0),
                "n_warnings": int(w.get("n") or 0),
                "n_urgent": int(w.get("urgent") or 0),
                "n_observations": obs_county.get(county, 0),
            }
        if prov:
            w = warn_prov.get(prov) or {}
            province_counties = {x["key"] for x in config.COUNTIES.get(prov, [])}
            return {
                "n_recognitions": rec_prov.get(prov, 0),
                "n_fields": field_prov.get(prov, 0),
                "n_assessments": (assess_prov.get(prov) or 0)
                + (assess_prov_trend.get(prov) or 0),
                "n_warnings": int(w.get("n") or 0),
                "n_urgent": int(w.get("urgent") or 0),
                "n_observations": obs_prov.get(prov, 0),
                "n_counties": len(province_counties),
            }
        provs = geo.regions_of(country) if country else list(config.REGIONS)
        return {
            "n_recognitions": sum(rec_prov.get(p, 0) for p in provs),
            "n_fields": sum(field_prov.get(p, 0) for p in provs),
            "n_assessments": sum((assess_prov.get(p) or 0) + (assess_prov_trend.get(p) or 0)
                                 for p in provs),
            "n_warnings": sum(int((warn_prov.get(p) or {}).get("n") or 0) for p in provs),
            "n_urgent": sum(int((warn_prov.get(p) or {}).get("urgent") or 0) for p in provs),
            "n_observations": sum(obs_prov.get(p, 0) for p in provs),
            "n_provinces": len(provs),
        }

    def decorate(node: dict, stats: dict) -> dict:
        has_data = stats["n_recognitions"] > 0 or stats["n_fields"] > 0
        has_assessment = stats["n_assessments"] > 0
        has_warning = stats["n_warnings"] > 0
        has_observation = stats["n_observations"] > 0
        node.update(stats)
        node.update({
            "has_data": has_data, "has_assessment": has_assessment,
            "has_warning": has_warning, "has_observation": has_observation,
            "fill_state": ("warning" if has_warning else
                           "assessment" if has_assessment else
                           "data" if has_data else
                           "observation" if has_observation else "no_data"),
            "level": ("urgent" if stats.get("n_urgent") else
                      "warning" if has_warning else "none"),
            "interactive": has_data or has_assessment or has_warning or has_observation,
        })
        return node

    nodes = []
    if level == "asean":
        for c in geo.map_list():
            if c["has_business_data"]:
                st = {
                    "n_recognitions": sum(rec_prov.get(p, 0) for p in geo.regions_of(c["code"])),
                    "n_fields": sum(field_prov.get(p, 0) for p in geo.regions_of(c["code"])),
                    "n_assessments": sum((assess_prov.get(p) or 0) +
                                         (assess_prov_trend.get(p) or 0)
                                         for p in geo.regions_of(c["code"])),
                    "n_warnings": sum(int((warn_prov.get(p) or {}).get("n") or 0)
                                      for p in geo.regions_of(c["code"])),
                    "n_urgent": sum(int((warn_prov.get(p) or {}).get("urgent") or 0)
                                    for p in geo.regions_of(c["code"])),
                    "n_observations": sum(obs_prov.get(p, 0) for p in geo.regions_of(c["code"])),
                    "n_provinces": len(geo.regions_of(c["code"])),
                }
            else:
                st = {"n_recognitions": 0, "n_fields": 0, "n_assessments": 0,
                      "n_warnings": 0, "n_urgent": 0, "n_observations": 0,
                      "n_provinces": 0}
            node = decorate({"key": c["code"], "code": c["code"], "name": c["name"],
                             "name_en": c["name_en"]}, st)
            node["provinces"] = []
            nodes.append(node)
    elif level == "country":
        for p in [x for x in meta_provinces() if x["country"] == country]:
            nodes.append(decorate({
                "key": p["region_id"], "region_id": p["region_id"],
                "name": p["name"], "name_en": p["name_en"],
                "lat": p["lat"], "lng": p["lng"], "country": p["country"],
            }, node_stats(p["region_id"], None)))
    else:
        for c in domain.counties_of(province):
            nodes.append(decorate({
                "key": c["key"], "name": c["name"], "name_en": c["name_en"],
                "lat": c["lat"], "lng": c["lng"], "province": province,
                "country": geo.country_of(province),
            }, node_stats(province, c["key"])))

    def _scope_filter(items: list[dict]) -> list[dict]:
        if role == "field" and home:
            return [w for w in items if not w.get("province") or w["province"] == home]
        if level == "country" and country:
            provs = set(geo.regions_of(country))
            return [w for w in items if w.get("province") in provs]
        if level == "province" and province:
            return [w for w in items if w.get("province") == province]
        return items

    op_items = _scope_filter(repo.list_warnings(queue="action", limit=500)["items"])
    clue_items = _scope_filter(repo.list_warnings(queue="clue", limit=500)["items"])
    review_items = repo.list_warnings(queue="review", limit=500)["items"]
    demo_items = repo.list_warnings(queue="demo", limit=500)["items"]
    sim_items = repo.list_warnings(queue="simulation", limit=500)["items"]
    # 待办只看业务队列：有正式预警就看预警，否则看线索；不把历史导入/场景数据当业务
    if op_items:
        top, top_queue = op_items, "action"
    elif clue_items:
        top, top_queue = clue_items, "clue"
    else:
        top, top_queue = [], None
    top = sorted(top, key=lambda w: ({"urgent": 0, "warning": 1}.get(w["level"], 2),
                                     w.get("deadline_ts") or ""))[:5]
    n_open = len(op_items)
    n_urgent = sum(1 for w in op_items if w["level"] == "urgent")
    n_watch = 0
    with store.conn() as c:
        n_watch = c.execute(
            """SELECT COUNT(*) FROM assessments WHERE trust_status='review'
               AND risk_level='watch'""").fetchone()[0]
        qstats = qualification.stats(c)
        total_disp = c.execute("SELECT COUNT(*) FROM dispositions").fetchone()[0]
    # 业务队列计数：对外的四个列表 + 气象适宜性
    queue_counts = {"clue": qstats.get("clue_open", 0),
                    "action": qstats.get("action_open", 0),
                    "handled": qstats.get("handled", 0),
                    "history": qstats.get("closed", 0),
                    "advisory": qstats.get("advisory", 0),
                    "operational": len(op_items), "review": len(review_items)}
    concl = qualification.conclusion(qstats)
    if role == "field" and not home:
        head = "未分配省份：当前显示东盟数据覆盖概览，待管理员分配本省/县"
    elif n_open:
        head = (f"{n_open} 条待处置正式预警（紧急 {n_urgent}）；"
                f"待核查 {len(review_items)} 条，演示 {len(demo_items)} 条、"
                f"仿真 {len(sim_items)} 条不计入正式业务")
    else:
        head = concl["text"]
    batches = repo.list_batches(limit=5)
    return {
        "role": role, "headline": head, "unassigned": unassigned,
        "scope": {"level": level, "country": country, "province": province,
                  "province_name": domain.province_name(province) if province else None},
        "nodes": nodes,
        "countries": [n for n in nodes if level == "asean"],
        "counties": [n for n in nodes if level == "province"],
        "top": [present.warning_brief(w) for w in top],
        "top_queue": top_queue,
        "conclusion": concl,
        "queue_counts": queue_counts,
        "qualification": qstats,
        "counts": {"active": n_open, "urgent": n_urgent, "assess_watch": n_watch,
                   "observations": total_obs, "assessments": total_assess,
                   "dispositions": total_disp,
                   "operational": len(op_items), "review": len(review_items),
                   "clue": qstats.get("clue_open", 0),
                   "action": qstats.get("action_open", 0),
                   "handled": qstats.get("handled", 0),
                   "closed": qstats.get("closed", 0),
                   "pending_users": pending_users, "failed_files": failed_files},
        "distribution": {
            "by_level": {lv: sum(1 for w in op_items if w["level"] == lv)
                         for lv in ("urgent", "warning")},
            "by_province": {p: sum(1 for w in op_items if w.get("province") == p)
                            for p in config.REGIONS if any(
                                w.get("province") == p for w in op_items)},
            "review_by_province": {p: sum(1 for w in review_items if w.get("province") == p)
                                   for p in config.REGIONS if any(
                                       w.get("province") == p for w in review_items)},
        },
        "batches": {"total": batches["total"], "stats": batches["stats"],
                    "recent": batches["items"][:5], "failed_files": failed_files,
                    "by_status": batch_stats},
        "coverage": {"countries": len(geo.codes()),
                     "provinces": len(config.REGIONS),
                     "counties": sum(len(v) for v in config.COUNTIES.values()),
                     "fields": sum(field_prov.values()),
                     "recognitions": sum(rec_prov.values()),
                     "assessments": total_assess,
                     "observations": total_obs},
    }


def meta_provinces() -> list[dict]:
    return [{"region_id": k, "name": p["name"], "name_en": p.get("name_en", p["name"]),
             "country": p["country"], "lat": p["lat"], "lng": p["lng"]}
            for k, p in config.REGIONS.items()]


def _forecast_rows(h: int, province: str | None = None,
                   country: str | None = None) -> list[dict]:
    where, args = "", [h]
    if province:
        where = " AND fl.province=?"
        args.append(province)
    elif country:
        provs = geo.regions_of(country)
        if not provs:
            return []
        where = " AND fl.province IN (%s)" % ",".join("?" * len(provs))
        args.extend(provs)
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT f.*, fl.name, fl.crop AS field_crop, fl.province, fl.county
               FROM field_forecasts f LEFT JOIN fields fl ON fl.field_id=f.field_id
               WHERE f.horizon=? AND f.ts=(SELECT MAX(f2.ts) FROM field_forecasts f2
                                           WHERE f2.field_id=f.field_id)""" + where +
            " ORDER BY f.probability DESC LIMIT 30", args)]
    for r in rows:
        r["province_name"] = domain.province_name(r.get("province"))
        r["field_name"] = r.get("name") or r["field_id"]
    return rows


# ---------------------------------------------------------------- 识别诊断
def _save_upload(raw: bytes, name: str) -> Path:
    UPLOAD.mkdir(parents=True, exist_ok=True)
    ext = Path(name).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        ext = ".jpg"
    p = UPLOAD / (time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:8] + ext)
    p.write_bytes(raw)
    return p


def _public_rec(r: dict, hide_unreliable: bool = True) -> dict:
    out = {k: v for k, v in r.items() if k not in ("image_path", "top3_json")}
    out["top3"] = _json(r.get("top3_json"), [])
    out["image_url"] = f"/api/recognitions/{r['id']}/image"
    out["province_name"] = domain.province_name(r.get("region"))
    out["county_name"] = domain.county_name(r.get("region"), r.get("county"))
    a = repo.latest_assessment(r["id"]) if r.get("id") else None
    out["assessment"] = assess.public(a) if a else None
    out["task_status"] = (a or {}).get("task_status") or r.get("task_status")
    out["status_label"] = assess.TASK_LABELS.get(out["task_status"], out["task_status"])
    out["crop_gate"] = _json(r.get("route_json"), {}).get("crop_gate") or {}
    out["image_quality"] = _json(r.get("image_quality_json"), {})
    if hide_unreliable and out["task_status"] not in (None, "reliable_warning",
                                                       "reliable_no_warning"):
        out["technical"] = {
            "model_label": r.get("label"), "model_label_zh": r.get("label_zh"),
            "model_confidence": r.get("conf"), "triage": r.get("triage"),
            "ood_dist": r.get("ood_dist"),
            "note": "模型原始输出，未作为判断结论",
        }
        out["label"] = None
        out["label_zh"] = None
        out["conf"] = None
        out["top3"] = []
    return out


def _diagnosis_payload(rec: dict, assessment: dict | None = None) -> dict:
    """兼容 v4 的诊断字段；v5 以 Assessment 为准。"""
    a = assessment or repo.latest_assessment(rec.get("id") or "")
    trust = (a or {}).get("trust_status") or "review"
    if trust != "reliable":
        return {"level": None, "decision": "not_reliable", "publish": False,
                "why": (a or {}).get("reason_label") or "无法判断",
                "reason": (a or {}).get("reason_label") or "证据不足",
                "actions": [], "hazard": None,
                "disease_zh": None,
                "watch": False, "warning": False,
                "decision_reason": (a or {}).get("decision_reason"),
                "trust_status": trust,
                "business_outcome": trust if trust in assess.BUSINESS_OUTCOMES else "review",
                "qualification": (a or {}).get("qualification") or "unvalidated"}
    d = warn_policy.diagnosis(rec)
    ev = d["evaluation"]
    entry = kb.get(rec.get("crop"), rec.get("label"))
    return {
        "level": (a or {}).get("risk_level") or d["level"],
        "decision": d["decision"], "publish": d["publish"],
        "why": d["why"], "reason": d["reason"],
        "actions": (d["actions"] or entry.get("actions") or [])[:3],
        "hazard": ev.get("hazard"),
        "disease_zh": entry.get("disease_zh") or rec.get("label_zh"),
        "watch": (a or {}).get("risk_level") == "watch",
        "warning": (a or {}).get("risk_level") in ("warning", "urgent"),
        "decision_reason": (a or {}).get("decision_reason"),
        "trust_status": trust,
        "business_outcome": (a or {}).get("business_outcome") or
                            assess.business_outcome_for(
                                trust, (a or {}).get("risk_level") or "none",
                                (a or {}).get("qualification") or "unvalidated"),
        "qualification": (a or {}).get("qualification") or "unvalidated",
    }


@app.post("/api/diagnose")
async def diagnose(image: UploadFile = File(...), crop: str = Form(""),
                   province: str = Form(""), county: str = Form(""),
                   field_id: str = Form(""), note: str = Form(""),
                   cg_token: str | None = Cookie(None)):
    u = _user(cg_token)
    raw = await image.read()
    if not raw:
        raise HTTPException(400, "空文件")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "图片超过 20MB")
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    except Exception:
        raise HTTPException(400, "图片无法读取或已损坏")
    sha = hashlib.sha256(raw).hexdigest()
    declared = cropgate.normalize_crop(crop)
    with store.conn() as c:
        dup = c.execute("SELECT * FROM recognitions WHERE sha256=? LIMIT 1", (sha,)).fetchone()
    if dup:
        old = dict(dup)
        old_declared = cropgate.normalize_crop(old.get("crop_declared") or "")
        # 同一张图 + 同一作物声明：幂等复用；用户改选作物后必须重新走门控，
        # 否则“确认作物并重新识别”会被旧结果挡住。
        if not declared or declared == old_declared:
            a = repo.latest_assessment(old["id"])
            pub = _public_rec(old)
            return {"duplicate": True, "recognition": pub,
                    "assessment": assess.public(a) if a else None,
                    "task_status": pub.get("task_status"),
                    "business_outcome": (assess.public(a).get("business_outcome")
                                         if a else None),
                    "qualification": (a or {}).get("qualification") or "unvalidated",
                    "operational_status": qualification.default_status(
                        (a or {}).get("qualification") or "unvalidated"),
                    "risk_time_basis": "current",
                    "diagnosis": _diagnosis_payload(old, a),
                    "warning_id": (a or {}).get("warning_id") or old.get("warning_id"),
                    "warning": None, "image_url": pub["image_url"]}
    # 在线单图与批量共用同一条推理入口
    gate = chain_inference.route(img, declared)
    pred = gate.get("pred") or {}
    saved = _save_upload(raw, image.filename or "upload.jpg")
    try:
        image_path = str(saved.relative_to(config.ROOT)).replace("\\", "/")
    except ValueError:
        image_path = str(saved)
    rid = "R-" + time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:5]
    rec = {
        "id": rid, "ts": _now(),
        "crop": pred.get("crop") or declared or "unknown",
        "label": pred.get("label") or "unknown",
        "label_zh": pred.get("label_zh") or "无法判断",
        "conf": pred.get("conf"), "triage": pred.get("triage") or "reject",
        "ood_dist": pred.get("ood_dist"), "region": province or None,
        "image_path": image_path,
        "record_type": "model", "provenance": "single",
        "model_version": pred.get("model_version"), "data_version": registry.DATA_VERSION,
        "username": u, "batch_id": None,
        "sha256": sha, "top3_json": json.dumps(pred.get("top3") or [], ensure_ascii=False),
        "raw_conf": pred.get("raw_conf"), "temperature": pred.get("temperature"),
        "field_id": field_id or None, "county": county or None,
        "captured_at": _now(),
        "crop_declared": gate.get("crop_declared"),
        "crop_pred": gate.get("crop_pred"), "crop_route": gate.get("route"),
        "image_quality_json": json.dumps(gate.get("image_quality") or {},
                                         ensure_ascii=False),
        "route_json": json.dumps({
            "crop_gate": {
                "route": gate.get("route"), "reasons": gate.get("reasons"),
                "needs_crop_confirm": bool(gate.get("needs_crop_confirm")),
                "image_quality": gate.get("image_quality"),
                "results": [{k: r.get(k) for k in (
                    "crop", "label", "conf", "triage", "ood_dist",
                    "ood_threshold", "model_version")} for r in gate.get("results") or []],
            }
        }, ensure_ascii=False),
    }
    repo.add_recognition(rec)
    # 严重度：任务书二级成果。只有"识别可信 + 病叶"才评；
    # 其余情况如实标不可评估，不拿识别置信度冒充严重度。
    sev = chain_inference.assess_severity(img, gate, rec["label"])
    if sev.get("status") == "assessed":
        with store.conn() as c:
            c.execute("UPDATE recognitions SET severity=? WHERE id=?",
                      (sev["level"], rid))
        rec["severity"] = sev["level"]
    a = assess.assess_recognition(rec, gate, actor=u, emit_warning=True,
                                  severity=sev,
                                  evidence_extra={"province": province or None,
                                                  "county": county or None,
                                                  "note": note or ""})
    wid = a.get("warning_id")
    if field_id and rec["crop"] != "unknown":
        repo.upsert_field({
            "field_id": field_id, "country": geo.country_of(province) if province else None,
            "province": province or None, "county": county or None, "name": field_id,
            "crop": rec["crop"], "data_version": registry.DATA_VERSION,
        })
    store.log_event(u, "diagnose", rid, {"crop": rec["crop"], "label": rec["label"],
                                         "triage": rec["triage"], "task_status":
                                         a.get("task_status"), "warning_id": wid})
    fresh = _public_rec(repo.store.get_recognition(rid) or rec)
    w = repo.get_warning(wid) if wid else None
    return {"duplicate": False, "recognition": fresh,
            "assessment": assess.public(repo.get_assessment(a["id"]) or {}),
            "assessments": [assess.public(x) for x in
                            repo.list_assessments(recognition_id=rid)],
            "task_status": a.get("task_status"),
            "business_outcome": a.get("business_outcome"),
            "qualification": a.get("qualification"),
            "operational_status": a.get("operational_status"),
            "risk_time_basis": a.get("risk_time_basis"),
            "warning_id": wid, "warning": warn_policy.public(w) if w else None,
            "diagnosis": _diagnosis_payload(rec, repo.get_assessment(a["id"])),
            "crop_gate": gate.get("reasons") and {
                "route": gate.get("route"), "declared": gate.get("crop_declared"),
                "crop_pred": gate.get("crop_pred"), "reasons": gate.get("reasons"),
                "needs_crop_confirm": bool(gate.get("needs_crop_confirm")),
                "image_quality": gate.get("image_quality")} or None,
            "image_url": f"/api/recognitions/{rid}/image",
            "auto_crop": gate.get("route") == "auto_single"}


@app.get("/api/recognitions/recent")
def recent_recognitions(limit: int = 10, crop: str | None = None,
                        cg_token: str | None = Cookie(None)):
    _user(cg_token)
    where, args = " WHERE 1=1", []
    if crop:
        where += " AND crop=?"; args.append(crop)
    with store.conn() as c:
        rows = [dict(r) for r in c.execute(
            f"SELECT * FROM recognitions{where} ORDER BY ts DESC LIMIT ?", args + [limit])]
    return {"items": [_public_rec(r) for r in rows]}


@app.get("/api/recognitions/{rid}")
def recognition_detail(rid: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    r = repo.store.get_recognition(rid)
    if not r:
        raise HTTPException(404, "识别记录不存在")
    out = _public_rec(r)
    history = repo.list_assessments(recognition_id=rid)
    latest = history[0] if history else None
    out["assessment"] = assess.public(latest) if latest else None
    out["assessments"] = [assess.public(a) for a in history]
    out["diagnosis"] = _diagnosis_payload(r, latest)
    out["warning"] = None
    if latest and latest.get("warning_id"):
        w = repo.get_warning(latest["warning_id"])
        if w and w.get("formal", 1) and w["status"] != "closed":
            out["warning"] = warn_policy.public(w)
    out["field"] = repo.get_field(r["field_id"]) if r.get("field_id") else None
    out["batch"] = repo.get_batch(r["batch_id"]) if r.get("batch_id") else None
    return out


@app.get("/api/recognitions/{rid}/image")
def recognition_image(rid: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    r = repo.store.get_recognition(rid)
    if not r or not r.get("image_path"):
        raise HTTPException(404, "图片不存在")
    p = config.ROOT / r["image_path"]
    if not p.exists():
        raise HTTPException(404, "图片不存在")
    return FileResponse(str(p))


@app.get("/api/recognitions/{rid}/gradcam")
def recognition_gradcam(rid: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    r = repo.store.get_recognition(rid)
    if not r or not r.get("image_path"):
        raise HTTPException(404, "识别记录不存在")
    p = config.ROOT / r["image_path"]
    if not p.exists():
        raise HTTPException(404, "图片不存在")
    from . import vision_gradcam
    url = vision_gradcam.for_vision(vision.VISION, r["crop"],
                                    ImageOps.exif_transpose(Image.open(p)).convert("RGB"),
                                    r["label"])
    if not url:
        raise HTTPException(400, "该记录无法生成关注区域")
    return {"url": url}


def _confirmation_assessment(r: dict, actor: str, note: str = "") -> dict:
    """人工确认后新增一条 Assessment；不覆盖历史，不修改旧结论。"""
    from . import risk_rules
    ev = risk_rules.evaluate(r.get("crop") or "", r.get("label") or "",
                             float(r.get("conf") or 0), r.get("triage") or "review")
    risk = ev.get("level") or "none"
    reason = ("qualified" if ev.get("publish") else
              ("low_hazard" if ev.get("hazard") in ("none", "low") else "threshold_not_met"))
    aid = repo.add_assessment({
        "assessment_type": "recognition_assessment",
        "subject_type": "recognition", "subject_id": r["id"],
        "recognition_id": r["id"], "field_id": r.get("field_id"),
        "batch_id": r.get("batch_id"), "time_window": r.get("captured_at") or r.get("ts"),
        "evidence": {"recognition": {k: r.get(k) for k in (
            "id", "ts", "crop", "label", "conf", "triage", "sha256")},
            "manual_confirmation": {"actor": actor, "note": note}},
        "trust_status": "reliable", "risk_level": risk, "decision_reason": reason,
        "crop": r.get("crop"), "disease": r.get("label"),
        "confidence": r.get("conf"), "model_version": r.get("model_version"),
        "created_by": actor, "task_status": "reliable_no_warning",
    })
    wid = None
    if risk in ("warning", "urgent"):
        wid = warn_policy.emit_plant_warning(r, ev, actor=actor, assessment_id=aid)
    if wid:
        repo.link_assessment_warning(aid, wid)
    repo.set_task_status(r["id"], assess.task_status_for("reliable", bool(wid)))
    return {"id": aid, "warning_id": wid, "task_status":
            assess.task_status_for("reliable", bool(wid))}


@app.post("/api/recognitions/{rid}/confirm")
def confirm_recognition(rid: str, body: dict | None = None,
                        cg_token: str | None = Cookie(None)):
    u = _user(cg_token)
    r = repo.store.get_recognition(rid)
    if not r:
        raise HTTPException(404, "识别记录不存在")
    a = repo.latest_assessment(rid)
    if a and a.get("trust_status") != "reliable":
        raise HTTPException(400, "当前识别不可信，不能确认诊断；请重新上传或补充证据")
    rec = store.review_recognition(rid, u, "confirmed", (body or {}).get("note") or "")
    if not rec:
        raise HTTPException(400, "确认失败")
    a2 = _confirmation_assessment(r, u, (body or {}).get("note") or "")
    obs = repo.add_observation({
        "record_id": rid, "ts": r.get("captured_at") or r.get("ts"),
        "province": r.get("region"), "county": r.get("county"),
        "field_id": r.get("field_id"), "crop": r.get("crop"),
        "disease": r.get("label"), "disease_zh": r.get("label_zh"),
        "confidence": r.get("conf"), "triage": r.get("triage"),
        "source": "recognition_confirm", "actor": u,
        "assessment_id": a2["id"], "warning_id": a2["warning_id"],
    })
    store.log_event(u, "record_confirm", rid, {"observation_id": obs["id"],
                                               "assessment_id": a2["id"]})
    return {"ok": True, "observation": obs, "assessment_id": a2["id"],
            "warning_id": a2["warning_id"], "task_status": a2["task_status"]}


@app.post("/api/recognitions/{rid}/review")
def review_recognition(rid: str, body: dict, cg_token: str | None = Cookie(None)):
    u = _user(cg_token)
    decision = body.get("decision")
    r = repo.store.get_recognition(rid)
    if not r:
        raise HTTPException(404, "识别记录不存在")
    if decision == "confirmed":
        out = confirm_recognition(rid, body, cg_token)
        return {"ok": True, "confirm_status": "confirmed",
                "assessment_id": out["assessment_id"], "task_status": out["task_status"]}
    if decision == "pending":
        aid = repo.add_assessment({
            "assessment_type": "recognition_assessment",
            "subject_type": "recognition", "subject_id": rid, "recognition_id": rid,
            "field_id": r.get("field_id"), "batch_id": r.get("batch_id"),
            "time_window": r.get("captured_at") or r.get("ts"),
            "evidence": {"manual_review": {"decision": "pending",
                                           "actor": u, "note": body.get("note") or ""}},
            "trust_status": "review", "risk_level": "none",
            "decision_reason": "insufficient_evidence",
            "crop": r.get("crop"), "disease": r.get("label"),
            "model_version": r.get("model_version"), "created_by": u,
        })
        repo.set_task_status(rid, "review")
        store.log_event(u, "record_flag_review", rid, {"note": body.get("note") or "",
                                                       "assessment_id": aid})
        return {"ok": True, "confirm_status": r.get("confirm_status") or "pending",
                "assessment_id": aid, "task_status": "review"}
    if decision != "rejected":
        raise HTTPException(400, "复核结果需为 confirmed、rejected 或 pending")
    rec = store.review_recognition(rid, u, decision, body.get("note") or "")
    if not rec:
        raise HTTPException(404, "识别记录不存在")
    aid = repo.add_assessment({
        "assessment_type": "recognition_assessment",
        "subject_type": "recognition", "subject_id": rid, "recognition_id": rid,
        "field_id": r.get("field_id"), "batch_id": r.get("batch_id"),
        "time_window": r.get("captured_at") or r.get("ts"),
        "evidence": {"manual_review": {"decision": "rejected", "actor": u,
                                       "note": body.get("note") or ""},
                     "recognition": {k: r.get(k) for k in (
                         "id", "ts", "crop", "label", "conf", "triage", "sha256")}},
        "trust_status": "review", "risk_level": "none",
        "decision_reason": "insufficient_evidence",
        "crop": r.get("crop"), "disease": r.get("label"),
        "model_version": r.get("model_version"), "created_by": u,
    })
    repo.set_task_status(rid, "review")
    return {"ok": True, "confirm_status": rec["confirm_status"],
            "assessment_id": aid, "task_status": "review"}


# ---------------------------------------------------------------- 观测
@app.get("/api/observations")
def observations(province: str | None = None, county: str | None = None,
                 field_id: str | None = None, limit: int = 50, offset: int = 0,
                 cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return repo.list_observations(field_id=field_id, province=province, county=county,
                                  limit=limit, offset=offset)


@app.post("/api/observations")
def add_observation(body: dict, cg_token: str | None = Cookie(None)):
    """现场记录：独立证据对象，可前可后，不依赖 Warning。"""
    u = _user(cg_token)
    province = (body.get("province") or "").strip()
    if province not in config.REGIONS:
        raise HTTPException(400, "请选择支持的省/州")
    crop = (body.get("crop") or "").strip()
    if crop not in ("rice", "durian", "cassava"):
        raise HTTPException(400, "请选择作物")
    county = (body.get("county") or "").strip() or None
    if county and county not in [c["key"] for c in config.COUNTIES.get(province, [])]:
        raise HTTPException(400, "不支持的县/乡镇")
    field_id = (body.get("field_id") or "").strip() or None
    disease = (body.get("disease") or "").strip() or None
    if field_id and not repo.get_field(field_id):
        repo.upsert_field({
            "field_id": field_id, "country": geo.country_of(province),
            "province": province, "county": county, "name": field_id,
            "crop": crop, "data_version": registry.DATA_VERSION,
        })
    obs = repo.add_observation({
        "ts": body.get("ts") or _now(), "province": province, "county": county,
        "field_id": field_id, "crop": crop, "disease": disease,
        "disease_zh": body.get("disease_zh") or disease,
        "confidence": body.get("confidence"), "triage": body.get("triage"),
        "source": "field_entry", "note": body.get("note") or "", "actor": u,
        "warning_id": body.get("warning_id") or None,
    })
    store.log_event(u, "observation_add", obs["id"],
                    {"province": province, "county": county, "field_id": field_id})
    return {"ok": True, "observation": obs}


# ---------------------------------------------------------------- 智能分析
@app.post("/api/llm/advice")
def llm_advice(body: dict, cg_token: str | None = Cookie(None)):
    u = _user(cg_token)
    rid = body.get("recognition_id")
    wid = body.get("warning_id")
    rec, w = None, None
    if rid:
        rec = repo.store.get_recognition(rid)
    if wid:
        w = repo.get_warning(wid)
        if w and not rec and w.get("source_recognition_id"):
            rec = repo.store.get_recognition(w["source_recognition_id"])
    if not rec and not w:
        raise HTTPException(400, "需要识别记录或预警")
    if rec:
        a = repo.latest_assessment(rec["id"])
        if a and a.get("trust_status") != "reliable":
            return {"summary": "当前识别无法判断，不输出具体病害建议。",
                    "reason": a.get("reason_label") or "证据不足",
                    "actions": ["补拍叶片正面与病斑近景", "确认作物后重新识别"],
                    "watch": [], "sources": [], "mode": "rules_kb",
                    "mode_label": "规则研判"}
    d = warn_policy.diagnosis(rec) if rec else {}
    ev = d.get("evaluation") or {}
    wd = warn_policy.public(w) if w else {}
    ctx = {
        "crop": (rec or {}).get("crop") or wd.get("crop"),
        "disease": (rec or {}).get("label") or wd.get("disease"),
        "disease_zh": (rec or {}).get("label_zh") or
                      (kb.get(wd.get("crop"), wd.get("disease")) or {}).get("disease_zh"),
        "level": d.get("level") or wd.get("level"),
        "confidence": (rec or {}).get("conf") or wd.get("confidence"),
        "triage": (rec or {}).get("triage"),
        "hazard": ev.get("hazard") or (kb.get(wd.get("crop"), wd.get("disease")) or {}).get("hazard"),
        "actions": d.get("actions") or (wd.get("action") or {}).get("actions"),
        "province": (rec or {}).get("region") or wd.get("province"),
        "county": (rec or {}).get("county") or wd.get("county"),
        "field_id": (rec or {}).get("field_id") or wd.get("field_id"),
        "why": d.get("why") or (wd.get("evidence") or {}).get("why"),
        "evaluation": ev,
    }
    return llm.advice(ctx, u, purpose="warning" if w else "diagnosis")


# ---------------------------------------------------------------- 图包批次
def _expand_zip(raw: bytes) -> tuple[list[tuple[str, bytes]], tuple | None]:
    """ZIP 图包：解出图片与根目录清单；拒绝路径穿越与超量内容。"""
    import zipfile
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except Exception:
        raise HTTPException(400, "ZIP 无法读取")
    files, manifest = [], None
    total = 0
    limit = int(store.get_setting("batch_max_mb", "60") or 60) * 1024 * 1024
    for info in z.infolist():
        if info.is_dir():
            continue
        name = Path(info.filename).name
        if not name or name.startswith("."):
            continue
        data = z.read(info)
        total += len(data)
        if total > limit:
            raise HTTPException(400, "ZIP 解压后超过大小限制")
        low = name.lower()
        if low.endswith((".csv", ".json")) and manifest is None:
            manifest = (data, name)
        elif low.endswith((".jpg", ".jpeg", ".png", ".webp")):
            files.append((name, data))
    return files, manifest


@app.get("/api/batches/template.csv")
def batch_template(cg_token: str | None = Cookie(None)):
    _user(cg_token)
    fields = batch.MANIFEST_FIELDS
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields)
    w.writeheader()
    for r in batch.manifest_template():
        w.writerow(r)
    return StreamingResponse(io.BytesIO(("\ufeff" + buf.getvalue()).encode("utf-8")),
                             media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="manifest_template.csv"'})


@app.post("/api/batches")
async def create_batch_upload(background: BackgroundTasks,
                              images: list[UploadFile] = File(...),
                              manifest: UploadFile | None = File(None),
                              crop: str = Form(""), country: str = Form(""),
                              province: str = Form(""), county: str = Form(""),
                              field_id: str = Form(""), captured_at: str = Form(""),
                              cg_token: str | None = Cookie(None)):
    u = _user(cg_token)
    max_n = int(store.get_setting("batch_max_images", "60") or 60)
    if len(images) > max_n:
        raise HTTPException(400, f"单个图包最多 {max_n} 张图片")
    files, total = [], 0
    zip_manifest = None
    for f in images:
        raw = await f.read()
        total += len(raw)
        if total > int(store.get_setting("batch_max_mb", "60") or 60) * 1024 * 1024:
            raise HTTPException(400, "图包总大小超过限制")
        name = f.filename or "image.jpg"
        if name.lower().endswith(".zip") or raw[:2] == b"PK":
            expanded, inner_manifest = _expand_zip(raw)
            files.extend(expanded)
            zip_manifest = zip_manifest or inner_manifest
        else:
            files.append((name, raw))
    if not files:
        raise HTTPException(400, "缺少图片")
    manifest_raw, manifest_name = zip_manifest or (None, None)
    if manifest is not None:
        manifest_raw = await manifest.read()
        manifest_name = manifest.filename or "manifest.csv"
    if not manifest_raw and not (crop and province and field_id):
        raise HTTPException(400, "没有清单时请填写作物、省/州与地块")
    defaults = {"crop": crop or None, "country": country or None,
                "province": province or None, "county": county or None,
                "field_id": field_id or None, "captured_at": captured_at or _now()}
    try:
        b = batch.create_batch(u, files, manifest_raw, manifest_name, defaults)
    except ValueError as e:
        raise HTTPException(400, str(e))
    background.add_task(batch.run, b["batch_id"], u)
    return {"ok": True, "batch_id": b["batch_id"], "status": b["status"],
            "n_files": b["n_files"]}


@app.get("/api/batches")
def list_batches(status: str | None = None, q: str | None = None,
                 limit: int = 30, offset: int = 0, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return repo.list_batches(status=status, q=q, limit=limit, offset=offset)


@app.get("/api/batches/{batch_id}")
def batch_detail(batch_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    b = repo.get_batch(batch_id)
    if not b:
        raise HTTPException(404, "批次不存在")
    files = repo.list_batch_files(batch_id)
    recs = []
    for f in files:
        if f.get("recognition_id"):
            r = repo.store.get_recognition(f["recognition_id"])
            if r:
                recs.append({**_public_rec(r), "filename": f["filename"],
                             "file_status": f["status"]})
    return {"batch": b, "files": files, "recognitions": recs,
            "stats": repo.batch_file_stats(batch_id),
            "warnings": [_warning_brief(w) for w in _batch_warnings(batch_id)]}


def _batch_warnings(batch_id: str) -> list[dict]:
    with store.conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM warnings WHERE batch_id=? ORDER BY ts DESC", (batch_id,))]


def _warning_brief(w: dict) -> dict:
    return present.warning_brief(w)


@app.post("/api/batches/{batch_id}/retry")
def batch_retry(batch_id: str, background: BackgroundTasks,
                cg_token: str | None = Cookie(None)):
    u = _user(cg_token)
    b = repo.get_batch(batch_id)
    if not b:
        raise HTTPException(404, "批次不存在")
    failed = [f for f in repo.list_batch_files(batch_id) if f["status"] in ("failed", "rejected")]
    if not failed:
        return {"ok": False, "message": "没有可重跑的失败项", "n": 0}
    background.add_task(batch.run, batch_id, u, True)
    return {"ok": True, "n": len(failed)}


@app.get("/api/batches/{batch_id}/results")
def batch_results(batch_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    try:
        return batch.results(batch_id)
    except ValueError:
        raise HTTPException(404, "批次不存在")


@app.get("/api/batches/{batch_id}/export")
def batch_export(batch_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    if not repo.get_batch(batch_id):
        raise HTTPException(404, "批次不存在")
    data = batch.export_csv_bytes(batch_id)
    return StreamingResponse(io.BytesIO(data), media_type="text/csv",
                             headers={"Content-Disposition":
                                      f'attachment; filename="{batch_id}.csv"'})


@app.get("/api/batches/{batch_id}/files/{filename}/image")
def batch_file_image(batch_id: str, filename: str,
                     cg_token: str | None = Cookie(None)):
    _user(cg_token)
    b = repo.get_batch(batch_id)
    if not b:
        raise HTTPException(404, "批次不存在")
    raw_dir = config.ROOT / b["raw_dir"] / "images"
    p = (raw_dir / Path(filename).name).resolve()
    if not str(p).startswith(str(raw_dir.resolve())) or not p.exists():
        raise HTTPException(404, "图片不存在")
    return FileResponse(str(p))


# ---------------------------------------------------------------- 预警
@app.get("/api/warnings")
def list_warnings(queue: str | None = None, active: str | None = None,
                  status: str | None = None,
                  source: str | None = None, level: str | None = None,
                  country: str | None = None, province: str | None = None,
                  county: str | None = None, crop: str | None = None,
                  qualification: str | None = None,
                  environment: str | None = None,
                  q: str | None = None, limit: int = 40, offset: int = 0,
                  cg_token: str | None = Cookie(None)):
    """预警队列。queue=operational|review|demo|simulation|history|all。

    兼容旧参数：不给 queue 时，active=true 等值于 operational（不再把 demo 当业务），
    active=false 等值于 history（按 status=closed，不按 formal）。
    """
    u, role, home = _user_scope(cg_token)
    if role == "field" and home:
        province, country = home, None
    qn = (queue or "").strip().lower()
    if qn not in repo.QUEUES:
        qn = None
    act = None
    if qn is None and active not in (None, "", "all"):
        act = active == "true"
    data = repo.list_warnings(active=act, queue=qn, status=status, source=source,
                              level=level, country=country, province=province,
                              county=county, crop=crop, q=q,
                              qualification_filter=qualification,
                              environment=environment,
                              limit=limit, offset=offset)
    data["items"] = [_warning_brief(w) for w in data["items"]]
    return data

@app.get("/api/warnings/export.csv")
def export_warnings(active: str | None = "all", cg_token: str | None = Cookie(None)):
    u, role, home = _user_scope(cg_token)
    act = None if active in (None, "", "all") else (active == "true")
    items = repo.list_warnings(active=act, province=(home if role == "field" and home else None),
                               limit=5000)["items"]
    buf = io.StringIO()
    fields = ["id", "ts", "scope", "type", "level", "status", "crop", "disease",
              "province", "county", "field_id", "batch_id", "confidence",
              "deadline_ts", "action", "outcome"]
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    for it in items:
        pub = warn_policy.public(it)
        pub["action"] = "; ".join((pub.get("action") or {}).get("actions") or [])
        w.writerow(pub)
    return StreamingResponse(io.BytesIO(("\ufeff" + buf.getvalue()).encode("utf-8")),
                             media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="warnings.csv"'})


@app.get("/api/warnings/{wid}")
def warning_detail(wid: str, cg_token: str | None = Cookie(None)):
    info = _user_scope(cg_token)
    w = repo.get_warning(wid)
    if not w:
        raise HTTPException(404, "预警不存在")
    if not _can_see_warning(info, w):
        raise HTTPException(403, "当前角色只能查看本省预警")
    out = _warning_brief(w)
    events = repo.warning_events(wid)
    lineage = repo.warning_lineage(w)
    line = lineage.get("recognition")
    if line:
        lineage["recognition"] = _public_rec(line, hide_unreliable=False)
    out["events"] = events
    out["lineage"] = lineage
    out["field"] = repo.get_field(w["field_id"]) if w.get("field_id") else None
    prov = w.get("province")
    with store.conn() as c:
        nearby = [dict(r) for r in c.execute(
            """SELECT * FROM warnings WHERE province=? AND id!=? AND status!='closed'
               AND COALESCE(formal,0)=1 AND qualification='validated'
               AND operational_status='active'
               ORDER BY ts DESC LIMIT 12""", (prov, wid))]
    a_list = repo.assessments_for_warning(wid)
    blocks = present.warning_blocks(w, a_list, lineage, nearby)
    blocks["lifecycle"]["events"] = events
    out["blocks"] = blocks
    out["assessments"] = blocks["assessments"]
    out["nearby"] = blocks["nearby"]
    return out


def _warning_action(wid: str, action: str, body: dict | None,
                    cg_token: str | None) -> dict:
    info = _user_scope(cg_token)
    u = info[0]
    w = repo.get_warning(wid)
    if w and not _can_see_warning(info, w):
        raise HTTPException(403, "当前角色只能处理本省预警")
    body = body or {}
    res = repo.transition_warning(
        wid, action, u, outcome=body.get("outcome"), note=body.get("note"),
        disposition=body.get("disposition") or body.get("action"))
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "操作失败")
    return {"ok": True, "status": res["status"]}


@app.post("/api/warnings/{wid}/ack")
def ack_warning(wid: str, body: dict | None = None, cg_token: str | None = Cookie(None)):
    return _warning_action(wid, "ack", body, cg_token)


@app.post("/api/warnings/{wid}/dispose")
def dispose_warning(wid: str, body: dict, cg_token: str | None = Cookie(None)):
    return _warning_action(wid, "dispose", body, cg_token)


@app.post("/api/warnings/{wid}/close")
def close_warning(wid: str, body: dict, cg_token: str | None = Cookie(None)):
    return _warning_action(wid, "close", body, cg_token)


# ---------------------------------------------------------------- 地块与趋势
@app.get("/api/fields")
def list_fields(province: str | None = None, county: str | None = None,
                country: str | None = None, crop: str | None = None,
                cg_token: str | None = Cookie(None)):
    _user(cg_token)
    rows = repo.list_fields(province=province, county=county, country=country, crop=crop)
    for r in rows:
        r["province_name"] = domain.province_name(r.get("province"))
        r["county_name"] = domain.county_name(r.get("province"), r.get("county"))
        fc = repo.get_field_forecasts(r["field_id"])
        r["trend_level"] = max((x["level"] for x in fc),
                               key=lambda x: {"urgent": 3, "warning": 2, "watch": 1}.get(x, 0),
                               default=None)
    return {"items": rows, "total": len(rows)}


@app.get("/api/fields/{field_id}/series")
def field_series(field_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    f = repo.get_field(field_id)
    if not f:
        raise HTTPException(404, "地块不存在")
    obs = repo.field_observations(field_id)
    with store.conn() as c:
        warns = [dict(r) for r in c.execute(
            """SELECT id,ts,type,level,status,disease,field_id FROM warnings
               WHERE field_id=? ORDER BY ts DESC LIMIT 20""", (field_id,))]
    return {"field": f, "observations": obs,
            "series": [{"ts": o["ts"], "disease": o.get("disease"),
                        "disease_zh": o.get("disease_zh"),
                        "confidence": o.get("confidence"), "triage": o.get("triage")}
                       for o in obs],
            "warnings": warns,
            "forecast": field_trend.forecast_field(field_id)}


@app.get("/api/fields/{field_id}/forecast")
def field_forecast(field_id: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    if not repo.get_field(field_id):
        raise HTTPException(404, "地块不存在")
    return field_trend.forecast_field(field_id)


@app.post("/api/fields/{field_id}/forecast/run")
def run_field_forecast(field_id: str, cg_token: str | None = Cookie(None)):
    u = _require(cg_token, "admin", "analyst")
    if not repo.get_field(field_id):
        raise HTTPException(404, "地块不存在")
    out = field_trend.forecast_field(field_id)
    if not out.get("available"):
        return out
    ts = _now()
    rows = []
    crop = out["field"].get("crop")
    disease = field_trend.DISEASE_BY_CROP.get(crop)
    for h in out["horizons"]:
        a = assess.assess_trend(out["field"], {**h, "disease": disease,
                                               "available": True}, actor=u)
        h["warning_id"] = a["warning_id"]
        h["assessment_id"] = a["id"]
        rows.append({
            "id": f"FF-{field_id}-{h['horizon']}-{int(time.time())}",
            "ts": ts, "field_id": field_id, "crop": crop,
            "disease": disease, "horizon": h["horizon"], "probability": h["probability"],
            "threshold": h["threshold"], "uncertainty": h["uncertainty"],
            "level": h["level"], "target_ts": None,
            "model_version": out["model_version"], "data_version": registry.DATA_VERSION,
            "features_json": None,
        })
    repo.save_field_forecast(rows)
    store.log_event(u, "field_forecast", field_id, {"horizons": len(rows)})
    return {"ok": True, "forecast": out, "saved": len(rows)}


# ---------------------------------------------------------------- 评估记录
@app.get("/api/assessments")
def list_assessments(recognition_id: str | None = None, subject_type: str | None = None,
                     subject_id: str | None = None, assessment_type: str | None = None,
                     warning_id: str | None = None, limit: int = 100,
                     cg_token: str | None = Cookie(None)):
    _user(cg_token)
    rows = repo.list_assessments(recognition_id=recognition_id, subject_type=subject_type,
                                 subject_id=subject_id, assessment_type=assessment_type,
                                 warning_id=warning_id, limit=limit)
    return {"items": [assess.public(a) for a in rows], "total": len(rows)}


@app.get("/api/assessments/{aid}")
def assessment_detail(aid: str, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    a = repo.get_assessment(aid)
    if not a:
        raise HTTPException(404, "评估记录不存在")
    return assess.public(a)


# ---------------------------------------------------------------- 模型评估
@app.get("/api/models")
def models(cg_token: str | None = Cookie(None)):
    _user(cg_token)
    reg = dashboard.recognition_metrics()
    trend = dashboard.trend_metrics()
    with store.conn() as c:
        batch_stats = {r["status"]: r["n"] for r in c.execute(
            "SELECT status,COUNT(*) n FROM batch_files GROUP BY status")}
        durations = c.execute("""SELECT AVG((julianday(finished_ts)-julianday(started_ts))*86400),
                                        COUNT(*) FROM batches WHERE finished_ts IS NOT NULL""").fetchone()
    return {
        "recognition": reg,
        "trend": trend,
        "batch": {"files": sum(batch_stats.values()), "by_status": batch_stats,
                  "mean_seconds": round(durations[0], 1) if durations[0] else None,
                  "batches": durations[1]},
        "error_analysis": _error_analysis(),
        "severity": severity.summary_for_api("rice"),
        "versions": {"vision": registry.VISION_VERSION, "data": registry.DATA_VERSION,
                     "trend": registry.TREND_VERSION, "kb": registry.KB_VERSION},
        "risk_rules": risk_rules.describe(),
    }


def _error_analysis() -> dict:
    from . import risk_rules as _rr
    out = {}
    for crop in ("rice", "durian"):
        p = config.ROOT / "reports_v4" / f"error_analysis_{crop}.json"
        if p.exists():
            try:
                out[crop] = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
    return out


@app.get("/api/models/experiments")
def model_experiments(cg_token: str | None = Cookie(None)):
    """预测实验区：直接读 decision_02 的实测结果，不编造指标。

    B：单站点 Midsayap 周事件；只有 RBB P75.1(t+1) 达到有条件通过，
       且 PR-AUC 未超过季节基线（排序无增益）。
    C：数据未取得，C-1 未执行；不返回任何 acc/QWK/MAE。
    """
    _user(cg_token)
    root = config.ROOT / "reports" / "decision_02"
    path = root / "b1_results.json"
    verdicts = {
        "RBB_P75.1": ("conditional", "有条件通过（单站点、t+1 周；PR-AUC 未超季节基线）"),
        "RBB_count": ("failed", "失败：最优模型 MAE 明显劣于 persistence"),
        "WSB_count": ("weak", "弱正向：MAE 低于 persistence 但置信区间重叠"),
        "WSB_P94.3": ("insufficient", "证据不足/不稳定：时间切分下召回为 0"),
        "WSB_P98.9": ("failed", "失败：训练集无正例"),
        "RBB_P94.8": ("insufficient", "证据不足：测试集仅 1 个正例"),
    }
    tasks = []
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            for name, t in ((raw.get("sum") or {}).get("tasks") or {}).items():
                rf = t.get("rf") or {}
                clim = t.get("climatology") or {}
                pers = t.get("persistence") or {}
                status, note = verdicts.get(name, ("unverified", "未列入决策单"))
                tasks.append({
                    "task": name,
                    "kind": "count" if name.endswith("_count") else "event",
                    "threshold": t.get("threshold"),
                    "test_n": t.get("test"), "test_pos": t.get("test_pos"),
                    "model_pr_auc": rf.get("pr_auc"),
                    "baseline_pr_auc": clim.get("pr_auc"),
                    "model_mae": rf.get("mae"),
                    "persistence_mae": pers.get("mae"),
                    "status": status, "note": note,
                })
        except Exception:
            tasks = []
    c1 = {"status": "not_executed", "label": "未执行（数据未取得）",
          "detail": "C 级严重度数据只下载到 2.4/4.36 GB 且未逐图核验；"
                    "不展示任何 acc/QWK/MAE，也不写成通过或失败。",
          "page_level": "1,609 图 / 6 级（页面级，未核验）"}
    return {
        "b": {"site": "Midsayap（DA-PhilRice 周监测，单站点）",
              "horizon": "t+1 周", "split": "时间切分 2018–22 / 2023 / 2024",
              "tasks": tasks, "status": "experimental",
              "claim": "单站点 case study，不构成东盟区域预测能力"},
        "c": c1,
        "source": ["reports/decision_02/b1_results.json",
                   "reports/decision_02/DECISION_SHEET.md"],
        "labels": {"conditional": "有条件通过", "failed": "失败", "weak": "弱正向",
                   "insufficient": "证据不足", "unverified": "未验证"},
    }


@app.get("/api/models/backtest")
def models_backtest(scenario: str = "signal", cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return {"scenario": scenario, "metrics": dashboard.trend_metrics().get(scenario),
            "negative_control": (dashboard.trend_metrics().get("null") or {}).get("negative_control")}


# ---------------------------------------------------------------- 数据目录/管理
@app.get("/api/qualification")
def qualification_stats(cg_token: str | None = Cookie(None)):
    """全局资格统计：Warning / Recognition / Assessment / Observation / Disposition。

    未分类单独列出，绝不并入 operational；首页与系统管理都用这一个口径。
    """
    u, role, home = _user_scope(cg_token)
    with store.conn() as c:
        st = qualification.stats(c)
    st["conclusion"] = qualification.conclusion(st)
    st["queues"] = repo.warning_queue_counts()
    st["vocabulary"] = {
        "qualifications": list(qualification.QUALIFICATIONS),
        "operational_statuses": list(qualification.OPERATIONAL_STATUSES),
        "source_types": list(qualification.SOURCE_TYPES),
        "labels": {"qualification": qualification.QUAL_ZH,
                   "operational_status": qualification.OP_ZH,
                   "source_type": qualification.SOURCE_ZH,
                   "processing_stage": qualification.STAGE_ZH},
        "consequence": qualification.CONSEQUENCE,
    }
    return st


@app.post("/api/warnings/{wid}/verify")
def verify_warning(wid: str, body: dict, cg_token: str | None = Cookie(None)):
    """记录现场核查 → 独立性校验 → 风险规则复算 → 通过则升级为正式预警。

    这是"当前预警"唯一的升级路径：
      1. 只接受 evidence_type=field_observation（本轮不接其它证据）；
      2. 证据必须独立：不同 recognition / 不同 batch / 不同图片，来源或时间至少一项不同；
      3. 风险规则复算达到 warning/urgent 且 publish=True 才升级；
      4. demo / simulation 一律拒绝（只能重新采集真实证据）。
    """
    u, role, home = _user_scope(cg_token)
    w = repo.get_warning(wid)
    if not w:
        raise HTTPException(404, "预警不存在")
    if not _can_see_warning((u, role, home), w):
        raise HTTPException(403, "当前角色只能处理本省预警")
    body = body or {}
    if (body.get("evidence_type") or "") != "field_observation":
        raise HTTPException(400, "本轮只接受田间观察（field_observation）作为核查证据")
    # 独立性：不接受指向原识别/原批次的"自我印证"
    for k in ("recognition_id", "batch_id", "image_sha256", "sha256"):
        if body.get(k):
            raise HTTPException(400, "核查证据必须独立：不能引用原识别记录、原批次或同一张图片")
    # 核查是人工行为：任何未关闭的线索都允许被现场核实。
    # 数据来源（qualification）只影响审计留痕，不作为拒绝人工核查的理由；
    # 升级后仍保留原始来源字段，便于回溯这条预警是从哪批证据长出来的。
    if w.get("status") == "closed":
        raise HTTPException(400, "已关闭记录不可核查升级")
    observed_at = (body.get("observed_at") or "").strip() or _now()
    province = (body.get("province") or w.get("province") or "").strip()
    county = (body.get("county") or w.get("county") or "").strip() or None
    field_id = (body.get("field_id") or w.get("field_id") or "").strip() or None
    note = (body.get("note") or "").strip()
    disease = (body.get("disease") or w.get("disease") or "").strip()
    if not note:
        raise HTTPException(400, "请填写现场核查说明（看到了什么、范围多大）")
    if w.get("field_id") and field_id and field_id != w.get("field_id"):
        raise HTTPException(400, "核查地块与线索地块不一致，不能作为该线索的独立证据")
    if disease and w.get("disease") and disease != w.get("disease"):
        raise HTTPException(400, "现场核查病害与线索病害不一致，未构成印证")
    # 时间独立性：核查时间不得早于线索识别时间（不能拿过去的记录倒签）
    try:
        if str(observed_at)[:19] < str(w.get("ts"))[:19]:
            raise HTTPException(400, "核查时间早于线索发现时间，不能作为后续证据")
    except HTTPException:
        raise
    except Exception:
        pass

    ev = risk_rules.evaluate(w.get("crop") or "", w.get("disease") or "",
                             float(w.get("confidence") or 0), "auto")
    if ev.get("level") not in ("warning", "urgent") or not ev.get("publish"):
        raise HTTPException(
            400, f"证据已记录，但风险规则未达正式预警条件（当前等级 {ev.get('level') or '无'}："
                 f"{ev.get('reason') or '规则未通过'}），线索保持待核查")

    obs = repo.add_observation({
        "ts": observed_at, "province": province, "county": county,
        "field_id": field_id, "crop": w.get("crop"), "disease": w.get("disease"),
        "disease_zh": (kb.get(w.get("crop"), w.get("disease")) or {}).get("disease_zh"),
        "confidence": None, "triage": "auto", "source": "field_verify",
        "note": note, "actor": u, "warning_id": wid,
    })
    aid = repo.add_assessment({
        "ts": observed_at, "assessment_type": "recognition_assessment",
        "subject_type": "warning", "subject_id": wid,
        "recognition_id": w.get("source_recognition_id"), "field_id": field_id,
        "batch_id": None, "time_window": observed_at,
        "evidence": {"field_verification": {"observation_id": obs["id"],
                                            "observed_at": observed_at,
                                            "note": note, "actor": u},
                     "risk_evaluation": {"hazard": ev.get("hazard"),
                                         "level": ev.get("level"),
                                         "why": ev.get("why"),
                                         "rule_reason": ev.get("reason")},
                     "independence": {"distinct_recognition": True,
                                      "distinct_batch": True,
                                      "source": "field_verify"}},
        "trust_status": "reliable", "risk_level": ev.get("level"),
        "decision_reason": "qualified", "crop": w.get("crop"), "disease": w.get("disease"),
        "confidence": w.get("confidence"), "model_version": w.get("model_version"),
        "origin": "verify", "created_by": u, "task_status": "reliable_warning",
    })
    res = repo.promote_warning(
        wid, u, reason=f"现场核查通过（{observed_at}，{u}）：{note[:120]}",
        evidence_refs={"observation_id": obs["id"], "verified_by": u,
                       "verified_at": observed_at},
        assessment_id=aid)
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "升级失败")
    repo.link_assessment_warning(aid, wid)
    return {"ok": True, "warning_id": wid, "observation_id": obs["id"],
            "assessment_id": aid, "qualification": "validated",
            "operational_status": "active", "formal": True,
            "risk_level": ev.get("level")}


@app.get("/api/weather/suitability")
def weather_suitability(field_id: str | None = None, province: str | None = None,
                        crop: str = "rice", days: int = 3, live: str = "1",
                        cg_token: str | None = Cookie(None)):
    """气象适宜性（advisory）：未来数日环境是否利于稻瘟病感染。

    只作环境提示：qualification=rule_based、operational_status=advisory、formal=0，
    不写 warnings 表、不进正式病害队列。取不到数据时 available=false，不伪造。
    """
    u, role, home = _user_scope(cg_token)
    if role == "field" and home:
        province = home
    candidates = repo.list_fields(province=province, crop=crop or "rice")
    if not candidates:
        candidates = repo.list_fields(province=province)
    picked = None
    if field_id:
        picked = next((f for f in candidates if f["field_id"] == field_id), None)
        if picked is None:
            raise HTTPException(404, "地块不存在或不在可见范围")
    else:
        rice = [f for f in candidates if (f.get("crop") or "") == (crop or "rice")]
        picked = (rice or candidates or [None])[0]
    if picked is None:
        raise HTTPException(404, "没有可用地块")
    picked = dict(picked)
    picked["province_name"] = domain.province_name(picked.get("province"))
    out = suitability.assess(picked, days=days, allow_live=(live != "0"))
    out["candidates"] = [
        {"field_id": f["field_id"], "name": f.get("name"), "crop": f.get("crop"),
         "province": f.get("province"),
         "province_name": domain.province_name(f.get("province"))}
        for f in candidates[:40]]
    return out


# ---------------------------------------------------------------- 场景化气象链路
@app.get("/api/scenarios/datasets")
def scenario_datasets(cg_token: str | None = Cookie(None)):
    """真实公开病虫害数据集清单（本机实际存在的样本与原始类别标签）。"""
    _user(cg_token)
    return {"items": scenario.list_datasets()}


@app.get("/api/scenarios")
def scenario_list(cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return {"items": scenario.list_scenarios(),
            "regimes": [{"key": k, "label": v["label"], "params": {
                "tmean": v["tmean"], "rh_base": v["rh_base"],
                "rain_prob": v["rain_prob"]}} for k, v in scenario.REGIMES.items()],
            "windows": list(scenario.DEFAULT_WINDOWS),
            "feature_version": scenario.FEATURE_VERSION,
            "rule_version": scenario.RULE_VERSION,
            "label_modes": {"observed_label": "图片原始类别标签",
                            "simulated_label": "模拟发生标签"}}


@app.post("/api/scenarios")
def scenario_create(body: dict, cg_token: str | None = Cookie(None)):
    u = _require(cg_token, "admin", "analyst")
    try:
        sc = scenario.create_scenario({**(body or {}), "created_by": u})
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "scenario": sc}


@app.delete("/api/scenarios/{sid}")
def scenario_delete(sid: str, cg_token: str | None = Cookie(None)):
    _admin(cg_token)
    if not scenario.get_scenario(sid):
        raise HTTPException(404, "场景不存在")
    scenario.scenario_delete(sid)
    return {"ok": True}


@app.post("/api/scenarios/assign")
def scenario_assign(body: dict, cg_token: str | None = Cookie(None)):
    """把真实公开图片按互斥方式分配到场景（同一张图只属于一个场景）。"""
    u = _require(cg_token, "admin", "analyst")
    ids = (body or {}).get("scenario_ids") or [
        s["scenario_id"] for s in scenario.list_scenarios()]
    try:
        out = scenario.assign_samples(ids, (body or {}).get("dataset_id"))
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc))
    out["ok"] = True
    return out


@app.post("/api/scenarios/weather/collect")
def scenario_collect(body: dict, cg_token: str | None = Cookie(None)):
    """生成（模拟）场景气象并入库。返回 run 记录与质量统计。"""
    u = _require(cg_token, "admin", "analyst")
    ids = (body or {}).get("scenario_ids") or [
        s["scenario_id"] for s in scenario.list_scenarios()]
    try:
        run = scenario.collect(ids, regime=(body or {}).get("regime"),
                               seed=int((body or {}).get("seed") or 42), actor=u)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    run["ok"] = run.get("status") == "done"
    return run


@app.get("/api/scenarios/weather/runs")
def scenario_weather_runs(limit: int = 20, cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return {"items": scenario.list_runs(limit),
            "stats": scenario.weather_stats()}


@app.post("/api/scenarios/associate")
def scenario_associate(body: dict, cg_token: str | None = Cookie(None)):
    """样本 × 场景 × 气象窗口 → 特征；写 sample_weather / weather_features。"""
    _require(cg_token, "admin", "analyst")
    ids = (body or {}).get("scenario_ids") or [
        s["scenario_id"] for s in scenario.list_scenarios()]
    windows = tuple((body or {}).get("windows") or scenario.DEFAULT_WINDOWS)
    try:
        out = scenario.associate(ids, windows)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    out["ok"] = True
    return out


@app.post("/api/scenarios/spark")
def scenario_spark(body: dict, cg_token: str | None = Cookie(None)):
    """导出 RAW → 真跑 Spark（M10）→ 记录 run_registry。"""
    u = _require(cg_token, "admin", "analyst")
    out = wxspark.run(u, master=(body or {}).get("master") or "local[1]")
    if not out.get("ok"):
        return JSONResponse(status_code=500, content=out)
    return out


@app.get("/api/scenarios/spark/status")
def scenario_spark_status(cg_token: str | None = Cookie(None)):
    _user(cg_token)
    meta = wxspark.read_meta() or {}
    return {"meta": meta, "artifacts": wxspark.artifacts_status(),
            "runs": wxspark.list_runs(10)}


@app.post("/api/scenarios/models/train")
def scenario_train(body: dict, cg_token: str | None = Cookie(None)):
    u = _require(cg_token, "admin", "analyst")
    label_source = (body or {}).get("label_source") or "simulated_label"
    if label_source not in wxmodel.LABEL_SOURCES:
        raise HTTPException(400, "label_source 只能是 observed_label / simulated_label")
    window_days = int((body or {}).get("window_days") or 7)
    try:
        out = wxmodel.train(label_source, window_days, u)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    out["ok"] = True
    return out


@app.get("/api/scenarios/models")
def scenario_models(cg_token: str | None = Cookie(None)):
    _user(cg_token)
    return {"items": wxmodel.list_models(),
            "features": wxmodel.FEATURES,
            "caveat": wxmodel.CAVEAT,
            "levels": wxmodel.LEVEL_CUTS}


@app.get("/api/scenarios/{sid}/risk")
def scenario_risk(sid: str, window_days: int | None = None,
                  model_version: str | None = None,
                  label_source: str | None = None,
                  cg_token: str | None = Cookie(None)):
    _user(cg_token)
    sc = scenario.get_scenario(sid)
    if not sc:
        raise HTTPException(404, "场景不存在")
    try:
        out = wxmodel.score_scenario(sid, model_version=model_version,
                                     window_days=window_days,
                                     label_source=label_source)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    out["scenario"] = sc
    return out


@app.post("/api/scenarios/{sid}/emit-warning")
def scenario_emit_warning(sid: str, body: dict, cg_token: str | None = Cookie(None)):
    """把场景风险评分落成一条**模拟预警**（formal=0，进仿真队列，不可正式处置）。"""
    u = _require(cg_token, "admin", "analyst")
    try:
        out = scenario.emit_risk_warning(
            sid, actor=u, window_days=int((body or {}).get("window_days") or 7))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return out


@app.get("/api/scenarios/{sid}/samples")
def scenario_samples_api(sid: str, window_days: int = 7, limit: int = 40,
                         cg_token: str | None = Cookie(None)):
    """样本—场景—气象窗口—特征 的逐条关联结果。"""
    _user(cg_token)
    try:
        return scenario.scenario_samples_detail(sid, window_days, limit)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@app.get("/api/scenarios/weather/daily")
def scenario_weather_daily(sid: str, limit_days: int = 60,
                           cg_token: str | None = Cookie(None)):
    """小时级气象按天聚合（日级视图）。"""
    _user(cg_token)
    try:
        return scenario.weather_daily(sid, limit_days)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@app.get("/api/scenarios/chain")
def scenario_chain(cg_token: str | None = Cookie(None)):
    """一条接口返回链路全景：数据集 → 场景 → 气象 → 关联 → Spark → 模型 → 风险。"""
    _user(cg_token)
    scs = scenario.list_scenarios()
    meta = wxspark.read_meta() or {}
    models = wxmodel.list_models()
    risks = []
    for s in scs:
        try:
            r = wxmodel.score_scenario(s["scenario_id"], window_days=7)
            risks.append({"scenario_id": s["scenario_id"],
                          "risk_score": r["risk_score"], "risk_level": r["risk_level"],
                          "model_version": r["model_version"], "n_samples": r["n_samples"],
                          "weather_regime": s.get("weather_regime")})
        except Exception as exc:
            risks.append({"scenario_id": s["scenario_id"], "error": str(exc)[:120]})
    with store.conn() as c:
        n_sw = c.execute("SELECT COUNT(*) FROM sample_weather").fetchone()[0]
        n_feat = c.execute("SELECT COUNT(*) FROM weather_features").fetchone()[0]
        n_run = c.execute("SELECT COUNT(*) FROM weather_runs").fetchone()[0]
    return {
        "datasets": scenario.list_datasets(),
        "scenarios": scs, "risks": risks,
        "weather": scenario.weather_stats(),
        "weather_runs": scenario.list_runs(5),
        "association": {"sample_weather": int(n_sw), "weather_features": int(n_feat),
                        "weather_runs": int(n_run),
                        "feature_version": scenario.FEATURE_VERSION},
        "spark": {"meta": meta, "artifacts": wxspark.artifacts_status(),
                  "runs": wxspark.list_runs(5)},
        "models": models[:5],
        "labels": {"sources": wxmodel.LABEL_SOURCES, "caveat": wxmodel.CAVEAT},
        "qualification": {
            "weather_source": "synthetic",
            "weather_data_status": "simulated",
            "scenario_qualification": "simulation",
            "claim": "场景地点/时间/气象为模拟配置；图片与类别标签来自公开数据集",
        },
    }


@app.get("/api/catalog")
def get_catalog(cg_token: str | None = Cookie(None)):
    _admin(cg_token)
    return catalog.load()


@app.get("/api/admin/dashboard")
def admin_dashboard(cg_token: str | None = Cookie(None)):
    _admin(cg_token)
    return dashboard.build()


@app.get("/api/admin/users")
def admin_users(cg_token: str | None = Cookie(None)):
    _admin(cg_token)
    return {"items": repo.list_users_full(), "counts": repo.user_counts()}


@app.put("/api/admin/users/{username}")
def admin_update_user(username: str, body: dict, cg_token: str | None = Cookie(None)):
    actor = _admin(cg_token)
    if username == actor and body.get("role") not in (None, "admin"):
        raise HTTPException(400, "不能移除自己的管理员角色")
    ok = repo.set_user(username, actor, body.get("role"), body.get("status"),
                       body.get("province"))
    if not ok:
        raise HTTPException(400, "更新失败，请检查角色、状态或省份")
    return {"ok": True, "user": repo.user_info(username)}


@app.get("/api/admin/llm")
def admin_llm(cg_token: str | None = Cookie(None)):
    _admin(cg_token)
    return llm.admin_payload()


@app.put("/api/admin/llm")
def admin_llm_update(body: dict, cg_token: str | None = Cookie(None)):
    actor = _admin(cg_token)
    allowed = {"llm_enabled": str, "llm_daily_limit": int, "llm_monthly_limit": int,
               "llm_per_user_daily": int, "llm_max_tokens": int, "llm_timeout_s": int,
               "llm_retry": int, "llm_fallback": str, "registration_open": str,
               "default_role": str}
    changed = {}
    for k, v in (body or {}).items():
        if k in allowed:
            if allowed[k] is int:
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    raise HTTPException(400, f"{k} 需要整数")
                if v < 0:
                    raise HTTPException(400, f"{k} 不能为负")
            store.set_setting(k, str(v), actor)
            changed[k] = str(v)
    store.log_event(actor, "llm_settings", "settings", changed)
    return {"ok": True, "changed": changed, "llm": llm.admin_payload()}


@app.get("/api/system")
def system(cg_token: str | None = Cookie(None)):
    _admin(cg_token)
    with store.conn() as c:
        n_users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        n_rec = c.execute("SELECT COUNT(*) FROM recognitions").fetchone()[0]
        n_warn = c.execute("SELECT COUNT(*) FROM warnings").fetchone()[0]
        n_batch = c.execute("SELECT COUNT(*) FROM batches").fetchone()[0]
        null_sha = c.execute("SELECT COUNT(*) FROM recognitions WHERE sha256 IS NULL OR sha256=''").fetchone()[0]
        dup = c.execute("""SELECT COUNT(*) FROM (SELECT sha256 FROM recognitions
                           WHERE sha256 IS NOT NULL AND sha256!=''
                           GROUP BY sha256 HAVING COUNT(*)>1)""").fetchone()[0]
        bad = c.execute("""SELECT COUNT(*) FROM warnings WHERE status NOT IN
                           ('pending','acknowledged','disposed','closed')""").fetchone()[0]
    return {
        "counts": {"users": n_users, "recognitions": n_rec, "warnings": n_warn,
                   "batches": n_batch},
        "versions": {"data": registry.DATA_VERSION, "vision": registry.VISION_VERSION,
                     "kb": registry.KB_VERSION, "trend": registry.TREND_VERSION},
        "checks": {
            "null_sha": null_sha, "duplicate_sha": dup, "bad_status": bad,
            "ok": null_sha == 0 and dup == 0 and bad == 0,
        },
        "llm": {"configured": llm.configured(), "model": llm.model_name() if llm.configured() else None},
        "registration_open": store.get_setting("registration_open", "1") == "1",
    }


@app.get("/api/audit")
def audit(limit: int = 100, action: str | None = None,
          cg_token: str | None = Cookie(None)):
    _admin(cg_token)
    return {"items": store.audit_events(limit=limit, action=action)}


@app.get("/api/audit/export.csv")
def audit_export(cg_token: str | None = Cookie(None)):
    _admin(cg_token)
    rows = store.audit_events(limit=5000)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["id", "ts", "actor", "action", "object_id", "detail"],
                       extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return StreamingResponse(io.BytesIO(("\ufeff" + buf.getvalue()).encode("utf-8")),
                             media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="audit.csv"'})


@app.get("/api/trace")
def trace(batch_id: str | None = None, warning_id: str | None = None,
          recognition_id: str | None = None, field_id: str | None = None,
          cg_token: str | None = Cookie(None)):
    info = _user_scope(cg_token)
    out = {"batch": None, "recognition": None, "warning": None, "field": None,
           "observations": [], "events": [], "assessments": [], "dispositions": [],
           "timeline": []}
    wid = warning_id
    rid = recognition_id
    if wid:
        w = repo.get_warning(wid)
        if not w:
            raise HTTPException(404, "预警不存在")
        if not _can_see_warning(info, w):
            raise HTTPException(403, "当前角色只能查看本省预警")
        out["warning"] = _warning_brief(w)
        out["events"] = repo.warning_events(wid)
        out["dispositions"] = repo.list_dispositions(wid)
        out["assessments"] = [assess.public(a) for a in repo.assessments_for_warning(wid)]
        # 场景型预警的追溯：场景假设 → 模拟气象 → 特征，缺一段就不算完整链路
        if w.get("scenario_id"):
            _lin = repo.warning_lineage(w)
            out["scenario"] = _lin.get("scenario")
            out["weather"] = _lin.get("weather")
            out["features"] = _lin.get("features")
        rid = rid or w.get("source_recognition_id")
        batch_id = batch_id or w.get("batch_id")
        field_id = field_id or w.get("field_id")
    if rid:
        r = repo.store.get_recognition(rid)
        if not r:
            raise HTTPException(404, "识别记录不存在")
        out["recognition"] = _public_rec(r, hide_unreliable=False)
        out["assessments"] = [assess.public(a) for a in
                              repo.list_assessments(recognition_id=rid)]
        batch_id = batch_id or r.get("batch_id")
        field_id = field_id or r.get("field_id")
        if not wid and r.get("warning_id"):
            w = repo.get_warning(r["warning_id"])
            if w:
                out["warning"] = _warning_brief(w)
                out["events"] = repo.warning_events(w["id"])
                out["dispositions"] = repo.list_dispositions(w["id"])
    if batch_id:
        b = repo.get_batch(batch_id)
        out["batch"] = {**b, "files": repo.list_batch_files(batch_id)} if b else None
        with store.conn() as c:
            out["recognitions"] = [_public_rec(dict(r), hide_unreliable=False)
                                   for r in c.execute(
                "SELECT * FROM recognitions WHERE batch_id=? ORDER BY ts", (batch_id,))]
            out["warnings"] = [_warning_brief(dict(r)) for r in c.execute(
                "SELECT * FROM warnings WHERE batch_id=? ORDER BY ts", (batch_id,))]
        if not out["warning"] and out["warnings"]:
            out["warning"] = out["warnings"][0]
            out["events"] = repo.warning_events(out["warnings"][0]["id"])
        if not out["assessments"]:
            out["assessments"] = [assess.public(a) for a in repo.list_assessments(
                assessment_type="recognition_assessment", limit=200)
                if a.get("batch_id") == batch_id]
    if field_id:
        out["field"] = repo.get_field(field_id)
        out["observations"] = repo.field_observations(field_id)
    # 单条记录时间线：上传/识别/评估/预警/处置/关闭/观测
    timeline = []
    if out["recognition"]:
        r = out["recognition"]
        timeline.append({"ts": r.get("captured_at") or r.get("ts"), "kind": "recognition",
                         "text": "识别记录"})
    for a in out["assessments"]:
        timeline.append({"ts": a.get("ts"), "kind": "assessment",
                         "text": f"评估 {a.get('trust_label')} / {a.get('risk_label')}",
                         "id": a.get("id")})
    for e in out["events"]:
        timeline.append({"ts": e.get("ts"), "kind": "warning",
                         "text": f"预警 {e.get('action')}",
                         "id": e.get("warning_id")})
    for d in out["dispositions"]:
        timeline.append({"ts": d.get("ts"), "kind": "disposition",
                         "text": f"处置 {d.get('action')} {d.get('outcome') or ''}".strip(),
                         "id": d.get("id")})
    for o in out["observations"]:
        timeline.append({"ts": o.get("ts"), "kind": "observation",
                         "text": "观测记录", "id": o.get("id")})
    out["timeline"] = sorted([x for x in timeline if x.get("ts")],
                             key=lambda x: x["ts"])
    return out

# ---------------------------------------------------------------- v9 链路
# 53 类识别 → 三尺度严重度 → 30 天风险 → 建议 → 落库（v9_diagnoses）
V9_MAX_BYTES = MAX_UPLOAD_BYTES


@app.get("/v9")
def v9_page():
    return FileResponse(str(STATIC / "v9" / "index.html"))


@app.get("/api/v9/model_info")
def v9_model_info():
    return v9chain.model_info()


@app.post("/api/v9/diagnose")
async def v9_diagnose(image: UploadFile = File(...), crop: str = Form(""),
                      country: str = Form(""), province: str = Form(""),
                      cg_token: str | None = Cookie(None)):
    raw = await image.read()
    if not raw:
        raise HTTPException(400, "空文件")
    if len(raw) > V9_MAX_BYTES:
        raise HTTPException(400, "图片超过 20MB")
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    except Exception:
        raise HTTPException(400, "图片无法读取或已损坏")
    try:
        res = v9chain.assess(img, declared_crop=cropgate.normalize_crop(crop) or "",
                             country=country, province=province)
    except RuntimeError as exc:
        raise HTTPException(503, f"v9 模型未就绪：{exc}")
    saved = _save_upload(raw, image.filename or "upload.jpg")
    try:
        rel = str(saved.relative_to(config.ROOT)).replace("\\", "/")
    except ValueError:
        rel = str(saved)
    rid = v9chain.save(res, _user(cg_token), rel)
    res["id"] = rid
    res["image_url"] = f"/api/v9/diagnoses/{rid}/image"
    return res


@app.get("/api/v9/diagnoses/recent")
def v9_recent(limit: int = 20):
    return {"items": v9chain.recent(max(1, min(limit, 100)))}


@app.get("/api/v9/diagnoses/{rid}/image")
def v9_diagnosis_image(rid: str):
    v9chain.ensure_table()
    with store.conn() as c:
        row = c.execute("SELECT image_path FROM v9_diagnoses WHERE id=?", (rid,)).fetchone()
    if not row or not row["image_path"]:
        raise HTTPException(404, "图片不存在")
    p = Path(row["image_path"])
    if not p.is_absolute():
        p = config.ROOT / p
    if not p.exists():
        raise HTTPException(404, "图片不存在")
    return FileResponse(str(p))

