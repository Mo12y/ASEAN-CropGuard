# -*- coding: utf-8 -*-
"""图包批处理链路：raw → ODS → DWD → DWS → ADS。

输入：图片 + 清单（manifest.csv / manifest.json）；清单字段：
    filename, captured_at, country, province, county, crop, field_id, lat, lng, note

分层（全部落盘，可重跑、可追溯）：
    data_v4/raw/<batch_id>/     原图 + 清单 + SHA256（不可变）
    data_v4/ods/<batch_id>/     校验/去重/标准化结果（validation.csv / standardized.csv）
    data_v4/dwd/<batch_id>/     识别记录 + 观测记录
    data_v4/dws/<batch_id>/     地块 / 省县聚合
    data_v4/ads/<batch_id>/     诊断预警 + 批次摘要

设计约束：
  - raw 不改写；每次重跑只写 ODS 之后的分层；
  - 失败项有错误码与原因，可重跑；
  - 每条识别可追到批次、文件名、SHA256；
  - 同一 SHA256 不重复入库（批内与库内都去重）。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import time
from collections import defaultdict
from pathlib import Path

from PIL import Image, ImageOps

from . import (assessments, config, cropgate, domain, registry, repo, store, vision,
               warnings as warn_policy)
from .chain import inference

ROOT = config.ROOT / "data_v4"
RAW, ODS, DWD, DWS, ADS = (ROOT / "raw", ROOT / "ods", ROOT / "dwd",
                           ROOT / "dws", ROOT / "ads")
LAYERS = {"raw": RAW, "ods": ODS, "dwd": DWD, "dws": DWS, "ads": ADS}

MANIFEST_FIELDS = ["filename", "captured_at", "country", "province", "county",
                   "crop", "field_id", "lat", "lng", "note"]
ALIASES = {
    "filename": ["filename", "file", "file_name", "name", "image", "图片", "文件名", "图像"],
    "captured_at": ["captured_at", "captured", "time", "shot_at", "timestamp", "拍摄时间", "时间"],
    "country": ["country", "国家"],
    "province": ["province", "state", "region", "省", "州", "省份"],
    "county": ["county", "district", "town", "县", "乡镇"],
    "crop": ["crop", "作物"],
    "field_id": ["field_id", "field", "plot", "地块", "地块id", "地块ID"],
    "lat": ["lat", "latitude", "纬度"],
    "lng": ["lng", "lon", "long", "longitude", "经度"],
    "note": ["note", "remark", "备注"],
}
CROP_ALIASES = {"rice": "rice", "paddy": "rice", "水稻": "rice", "稻": "rice",
                "durian": "durian", "榴莲": "durian", "木薯": "cassava", "cassava": "cassava",
                "healthy": "rice"}
COUNTRY_ALIASES = {"vn": "VN", "vietnam": "VN", "việt nam": "VN", "越南": "VN",
                   "th": "TH", "thailand": "TH", "泰国": "TH",
                   "ph": "PH", "philippines": "PH", "菲律宾": "PH",
                   "my": "MY", "malaysia": "MY", "马来西亚": "MY",
                   "id": "ID", "indonesia": "ID", "印度尼西亚": "ID", "印尼": "ID",
                   "kh": "KH", "cambodia": "KH", "柬埔寨": "KH"}
MAX_BYTES = 20 * 1024 * 1024
MIN_SIDE = 64


# ---------------------------------------------------------------- 工具
def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _safe_name(name: str) -> str:
    name = os.path.basename(name.replace("\\", "/"))
    name = re.sub(r"[^\w.\-()\u4e00-\u9fa5]", "_", name)
    return name or "image.jpg"


def _rel(p: Path) -> str:
    """仓库内路径写相对路径；上传目录在仓库外时保留绝对路径（不抛 ValueError）。"""
    try:
        return str(Path(p).relative_to(config.ROOT)).replace("\\", "/")
    except ValueError:
        return str(Path(p)).replace("\\", "/")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def _dir(layer: str, batch_id: str) -> Path:
    p = LAYERS[layer] / batch_id
    p.mkdir(parents=True, exist_ok=True)
    return p


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- 清单
def normalize_key(k: str) -> str:
    k = (k or "").strip().lower().replace(" ", "_").replace("-", "_")
    for canon, alts in ALIASES.items():
        if k in [a.lower() for a in alts]:
            return canon
    return k


def parse_manifest(raw: bytes, name: str) -> list[dict]:
    text = _decode(raw)
    if name.lower().endswith(".json") or text.strip().startswith(("{", "[")):
        data = json.loads(text)
        rows = data.get("files") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError("清单 JSON 需要 files 数组")
        return [{(normalize_key(k)): v for k, v in r.items()} for r in rows if isinstance(r, dict)]
    reader = csv.DictReader(io.StringIO(text))
    out = []
    for r in reader:
        out.append({normalize_key(k): (v or "").strip() for k, v in r.items()})
    return out


def _crop(v: str | None) -> str | None:
    key = (v or "").strip().lower()
    return CROP_ALIASES.get(key, key or None)


def _country(v: str | None) -> str | None:
    key = (v or "").strip().lower()
    return COUNTRY_ALIASES.get(key, (v or "").strip().upper() or None)


def _time(v: str | None) -> str | None:
    if not v:
        return None
    v = str(v).strip().replace("/", "-")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                "%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y"):
        try:
            return time.strftime("%Y-%m-%dT%H:%M:%S", time.strptime(v, fmt))
        except ValueError:
            continue
    return None


def manifest_template() -> list[dict]:
    return [{"filename": "IMG_0001.jpg", "captured_at": "2026-11-10 08:30",
             "country": "VN", "province": "long_an_vn", "county": "tan_an",
             "crop": "rice", "field_id": "F-LA-01", "lat": 10.53, "lng": 106.41,
             "note": ""}]


# ---------------------------------------------------------------- 创建批次
def create_batch(username: str, files: list[tuple[str, bytes]],
                 manifest_raw: bytes | None = None, manifest_name: str | None = None,
                 defaults: dict | None = None) -> dict:
    defaults = defaults or {}
    batch_id = "B-" + time.strftime("%Y%m%d%H%M%S") + "-" + hashlib.md5(
        (username + str(time.time())).encode()).hexdigest()[:4]
    raw_dir = _dir("raw", batch_id)
    img_dir = raw_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)

    # 保存原始文件（同名自动加序号）
    saved: dict[str, str] = {}
    used: set[str] = set()
    for name, raw in files:
        base = _safe_name(name)
        target = base
        i = 1
        while target.lower() in used:
            stem, ext = os.path.splitext(base)
            target = f"{stem}__{i}{ext}"
            i += 1
        used.add(target.lower())
        (img_dir / target).write_bytes(raw)
        saved[base] = target

    # 清单 → 标准化
    rows = []
    if manifest_raw:
        try:
            rows = parse_manifest(manifest_raw, manifest_name or "manifest.csv")
        except Exception as e:
            shutil.rmtree(raw_dir, ignore_errors=True)
            raise ValueError(f"清单解析失败：{e}")
        (raw_dir / ("manifest" + (".json" if (manifest_name or "").lower().endswith(".json")
                                  else ".csv"))).write_bytes(manifest_raw)
    # 没有清单：用表单默认值 + 文件名生成
    if not rows:
        rows = [{"filename": n, "captured_at": defaults.get("captured_at") or now(),
                 "country": defaults.get("country"), "province": defaults.get("province"),
                 "county": defaults.get("county"), "crop": defaults.get("crop"),
                 "field_id": defaults.get("field_id"), "lat": defaults.get("lat"),
                 "lng": defaults.get("lng"), "note": "由上传表单生成"} for n, _ in files]

    # 标准化并落 raw/manifest_normalized.csv
    norm_rows = []
    file_sha = {}
    for name, raw in files:
        file_sha[_safe_name(name)] = _sha(raw)
    for i, r in enumerate(rows, 1):
        base = _safe_name(str(r.get("filename") or ""))
        target = saved.get(base)
        norm = {
            "row": i, "filename": base, "stored_name": target or "",
            "captured_at": _time(r.get("captured_at")) or now(),
            "country": _country(r.get("country")) or defaults.get("country"),
            "province": (r.get("province") or defaults.get("province") or "").strip(),
            "county": (r.get("county") or defaults.get("county") or "").strip(),
            "crop": _crop(r.get("crop")) or _crop(defaults.get("crop")),
            "field_id": (r.get("field_id") or defaults.get("field_id") or "").strip(),
            "lat": r.get("lat") or defaults.get("lat"),
            "lng": r.get("lng") or defaults.get("lng"),
            "note": r.get("note") or "",
            "sha256": file_sha.get(base),
        }
        norm_rows.append(norm)
    _write_csv(raw_dir / "manifest_normalized.csv", norm_rows, MANIFEST_FIELDS + ["row", "stored_name", "sha256"])
    (raw_dir / "_meta.json").write_text(json.dumps({
        "batch_id": batch_id, "username": username, "created_ts": now(),
        "manifest_name": manifest_name, "n_files": len(norm_rows),
        "defaults": defaults,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (raw_dir / "sha256.json").write_text(json.dumps(file_sha, ensure_ascii=False, indent=2),
                                         encoding="utf-8")

    crops = {r["crop"] for r in norm_rows if r.get("crop")}
    provs = {r["province"] for r in norm_rows if r.get("province")}
    countries = {r["country"] for r in norm_rows if r.get("country")}
    repo.create_batch({
        "batch_id": batch_id, "username": username, "status": "pending",
        "crop": (list(crops)[0] if len(crops) == 1 else defaults.get("crop")),
        "country": (list(countries)[0] if len(countries) == 1 else defaults.get("country")),
        "province": (list(provs)[0] if len(provs) == 1 else defaults.get("province")),
        "county": defaults.get("county"),
        "field_id": defaults.get("field_id"), "n_files": len(norm_rows),
        "manifest_name": manifest_name,
        "manifest_sha256": _sha(manifest_raw) if manifest_raw else None,
        "raw_dir": _rel(raw_dir),
        "model_version": registry.VISION_VERSION.get(defaults.get("crop") or "", "auto"),
        "data_version": registry.DATA_VERSION,
    })
    for r in norm_rows:
        repo.add_batch_file({
            "batch_id": batch_id, "filename": r["filename"], "status": "pending",
            "sha256": r["sha256"], "size_bytes": ((img_dir / r["stored_name"]).stat().st_size
                                                  if r["stored_name"] else None),
            "captured_at": r["captured_at"], "crop": r["crop"], "country": r["country"],
            "province": r["province"], "county": r["county"], "field_id": r["field_id"],
            "lat": _num(r["lat"]), "lng": _num(r["lng"]), "created_ts": now(),
            "layer": "raw",
        })
    store.log_event(username, "batch_create", batch_id,
                    {"n_files": len(norm_rows), "manifest": manifest_name})
    return repo.get_batch(batch_id)


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 运行
def run(batch_id: str, actor: str = "system", retry: bool = False) -> dict:
    batch = repo.get_batch(batch_id)
    if not batch:
        raise ValueError("批次不存在")
    raw_dir = config.ROOT / batch["raw_dir"]
    img_dir = raw_dir / "images"
    norm = _read_csv(raw_dir / "manifest_normalized.csv")
    norm_by_name = {r["filename"]: r for r in norm}
    files = repo.list_batch_files(batch_id)
    if retry:
        files = [f for f in files if f["status"] in ("failed", "rejected")]
        if not files:
            return {"batch_id": batch_id, "status": batch["status"], "retried": 0}
    repo.update_batch(batch_id, status="validating", started_ts=now(),
                      finished_ts=None, error=None)
    store.log_event(actor, "batch_validate", batch_id, {"retry": retry, "n": len(files)})

    # ---------------------------------------------------------------- ODS
    ods_dir = _dir("ods", batch_id)
    seen_sha: dict[str, str] = {}
    valid = []
    for f in files:
        row = norm_by_name.get(f["filename"], {})
        err, code = None, None
        stored = row.get("stored_name") or f["filename"]
        path = img_dir / stored
        raw = None
        if not stored or not path.exists():
            err, code = "原图缺失", "missing_file"
        else:
            raw = path.read_bytes()
            if len(raw) > MAX_BYTES:
                err, code = "文件超过 20MB", "too_large"
            else:
                try:
                    with Image.open(io.BytesIO(raw)) as im:
                        im.verify()
                    with Image.open(io.BytesIO(raw)) as im:
                        im = ImageOps.exif_transpose(im).convert("RGB")
                        w, h = im.size
                        if min(w, h) < MIN_SIDE:
                            err, code = f"分辨率过低 {w}×{h}", "low_resolution"
                except Exception:
                    err, code = "图片无法读取或已损坏", "unreadable"
        if not err:
            if not row.get("field_id"):
                err, code = "清单缺少地块 ID", "missing_field_id"
            elif row.get("crop") not in ("rice", "durian"):
                err, code = f"不支持的作物：{row.get('crop') or '空'}", "unsupported_crop"
            elif row.get("province") not in config.REGIONS:
                err, code = f"不支持的省/州：{row.get('province') or '空'}", "unsupported_region"
            elif row.get("county") and row["county"] not in [
                    c["key"] for c in config.COUNTIES.get(row["province"], [])]:
                err, code = f"不支持的县/乡镇：{row['county']}", "unsupported_county"
            elif not row.get("country"):
                err, code = "清单缺少国家", "missing_country"
        if not err:
            sha = _sha(raw)
            if sha in seen_sha:
                err, code = f"批内重复（同 {seen_sha[sha]}）", "duplicate_sha"
            else:
                seen_sha[sha] = row["filename"]
                with store.conn() as c:
                    dup = c.execute("SELECT id FROM recognitions WHERE sha256=? LIMIT 1",
                                    (sha,)).fetchone()
                if dup:
                    err, code = f"库内已存在（{dup['id']}）", "duplicate_sha"
        status = "failed" if err else "ready"
        repo.update_batch_file(batch_id, f["filename"], status=status, error_code=code,
                               error_msg=err, layer="ods")
        if err:
            store.log_event(actor, "batch_file_reject", f["filename"],
                            {"batch_id": batch_id, "code": code, "error": err})
        else:
            valid.append({**f, "row": row, "sha256": _sha(raw), "path": path})

    ods_rows = []
    for f in repo.list_batch_files(batch_id):
        ods_rows.append({**f, "layer": "ods"})
    _write_csv(ods_dir / "validation.csv", ods_rows,
               ["batch_id", "filename", "status", "error_code", "error_msg", "sha256",
                "crop", "country", "province", "county", "field_id", "captured_at", "layer"])
    quality = {
        "n_files": len(files), "n_ready": len(valid),
        "n_failed": len(files) - len(valid),
        "n_duplicate": sum(1 for f in files if repo.get_batch_file(batch_id, f["filename"]).get("error_code") == "duplicate_sha"),
        "min_side": MIN_SIDE, "max_bytes": MAX_BYTES,
    }
    (ods_dir / "quality.json").write_text(json.dumps(quality, ensure_ascii=False, indent=2),
                                          encoding="utf-8")

    repo.update_batch(batch_id, status="processing", started_ts=batch.get("started_ts") or now())
    store.log_event(actor, "batch_process", batch_id, quality)

    # ---------------------------------------------------------------- DWD
    dwd_dir = _dir("dwd", batch_id)
    recs, new_obs, assessed = [], [], []
    for f in valid:
        row = f["row"]
        try:
            img = ImageOps.exif_transpose(Image.open(f["path"])).convert("RGB")
            # 在线/批量共用同一条推理入口（chain.inference）
            gate = inference.route(img, row.get("crop"))
            pred = gate.get("pred") or {}
            rid = "R-" + time.strftime("%Y%m%d%H%M%S") + "-" + hashlib.md5(
                (f["filename"] + batch_id).encode()).hexdigest()[:5]
            crop = pred.get("crop") or gate.get("crop_declared") or "unknown"
            label = pred.get("label") or "unknown"
            label_zh = pred.get("label_zh") or "无法判断"
            rec = {
                "id": rid, "ts": row.get("captured_at") or now(),
                "crop": crop, "label": label, "label_zh": label_zh,
                "conf": pred.get("conf"), "triage": pred.get("triage") or "reject",
                "ood_dist": pred.get("ood_dist"),
                "region": row.get("province"), "image_path": _rel(f["path"]),
                "record_type": "model", "provenance": "batch",
                "model_version": pred.get("model_version"), "data_version": registry.DATA_VERSION,
                "username": actor, "batch_id": batch_id, "sha256": f["sha256"],
                "top3_json": json.dumps(pred.get("top3") or [], ensure_ascii=False),
                "raw_conf": pred.get("raw_conf"), "temperature": pred.get("temperature"),
                "confirm_status": "pending", "field_id": row.get("field_id"),
                "county": row.get("county"),
                "crop_declared": gate.get("crop_declared"),
                "crop_pred": gate.get("crop_pred"),
                "crop_route": gate.get("route"),
                "image_quality_json": json.dumps(gate.get("image_quality") or {},
                                                 ensure_ascii=False),
                "route_json": json.dumps({
                    "crop_gate": {
                        "route": gate.get("route"),
                        "reasons": gate.get("reasons"),
                        "image_quality": gate.get("image_quality"),
                        "results": [{k: r.get(k) for k in (
                            "crop", "label", "conf", "triage", "ood_dist",
                            "ood_threshold", "model_version")} for r in gate.get("results") or []],
                    }
                }, ensure_ascii=False),
            }
            # 严重度：与在线单图同一套判定（可信 + 病叶才评）
            sev = inference.assess_severity(img, gate, label)
            if sev.get("status") == "assessed":
                rec["severity"] = sev.get("level")
            repo.add_recognition(rec)
            a = assessments.assess_recognition(
                rec, gate, actor=actor, emit_warning=False,
                severity=sev,
                evidence_extra={"batch_id": batch_id, "filename": f["filename"],
                                "source": "batch"})
            rec["assessment"] = a
            rec["task_status"] = a["task_status"]
            rec["risk_level"] = a["risk_level"]
            rec["trust_status"] = a["trust_status"]
            repo.update_batch_file(batch_id, f["filename"], status="processed",
                                   recognition_id=rid, layer="dwd", error_code=None,
                                   error_msg=None)
            recs.append(rec)
            if a["trust_status"] == "reliable":
                o = repo.add_observation({
                    "record_id": rid, "ts": rec["ts"], "province": row.get("province"),
                    "county": row.get("county"), "field_id": row.get("field_id"),
                    "crop": crop, "disease": label,
                    "disease_zh": label_zh, "confidence": pred.get("conf"),
                    "triage": pred.get("triage"), "source": "batch", "actor": actor,
                    "assessment_id": a["id"],
                })
                new_obs.append(o)
            if a["trust_status"] == "reliable" and a["risk_level"] in ("warning", "urgent"):
                assessed.append({"rec": rec, "assessment": a})
            repo.upsert_field({
                "field_id": row["field_id"], "country": row.get("country"),
                "province": row.get("province"), "county": row.get("county"),
                "name": row["field_id"], "crop": crop if crop != "unknown" else (
                    row.get("crop") or None),
                "lat": _num(row.get("lat")), "lng": _num(row.get("lng")),
                "data_version": registry.DATA_VERSION,
            })
        except Exception:
            repo.update_batch_file(batch_id, f["filename"], status="failed",
                                   error_code="model_error", error_msg="识别失败，可重试",
                                   layer="dwd")

    # 重跑只处理失败项，不能覆盖已有识别/观测；与旧分层按 id 合并
    old_recs = _read_csv(dwd_dir / "recognitions.csv") if retry else []
    old_obs = _read_csv(dwd_dir / "observations.csv") if retry else []
    merged_recs = {r["id"]: r for r in old_recs}
    for r in recs:
        merged_recs[r["id"]] = r
    all_recs = list(merged_recs.values())
    merged_obs = {r["id"]: r for r in old_obs}
    for r in new_obs:
        merged_obs[r["id"]] = r
    all_obs = list(merged_obs.values())
    _write_csv(dwd_dir / "recognitions.csv", all_recs,
               ["id", "ts", "crop", "label", "label_zh", "conf", "triage", "ood_dist",
                "region", "field_id", "county", "batch_id", "sha256", "model_version",
                "data_version", "image_path", "task_status", "trust_status", "risk_level"])
    _write_csv(dwd_dir / "observations.csv", all_obs,
               ["id", "ts", "record_id", "region", "county", "field_id", "crop",
                "disease", "disease_zh", "confidence", "triage", "source"])

    # ---------------------------------------------------------------- DWS
    dws_dir = _dir("dws", batch_id)
    field_agg = _aggregate(all_recs, "field")
    prov_agg = _aggregate(all_recs, "province")
    _write_csv(dws_dir / "fields.csv", field_agg,
               ["field_id", "province", "county", "crop", "n_images", "n_positive",
                "n_review", "n_reject", "n_unable", "n_mismatch", "n_unsupported",
                "mean_conf", "max_level", "diseases"])
    _write_csv(dws_dir / "provinces.csv", prov_agg,
               ["province", "crop", "n_images", "n_fields", "n_positive", "mean_conf",
                "max_level", "diseases"])

    # ---------------------------------------------------------------- ADS
    ads_dir = _dir("ads", batch_id)
    batch_now = repo.get_batch(batch_id)
    assigned = warn_policy.emit_field_and_region(batch_now, assessed, actor=actor)
    warn_rows = []
    for w in _batch_warnings(batch_id):
        warn_rows.append({**w, "events": repo.warning_events(w["id"])})
    (ads_dir / "warnings.json").write_text(
        json.dumps([warn_policy.public(w) for w in warn_rows], ensure_ascii=False, indent=2),
        encoding="utf-8")

    stats = repo.batch_file_stats(batch_id)
    n_ok = stats.get("processed", 0)
    n_fail = stats.get("failed", 0)
    n_dup = sum(1 for f in repo.list_batch_files(batch_id)
                if f.get("error_code") == "duplicate_sha")
    status = "done" if n_fail == 0 and n_ok > 0 else ("partial" if n_ok else "failed")
    summary = {
        "batch_id": batch_id, "status": status, "n_files": batch["n_files"],
        "n_ok": n_ok, "n_fail": n_fail, "n_duplicate": n_dup,
        "field_warnings": sum(1 for w in warn_rows if w["type"] == "diagnosis"),
        "region_warnings": sum(1 for w in warn_rows if w["type"] == "region_hint"),
        "fields": len({r.get("field_id") for r in all_recs if r.get("field_id")}),
        "provinces": len({r.get("region") for r in all_recs if r.get("region")}),
        "states": {s: sum(1 for r in all_recs if r.get("task_status") == s)
                   for s in ("reliable_warning", "reliable_no_warning", "review",
                             "unable", "mismatch", "unsupported")},
        "warnings_formal": sum(1 for w in warn_rows
                               if w.get("level") in ("warning", "urgent")),
        "model_version": (recs[0]["model_version"] if recs else None),
        "data_version": registry.DATA_VERSION,
        "layers": {k: _rel(v) for k, v in LAYERS.items()},
        "generated_at": now(),
    }
    (ads_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    repo.update_batch(batch_id, status=status, n_ok=n_ok, n_fail=n_fail, n_dup=n_dup,
                      finished_ts=now(),
                      model_version=summary["model_version"],
                      error=None if status != "failed" else "全部文件失败")
    store.log_event(actor, "batch_finish", batch_id, summary)
    return summary


def _batch_warnings(batch_id: str) -> list[dict]:
    with store.conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM warnings WHERE batch_id=? ORDER BY ts DESC", (batch_id,))]


def _aggregate(recs: list[dict], by: str) -> list[dict]:
    key = "field_id" if by == "field" else "region"
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in recs:
        groups[(r.get(key), r.get("crop"))].append(r)
    out = []
    for (k, crop), items in groups.items():
        lvl = "info"
        for r in items:
            if r.get("trust_status") is not None:
                if r.get("trust_status") != "reliable":
                    continue
                risk = r.get("risk_level") or "info"
            else:
                d = warn_policy.diagnosis(r)
                risk = d["level"] or "info"
            if warn_policy.LEVEL_ORDER.get(risk, 0) > \
                    warn_policy.LEVEL_ORDER.get(lvl, 0):
                lvl = risk
        row = {
            key: k, "crop": crop, "n_images": len(items),
            "n_positive": sum(1 for r in items if r["label"] != "healthy"),
            "n_review": sum(1 for r in items if r.get("task_status") == "review"),
            "n_reject": sum(1 for r in items if r["triage"] == "reject"
                            and r.get("trust_status") == "reliable"),
            "n_unable": sum(1 for r in items if r.get("task_status") == "unable"),
            "n_mismatch": sum(1 for r in items if r.get("task_status") == "mismatch"),
            "n_unsupported": sum(1 for r in items if r.get("task_status") == "unsupported"),
            "mean_conf": round(sum(float(r["conf"] or 0) for r in items
                                   if r.get("conf") is not None) /
                               max(1, sum(1 for r in items if r.get("conf") is not None)), 4),
            "max_level": lvl,
            "diseases": ";".join(sorted({r["label"] for r in items
                                         if r.get("trust_status") == "reliable"})),
        }
        if by == "field":
            row.update(province=items[0].get("region"), county=items[0].get("county"))
        else:
            row["n_fields"] = len({r.get("field_id") for r in items if r.get("field_id")})
        out.append(row)
    return out


# ---------------------------------------------------------------- 查询/导出
def results(batch_id: str) -> dict:
    batch = repo.get_batch(batch_id)
    if not batch:
        raise ValueError("批次不存在")
    files = repo.list_batch_files(batch_id)
    recs = []
    for f in files:
        if f.get("recognition_id"):
            r = store.get_recognition(f["recognition_id"])
            if r:
                recs.append({**r, "filename": f["filename"], "file_status": f["status"],
                             "error_code": f.get("error_code"), "error_msg": f.get("error_msg"),
                             "warning_id": f.get("warning_id") or r.get("warning_id")})
    for r in recs:
        r.pop("image_path", None)
        try:
            r["top3"] = json.loads(r.get("top3_json") or "[]")
        except Exception:
            r["top3"] = []
        a = repo.latest_assessment(r["id"])
        r["assessment"] = assessments.public(a) if a else None
        r["task_status"] = (a or {}).get("task_status") or r.get("task_status")
    return {"batch": batch, "files": files, "recognitions": recs,
            "stats": repo.batch_file_stats(batch_id)}


def export_rows(batch_id: str) -> list[dict]:
    out = []
    for f in repo.list_batch_files(batch_id):
        r = store.get_recognition(f["recognition_id"]) if f.get("recognition_id") else None
        w = repo.get_warning(f.get("warning_id")) if f.get("warning_id") else None
        out.append({
            "batch_id": batch_id, "filename": f["filename"], "status": f["status"],
            "error_code": f.get("error_code") or "", "error_msg": f.get("error_msg") or "",
            "captured_at": f.get("captured_at") or "", "country": f.get("country") or "",
            "province": f.get("province") or "", "county": f.get("county") or "",
            "field_id": f.get("field_id") or "", "sha256": f.get("sha256") or "",
            "recognition_id": f.get("recognition_id") or "",
            "crop": (r or {}).get("crop") or f.get("crop") or "",
            "disease": (r or {}).get("label") or "",
            "disease_zh": (r or {}).get("label_zh") or "",
            "confidence": (r or {}).get("conf") or "",
            "triage": (r or {}).get("triage") or "",
            "warning_id": (w or {}).get("id") or "",
            "warning_level": (w or {}).get("level") or "",
            "model_version": (r or {}).get("model_version") or "",
        })
    return out


EXPORT_FIELDS = ["batch_id", "filename", "status", "error_code", "error_msg", "captured_at",
                 "country", "province", "county", "field_id", "sha256", "recognition_id",
                 "crop", "disease", "disease_zh", "confidence", "triage", "warning_id",
                 "warning_level", "model_version"]


def export_csv_bytes(batch_id: str) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=EXPORT_FIELDS, extrasaction="ignore")
    w.writeheader()
    for r in export_rows(batch_id):
        w.writerow(r)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")
