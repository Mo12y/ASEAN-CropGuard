# -*- coding: utf-8 -*-
"""v4 一键演示数据：地块 → 历史观测 → 图包批次 → 诊断预警 → 地块趋势 → 数据目录。

    python -m cropguard.pipeline.seed_v4 --reset

做四件事：
  1. 生成/复用第三层地块仿真与回测模型；
  2. 建 36 个地块与历史观测时间线；
  3. 造一个 7 地块 × 3 个观测周的田间图包，走 raw→ODS→DWD→DWS→ADS；
  4. 生成 1–4 步地块趋势、数据目录与运行记录。

产出全部落在 data_v4/，可重复执行；--reset 会清空演示库与批次分层。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from pathlib import Path

import pandas as pd
from PIL import Image

from .. import batch, catalog, config, field_trend, registry, repo, store, vision

ROOT = config.ROOT / "data_v4"
DEMO = ROOT / "demo_pack"
ADMIN_PW = os.environ.get("AGRI_ADMIN_PASSWORD") or "123456"
SOURCES = {
    "rice": config.ROOT.parent / "thesis_materials" / "research" / "data_probes" /
            "data_expansion" / "candidates" / "rice_multi" / "images",
    "durian": config.ROOT / "data" / "field" / "images" / "test",
}
FIELDS = [
    ("F-LA-01", "rice", "blast"), ("F-LA-02", "rice", "blast"),
    ("F-CT-01", "rice", "blast"), ("F-SB-01", "rice", "blast"),
    ("F-KD-01", "rice", "healthy"),
    ("F-CB-01", "durian", "anthracnose"), ("F-DV-01", "durian", "anthracnose"),
]
DATES = ("2026-11-03", "2026-11-10", "2026-11-17")


def reset() -> None:
    db = Path(store.DB_PATH)
    for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        if p.exists():
            p.unlink()
    for name in ("raw", "ods", "dwd", "dws", "ads", "uploads"):
        shutil.rmtree(ROOT / name, ignore_errors=True)
    shutil.rmtree(DEMO, ignore_errors=True)
    print("[seed] 演示库与批次分层已清空", flush=True)


def seed_users() -> None:
    store.ensure_admin(ADMIN_PW)
    for username, pw, role, status, province in (
            ("analyst", "Analyst2026", "analyst", "active", "long_an_vn"),
            ("field", "Field2026", "field", "active", "long_an_vn"),
            ("pending_farmer", "Farmer2026", "field", "pending", "long_an_vn")):
        if not repo.user_info(username):
            repo.create_user(username, pw, role, status=status,
                             nickname={"analyst": "区域分析员", "field": "田间管理员",
                                       "pending_farmer": "待审核农户"}.get(username, username),
                             org="CropGuard", province=province)


def seed_fields() -> None:
    for f in field_trend.fields_meta():
        repo.upsert_field({**f, "lat": config.REGIONS[f["province"]]["lat"],
                           "lng": config.REGIONS[f["province"]]["lng"],
                           "data_version": registry.DATA_VERSION,
                           "name": f["name"]})


def seed_history(weeks: int = 20) -> int:
    p = ROOT / "field_trend" / "signal" / "series.csv"
    if not p.exists():
        return 0
    df = pd.read_csv(p)
    df = df[(df.observed == 1) & (df.week <= "2026-10-27")].copy()
    df = df.sort_values("week").groupby("field_id").tail(weeks)
    n = 0
    for r in df.itertuples():
        healthy = r.severity < 0.5
        disease = "healthy" if healthy else r.disease
        disease_zh = "健康" if healthy else {"blast": "稻瘟病",
                                            "anthracnose": "炭疽病"}.get(disease, disease)
        repo.add_observation({
            "ts": str(r.week) + "T09:00:00", "province": r.province,
            "county": r.county, "field_id": r.field_id, "crop": r.crop,
            "disease": disease, "disease_zh": disease_zh,
            "confidence": round(float(r.confidence or 0.7), 4),
            "triage": "auto", "source": "field_history", "actor": "seed",
        })
        n += 1
    return n


def _pick(folder: Path, n: int, start: int = 0) -> list[Path]:
    files = sorted([p for p in folder.iterdir() if p.is_file()])
    if len(files) < start + n:
        start = 0
    return files[start:start + n]


def build_demo_pack() -> dict:
    """7 个地块 × 3 周 × 2 张 = 42 张图；同地块同周可形成地块级诊断。"""
    img_dir = DEMO / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    blast = _pick(SOURCES["rice"] / "minhhungg" / "blast", 30)
    healthy = _pick(SOURCES["rice"] / "paddy_doctor" / "healthy", 6)
    anth = _pick(SOURCES["durian"] / "anthracnose_disease", 12)
    pools = {"blast": blast, "healthy": healthy, "anthracnose": anth}
    idx = {k: 0 for k in pools}
    rows = []
    meta = {f["field_id"]: f for f in field_trend.fields_meta()}
    for field_id, crop, disease in FIELDS:
        f = meta[field_id]
        for d_i, d in enumerate(DATES):
            for k in (1, 2):
                src = pools[disease][idx[disease]]
                idx[disease] += 1
                name = f"{field_id}_{d.replace('-', '')}_{k}.jpg"
                im = Image.open(src).convert("RGB")
                im.thumbnail((640, 640))
                im.save(img_dir / name, "JPEG", quality=88)
                rows.append({
                    "filename": name, "captured_at": d + " 08:30",
                    "country": f["country"], "province": f["province"],
                    "county": f["county"], "crop": crop, "field_id": field_id,
                    "lat": config.REGIONS[f["province"]]["lat"],
                    "lng": config.REGIONS[f["province"]]["lng"],
                    "note": f"第 {d_i + 1} 次巡田",
                })
    manifest = pd.DataFrame(rows)
    manifest.to_csv(DEMO / "manifest.csv", index=False, encoding="utf-8-sig")
    return {"rows": len(rows), "fields": len(FIELDS), "images": str(img_dir),
            "manifest": str(DEMO / "manifest.csv")}


def run_demo_batch() -> dict:
    manifest_raw = (DEMO / "manifest.csv").read_bytes()
    files = [(p.name, p.read_bytes()) for p in sorted((DEMO / "images").iterdir())]
    b = batch.create_batch("admin", files, manifest_raw, "manifest.csv")
    out = batch.run(b["batch_id"], "admin")
    return {**out, "batch_id": b["batch_id"]}


def seed_forecasts(top_trend: int = 8) -> dict:
    saved, trend_warnings = 0, 0
    fields = repo.list_fields()
    scored = []
    for f in fields:
        fc = field_trend.forecast_field(f["field_id"])
        if not fc.get("available"):
            continue
        rows = []
        h1 = None
        disease = field_trend.DISEASE_BY_CROP.get(f.get("crop"))
        for h in fc["horizons"]:
            if h["horizon"] == 1:
                h1 = h
            rows.append({
                "id": f"FF-{f['field_id']}-{h['horizon']}-{int(time.time() * 1000)}",
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "field_id": f["field_id"],
                "crop": f.get("crop"), "disease": disease,
                "horizon": h["horizon"], "probability": h["probability"],
                "threshold": h["threshold"], "uncertainty": h["uncertainty"],
                "level": h["level"], "target_ts": None,
                "model_version": fc["model_version"],
                "data_version": registry.DATA_VERSION, "features_json": None,
            })
        repo.save_field_forecast(rows)
        saved += len(rows)
        if h1 and h1["level"] in ("warning", "urgent"):
            scored.append((h1["probability"], f, h1, disease))
    scored.sort(key=lambda x: -x[0])
    for p, f, h1, disease in scored[:top_trend]:
        from .. import assessments
        aid = assessments.assess_trend(f, {**h1, "disease": disease, "available": True},
                                       actor="seed")
        if aid.get("warning_id"):
            trend_warnings += 1
    return {"forecasts": saved, "trend_warnings": trend_warnings,
            "fields_scored": len(scored)}


def run(reset_first: bool = True, retrain_trend: bool = False) -> dict:
    t0 = time.time()
    if reset_first:
        reset()
    repo.init()
    seed_users()
    seed_fields()
    # 第三层：仿真 + 回测 + 模型
    metrics_path = field_trend.MODEL_ROOT / "signal" / "metrics.json"
    if retrain_trend or not metrics_path.exists():
        print("[seed] 训练地块趋势模型（4 情景）…", flush=True)
        field_trend.run_all()
    else:
        print("[seed] 复用地块趋势模型", metrics_path, flush=True)
    n_hist = seed_history()
    print(f"[seed] 历史观测 {n_hist} 条", flush=True)
    pack = build_demo_pack()
    print(f"[seed] 演示图包 {pack['rows']} 张 / {pack['fields']} 地块", flush=True)
    b = run_demo_batch()
    print(f"[seed] 批次 {b['batch_id']} → {b['status']} ok={b['n_ok']} fail={b['n_fail']}",
          flush=True)
    trend = seed_forecasts()
    cat = catalog.build()
    run_id = "RUN-" + time.strftime("%Y%m%d%H%M%S")
    registry.register_run(run_id, "seed_v4", {
        "scenario": "signal", "fields": 36, "demo_fields": len(FIELDS),
        "dates": list(DATES), "pack": pack,
    }, field_trend.SEED, [
        "data_v4/field_trend/signal/series.csv",
        "data_v4/field_trend/signal/truth.csv",
        "models_v4/field_trend/signal/metrics.json",
        f"data_v4/raw/{b['batch_id']}",
        f"data_v4/ads/{b['batch_id']}/summary.json",
        "data_v4/registry/data_card.json",
    ], "ok")
    summary = {
        "run_id": run_id, "batch_id": b["batch_id"], "batch_status": b["status"],
        "n_ok": b["n_ok"], "n_fail": b["n_fail"],
        "n_dup": b.get("n_duplicate", b.get("n_dup", 0)),
        "field_warnings": b["field_warnings"], "region_warnings": b["region_warnings"],
        "history_observations": n_hist, "pack": pack, "trend": trend,
        "catalog_version": cat["catalog_version"],
        "users": {"admin": ADMIN_PW, "analyst": "Analyst2026",
                  "field": "Field2026", "pending": "pending_farmer"},
        "elapsed_s": round(time.time() - t0, 1),
    }
    (ROOT / "demo_pack" / "seed_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--retrain-trend", action="store_true")
    ap.add_argument("--keep", action="store_true", help="不重置，追加运行（可能触发重复去重）")
    args = ap.parse_args()
    out = run(reset_first=not args.keep, retrain_trend=args.retrain_trend)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
