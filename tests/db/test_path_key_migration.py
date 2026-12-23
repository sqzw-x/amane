"""迁移: 回填 media_files.path_key 的路径比较键."""

from pathlib import Path

from alembic import command
from sqlalchemy import create_engine, text

from amane.utils.path import path_key
from tests.helpers import alembic_config

_PREVIOUS = "335d6ba6c277"
_TARGET = "fba1fbdf3649"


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

    command.upgrade(cfg, _TARGET)

    with engine.connect() as conn:
        rows = conn.execute(text("SELECT path, path_key FROM media_files")).all()
        indexes = {row[1] for row in conn.execute(text("PRAGMA index_list('media_files')"))}

    assert {row.path: row.path_key for row in rows} == {p: path_key(p) for p in paths}
    assert path_key(nfd) != nfd
    assert path_key(paths[1]) == path_key("/video/show2/b.mp4")
    assert "ix_media_files_path_key" in indexes

    engine.dispose()
