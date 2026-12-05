# -*- coding: utf-8 -*-
"""EW：单图推理命令行（与 API 使用同一模型与预处理）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cropguard.early import model  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--threshold", type=float, default=0.60)
    args = ap.parse_args()
    from PIL import Image

    with Image.open(args.image) as im:
        out = model.predict(im, args.threshold)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
