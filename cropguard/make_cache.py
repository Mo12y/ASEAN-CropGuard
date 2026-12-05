# -*- coding: utf-8 -*-
"""把清单里的图统一预缩到 320×320，训练时只读小图。

目的：原图里有 4000px 的手机照，PIL 解码占掉训练 70% 时间。
缓存按 sha256 命名，天然去重、可反复复用；不改变清单口径。

用法：python -m cropguard.make_cache --size 320 --workers 8
"""
from __future__ import annotations

import argparse
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

from . import config


def _one(args):
    src, dst, size = args
    dst = Path(dst)
    if dst.exists():
        return 0, ""
    try:
        from PIL import Image, ImageOps
        dst.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im = ImageOps.fit(im, (size, size), method=Image.BILINEAR)
            im.save(dst, "JPEG", quality=90, optimize=True)
        return 1, ""
    except Exception as e:
        return 0, f"{src} :: {type(e).__name__}: {e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", type=int, default=320)
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    man = pd.read_csv(config.DATA / "manifest.csv")
    out = config.DATA / f"cache{a.size}"
    tasks = []
    for sha, p in zip(man.sha256, man.path):
        tasks.append((p, str(out / sha[:2] / f"{sha}.jpg"), a.size))
    print(f"[cache] {len(tasks)} 张 → {out}")
    t0, ok, errs = time.time(), 0, []
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        for k, (n, e) in enumerate(ex.map(_one, tasks, chunksize=64), 1):
            ok += n
            if e:
                errs.append(e)
            if k % 5000 == 0:
                print(f"[cache] {k}/{len(tasks)}  {time.time()-t0:.0f}s")
    print(f"[cache] 新生成 {ok}，失败 {len(errs)}，耗时 {time.time()-t0:.0f}s")
    if errs:
        (config.DATA / "cache_errors.txt").write_text("\n".join(errs), encoding="utf-8")


if __name__ == "__main__":
    main()
