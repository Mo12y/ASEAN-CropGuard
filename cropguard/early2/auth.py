# -*- coding: utf-8 -*-
"""轻量会话认证：sha256(密码+盐) + 会话令牌（cookie cg_token）。

不做 JWT/OAuth，够校园毕设的登录与角色分离即可。
"""
from __future__ import annotations

import hashlib
import secrets
import time
from datetime import datetime, timedelta

from fastapi import Cookie, HTTPException

from . import schema

SESSION_DAYS = 7


def hash_pw(password: str, salt: str) -> str:
    return hashlib.sha256((password + salt).encode("utf-8")).hexdigest()


def create_user(username: str, password: str, role: str = "user",
                display_name: str = "") -> int:
    schema.init()
    salt = secrets.token_hex(8)
    with schema.connect() as c:
        if c.execute("SELECT 1 FROM app_user WHERE username=?", (username,)).fetchone():
            raise HTTPException(409, "用户名已存在")
        cur = c.execute("INSERT INTO app_user(username,password_hash,salt,role,"
                        "display_name,status,created_at) VALUES(?,?,?,?,?,?,?)",
                        (username, hash_pw(password, salt), salt, role,
                         display_name or username, "active",
                         time.strftime("%Y-%m-%dT%H:%M:%S")))
        return int(cur.lastrowid)


def verify(username: str, password: str) -> dict | None:
    schema.init()
    with schema.connect() as c:
        u = c.execute("SELECT * FROM app_user WHERE username=? AND status='active'",
                      (username,)).fetchone()
        if not u:
            return None
        u = dict(u)
        if hash_pw(password, u["salt"]) != u["password_hash"]:
            return None
        c.execute("UPDATE app_user SET last_login=? WHERE id=?",
                  (time.strftime("%Y-%m-%dT%H:%M:%S"), u["id"]))
        return {"id": u["id"], "username": u["username"], "role": u["role"],
                "display_name": u["display_name"]}


def new_session(user_id: int) -> str:
    token = secrets.token_urlsafe(24)
    now = datetime.now()
    with schema.connect() as c:
        c.execute("INSERT INTO session_token VALUES(?,?,?,?)",
                  (token, user_id, now.isoformat(timespec="seconds"),
                   (now + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")))
    return token


def drop_session(token: str) -> None:
    with schema.connect() as c:
        c.execute("DELETE FROM session_token WHERE token=?", (token,))


def current_user(cg_token: str | None = Cookie(default=None)) -> dict | None:
    if not cg_token:
        return None
    schema.init()
    with schema.connect() as c:
        r = c.execute(
            "SELECT u.id,u.username,u.role,u.display_name FROM session_token s "
            "JOIN app_user u ON u.id=s.user_id "
            "WHERE s.token=? AND s.expires_at>? AND u.status='active'",
            (cg_token, datetime.now().isoformat(timespec="seconds"))).fetchone()
        return dict(r) if r else None


def require_user(cg_token: str | None = Cookie(default=None)) -> dict:
    u = current_user(cg_token)
    if not u:
        # 未登录时允许匿名访问识别接口（演示友好），但管理接口必须登录
        raise HTTPException(401, "未登录")
    return u


def require_admin(cg_token: str | None = Cookie(default=None)) -> dict:
    u = require_user(cg_token)
    if u.get("role") != "admin":
        raise HTTPException(403, "需要管理员权限")
    return u
