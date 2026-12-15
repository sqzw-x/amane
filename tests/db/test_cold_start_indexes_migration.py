"""片库筛选、列表排序与订阅未读计数的索引迁移."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, create_engine, text

from tests.helpers import alembic_config

# (表, 索引名, 建索引语句里必须出现的键列). 方向与列序是本次改动的要害, 只断言索引存在无法发现方向错误.
_INDEXES: list[tuple[str, str, str]] = [
    ("metadata", "ix_metadata_created_at", "(created_at DESC)"),
    ("metadata", "ix_metadata_title", "(title DESC)"),
    ("metadata", "ix_metadata_release", "(release DESC)"),
    ("feed_items", "ix_feed_items_unread", "(ignored_at, read_at, feed_id)"),
]
_TABLES = sorted({table for table, _, _ in _INDEXES})


@pytest.fixture
def alembic_cfg(tmp_path: Path) -> Config:
    return alembic_config(tmp_path / "migrate.db")


def _indexes(conn: Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(text(f"PRAGMA index_list({table})"))}


def _present(conn: Connection) -> set[tuple[str, str]]:
    return {(table, name) for table in _TABLES for name in _indexes(conn, table)}


def _create_sql(conn: Connection, name: str) -> str:
    return conn.execute(text("SELECT sql FROM sqlite_master WHERE name = :name"), {"name": name}).scalar_one()


def test_cold_start_indexes(alembic_cfg: Config) -> None:
    previous, target = "e23ae9ca4a36", "0c84b2258f8f"
    command.upgrade(alembic_cfg, previous)

    url = alembic_cfg.get_main_option("sqlalchemy.url")
    assert url is not None
    engine = create_engine(url)
    expected = {(table, name) for table, name, _ in _INDEXES}

    with engine.connect() as conn:
        assert _present(conn).isdisjoint(expected)

    command.upgrade(alembic_cfg, target)

    with engine.connect() as conn:
        assert _present(conn) >= expected
        for _, name, fragment in _INDEXES:
            assert fragment in _create_sql(conn, name)

    command.downgrade(alembic_cfg, previous)

    with engine.connect() as conn:
        assert _present(conn).isdisjoint(expected)

    engine.dispose()


def test_media_link_index(alembic_cfg: Config) -> None:
    previous, target = "0c84b2258f8f", "335d6ba6c277"
    command.upgrade(alembic_cfg, previous)
    url = alembic_cfg.get_main_option("sqlalchemy.url")
    assert url is not None
    engine = create_engine(url)
    name = "ix_media_files_metadata_id"
    try:
        with engine.connect() as conn:
            original = _create_sql(conn, name)
        command.upgrade(alembic_cfg, target)
        with engine.connect() as conn:
            assert "(metadata_id) WHERE metadata_id IS NOT NULL" in _create_sql(conn, name)
        command.downgrade(alembic_cfg, previous)
        with engine.connect() as conn:
            assert _create_sql(conn, name) == original
    finally:
        engine.dispose()
