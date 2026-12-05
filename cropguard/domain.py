# -*- coding: utf-8 -*-
"""领域模型：识别 → 诊断预警 → 处置 的唯一口径。

三层概念严格分开（不要把分类器叫预测）：
  识别      recognitions：图片 → 作物/病害/置信度/分诊。不是预警。
  诊断预警  warnings    ：对被识别的植株/地块/区域给出等级、依据、动作、时间窗。
  地块趋势  field_forecasts：同一地块多次观测 → 未来 1–4 步风险；有回测才叫预测。

预警对象字段（warnings 表）：
  scope  plant | field | region
  type   diagnosis | trend | region_hint
  level  info | watch | warning | urgent
  status pending | acknowledged | disposed | closed

不变量：
  1. 同一 (type, scope, 对象, 作物, 病害, 时间窗) 只保留一个未关闭预警；
  2. 关闭必须有 outcome；ack/dispose/close 记录 actor 与时间；
  3. 关闭后不可改；每个预警至少一条事件；
  4. 必须能追到批次 / 图片 / 识别（plant、field）或聚合来源（region）。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import config

SCOPES = ("plant", "field", "region")
TYPES = ("diagnosis", "trend", "region_hint", "scenario_risk")
LEVELS = ("info", "watch", "warning", "urgent")
STATUSES = ("pending", "acknowledged", "disposed", "closed")

SCOPE_ZH = {"plant": "单株", "field": "地块", "region": "区域"}
TYPE_ZH = {"diagnosis": "诊断预警", "trend": "地块趋势", "region_hint": "区域提示",
           "scenario_risk": "场景模拟风险"}
LEVEL_ZH = {"info": "提示", "watch": "观察", "warning": "预警", "urgent": "紧急"}
STATUS_ZH = {"pending": "待确认", "acknowledged": "处理中", "disposed": "已处置", "closed": "已关闭"}

# 危害权重：决定同样的概率在不同病害上落到哪个等级
HAZARD_WEIGHT = {"high": 1.0, "medium": 0.85, "low": 0.65, "none": 0.4, "unknown": 0.72}

# 等级 → 建议时限（小时），写进 action_json.deadline_hint 与 deadline_ts
LEVEL_DEADLINE_H = {"urgent": 24, "warning": 48, "watch": 96, "info": 168}

# 各类型允许的 scope，防止出现"区域级的单株预警"这类脏数据
TYPE_SCOPE = {"diagnosis": ("plant", "field"), "trend": ("field",),
              "region_hint": ("region",), "scenario_risk": ("region", "field")}


def now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def week_of(ts: str | None = None) -> str:
    """观测时间窗：ISO 周（周一）。"""
    d = datetime.strptime((ts or now())[:10], "%Y-%m-%d")
    return str((d - timedelta(days=d.weekday())).date())


def deadline(level: str, from_ts: str | None = None) -> str:
    base = datetime.strptime((from_ts or now())[:19], "%Y-%m-%dT%H:%M:%S")
    return (base + timedelta(hours=LEVEL_DEADLINE_H.get(level, 48))).strftime("%Y-%m-%dT%H:%M:%S")


def object_key(scope: str, province: str | None, field_id: str | None,
               recognition_id: str | None) -> str:
    """预警的对象标识。同一对象同一时间窗内不重复开预警。"""
    if scope == "plant":
        return recognition_id or "unknown"
    if scope == "field":
        return field_id or "unknown"
    return province or "unknown"


def window(scope: str, ts: str | None = None) -> str:
    """plant 每次识别独立；field/region 按周合并。"""
    if scope == "plant":
        return ""
    return week_of(ts)


def level_from_score(score: float) -> str:
    if score >= 0.78:
        return "urgent"
    if score >= 0.50:
        return "warning"
    if score >= 0.30:
        return "watch"
    return "info"


def risk_score(probability: float, hazard: str, uncertainty: float = 0.0) -> float:
    """概率 × 危害权重 × (1 − 不确定性)。返回值即等级判据，可复算、可解释。"""
    p = min(max(float(probability or 0.0), 0.0), 1.0)
    u = min(max(float(uncertainty or 0.0), 0.0), 0.4)
    return round(p * HAZARD_WEIGHT.get(hazard, 0.72) * (1 - u), 4)


def check(scope: str, wtype: str, level: str, status: str) -> None:
    if scope not in SCOPES:
        raise ValueError(f"未知 scope：{scope}")
    if wtype not in TYPES:
        raise ValueError(f"未知 type：{wtype}")
    if level not in LEVELS:
        raise ValueError(f"未知 level：{level}")
    if status not in STATUSES:
        raise ValueError(f"未知 status：{status}")
    if scope not in TYPE_SCOPE[wtype]:
        raise ValueError(f"{wtype} 不允许 scope={scope}")


def province_of(region: str | None) -> str | None:
    return region if region in config.REGIONS else None


def county_name(province: str | None, county: str | None) -> str:
    for c in config.COUNTIES.get(province or "", []):
        if c["key"] == county:
            return c["name"]
    return county or "—"


def province_name(province: str | None) -> str:
    if not province or province == "unknown":
        return "未指定区域"
    return config.REGIONS.get(province, {}).get("name", province)


def counties_of(province: str | None) -> list[dict]:
    return [{"key": c["key"], "name": c["name"], "name_en": c["name_en"],
             "lat": c["lat"], "lng": c["lng"]}
            for c in config.COUNTIES.get(province or "", [])]
