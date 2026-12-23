"""迁移: 回填 media_files.path_key 的路径比较键."""

from pathlib import Path

from alembic import command
from sqlalchemy import Connection, create_engine, text

from amane.utils.path import path_key
from tests.helpers import alembic_config

_PREVIOUS = "335d6ba6c277"
_TARGET = "fba1fbdf3649"


def _index_names(conn: Connection) -> set[str]:
    return {str(row[1]) for row in conn.execute(text("PRAGMA index_list('media_files')"))}


def test_path_key_backfilled_with_normalized_paths(tmp_path: Path) -> None:
    db_path = tmp_path / "migrate.db"
    cfg = alembic_config(db_path)
    command.upgrade(cfg, _PREVIOUS)

    nfd = "/video/\u3057\u3099.mp4"
    paths = ["/video/show/a.mp4", "/video/show/../show2/b.mp4", nfd]
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO libraries "
                "(name, path, automation, recursive, patterns, move_mode, link_mode, video_template, "
                "write_nfo, copy_resources, trailer_pattern, blacklist_patterns, subtitle_extensions, "
                "min_file_size) "
                "VALUES ('t', '/m', 'SCRAPE', 1, '[]', 'MOVE', 'STRM', '{number}.{ext}', 1, "
                "'[]', '', '[]', '[]', 0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO media_files (path, status, library_id, created_at, updated_at) VALUES "
                "(:a, 'PENDING', 1, '2026-01-01 00:00:00', '2026-01-01 00:00:00'), "
                "(:b, 'PENDING', 1, '2026-01-01 00:00:00', '2026-01-01 00:00:00'), "
                "(:c, 'PENDING', 1, '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
            ),
            {"a": paths[0], "b": paths[1], "c": paths[2]},
        )
    with engine.connect() as conn:
        previous_indexes = _index_names(conn)
    assert "ix_media_files_path_key" not in previous_indexes

    command.upgrade(cfg, _TARGET)

    with engine.connect() as conn:
        rows = conn.execute(text("SELECT path, path_key FROM media_files")).all()
        indexes = _index_names(conn)
        columns = {row.name: row for row in conn.execute(text("PRAGMA table_info('media_files')"))}

    assert {row.path: row.path_key for row in rows} == {p: path_key(p) for p in paths}
    assert path_key(nfd) != nfd
    assert path_key(paths[1]) == path_key("/video/show2/b.mp4")
    assert indexes >= previous_indexes
    assert "ix_media_files_path_key" in indexes
    assert columns["path_key"].notnull == 1

    # 整表重建的 downgrade 必须还原旧 schema 及其索引, 且不动数据.
    command.downgrade(cfg, _PREVIOUS)
    with engine.connect() as conn:
        columns = {row.name for row in conn.execute(text("PRAGMA table_info('media_files')"))}
        indexes = _index_names(conn)
        remaining = set(conn.execute(text("SELECT path FROM media_files")).scalars())

    assert "path_key" not in columns
    assert indexes == previous_indexes
    assert {"ix_media_files_path", "ix_media_files_status"} <= indexes
    assert remaining == set(paths)

    command.upgrade(cfg, _TARGET)
    with engine.connect() as conn:
        columns = {row.name: row for row in conn.execute(text("PRAGMA table_info('media_files')"))}
        rows = conn.execute(text("SELECT path, path_key FROM media_files")).all()
        indexes = _index_names(conn)

    assert {row.path: row.path_key for row in rows} == {p: path_key(p) for p in paths}
    assert "ix_media_files_path_key" in indexes
    assert columns["path_key"].notnull == 1

    engine.dispose()
