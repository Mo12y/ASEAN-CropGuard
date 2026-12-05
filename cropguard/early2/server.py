# -*- coding: utf-8 -*-
"""V9 early2 独立服务：正式入口（V4 前端 + early2 API）。

启动：python -m uvicorn cropguard.early2.server:app --port 8020
页面：GET / → cropguard/static/app_v4.html（V4 壳层，挂 /static/v4）
"""
import re
import secrets
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import app as e2

ROOT = Path(__file__).resolve().parents[2]

app = FastAPI(title="CropGuard V9 early2")
app.include_router(e2.router)


def _asset_version() -> str:
    """静态资源指纹取 v4 目录下 css/js 的最新修改时间。

    页面每次请求都重写 ?v=，文件一改 URL 必变，不依赖手工改版本号，
    也不会让浏览器继续使用上一轮的前端样式。
    """
    base = ROOT / "cropguard" / "static" / "v4"
    latest = 0
    for f in base.rglob("*"):
        if f.is_file() and f.suffix.lower() in (".css", ".js"):
            latest = max(latest, int(f.stat().st_mtime))
    return str(latest or 1)


@app.middleware("http")
async def ui_no_cache(request: Request, call_next):
    """壳层与静态资源一律 no-store：从根上禁止浏览器留旧样式/旧脚本。"""
    resp = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    return resp


@app.middleware("http")
async def csrf_guard(request: Request, call_next):
    """CSRF 双提交 + 同源校验（只保护 /api/e2/ 的写请求，登录除外）。"""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        path = request.url.path
        if path.startswith("/api/e2/") and path != "/api/e2/auth/login":
            origin = request.headers.get("origin")
            if origin:
                host = request.headers.get("host", "")
                if urlparse(origin).netloc != host:
                    return JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)
            cookie = request.cookies.get("cg_csrf")
            header = request.headers.get("x-csrf-token")
            if not cookie or not header or not secrets.compare_digest(cookie, header):
                return JSONResponse({"detail": "CSRF 校验失败"}, status_code=403)
    return await call_next(request)


@app.get("/")
def index():
    """正式入口：V4 壳层；每次请求重写静态资源指纹。"""
    p = ROOT / "cropguard" / "static" / "app_v4.html"
    if not p.exists():
        return JSONResponse({"detail": "app_v4.html 不存在"}, status_code=404)
    ver = _asset_version()
    html = p.read_text(encoding="utf-8")
    html = re.sub(
        r'(/static/v4/[^"\']+?)(?:\?v=[^"\']*)?(["\'])',
        lambda m: m.group(1) + "?v=" + ver + m.group(2),
        html,
    )
    return HTMLResponse(html, headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})


app.mount("/static/ew2", StaticFiles(directory=str(ROOT / "cropguard" / "static" / "ew2")),
          name="ew2")
app.mount("/static/ew3", StaticFiles(directory=str(ROOT / "cropguard" / "static" / "ew3")),
          name="ew3")
app.mount("/static/ew4", StaticFiles(directory=str(ROOT / "cropguard" / "static" / "ew4")),
          name="ew4")
# ew3 继承 v4 设计系统：必须把 v4 静态目录也挂上，否则样式表 404、页面裸奔
app.mount("/static/v4", StaticFiles(directory=str(ROOT / "cropguard" / "static" / "v4")),
          name="v4")
