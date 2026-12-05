# -*- coding: utf-8 -*-
"""W4：本地 / HDFS 路径统一解析（设计基准 §7.3）。

为什么单独一个模块
------------------
v9 十个 job 现在把 `data_v9/...` 写成 `Path`，一旦要跑 HDFS 就得逐个改字符串拼接；
而且集群路径与本地路径的差异（`hdfs://host:9000/cropguard/...`、无盘符、正斜杠）不能
散落在 10 个文件里。这里只做一件事：**把"相对仓库的路径"解析成当前文件系统下的 URI**。

约定
----
- `CG_FS=file|hdfs`（默认 file）决定目标文件系统；
- `CG_FS_BASE` 是远端根，例如 `hdfs://192.168.88.201:9000/cropguard`，只对 hdfs 生效；
- 输入可以是 `Path`、`str`，也可以是已带 scheme 的 URI（原样返回，幂等）；
- hdfs 输出统一正斜杠、去掉重复斜杠，不做 `..` 归一（集群路径不应出现 `..`，出现即报错）。

不在这里做的事：读写、鉴权、建目录。job 侧仍用 `spark.read/write`。
"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

SCHEMES = ("file", "hdfs")
DEFAULT_HDFS_BASE = "hdfs://localhost:9000/cropguard"


class PathSchemeError(ValueError):
    """非法 scheme 或非法 hdfs 路径。"""


def fs_scheme() -> str:
    s = (os.environ.get("CG_FS") or "file").strip().lower()
    if s not in SCHEMES:
        raise PathSchemeError(f"未知 CG_FS={s}，只支持 {'/'.join(SCHEMES)}")
    return s


def hdfs_base() -> str:
    base = (os.environ.get("CG_FS_BASE") or DEFAULT_HDFS_BASE).strip()
    if not base.startswith("hdfs://"):
        raise PathSchemeError(f"CG_FS_BASE 必须是 hdfs:// 开头，收到 {base!r}")
    return base.rstrip("/")


def _as_posix(p: str | Path) -> str:
    return PurePosixPath(str(p).replace("\\", "/")).as_posix()


def resolve(path: str | Path, *, scheme: str | None = None, base: str | None = None) -> str:
    """把仓库相对路径解析成当前文件系统下的路径字符串。

    >>> resolve("data_v9/spark/dwd_image_raw")            # doctest: +SKIP
    'D:/DSH/thesis/ASEAN-CropGuard/data_v9/spark/dwd_image_raw'
    """
    raw = str(path)
    if raw.startswith("hdfs://") or raw.startswith("file://"):
        return raw                      # 已是 URI，幂等
    sch = (scheme or fs_scheme()).lower()
    if sch == "file":
        p = Path(raw)
        if not p.is_absolute():
            p = Path(__file__).resolve().parents[2] / p
        return str(p)
    if sch != "hdfs":
        raise PathSchemeError(f"未知 scheme={sch}")
    b = (base or hdfs_base()).rstrip("/")
    rel = _as_posix(raw).lstrip("/")
    if ".." in PurePosixPath(rel).parts:
        raise PathSchemeError(f"hdfs 路径不允许包含 '..'：{raw}")
    if not rel:
        return b
    return f"{b}/{rel}"


def local_path(path: str | Path) -> Path:
    """把 URI 还原成本地 Path（只支持 file/无 scheme）；用于单进程对拍脚本。"""
    raw = str(path)
    if raw.startswith("hdfs://"):
        raise PathSchemeError(f"这是 HDFS 路径，不能当本地路径用：{raw}")
    if raw.startswith("file://"):
        raw = raw[len("file://"):]
        if raw.startswith("/") and len(raw) > 2 and raw[2] == ":":
            raw = raw[1:]               # file:///D:/x → D:/x
    return Path(raw)
