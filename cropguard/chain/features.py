# -*- coding: utf-8 -*-
"""特征快照：评估/预测只引用 snapshot_id，不直接读最新表。

口径
----
  cutoff_time   特征只用到这一时刻之前的数据（weather.event_time <= cutoff）
  target_window 目标窗（默认 7 天），标签只用于训练，不进特征
  rows_path     CSV 落盘 + sha256 + 行数 + schema，消费前校验

标签来源分开：
  - 预测的标签来自观测/真值，只在 `include_target=True` 的训练快照里出现；
  - 推理用快照不含任何 target 列。
"""
from __future__ import annotations

import csv
import hashlib
import json
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from .. import config, store
from . import runctx

FEATURE_VERSION = "cg-feat-v1"
FEATURE_DIR = Path(config.ROOT) / "data_v4" / "features"
FEATURE_COLUMNS = [
    "run_id", "snapshot_id", "field_id", "province", "county", "crop",
    "feature_cutoff", "window_days",
    "tmean_c", "tmax_c", "tmin_c", "rh_mean", "rain_sum_mm", "rain_days",
    "high_humidity_days", "consecutive_rain_days", "missing_days",
    "obs_count", "obs_max_severity", "obs_last_severity", "days_since_obs",
    "rec_count", "rec_positive", "rec_mean_conf",
]
TARGET_COLUMNS = ["target_window", "target_onset", "label_source"]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _d(v) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def _sev_rank(v) -> int:
    return {"healthy": 0, "mild": 1, "moderate": 2, "severe": 3}.get(
        (v or "").strip().lower(), 0)


def _fields_for(run: dict) -> list[dict]:
    with store.conn() as c:
        sql = "SELECT * FROM fields WHERE (execution_scope IS NULL OR execution_scope=?)"
        args: list = [run["execution_scope"]]
        if run.get("pack_id"):
            sql += " AND (pack_id=? OR pack_id IS NULL)"
            args.append(run["pack_id"])
        rows = [dict(r) for r in c.execute(sql + " ORDER BY field_id", args)]
    return rows


def build_snapshot(run_id: str, cutoff: str, target_days: int = 7,
                   include_target: bool = False, write_dir: str | Path | None = None) -> dict:
    run = runctx.require_run(run_id)
    cutoff_d = _d(cutoff)
    fields = _fields_for(run)
    if not fields:
        raise ValueError("该运行没有可用地块；先导入 DataPack 或生成场景")
    fids = [f["field_id"] for f in fields]
    marks = ",".join("?" for _ in fids)
    with store.conn() as c:
        weather = [dict(r) for r in c.execute(
            f"""SELECT field_id,event_time,temp_c,rh_pct,rain_mm,data_status
                FROM scenario_weather WHERE field_id IN ({marks})
                AND event_time<=? AND data_status='observed' ORDER BY event_time""",
            fids + [cutoff_d.isoformat()])]
        obs = [dict(r) for r in c.execute(
            f"""SELECT field_id,ts,observed_at,severity FROM observations
                WHERE field_id IN ({marks})
                AND substr(COALESCE(observed_at,ts),1,10)<=? ORDER BY ts""",
            fids + [cutoff_d.isoformat()])]
        recs = [dict(r) for r in c.execute(
            f"""SELECT field_id,ts,crop,label,conf FROM recognitions
                WHERE field_id IN ({marks}) AND substr(ts,1,10)<=?""",
            fids + [cutoff_d.isoformat()])]
    truth: dict[str, dict] = {}
    if include_target and run.get("meta", {}).get("scenario_id"):
        from . import scenario_engine
        for t in scenario_engine.read_truth(run["meta"]["scenario_id"],
                                            for_evaluation=True):
            truth[t["field_id"]] = t

    by_field_w: dict[str, list[dict]] = {}
    for w in weather:
        by_field_w.setdefault(w["field_id"], []).append(w)
    by_field_o: dict[str, list[dict]] = {}
    for o in obs:
        by_field_o.setdefault(o["field_id"], []).append(o)
    by_field_r: dict[str, list[dict]] = {}
    for r in recs:
        by_field_r.setdefault(r["field_id"], []).append(r)

    snapshot_id = "fs_" + uuid.uuid4().hex[:14]
    rows = []
    for f in fields:
        ws = [w for w in by_field_w.get(f["field_id"], [])
              if 0 <= (cutoff_d - _d(w["event_time"])).days < 7]
        temps = [float(w["temp_c"]) for w in ws if w.get("temp_c") is not None]
        rhs = [float(w["rh_pct"]) for w in ws if w.get("rh_pct") is not None]
        rains = [float(w["rain_mm"] or 0) for w in ws]
        rain_days = sum(1 for x in rains if x > 0)
        high_hum = sum(1 for x in rhs if x >= 90)
        consec = best = 0
        for x in rains:
            consec = consec + 1 if x > 0 else 0
            best = max(best, consec)
        os_ = by_field_o.get(f["field_id"], [])
        last_obs = os_[-1] if os_ else None
        days_since = ((cutoff_d - _d((last_obs or {}).get("observed_at")
                                     or (last_obs or {}).get("ts"))).days
                      if last_obs else None)
        rs = by_field_r.get(f["field_id"], [])
        row = {
            "run_id": run_id, "snapshot_id": snapshot_id,
            "field_id": f["field_id"], "province": f.get("province"),
            "county": f.get("county"), "crop": f.get("crop"),
            "feature_cutoff": cutoff_d.isoformat(), "window_days": 7,
            "tmean_c": round(sum(temps) / len(temps), 3) if temps else None,
            "tmax_c": round(max(temps), 3) if temps else None,
            "tmin_c": round(min(temps), 3) if temps else None,
            "rh_mean": round(sum(rhs) / len(rhs), 3) if rhs else None,
            "rain_sum_mm": round(sum(rains), 2), "rain_days": rain_days,
            "high_humidity_days": high_hum, "consecutive_rain_days": best,
            "missing_days": max(0, 7 - len(ws)),
            "obs_count": len(os_),
            "obs_max_severity": max([_sev_rank(o.get("severity")) for o in os_],
                                    default=0),
            "obs_last_severity": _sev_rank((last_obs or {}).get("severity")),
            "days_since_obs": days_since,
            "rec_count": len(rs),
            "rec_positive": sum(1 for r in rs if (r.get("label") or "") != "healthy"),
            "rec_mean_conf": (round(sum(float(r.get("conf") or 0) for r in rs) / len(rs), 4)
                              if rs else None),
        }
        if include_target:
            t = truth.get(f["field_id"])
            onset = None
            if t and t.get("onset_date"):
                od = _d(t["onset_date"])
                onset = int(0 <= (od - cutoff_d).days <= target_days)
            row.update({"target_window": f"{target_days}d",
                        "target_onset": onset,
                        "label_source": "scenario_truth" if t else None})
        rows.append(row)

    cols = FEATURE_COLUMNS + (TARGET_COLUMNS if include_target else [])
    out_dir = Path(write_dir) if write_dir else FEATURE_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{snapshot_id}.csv"
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols)
        writer.writeheader()
        writer.writerows(rows)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    schema = {"columns": cols, "feature_version": FEATURE_VERSION,
              "cutoff": cutoff_d.isoformat(), "target_window": f"{target_days}d"}
    with store.conn() as c:
        c.execute("""INSERT INTO feature_snapshots(snapshot_id,run_id,feature_version,
                     cutoff_time,target_window,rows_path,row_count,schema_json,sha256,
                     created_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?)""",
                  (snapshot_id, run_id, FEATURE_VERSION, cutoff_d.isoformat(),
                   f"{target_days}d", str(path), len(rows),
                   json.dumps(schema, ensure_ascii=False), digest, _now()))
    return {"snapshot_id": snapshot_id, "rows_path": str(path), "rows": len(rows),
            "sha256": digest, "schema": schema,
            "cutoff": cutoff_d.isoformat(), "target_window": f"{target_days}d"}


def get_snapshot(snapshot_id: str) -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT * FROM feature_snapshots WHERE snapshot_id=?",
                      (snapshot_id,)).fetchone()
    if not r:
        return None
    out = dict(r)
    try:
        out["schema"] = json.loads(out.get("schema_json") or "{}")
    except Exception:
        out["schema"] = {}
    return out


def list_snapshots(run_id: str | None = None, limit: int = 50) -> list[dict]:
    sql, args = "SELECT * FROM feature_snapshots", []
    if run_id:
        sql += " WHERE run_id=?"
        args.append(run_id)
    with store.conn() as c:
        return [dict(r) for r in c.execute(sql + " ORDER BY created_at DESC LIMIT ?",
                                           args + [limit])]


def load_rows(snapshot_id: str) -> list[dict]:
    s = get_snapshot(snapshot_id)
    if not s:
        raise ValueError("snapshot 不存在")
    path = Path(s["rows_path"])
    if not path.exists():
        raise ValueError("snapshot 文件缺失")
    if hashlib.sha256(path.read_bytes()).hexdigest() != s.get("sha256"):
        raise ValueError("snapshot 文件哈希与登记不一致")
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def validate_rows(rows: list[dict], run_id: str, require_target: bool = False) -> dict:
    """消费前校验：schema、run_id 一致性、行数、目标列。"""
    if not rows:
        raise ValueError("快照没有数据行")
    missing = [c for c in FEATURE_COLUMNS if c not in rows[0]]
    if missing:
        raise ValueError(f"特征列缺失：{','.join(missing)}")
    bad = [r["field_id"] for r in rows if r.get("run_id") != run_id]
    if bad:
        raise ValueError(f"{len(bad)} 行 run_id 与快照不一致")
    if require_target and "target_onset" not in rows[0]:
        raise ValueError("训练快照缺少 target_onset")
    return {"rows": len(rows), "columns": len(rows[0]),
            "fields": len({r["field_id"] for r in rows})}
