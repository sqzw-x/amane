#!/usr/bin/env python3
"""打包前的解释器断言: 打印解释器来源与 SQLite 版本, 低于发布下限即失败.

两个构建脚本 (``build_macos_app.sh``、``build_windows_app.ps1``) 都从 ``.venv`` 的解释器运行本脚本.
发布产物的解释器必须是 uv 托管安装, 当前随 3.14 提供 SQLite 3.5x; 低于 3.46 基本说明解释器来自
系统安装或构建异常, 因此报错指向 uv 托管安装.
"""

from __future__ import annotations

import sqlite3
import sys

MIN_SQLITE = (3, 46)


def main() -> int:
    """输出解释器与 SQLite 版本; 低于下限时说明原因并返回 1."""
    print(f"base_prefix={sys.base_prefix}")  # noqa: T201
    print(f"sqlite_version={sqlite3.sqlite_version}")  # noqa: T201
    if sqlite3.sqlite_version_info < MIN_SQLITE:
        floor = ".".join(str(part) for part in MIN_SQLITE)
        print(  # noqa: T201
            f"SQLite {sqlite3.sqlite_version} 低于发布下限 {floor}: 请检查解释器是否来自 uv 托管安装",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
