# -*- coding: utf-8 -*-
"""DataPack 导入：扫描 → 校验 → 质量/泄漏 → 事务导入 → 激活。

契约见 docs/CRG_MASTER_BUILD_BASELINE.md §2。要点：
  - 关键契约错误 → 整包不可激活（登记 status=invalid，保留原因）；
  - 非关键行错误 → 允许部分导入，报告行号；
  - 失败不留活动 pack；重复导入幂等；旧 pack 不删除；
  - images.csv 不含运行时标签；labels.csv 只做登记与泄漏检查，不进入推理链。
"""
from __future__ import annotations

import csv
import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any

from .. import packs, store

ROLE_FILES = {
    "images": "images.csv",
    "labels": "labels.csv",
    "fields": "fields.csv",
    "weather": "weather.csv",
    "observations": "observations.csv",
    "scenarios": "scenarios.csv",
}
REQUIRED_COLUMNS = {
    "images": ("image_id", "relative_path", "crop"),
    "labels": ("image_id",),
    "fields": ("field_id", "crop"),
    "weather": ("weather_id", "event_time", "temp_c", "rh_pct", "rain_mm"),
    "observations": ("observation_id", "observed_at", "crop"),
    "scenarios": ("scenario_id", "crop", "start_date", "end_date"),
}
PACK_ROOT = None  # 由调用方传目录；不设模块级常量，避免测试 monkeypatch 失效


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_csv(path: Path) -> tuple[list[dict], list[str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in reader]
        cols = [c.strip() for c in (reader.fieldnames or [])]
    return rows, cols


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def scan_pack(path: str | Path) -> dict:
    """只读扫描：返回 {manifest, files, errors, warnings, counts, quality}。"""
    root = Path(path)
    errors: list[str] = []
    warnings: list[str] = []
    files: dict[str, dict] = {}
    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        return {"errors": ["缺少 manifest.json"], "warnings": [], "files": {},
                "manifest": None, "counts": {}}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"errors": [f"manifest.json 无法解析：{exc}"], "warnings": [], "files": {},
                "manifest": None, "counts": {}}
    check = packs.validate_manifest(manifest)
    errors.extend(check["errors"])
    warnings.extend(check["warnings"])
    caps = (check["normalized"] or {}).get("capabilities") or {}

    rows_by_role: dict[str, list[dict]] = {}
    for role, name in ROLE_FILES.items():
        p = root / name
        if not p.exists():
            files[role] = {"exists": False, "rows": 0, "columns": []}
            if role in ("images", "fields") and any(caps.values()):
                warnings.append(f"缺少 {name}")
            continue
        try:
            rows, cols = _read_csv(p)
        except Exception as exc:
            errors.append(f"{name} 无法读取：{exc}")
            files[role] = {"exists": True, "rows": 0, "columns": [], "error": str(exc)}
            continue
        rows_by_role[role] = rows
        missing = [c for c in REQUIRED_COLUMNS.get(role, ()) if c not in cols]
        if missing:
            errors.append(f"{name} 缺少必填列：{','.join(missing)}")
        files[role] = {"exists": True, "rows": len(rows), "columns": cols,
                       "sha256": _sha_file(p)}
        if len(rows) == 0:
            warnings.append(f"{name} 没有数据行")

    # 图像：存在性 / 哈希 / 重复
    image_ids: set[str] = set()
    sha_seen: dict[str, str] = {}
    missing_images: list[str] = []
    sha_mismatch: list[str] = []
    dup_images: list[str] = []
    for i, row in enumerate(rows_by_role.get("images", []), start=2):
        iid = row.get("image_id")
        if not iid:
            errors.append(f"images.csv 第 {i} 行缺 image_id")
            continue
        if iid in image_ids:
            dup_images.append(iid)
        image_ids.add(iid)
        rel = row.get("relative_path") or ""
        if not rel:
            errors.append(f"images.csv 第 {i} 行缺 relative_path")
            continue
        p = root / rel
        if not p.exists():
            missing_images.append(f"{iid}:{rel}")
            continue
        digest = _sha_file(p)
        declared = (row.get("sha256") or "").lower()
        if declared and declared != digest:
            sha_mismatch.append(f"{iid}:{rel}")
        if digest in sha_seen:
            warnings.append(f"重复图像内容：{sha_seen[digest]} 与 {iid}")
        else:
            sha_seen[digest] = iid
    if dup_images:
        errors.append(f"images.csv image_id 重复 {len(dup_images)} 个")
    if missing_images:
        errors.append(f"图像文件缺失 {len(missing_images)} 个")
    if sha_mismatch:
        errors.append(f"图像哈希不一致 {len(sha_mismatch)} 个")

    # 标签：引用完整性 + 跨 split 泄漏（group_id / 同图）
    label_rows = rows_by_role.get("labels", [])
    split_of: dict[str, set[str]] = {}
    group_split: dict[str, set[str]] = {}
    unknown_label_ids: list[str] = []
    for i, row in enumerate(label_rows, start=2):
        iid = row.get("image_id")
        if iid and image_ids and iid not in image_ids:
            unknown_label_ids.append(f"第 {i} 行 {iid}")
        split = (row.get("split") or "").strip()
        if iid and split:
            split_of.setdefault(iid, set()).add(split)
        gid = (row.get("group_id") or "").strip()
        if gid and split:
            group_split.setdefault(gid, set()).add(split)
    if unknown_label_ids:
        warnings.append(f"labels.csv 引用未知图片 {len(unknown_label_ids)} 行")
    cross_image = [k for k, v in split_of.items() if len(v) > 1]
    cross_group = [k for k, v in group_split.items() if len(v) > 1]
    if cross_image:
        errors.append(f"同一图片出现在多个 split：{len(cross_image)} 张")
    if cross_group:
        errors.append(f"同一 group 跨 split（数据泄漏）：{len(cross_group)} 组")

    # 地块 / 气象 / 观测引用
    field_ids = {r.get("field_id") for r in rows_by_role.get("fields", []) if r.get("field_id")}
    weather_rows = rows_by_role.get("weather", [])
    weather_unknown = [r.get("field_id") for r in weather_rows
                       if r.get("field_id") and field_ids and r.get("field_id") not in field_ids]
    if weather_unknown:
        warnings.append(f"weather.csv 引用未知地块 {len(weather_unknown)} 行")
    covered = {r.get("field_id") for r in weather_rows if r.get("field_id")}
    uncovered = sorted(field_ids - covered) if field_ids and weather_rows else []
    if uncovered:
        warnings.append(f"{len(uncovered)} 个地块没有气象记录")
    obs_unknown = [r.get("field_id") for r in rows_by_role.get("observations", [])
                   if r.get("field_id") and field_ids and r.get("field_id") not in field_ids]
    if obs_unknown:
        warnings.append(f"observations.csv 引用未知地块 {len(obs_unknown)} 行")

    # 时间/数值字段
    bad_time = 0
    for r in weather_rows:
        ev = (r.get("event_time") or "")
        if ev and len(ev) < 10:
            bad_time += 1
    if bad_time:
        warnings.append(f"weather.csv 时间格式可疑 {bad_time} 行")
    for r in weather_rows:
        for key in ("temp_c", "rh_pct", "rain_mm"):
            if _num(r.get(key)) is None:
                warnings.append(f"weather.csv {key} 非数值行：{r.get('weather_id')}")
                break

    counts = {"images": len(image_ids), "labels": len(label_rows),
              "fields": len(field_ids), "weather": len(weather_rows),
              "observations": len(rows_by_role.get("observations", [])),
              "scenarios": len(rows_by_role.get("scenarios", [])),
              "images_on_disk": len(sha_seen)}
    quality = {
        "ts": _now(), "pack_id": (check["normalized"] or {}).get("pack_id"),
        "source_dir": str(root), "counts": counts,
        "errors": errors, "warnings": warnings,
        "missing_images": missing_images[:50],
        "sha_mismatch": sha_mismatch[:50],
        "cross_split_images": cross_image[:20], "cross_split_groups": cross_group[:20],
        "uncovered_fields": uncovered[:50],
        "critical": len(errors), "warned": len(warnings),
    }
    return {"manifest": check["normalized"], "errors": errors, "warnings": warnings,
            "files": files, "counts": counts, "quality": quality,
            "rows": rows_by_role, "root": str(root)}


def import_pack(path: str | Path, actor: str = "system", quality_dir: str | Path | None = None) -> dict:
    """事务导入。关键错误：登记 invalid，不激活；否则登记 validated + 导入数据行。"""
    scan = scan_pack(path)
    if not scan.get("manifest"):
        raise packs.PackError("；".join(scan["errors"]) or "manifest 不合法")
    manifest = scan["manifest"]
    pid = manifest["pack_id"]
    mode = manifest["mode"]
    quality = scan["quality"]
    qpath = None
    try:
        qdir = Path(quality_dir) if quality_dir else Path(path) / "_quality"
        qdir.mkdir(parents=True, exist_ok=True)
        qpath = qdir / f"{pid}.json"
        qpath.write_text(json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        qpath = None

    with store.conn() as c:
        # 同 pack_id 重复导入：先清掉该包派生数据，再写；旧包记录不删
        c.execute("DELETE FROM pack_files WHERE pack_id=?", (pid,))
        c.execute("DELETE FROM fields WHERE pack_id=?", (pid,))
        c.execute("DELETE FROM observations WHERE pack_id=? AND source='datapack'", (pid,))
        c.execute("DELETE FROM scenario_weather WHERE pack_id=?", (pid,))
        c.execute("DELETE FROM scenarios WHERE pack_id=?", (pid,))
        for role, info in scan["files"].items():
            if not info.get("exists"):
                continue
            c.execute("""INSERT INTO pack_files(pack_id,rel_path,role,sha256,bytes,rows,
                         status,detail_json,created_at)
                         VALUES(?,?,?,?,?,?,?,?,?)""",
                      (pid, ROLE_FILES[role], role, info.get("sha256"), None,
                       info.get("rows"), "ok", json.dumps(
                           {"columns": info.get("columns")}, ensure_ascii=False), _now()))
        status = "invalid" if scan["errors"] else "validated"
        raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        caps = manifest["capabilities"]
        c.execute("""INSERT INTO packs(pack_id,pack_version,schema_version,name,mode,source,
                     license,created_at,manifest_json,manifest_sha256,capabilities_json,
                     crop_scope_json,pest_scope_json,region_scope_json,status,quality_json,
                     activated_at,created_by)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(pack_id) DO UPDATE SET
                     pack_version=excluded.pack_version, schema_version=excluded.schema_version,
                     name=excluded.name, mode=excluded.mode, source=excluded.source,
                     license=excluded.license, created_at=excluded.created_at,
                     manifest_json=excluded.manifest_json,
                     manifest_sha256=excluded.manifest_sha256,
                     capabilities_json=excluded.capabilities_json,
                     crop_scope_json=excluded.crop_scope_json,
                     pest_scope_json=excluded.pest_scope_json,
                     region_scope_json=excluded.region_scope_json,
                     status=excluded.status, quality_json=excluded.quality_json,
                     activated_at=NULL, created_by=excluded.created_by""",
                  (pid, manifest["pack_version"], manifest["schema_version"], manifest["name"],
                   mode, manifest["source"], manifest["license"], manifest["created_at"],
                   raw, digest, json.dumps(caps, ensure_ascii=False),
                   json.dumps(manifest["crop_scope"], ensure_ascii=False),
                   json.dumps(manifest["pest_scope"], ensure_ascii=False),
                   json.dumps(manifest["region_scope"], ensure_ascii=False),
                   status, json.dumps(quality, ensure_ascii=False), None, actor))
        imported = {"fields": 0, "observations": 0, "weather": 0, "scenarios": 0}
        if status == "validated":
            imported = _import_rows(c, pid, mode, scan["root"], scan["rows"])
        c.execute("""UPDATE packs SET quality_json=? WHERE pack_id=?""",
                  (json.dumps({**quality, "imported": imported}, ensure_ascii=False), pid))
    return {"pack_id": pid, "status": status, "errors": scan["errors"],
            "warnings": scan["warnings"], "counts": scan["counts"],
            "imported": imported, "quality_path": str(qpath) if qpath else None}


def _import_rows(c, pid: str, mode: str, root: str, rows: dict) -> dict:
    n = {"fields": 0, "observations": 0, "weather": 0, "scenarios": 0}
    for r in rows.get("fields", []):
        fid = r.get("field_id")
        if not fid:
            continue
        c.execute("""INSERT INTO fields(field_id,country,province,county,name,crop,lat,lng,
                     area_ha,owner,created_ts,data_version,run_id,pack_id,execution_scope,
                     planting_date,growth_stage)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(field_id) DO UPDATE SET
                     country=excluded.country, province=excluded.province,
                     county=excluded.county, name=excluded.name, crop=excluded.crop,
                     lat=excluded.lat, lng=excluded.lng, area_ha=excluded.area_ha,
                     pack_id=excluded.pack_id, execution_scope=excluded.execution_scope,
                     planting_date=excluded.planting_date,
                     growth_stage=excluded.growth_stage""",
                  (fid, r.get("country"), r.get("province"), r.get("county"),
                   r.get("name") or fid, r.get("crop"), _num(r.get("lat")), _num(r.get("lng")),
                   _num(r.get("area_ha")), r.get("owner"), _now(),
                   f"pack:{pid}", None, pid, mode,
                   r.get("planting_date"), r.get("growth_stage")))
        n["fields"] += 1
    for r in rows.get("observations", []):
        oid = r.get("observation_id")
        if not oid:
            continue
        c.execute("""INSERT INTO observations(id,ts,record_id,region,crop,disease,disease_zh,
                     week,source,note,actor,created_ts,field_id,county,confidence,triage,
                     warning_id,assessment_id,qualification,run_id,pack_id,execution_scope,
                     severity,observed_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(id) DO UPDATE SET note=excluded.note,
                     field_id=excluded.field_id, pack_id=excluded.pack_id,
                     severity=excluded.severity, observed_at=excluded.observed_at""",
                  (oid, r.get("observed_at") or _now(), None,
                   r.get("province") or "unknown", r.get("crop"),
                   r.get("pest_id"), None, r.get("observed_at", "")[:10], r.get("source") or "datapack",
                   r.get("note") or "", r.get("actor") or "pack", _now(), r.get("field_id"),
                   r.get("county"), None, None, None, None,
                   "unvalidated", None, pid, mode,
                   r.get("severity") or None, r.get("observed_at") or None))
        n["observations"] += 1
    for r in rows.get("weather", []):
        wid = r.get("weather_id")
        if not wid:
            continue
        c.execute("""INSERT OR REPLACE INTO scenario_weather(weather_id,run_id,pack_id,
                     scenario_id,field_id,event_time,valid_time,issued_at,temp_c,rh_pct,
                     rain_mm,wind_ms,source,data_status,created_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (f"{pid}:{wid}", None, pid, None, r.get("field_id"),
                   r.get("event_time"), r.get("valid_time"), r.get("issued_at"),
                   _num(r.get("temp_c")), _num(r.get("rh_pct")), _num(r.get("rain_mm")),
                   _num(r.get("wind_ms")), r.get("source") or "pack",
                   r.get("data_status") or "observed", _now()))
        n["weather"] += 1
    for r in rows.get("scenarios", []):
        sid = r.get("scenario_id")
        if not sid:
            continue
        c.execute("""INSERT OR REPLACE INTO scenarios(scenario_id,scenario_name,crop,disease,
                     location_country,location_province,county,latitude,longitude,
                     assumed_start_date,assumed_end_date,dataset_id,scenario_assumption,
                     weather_regime,label_mode,qualification,created_ts,created_by,
                     run_id,pack_id,execution_scope)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (f"{pid}:{sid}", r.get("name") or sid, r.get("crop"), r.get("pest_id"),
                   r.get("country"), r.get("province"), r.get("county"),
                   _num(r.get("lat")), _num(r.get("lng")),
                   r.get("start_date"), r.get("end_date"), None,
                   r.get("assumptions") or "", r.get("weather_regime"), "pack",
                   "simulation" if mode == "scenario" else "unvalidated",
                   _now(), "pack", None, pid, mode))
        n["scenarios"] += 1
    return n


def activate_pack(pack_id: str, actor: str = "system") -> dict:
    p = packs.get_pack(pack_id)
    if not p:
        raise packs.PackError("pack 不存在")
    if p["status"] == "invalid":
        raise packs.PackError("pack 存在关键契约错误，不能激活")
    with store.conn() as c:
        c.execute("""UPDATE packs SET status='inactive'
                     WHERE mode=? AND status='active' AND pack_id!=?""",
                  (p["mode"], pack_id))
        c.execute("UPDATE packs SET status='active', activated_at=? WHERE pack_id=?",
                  (_now(), pack_id))
    return packs.get_pack(pack_id) or {}


def deactivate_pack(pack_id: str) -> dict:
    with store.conn() as c:
        c.execute("UPDATE packs SET status='validated', activated_at=NULL WHERE pack_id=?",
                  (pack_id,))
    return packs.get_pack(pack_id) or {}


def pack_quality(pack_id: str) -> dict:
    p = packs.get_pack(pack_id)
    if not p:
        raise packs.PackError("pack 不存在")
    return p.get("quality") or {}
