"""启动期统计刷新: 建过统计的表增长后, 新连接必须重新分析, 否则计划仍按旧行数选择."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from amane.db.engine import create_async_engine_from_path
from tests.schema_template import copy_schema

# 先 ANALYZE 的行数; 之后的增长超过它 10 倍才会被 PRAGMA optimize 的 0x10000 分支发现.
_ANALYZED = 2000
_ROWS = 25_000
_T0 = "2024-01-01 00:00:00"


def _fill(db_path: Path, count: int, tag: str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executemany(
            "INSERT INTO metadata (number, created_at, updated_at) VALUES (?, ?, ?)",
            [(f"{tag}-{i:06d}", _T0, _T0) for i in range(count)],
        )
        conn.commit()


def _row_estimate(db_path: Path) -> int:
    with closing(sqlite3.connect(db_path)) as conn:
        stat = conn.execute(
            "SELECT stat FROM sqlite_stat1 WHERE tbl = 'metadata' AND idx = 'ix_metadata_created_at'"
        ).fetchone()
    assert stat is not None, "sqlite_stat1 里没有该索引的统计"
    return int(str(stat[0]).split()[0])


@pytest.mark.asyncio
async def test_startup_refresh_detects_growth(tmp_path: Path) -> None:
    db_path = tmp_path / "amane.db"
    copy_schema(db_path)
    _fill(db_path, _ANALYZED, "A")
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("ANALYZE")
        conn.commit()
    assert _row_estimate(db_path) == _ANALYZED

    _fill(db_path, _ROWS - _ANALYZED, "B")

    # 对照: 连接尚未查询过该表时, 无参形式不检查已建统计的表, 旧行数原样留着.
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA optimize")
        conn.commit()
    assert _row_estimate(db_path) == _ANALYZED

    engine = await create_async_engine_from_path(db_path)
    await engine.dispose()

    assert _row_estimate(db_path) == _ROWS
