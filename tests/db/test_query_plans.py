"""列表排序与 feed 聚合的计划契约: 退化为临时排序或回表, 冷启动读盘随表大小放大."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.schema_template import copy_schema

_LIST_METADATA = "SELECT * FROM metadata ORDER BY created_at DESC, id ASC LIMIT 30"
_COUNT_UNREAD = "SELECT feed_id, count(*) FROM feed_items WHERE ignored_at IS NULL AND read_at IS NULL GROUP BY feed_id"

_METADATA_ROWS = 2000
_FEED_ROWS = 4000
_FEEDS = 5
_T0 = "2024-01-01 00:00:00"
_READ_AT = "2024-01-02 00:00:00"


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """已执行 ANALYZE 的库: 计划依赖统计, 生产上由启动期 ``PRAGMA optimize`` 提供."""
    path = tmp_path / "plans.db"
    copy_schema(path)
    db = sqlite3.connect(path)
    db.executemany(
        "INSERT INTO metadata (number, title, release, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        # created_at 只落在 28 天里, 排序键大量并列, tie-break 才在计划里可见.
        [
            (f"N-{i:05d}", f"title {i:05d}", f"2024-{i % 12 + 1:02d}-01", f"2024-01-{i % 28 + 1:02d} 00:00:00", _T0)
            for i in range(_METADATA_ROWS)
        ],
    )
    db.executemany(
        "INSERT INTO feeds (name, url, enabled, interval_seconds, use_cache, last_enqueued) VALUES (?, ?, 1, 600, ?, 0)",
        [(f"feed-{n}", f"https://example.com/{n}.xml", "[]") for n in range(_FEEDS)],
    )
    db.executemany(
        "INSERT INTO feed_items (feed_id, item_key, title, ignored_at, read_at, created_at) "
        "VALUES (?, ?, ?, NULL, ?, ?)",
        [(i % _FEEDS + 1, f"item-{i}", f"title {i}", _READ_AT if i % 8 == 0 else None, _T0) for i in range(_FEED_ROWS)],
    )
    db.commit()
    db.execute("ANALYZE")
    db.commit()
    try:
        yield db
    finally:
        db.close()


@pytest.mark.parametrize(
    ("sql", "required", "forbidden"),
    [
        pytest.param(_LIST_METADATA, ("USING INDEX ix_metadata_created_at",), ("TEMP B-TREE",), id="metadata-list"),
        pytest.param(_COUNT_UNREAD, ("COVERING INDEX ix_feed_items_unread",), (), id="feed-unread-count"),
    ],
)
def test_plan_uses_index(
    conn: sqlite3.Connection, sql: str, required: tuple[str, ...], forbidden: tuple[str, ...]
) -> None:
    rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
    plan = " | ".join(str(row[3]) for row in rows)
    for fragment in required:
        assert fragment in plan, plan
    for fragment in forbidden:
        assert fragment not in plan, plan
