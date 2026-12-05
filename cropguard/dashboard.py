# -*- coding: utf-8 -*-
"""管理员 dashboard 聚合：用户、批次、识别、预警、模型、覆盖、LLM。

只读聚合，不改业务状态；图表前端用 SVG 渲染，后端只返回序列。
"""
from __future__ import annotations

import json
import time

from . import catalog, config, geo, kb, llm, registry, repo, store


def _daily(table: str, days: int = 14, ts_col: str = "ts") -> list[dict]:
    with store.conn() as c:
        rows = c.execute(
            f"""SELECT substr({ts_col},1,10) d,COUNT(*) n FROM {table}
                WHERE {ts_col}>=date('now','localtime',?) GROUP BY d ORDER BY d""",
            (f"-{days} day",)).fetchall()
    return [{"date": r["d"], "n": r["n"]} for r in rows]


def _table_counts(table: str, col: str) -> dict:
    with store.conn() as c:
        return {str(r[0]): r[1] for r in c.execute(
            f"SELECT {col},COUNT(*) FROM {table} GROUP BY {col} ORDER BY 2 DESC")}


def recognition_metrics() -> dict:
    out = {}
    for crop in ("rice", "durian"):
        for p in (registry.REPORT_DIR / f"metrics_{crop}.json",
                  config_reports(crop)):
            if p and p.exists():
                try:
                    out[crop] = json.loads(p.read_text(encoding="utf-8"))
                    break
                except Exception:
                    pass
    if not out:
        out = registry._recognition_metrics()
    return out


def config_reports(crop: str):
    return config.ROOT / "reports_v3" / f"metrics_{crop}.json"


def trend_metrics() -> dict:
    from . import config
    root = config.ROOT / "models_v4" / "field_trend"
    out = {}
    if root.exists():
        for d in sorted(root.iterdir()):
            p = d / "metrics.json"
            if p.exists():
                try:
                    out[d.name] = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    pass
    return out


def batch_daily(days: int = 14) -> list[dict]:
    with store.conn() as c:
        rows = c.execute(
            """SELECT substr(ts,1,10) d,COUNT(*) n,SUM(n_ok) ok,SUM(n_fail) fail
               FROM batches WHERE ts>=date('now','localtime',?)
               GROUP BY d ORDER BY d""", (f"-{days} day",)).fetchall()
    return [{"date": r["d"], "n": r["n"], "ok": r["ok"] or 0, "fail": r["fail"] or 0}
            for r in rows]


def build() -> dict:
    with store.conn() as c:
        n_rec = c.execute("SELECT COUNT(*) FROM recognitions").fetchone()[0]
        n_warn = c.execute("SELECT COUNT(*) FROM warnings").fetchone()[0]
        n_active = c.execute("SELECT COUNT(*) FROM warnings WHERE status!='closed'").fetchone()[0]
        n_closed = c.execute("SELECT COUNT(*) FROM warnings WHERE status='closed'").fetchone()[0]
        n_obs = c.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        n_events = c.execute("SELECT COUNT(*) FROM warning_events").fetchone()[0]
        n_fields = c.execute("SELECT COUNT(*) FROM fields").fetchone()[0]
        n_files = c.execute("SELECT COUNT(*) FROM batch_files").fetchone()[0]
        n_files_ok = c.execute("SELECT COUNT(*) FROM batch_files WHERE status='processed'").fetchone()[0]
        n_files_fail = c.execute("SELECT COUNT(*) FROM batch_files WHERE status='failed'").fetchone()[0]
        n_dup = c.execute("SELECT COUNT(*) FROM batch_files WHERE error_code='duplicate_sha'").fetchone()[0]
        dur = c.execute("""SELECT SUM((julianday(finished_ts)-julianday(started_ts))*86400)
                           FROM batches WHERE finished_ts IS NOT NULL AND started_ts IS NOT NULL""").fetchone()[0]
        n_b_done = c.execute("SELECT COUNT(*) FROM batches WHERE finished_ts IS NOT NULL").fetchone()[0]
        top_prov = [dict(r) for r in c.execute(
            """SELECT province,COUNT(*) n,SUM(level IN ('warning','urgent')) high
               FROM warnings WHERE province IS NOT NULL AND status!='closed'
               GROUP BY province ORDER BY high DESC, n DESC LIMIT 8""")]
        triage = {r["triage"]: r["n"] for r in c.execute(
            "SELECT triage,COUNT(*) n FROM recognitions GROUP BY triage")}
        confirm = {r["confirm_status"]: r["n"] for r in c.execute(
            "SELECT confirm_status,COUNT(*) n FROM recognitions GROUP BY confirm_status")}
        field_series = c.execute("SELECT COUNT(DISTINCT field_id) FROM observations").fetchone()[0]
        n_assess = c.execute("SELECT COUNT(*) FROM assessments").fetchone()[0]
        n_disp = c.execute("SELECT COUNT(*) FROM dispositions").fetchone()[0]
    batches = repo.list_batches(limit=1)
    cat = catalog.load()
    support = cat.get("support") or []
    metrics = recognition_metrics()
    trend = trend_metrics()
    recent_audit = store.audit_events(limit=12)
    throughput = None
    if n_b_done and dur:
        throughput = {"batches": n_b_done, "mean_seconds": round(float(dur) / n_b_done, 1)}
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "users": repo.user_counts(),
        "batches": {
            "total": batches["total"], "by_status": batches["stats"],
            "daily": batch_daily(), "files": n_files, "files_ok": n_files_ok,
            "files_fail": n_files_fail, "duplicates": n_dup,
            "throughput": throughput,
        },
        "recognitions": {
            "total": n_rec, "daily": _daily("recognitions"),
            "by_crop": _table_counts("recognitions", "crop"),
            "by_disease": dict(list(_table_counts("recognitions", "label").items())[:10]),
            "triage": triage, "confirm": confirm,
        },
        "warnings": {
            "total": n_warn, "active": n_active, "closed": n_closed,
            "events": n_events,
            "by_level": _table_counts("warnings", "level"),
            "by_type": _table_counts("warnings", "type"),
            "by_scope": _table_counts("warnings", "scope"),
            "top_provinces": top_prov, "daily": _daily("warnings"),
        },
        "fields": {"total": n_fields, "with_series": field_series,
                   "observations": n_obs},
        "assessments": {"total": n_assess, "dispositions": n_disp,
                        "by_trust": _table_counts("assessments", "trust_status"),
                        "by_risk": _table_counts("assessments", "risk_level"),
                        "by_type": _table_counts("assessments", "assessment_type")},
        "models": {"recognition": metrics, "trend": trend,
                   "versions": {"data": registry.DATA_VERSION,
                                "vision": registry.VISION_VERSION,
                                "kb": registry.KB_VERSION,
                                "trend": registry.TREND_VERSION}},
        "coverage": {
            "countries": len(geo.codes()),
            "provinces": 12,
            "counties": sum(len(v) for v in config.COUNTIES.values()),
            "supported": sum(1 for s in support if s["status"] == "supported"),
            "unsupported": [s for s in support if s["status"] != "supported"],
            "kb_entries": kb.counts().get("total", 0),
        },
        "llm": llm.admin_payload(),
        "audit": recent_audit,
    }
