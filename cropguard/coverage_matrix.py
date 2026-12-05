# -*- coding: utf-8 -*-
"""生成东盟覆盖矩阵快照（论文/审计用）。

用法：python -m cropguard.coverage_matrix
输出：data_v3/asean_coverage_matrix.json（与 /api/coverage/matrix 同源）
"""
from __future__ import annotations

import json

from . import config


def main() -> int:
    from .app_v3 import build_coverage_matrix

    doc = build_coverage_matrix()
    out = config.ROOT / "data_v3" / "asean_coverage_matrix.json"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"output": str(out), "summary": doc.get("summary")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
