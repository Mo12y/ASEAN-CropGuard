# -*- coding: utf-8 -*-
"""V9 Spark 作业公共件：路径、schema、哈希、写 meta。

Spark 侧哈希必须与 `scripts/v9/00_manifest.py::hash_one` 完全一致，
否则 S1 与单进程对拍不可能 100%。两边算法都写死在这里的 `hash_image` 里。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PACK = ROOT / "data_v9" / "packs" / "A"
SPARK_OUT = ROOT / "data_v9" / "spark"
# 集群上 ROOT 为 /opt/agri_project，父目录 /opt 不可写；用 CG_REPORTS 指定可写目录。
REPORTS = Path(os.environ.get("CG_REPORTS", str(ROOT.parent / "AI_DOCS" / "reports" / "v9")))

DWD_COLS = ["image_id", "path", "sha256", "dhash64", "source", "country", "crop", "class",
            "organ", "width", "height", "bytes", "format", "mode", "group_id", "split",
            "role", "label_conflict", "license", "license_status", "pack_id"]


def dhash_grid(im) -> str:
    """确定性 dHash64：numpy 盒均值缩到 9×8（与 scripts/v9/00_manifest.py 逐字一致）。"""
    import numpy as np
    a = np.asarray(im.convert("L"), dtype=np.float64)
    h, w = a.shape
    if h < 8 or w < 9:
        g = im.convert("L").resize((9, 8), Image.BILINEAR)
        px = list(g.getdata())
        bits = 0
        for r in range(8):
            for c in range(8):
                bits = (bits << 1) | (1 if px[r * 9 + c] > px[r * 9 + c + 1] else 0)
        return f"{bits:016x}"
    ys = np.linspace(0, h, 9).round().astype(int)
    xs = np.linspace(0, w, 10).round().astype(int)
    ys[-1], xs[-1] = h, w
    ys = np.maximum.accumulate(ys)
    xs = np.maximum.accumulate(xs)
    tmp = np.add.reduceat(a, ys[:-1], axis=0) / np.diff(ys)[:, None]
    tmp = np.add.reduceat(tmp, xs[:-1], axis=1) / np.diff(xs)[None, :]
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (1 if tmp[r, c] > tmp[r, c + 1] else 0)
    return f"{bits:016x}"


def hash_image(path: str) -> dict:
    """sha256 + dHash64 + 尺寸/格式/模式 + 坏图判定（与单进程实现逐字一致）。"""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception as e:
        rec = {"sha256": "", "dhash64": "", "width": 0, "height": 0,
               "format": "", "mode": "", "bytes": 0, "bad": f"decode_error:{type(e).__name__}"}
        return rec
    return hash_bytes(data)


def hash_bytes(data: bytes) -> dict:
    """与 `hash_image` 逐字一致的字节版实现（供 HDFS binaryFile 使用）。

    两条路径必须给出同样的 sha256/dhash64，否则本地与集群对拍不可能 100%；
    S1 的 parity 检查就是这条约束的守门人。
    """
    rec = {"sha256": "", "dhash64": "", "width": 0, "height": 0,
           "format": "", "mode": "", "bytes": len(data or b""), "bad": ""}
    if not data:
        rec["bad"] = "zero_bytes"
        return rec
    try:
        rec["sha256"] = hashlib.sha256(data).hexdigest()
        import io

        from PIL import Image
        Image.MAX_IMAGE_PIXELS = None
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            rec["width"], rec["height"] = w, h
            rec["format"] = (im.format or "").upper()
            rec["mode"] = im.mode
            if min(w, h) < 64:
                rec["bad"] = "short_side_lt64"
                return rec
            if im.mode == "CMYK":
                rec["bad"] = "cmyk"
                return rec
            rec["dhash64"] = dhash_grid(im)
    except Exception as e:
        rec["bad"] = f"decode_error:{type(e).__name__}"
    return rec


def write_meta(job: str, payload: dict) -> Path:
    REPORTS.mkdir(parents=True, exist_ok=True)
    out = REPORTS / f"{job}_meta.json"
    payload = {**payload, "job": job, "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def build_spark(app: str, master: str | None = None, partitions: int = 4):
    from pyspark.sql import SparkSession
    m = master or os.environ.get("CG_SPARK_MASTER", f"local[{partitions}]")
    spark = (SparkSession.builder
             .appName(app)
             .master(m)
             .config("spark.sql.shuffle.partitions", str(max(partitions, 4)))
             .config("spark.ui.enabled", "false")
             .config("spark.driver.memory", os.environ.get("CG_SPARK_DRIVER_MEM", "3g"))
             .config("spark.sql.execution.arrow.pyspark.enabled", "true")
             .getOrCreate())
    spark.sparkContext.setLogLevel("WARN")
    # worker 需要 import common（hash_image 在 executor 侧调用）
    spark.sparkContext.addPyFile(str(Path(__file__).resolve().parent / "common.py"))
    return spark
