# -*- coding: utf-8 -*-
"""W3：东盟国家适用知识检索（设计基准 §6）。

核心约束（防止"拿越南条目冒充泰国标准"）：
  1. 国家过滤在 SQL 层完成（`country_code IN (:country,'*')`），不靠提示词提醒；
  2. 结果区分 `scope`：`country` = 该国条目；`regional` = 区域通用（country_code='*'）；
     区域通用必须显式标注，不能显示成该国标准；
  3. 该国无条目时返回空 + `missing_country=true`，调用方据此说"该国暂无收录"，
     不允许自动用邻国条目替代；
  4. FTS5 可用时走 BM25，不可用时退回 LIKE（功能不缺，只是排序不同）。
"""
from __future__ import annotations

import time

from . import schema

CATEGORIES = ("symptom", "risk_condition", "management", "monitoring")
SOURCE_TYPES = ("ministry", "research", "intl_org", "expert", "legacy")

#: 任务书东盟范围的最小覆盖（每国至少要有这些作物×类别的条目）
MIN_COVERAGE = {
    "TH": ("rice", "durian"),
    "VN": ("rice", "durian", "coffee"),
    "ID": ("rice", "durian", "banana"),
    "MY": ("rice", "durian"),
    "PH": ("rice",),
    "KH": ("rice",),
}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def upsert_entry(*, country_code: str, crop: str, content: str, source_ref: str,
                 pest_or_disease: str | None = None, category: str = "management",
                 applicable_stage: str | None = None, language: str | None = None,
                 source_type: str = "legacy", source_date: str | None = None,
                 verified_status: str = "unverified", version: str = "kb-v2",
                 verified_by: int | None = None, conn=None) -> int:
    if not content.strip():
        raise ValueError("content 不能为空")
    if not source_ref.strip():
        raise ValueError("必须填写来源凭证 source_ref")
    cc = (country_code or "").strip().upper()
    if not cc:
        raise ValueError("必须指定国家代码（区域通用用 '*'）")
    if category not in CATEGORIES:
        raise ValueError(f"未知 category：{category}")
    if source_type not in SOURCE_TYPES:
        raise ValueError(f"未知 source_type：{source_type}")
    kw = dict(country_code=cc, crop=crop, content=content, source_ref=source_ref,
              pest_or_disease=pest_or_disease, category=category,
              applicable_stage=applicable_stage, language=language,
              source_type=source_type, source_date=source_date,
              verified_status=verified_status, version=version, verified_by=verified_by)
    if conn is not None:
        return _upsert_entry(conn, **kw)
    with schema.connect() as c:
        return _upsert_entry(c, **kw)


def _upsert_entry(c, *, country_code: str, crop: str, content: str, source_ref: str,
                  pest_or_disease: str | None, category: str,
                  applicable_stage: str | None, language: str | None, source_type: str,
                  source_date: str | None, verified_status: str, version: str,
                  verified_by: int | None) -> int:
    cc = country_code
    now = _now()
    cur = c.execute(
        "UPDATE knowledge_entry SET content=?, language=?, source_type=?, source_date=?,"
        " verified_status=?, version=?, applicable_stage=?, category=? "
        "WHERE country_code=? AND crop=? AND pest_or_disease IS ? AND version=? AND category=?",
        (content, language, source_type, source_date, verified_status, version,
         applicable_stage, category, cc, crop, pest_or_disease, version, category))
    if cur.rowcount:
        row = c.execute("SELECT id FROM knowledge_entry WHERE country_code=? AND crop=? "
                        "AND pest_or_disease IS ? AND version=? AND category=?",
                        (cc, crop, pest_or_disease, version, category)).fetchone()
        kid = int(row["id"])
    else:
        cur = c.execute(
            "INSERT INTO knowledge_entry(country_code,crop,pest_or_disease,category,"
            "applicable_stage,content,language,source_type,source_ref,source_date,"
            "verified_status,verified_by,verified_at,version,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cc, crop, pest_or_disease, category, applicable_stage, content, language,
             source_type, source_ref, source_date, verified_status, verified_by,
             now if verified_status == "verified" else None, version, now))
        kid = int(cur.lastrowid or 0)
    _reindex(c, kid)
    return kid


def _reindex(c, kid: int) -> None:
    """FTS5 增量同步：表不存在就跳过（检索走 LIKE）。"""
    try:
        c.execute("INSERT INTO knowledge_fts(rowid, content, crop, pest_or_disease) "
                  "SELECT id, content, crop, IFNULL(pest_or_disease,'') FROM knowledge_entry "
                  "WHERE id=?", (kid,))
    except Exception:       # noqa: BLE001  无 FTS5 编译时静默退回 LIKE
        pass


def search(*, country: str | None, crop: str | None = None,
           pest_or_disease: str | None = None, category: str | None = None,
           stage: str | None = None, q: str | None = None, limit: int = 20,
           include_regional: bool = True, conn=None) -> dict:
    """按国家硬过滤检索；返回条目 + 覆盖诊断（该国有没有、是否只能用区域通用）。"""
    own = conn is None
    c = conn or schema.connect()
    cc = (country or "").strip().upper()
    where, args = [], []
    if cc:
        if include_regional:
            where.append("country_code IN (?, '*')")
            args.append(cc)
        else:
            where.append("country_code=?")
            args.append(cc)
    else:
        where.append("country_code='*'")
    if crop:
        where.append("crop=?")
        args.append(crop)
    if pest_or_disease:
        where.append("(pest_or_disease IS NULL OR pest_or_disease='' OR pest_or_disease=?)")
        args.append(pest_or_disease)
    if category:
        where.append("IFNULL(category,'')=?")
        args.append(category)
    if stage:
        where.append("(applicable_stage IS NULL OR applicable_stage='' OR applicable_stage=? "
                     "OR applicable_stage='全生育期')")
        args.append(stage)
    sql = ("SELECT id,country_code,crop,pest_or_disease,category,applicable_stage,content,"
           "language,source_type,source_ref,source_date,verified_status,version "
           "FROM knowledge_entry WHERE " + " AND ".join(where))
    if q and q.strip():
        # 有 FTS5 就用 BM25；失败再退回 LIKE。两者都只在该国+区域范围内检索。
        rows = None
        try:
            fts_ids = [r[0] for r in c.execute(
                "SELECT rowid FROM knowledge_fts WHERE knowledge_fts MATCH ? "
                "ORDER BY rank LIMIT ?", (q.strip(), limit * 4))]
            if fts_ids:
                marks = ",".join("?" * len(fts_ids))
                rows = c.execute(sql + f" AND id IN ({marks})", (*args, *fts_ids)).fetchall()
        except Exception:   # noqa: BLE001
            rows = None
        if rows is None:
            like = f"%{q.strip()}%"
            rows = c.execute(sql + " AND (content LIKE ? OR IFNULL(pest_or_disease,'') LIKE ?) "
                             "LIMIT ?", (*args, like, like, limit)).fetchall()
    else:
        rows = c.execute(sql + " ORDER BY verified_status='verified' DESC, id DESC LIMIT ?",
                         (*args, limit)).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["scope"] = "regional" if d["country_code"] == "*" else "country"
        items.append(d)
    has_country = any(i["scope"] == "country" for i in items)
    country_total = 0
    if cc:
        country_total = c.execute("SELECT COUNT(*) FROM knowledge_entry WHERE country_code=?",
                                  (cc,)).fetchone()[0]
    out = {"items": items, "total": len(items), "requested_country": cc,
           "has_country_entry": has_country, "country_entries": int(country_total),
           "missing_country": bool(cc) and country_total == 0,
           "note": ("该国暂无已收录条目，以下为区域通用资料" if (cc and not has_country and items)
                    else ("该国暂无已收录条目" if (cc and not items) else ""))}
    if own:
        c.close()
    return out


def coverage(*, conn=None) -> dict:
    """六国覆盖看板：每国条目数 / 已验证数 / 是否达到最小覆盖。"""
    own = conn is None
    c = conn or schema.connect()
    try:
        rows = c.execute("SELECT country_code,crop,COUNT(*) n,"
                         "SUM(verified_status='verified') v FROM knowledge_entry "
                         "GROUP BY country_code,crop").fetchall()
        by: dict[str, dict] = {}
        for r in rows:
            by.setdefault(r["country_code"], {})[r["crop"]] = {"n": int(r["n"]),
                                                               "verified": int(r["v"] or 0)}
        out = {}
        for cc, crops in MIN_COVERAGE.items():
            have = by.get(cc, {})
            missing = [cr for cr in crops if cr not in have]
            out[cc] = {"crops_required": list(crops), "crops_covered": sorted(have),
                       "missing_crops": missing, "entries": sum(v["n"] for v in have.values()),
                       "verified": sum(v["verified"] for v in have.values()),
                       "ok": not missing}
        out["*"] = {"entries": sum(v["n"] for v in by.get("*", {}).values())}
        return {"coverage": out, "min_coverage_ok": all(v["ok"] for k, v in out.items() if k != "*")}
    finally:
        if own:
            c.close()
