# -*- coding: utf-8 -*-
"""核对新下载数据集相对现有清单的真实新增量（sha256 + dHash + 16×16 像素闸门）。

用法：python -m cropguard.check_new_source <zip路径> <crop>
"""
from __future__ import annotations

import hashlib
import io
import sys
import zipfile
from collections import defaultdict

import numpy as np
import pandas as pd
from PIL import Image

from . import config
from .collect import _pixel_same


def feats(raw: bytes):
    im = Image.open(io.BytesIO(raw))
    w, h = im.size
    g = im.convert("L").resize((9, 8), Image.BILINEAR)
    px = list(g.getdata())
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (1 if px[r * 9 + c] > px[r * 9 + c + 1] else 0)
    thumb = im.convert("L").resize((16, 16), Image.BILINEAR).tobytes()
    return hashlib.sha256(raw).hexdigest(), f"{bits:016x}", thumb, w, h


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def run(zip_path: str, crop: str = "durian"):
    man = pd.read_csv(config.DATA / "manifest.csv")
    man = man[man.crop == crop].reset_index(drop=True)
    exact = set(man.sha256.astype(str))
    buckets = defaultdict(list)
    for i, d in enumerate(man.dhash64.astype(str)):
        for j in range(4):
            buckets[(j, d[j * 4:(j + 1) * 4])].append(i)

    z = zipfile.ZipFile(zip_path)
    names = [n for n in z.namelist() if n.lower().endswith((".jpg", ".jpeg", ".png"))]
    cnt = {"total": 0, "sha_dup": 0, "pixel_dup": 0, "new": 0, "bad": 0}
    new_rows = []
    for n in names:
        raw = z.read(n)
        cnt["total"] += 1
        try:
            sha, dh, thumb, w, h = feats(raw)
        except Exception:
            cnt["bad"] += 1; continue
        if sha in exact:
            cnt["sha_dup"] += 1; continue
        cand = set()
        for j in range(4):
            cand.update(buckets.get((j, dh[j * 4:(j + 1) * 4]), []))
        dup = False
        for i in cand:
            if hamming(dh, str(man.dhash64[i])) > 2:
                continue
            try:
                im = Image.open(man.path[i])
                t2 = im.convert("L").resize((16, 16), Image.BILINEAR).tobytes()
            except Exception:
                continue
            if _pixel_same(thumb, t2):
                dup = True; break
        if dup:
            cnt["pixel_dup"] += 1
        else:
            cnt["new"] += 1
            new_rows.append({"path_in_zip": n, "sha": sha, "dhash": dh, "w": w, "h": h})
    out = config.ROOT / "data_v3" / "new_source_check.csv"
    pd.DataFrame(new_rows).to_csv(out, index=False, encoding="utf-8-sig")
    print({"zip": zip_path, "crop": crop, **cnt})
    print("new rows ->", out)


if __name__ == "__main__":
    run(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "durian")
