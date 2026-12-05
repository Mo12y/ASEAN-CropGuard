# -*- coding: utf-8 -*-
"""W2：国家·作物·病害·生育期维度的阈值解析（设计基准 §5.1）。

设计要点（与旧实现的分工）：
  - 旧 `warning_thresholds(key,value)` 是全局技术参数（等级分界、复查间隔等），继续保留；
  - 本模块只管"某个国家某作物的某病害在当前生育期，用什么 θ 判越线"；
  - 解析顺序固定四级，前三级是国家级/区域级正式规则（enabled=1），
    第四级是 `model_bootstrap`（训练集 s0 的 P75，enabled=0），只作技术默认值，
    返回时必须带 scope='bootstrap'，调用方不得把它当防治标准展示；
  - 找不到任何规则时返回 None，由调用方给 409/缺参提示，**不回退 P75 冒充正式规则**。
"""
from __future__ import annotations

import csv
import time
from datetime import date
from pathlib import Path

from . import schema

ROOT = Path(__file__).resolve().parents[2]
CALENDAR = ROOT / "data_v9" / "labels" / "crop_calendar.csv"
_CAL: dict = {}

BOOTSTRAP = "model_bootstrap"
REGIONAL = "*"

TIER_COUNTRY_STAGE = "country_stage"
TIER_COUNTRY_DISEASE = "country"
TIER_COUNTRY_CROP = "country_crop"
TIER_REGIONAL = "regional"
TIER_BOOTSTRAP = "bootstrap"

_LIVE_TIERS = (TIER_COUNTRY_STAGE, TIER_COUNTRY_DISEASE, TIER_COUNTRY_CROP, TIER_REGIONAL)


def _row_to_rule(r, scope: str) -> dict:
    return {
        "rule_id": r["id"],
        "country_code": r["country_code"],
        "crop": r["crop"],
        "disease": r["disease"],
        "stage": r["stage"],
        "metric": r["metric"],
        "theta": float(r["theta"]),
        "comparator": r["comparator"] or "gte",
        "source_type": r["source_type"],
        "source_ref": r["source_ref"],
        "source_date": r["source_date"],
        "version": r["version"],
        "scope": scope,
        "fallback_used": scope != TIER_COUNTRY_STAGE and scope != TIER_COUNTRY_DISEASE,
    }


def resolve(country: str | None, crop: str | None, disease: str | None = None,
            stage: str | None = None, *, conn=None,
            allow_bootstrap: bool = True, metric: str = "lad_ratio") -> dict | None:
    """按四级顺序解析阈值；找不到返回 None。

    `allow_bootstrap=True` 时，前四级都没有才回落到 model_bootstrap（scope='bootstrap'）。
    """
    if not crop:
        return None
    country = (country or "").strip().upper()
    stage_key = (stage or "").strip() or None
    own = conn is None
    c = conn or schema.connect()
    try:
        q = ("SELECT * FROM threshold_rule WHERE enabled=1 AND metric=? "
             "AND crop=? AND country_code=? ")
        # ① 国家 + 作物 + 病害 + 生育期
        if country and disease and stage_key:
            r = c.execute(q + "AND disease=? AND stage=? ORDER BY id DESC LIMIT 1",
                          (metric, crop, country, disease, stage_key)).fetchone()
            if r:
                return _row_to_rule(r, TIER_COUNTRY_STAGE)
        # ② 国家 + 作物 + 病害（不限生育期）
        if country and disease:
            r = c.execute(q + "AND disease=? AND (stage IS NULL OR stage='') "
                              "ORDER BY id DESC LIMIT 1",
                          (metric, crop, country, disease)).fetchone()
            if r:
                return _row_to_rule(r, TIER_COUNTRY_DISEASE)
        # ③ 国家 + 作物（不限病害）
        if country:
            r = c.execute(q + "AND (disease IS NULL OR disease='') "
                              "AND (stage IS NULL OR stage='') ORDER BY id DESC LIMIT 1",
                          (metric, crop, country)).fetchone()
            if r:
                return _row_to_rule(r, TIER_COUNTRY_CROP)
        # ④ 区域通用（country_code='*'），病害优先匹配
        if disease:
            r = c.execute(q + "AND disease=? ORDER BY id DESC LIMIT 1",
                          (metric, crop, REGIONAL, disease)).fetchone()
            if r:
                return _row_to_rule(r, TIER_REGIONAL)
        r = c.execute(q + "AND (disease IS NULL OR disease='') ORDER BY id DESC LIMIT 1",
                      (metric, crop, REGIONAL)).fetchone()
        if r:
            return _row_to_rule(r, TIER_REGIONAL)
        # ⑤ 技术默认值：仅展示/演示用
        if allow_bootstrap and disease:
            r = c.execute(
                "SELECT * FROM threshold_rule WHERE metric=? AND crop=? AND disease=? "
                "AND source_type=? ORDER BY id DESC LIMIT 1",
                (metric, crop, disease, BOOTSTRAP)).fetchone()
            if r:
                return _row_to_rule(r, TIER_BOOTSTRAP)
        return None
    finally:
        if own:
            c.close()


def is_formal(rule: dict | None) -> bool:
    """正式规则 = 国家级或区域级且已启用；bootstrap 不算。"""
    return bool(rule) and rule.get("scope") in _LIVE_TIERS


def _calendar() -> list[dict]:
    """作物日历（crop_calendar.csv）；读不到就空表，由调用方给 no_calendar。"""
    if "rows" not in _CAL:
        try:
            with CALENDAR.open(encoding="utf-8-sig") as f:
                _CAL["rows"] = list(csv.DictReader(f))
        except Exception:      # noqa: BLE001  日历缺失不阻断识别链
            _CAL["rows"] = []
    return _CAL["rows"]


def _in_window(today: int, start: int, end: int) -> bool:
    """mmdd 落窗判断；start > end 表示跨年（如 1201–0131）。"""
    if start <= end:
        return start <= today <= end
    return today >= start or today <= end


# 阈值表用两位国家码（VN/TH/…），作物日历用国家全名；这里做唯一一处对齐
_COUNTRY_ALIAS = {
    "VN": "vietnam", "TH": "thailand", "MY": "malaysia", "PH": "philippines",
    "ID": "indonesia", "IN": "india", "BD": "bangladesh", "MM": "myanmar",
    "KH": "cambodia", "LA": "laos", "LK": "sri lanka", "BR": "brazil",
    "CO": "colombia", "GP": "guadeloupe",
}


def _country_match(row_country: str | None, country: str | None) -> bool:
    rc = str(row_country or "").strip().lower()
    c = str(country or "").strip().lower()
    if not rc or not c:
        return False
    return rc == c or rc == _COUNTRY_ALIAS.get(c.upper(), "")


def stage_of(crop: str | None, country: str | None,
             today: date | str | None = None) -> tuple[str, str]:
    """当前生育期与依据：日期落在某个种植窗口内 → 该窗口首段；否则 off_season。

    返回 (stage, basis)；basis 必须非空，答"为什么是这个物候"时直接用。
    没有该作物/国家的日历 → ("off_season", "no_calendar")。
    """
    if not crop or not country:
        return "off_season", "no_calendar"
    if isinstance(today, str):
        try:
            today = date.fromisoformat(today[:10])
        except ValueError:
            today = None
    d = today or date.today()
    mmdd = d.month * 100 + d.day
    rows = [r for r in _calendar()
            if str(r.get("crop") or "").lower() == str(crop).lower()
            and _country_match(r.get("country"), country)]
    if not rows:
        return "off_season", "no_calendar"
    for r in rows:
        try:
            start, end = int(r["start_mmdd"]), int(r["end_mmdd"])
        except (KeyError, TypeError, ValueError):
            continue
        if _in_window(mmdd, start, end):
            window = str(r.get("window_type") or "")
            stage = window.split("_")[0] if window else "off_season"
            return stage, f"calendar:{crop}/{country}:{window}"
    return "off_season", f"calendar:{crop}/{country}:no_window"


def list_rules(*, country: str | None = None, crop: str | None = None,
               disease: str | None = None, enabled: int | None = None,
               limit: int = 200) -> list[dict]:
    where, args = ["1=1"], []
    if country:
        where.append("country_code=?")
        args.append(country.upper())
    if crop:
        where.append("crop=?")
        args.append(crop)
    if disease:
        where.append("disease=?")
        args.append(disease)
    if enabled is not None:
        where.append("enabled=?")
        args.append(int(enabled))
    with schema.connect() as c:
        rows = c.execute(
            "SELECT * FROM threshold_rule WHERE " + " AND ".join(where) +
            " ORDER BY country_code,crop,disease,id DESC LIMIT ?", (*args, limit)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["theta"] = float(d["theta"])
        d["enabled"] = int(d["enabled"])
        out.append(d)
    return out


def upsert_rule(*, country_code: str, crop: str, disease: str | None, stage: str | None,
                theta: float, source_type: str, source_ref: str, source_date: str | None,
                version: str, metric: str = "lad_ratio", comparator: str = "gte",
                enabled: int = 1, note: str = "", created_by: int | None = None,
                conn=None) -> int:
    """写入一条阈值规则；同 (国家,作物,病害,生育期,指标,版本) 幂等。

    `conn` 用于把写入并入调用方事务（测试与批量导入），不传则自开连接并提交。
    """
    if source_type not in ("official_standard", "literature", "expert_panel", BOOTSTRAP):
        raise ValueError(f"未知 source_type：{source_type}")
    if source_type != BOOTSTRAP and (enabled and not source_ref.strip()):
        raise ValueError("正式规则必须填写来源凭证 source_ref")
    if float(theta) <= 0:
        raise ValueError("theta 必须大于 0")
    if conn is not None:
        return _upsert_rule(conn, country_code=country_code, crop=crop, disease=disease,
                            stage=stage, theta=theta, source_type=source_type,
                            source_ref=source_ref, source_date=source_date, version=version,
                            metric=metric, comparator=comparator, enabled=enabled, note=note,
                            created_by=created_by)
    with schema.connect() as c:
        return _upsert_rule(c, country_code=country_code, crop=crop, disease=disease,
                            stage=stage, theta=theta, source_type=source_type,
                            source_ref=source_ref, source_date=source_date, version=version,
                            metric=metric, comparator=comparator, enabled=enabled, note=note,
                            created_by=created_by)


def _upsert_rule(c, *, country_code: str, crop: str, disease: str | None, stage: str | None,
                 theta: float, source_type: str, source_ref: str, source_date: str | None,
                 version: str, metric: str, comparator: str, enabled: int, note: str,
                 created_by: int | None) -> int:
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    cc = country_code.upper()
    # UNIQUE 里含 NULL 时 SQLite 不会冲突，先 UPDATE 再 INSERT，保证幂等
    cur = c.execute(
        "UPDATE threshold_rule SET theta=?, comparator=?, source_type=?, source_ref=?, "
        "source_date=?, enabled=?, note=? WHERE country_code=? AND crop=? AND "
        "disease IS ? AND stage IS ? AND metric=? AND version=?",
        (float(theta), comparator, source_type, source_ref, source_date, int(enabled),
         note, cc, crop, disease, stage, metric, version))
    if cur.rowcount:
        r = c.execute("SELECT id FROM threshold_rule WHERE country_code=? AND crop=? "
                      "AND disease IS ? AND stage IS ? AND metric=? AND version=?",
                      (cc, crop, disease, stage, metric, version)).fetchone()
        return int(r["id"]) if r else 0
    cur = c.execute(
        "INSERT INTO threshold_rule(country_code,crop,disease,stage,metric,theta,"
        "comparator,source_type,source_ref,source_date,version,enabled,note,"
        "created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (cc, crop, disease, stage, metric, float(theta), comparator,
         source_type, source_ref, source_date, version, int(enabled), note,
         created_by, now))
    return int(cur.lastrowid or 0)


def toggle(rule_id: int, enabled: bool) -> dict:
    with schema.connect() as c:
        c.execute("UPDATE threshold_rule SET enabled=? WHERE id=?",
                  (1 if enabled else 0, int(rule_id)))
        r = c.execute("SELECT * FROM threshold_rule WHERE id=?", (int(rule_id),)).fetchone()
    if not r:
        raise KeyError(rule_id)
    return dict(r)
