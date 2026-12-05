# -*- coding: utf-8 -*-
"""§14.3 作物注册表读取（唯一入口）。

为什么不做 if/else 分支：四种作物的差异只在"用哪份参数/日历/模型"，属于配置差异，
不是逻辑差异。新增作物只加一行 YAML，不改代码。

解析采用极简 YAML 子集（缩进 + key: value + 列表项 + 内联 {k: v}），
避免为一个 15 行配置引入 PyYAML 依赖（§0：不许引入本文没有的依赖）。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "data_v9" / "config" / "crops.yaml"

_CACHE: dict = {}


def _parse_inline_map(text: str) -> dict:
    out = {}
    for part in text.strip().strip("{}").split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def load(path: Path | None = None) -> dict:
    """返回 {name: {...}}；文件缺失或格式损坏时抛错，不静默返回空表。"""
    p = path or CONFIG
    key = str(p)
    if key in _CACHE:
        return _CACHE[key]
    if not p.exists():
        raise FileNotFoundError(f"作物注册表缺失：{p}")

    crops: dict[str, dict] = {}
    cur: dict | None = None
    in_crops = False
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if line.startswith("crops:"):
            in_crops = True
            continue
        if not in_crops:
            continue
        m = re.match(r"^\s*-\s*name:\s*(\S+)\s*$", line)
        if m:
            cur = {"name": m.group(1)}
            crops[cur["name"]] = cur
            continue
        m = re.match(r"^\s*(\w+):\s*(.+?)\s*$", line)
        if m and cur is not None:
            k, v = m.group(1), m.group(2)
            if v.startswith("{"):
                cur[k] = _parse_inline_map(v)
            else:
                cur[k] = v
    if not crops:
        raise ValueError("作物注册表为空或格式不符")
    for name, spec in crops.items():
        for req in ("display", "disease_params", "calendar", "default_horizon"):
            if req not in spec:
                raise ValueError(f"作物 {name} 缺少字段 {req}")
        spec["default_horizon"] = int(spec["default_horizon"])
    _CACHE[key] = crops
    return crops


def names() -> list[str]:
    return sorted(load())


def get(name: str) -> dict:
    crops = load()
    if name not in crops:
        raise KeyError(f"未注册的作物：{name}（已注册：{sorted(crops)}）")
    return crops[name]


def display(name: str, lang: str = "zh") -> str:
    return (get(name).get("display") or {}).get(lang) or name
