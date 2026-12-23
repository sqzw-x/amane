"""片库筛选、列表排序与订阅聚合的查询计划."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import func
from sqlalchemy.dialects.sqlite import dialect
from sqlmodel import select

from amane.db.engine import STATS_ANALYSIS_LIMIT
from amane.db.models import Metadata, has_subtitle_predicate
from amane.db.repo_types import _metadata_linked_file_exists
from amane.db.repos.media import _media_files_under_statement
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
    """使用与启动期相同的采样上限."""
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
    db.execute(f"PRAGMA analysis_limit={STATS_ANALYSIS_LIMIT}")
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


def test_subtitle_filter_after_analyzing_unlinked_files(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO libraries (id, name, path, recursive, patterns, video_template) "
        "VALUES (1, 'test', '/media', 1, '[]', '{number}.{ext}')"
    )
    conn.execute(
        "INSERT INTO media_files (id, path, path_key, status, library_id, has_external_subtitle, created_at, updated_at) "
        "SELECT id, number || '.mp4', number || '.mp4', 'PENDING', 1, id % 2, created_at, updated_at FROM metadata"
    )
    conn.execute("ANALYZE media_files")
    stmt = select(func.count()).select_from(Metadata).where(_metadata_linked_file_exists(has_subtitle_predicate()))
    sql = str(stmt.compile(dialect=dialect()))
    plan = " | ".join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}"))
    assert "SEARCH media_files" in plan and "ix_media_files_metadata_id" in plan, plan
    assert conn.execute(sql).fetchone() == (0,)

    # 扫描后建立关联, 直至下次启动仍使用全部文件未关联时的统计.
    conn.execute("UPDATE media_files SET metadata_id = id WHERE id <= 100")
    assert conn.execute(sql).fetchone() == (50,)


def test_media_files_under_plan_uses_path_key_index(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO libraries (id, name, path, recursive, patterns, video_template) "
        "VALUES (1, 'test', '/media', 1, '[]', '{number}.{ext}')"
    )
    # 一半在 show, 一半在 namesake show2; 前缀边界要靠 WHERE 而不是 Python 过滤.
    conn.execute(
        "INSERT INTO media_files (path, path_key, status, library_id, has_external_subtitle, created_at, updated_at) "
        "SELECT CASE WHEN id % 2 THEN '/media/show/' || number || '.mp4' "
        "ELSE '/media/show2/' || number || '.mp4' END, "
        "CASE WHEN id % 2 THEN '/media/show/' || number || '.mp4' "
        "ELSE '/media/show2/' || number || '.mp4' END, "
        "'PENDING', 1, 0, created_at, updated_at FROM metadata"
    )
    conn.execute("ANALYZE media_files")

    stmt = _media_files_under_statement(1, "/media/show")
    sql = str(stmt.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    plan = " | ".join(str(row[3]) for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}"))

    assert "ix_media_files_path_key" in plan, plan
    assert "SCAN media_files" not in plan, plan
