"""迁移: 九个模板列合并为 templates, 两个方向都要可用."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, create_engine, text

from amane.organize.path_templates import VIDEO_TEMPLATE_DEFAULT
from tests.helpers import alembic_config

_PREVIOUS = "5b9335c09f86"
_TARGET = "87c208372b40"

_TEMPLATE_COLUMNS = (
    "video_template",
    "thumb_template",
    "poster_template",
    "fanart_template",
    "extrafanart_template",
    "extrafanart_name_template",
    "nfo_template",
    "trailer_template",
    "subtitle_template",
)


@pytest.fixture
def alembic_cfg(tmp_path: Path) -> Config:
    return alembic_config(tmp_path / "migrate.db")


def _columns(conn: Connection) -> set[str]:
    return {row[1] for row in conn.execute(text("PRAGMA table_info(libraries)"))}


def _insert_library(conn: Connection, **templates: str) -> None:
    """只填迁移相关的列: 其余列在上一版里都有可用默认值或可空."""
    conn.execute(
        text(
            "INSERT INTO libraries (name, path, automation, recursive, move_mode, ingest, "
            "trailer_pattern, min_file_size, link_mode, write_nfo, patterns, subtitle_extensions, "
            "blacklist_patterns, copy_resources, "
            + ", ".join(_TEMPLATE_COLUMNS)
            + ") VALUES ('L', '/tmp/x', 'scrape', 1, 'move', 'native', 'x', 0, 'strm', 1, "
            "'[]', '[]', '[]', '[]', " + ", ".join(f":{name}" for name in _TEMPLATE_COLUMNS) + ")"
        ),
        {name: templates.get(name) or "" for name in _TEMPLATE_COLUMNS},
    )


class TestMergeTemplates:
    @pytest.mark.parametrize(
        ("blank", "dropped"),
        [(None, True), ("", True), ("   ", True), ("{link_dir}/t.jpg", False)],
        ids=["NULL", "空串", "空白", "有值"],
    )
    def test_blank_columns_not_carried_over(self, alembic_cfg: Config, blank: str | None, dropped: bool) -> None:
        """旧列的空值表示"未设置", 新结构体九项都拒绝空串, 因此不能原样搬过去.

        上一个 release 的列可空且允许空白, 这些行升级后若保留空串, 启动时的模型校验
        会直接拒绝, 库打不开.
        """
        command.upgrade(alembic_cfg, _PREVIOUS)
        url = alembic_cfg.get_main_option("sqlalchemy.url")
        assert url is not None
        engine = create_engine(url)

        with engine.begin() as conn:
            _insert_library(conn, video_template="{n}/{n}.mp4", thumb_template=blank or "")

        command.upgrade(alembic_cfg, _TARGET)

        with engine.connect() as conn:
            raw = conn.execute(text("SELECT templates FROM libraries")).scalar()
        stored = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        assert stored["video"] == "{n}/{n}.mp4"
        assert ("thumb" in stored) is not dropped
        assert all(value.strip() for value in stored.values())

    def test_upgrade_keeps_values(self, alembic_cfg: Config) -> None:
        command.upgrade(alembic_cfg, _PREVIOUS)
        url = alembic_cfg.get_main_option("sqlalchemy.url")
        assert url is not None
        engine = create_engine(url)

        with engine.begin() as conn:
            _insert_library(conn, video_template="{n}/{n}", nfo_template="{link}/{n}.nfo")

        command.upgrade(alembic_cfg, _TARGET)

        with engine.connect() as conn:
            assert "video_template" not in _columns(conn)
            raw = conn.execute(text("SELECT templates FROM libraries")).scalar()
        # 裸连接不过列类型装饰器, JSON 列取回来是字符串.
        stored = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        assert stored["video"] == "{n}/{n}"
        assert stored["nfo"] == "{link}/{n}.nfo"

    def test_downgrade_restores_columns(self, alembic_cfg: Config) -> None:
        """回滚在 SQLite 上要能跑通: 新增的非空列必须带默认值."""
        command.upgrade(alembic_cfg, _TARGET)
        url = alembic_cfg.get_main_option("sqlalchemy.url")
        assert url is not None
        engine = create_engine(url)

        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO libraries (name, path, automation, recursive, move_mode, ingest, "
                    "trailer_pattern, min_file_size, link_mode, write_nfo, patterns, "
                    "subtitle_extensions, blacklist_patterns, copy_resources, templates) "
                    "VALUES ('L', '/tmp/x', 'scrape', 1, 'move', 'native', 'x', 0, 'strm', 1, "
                    "'[]', '[]', '[]', '[]', '{\"video\": \"{n}\", \"nfo\": \"{link}.nfo\"}')"
                )
            )

        command.downgrade(alembic_cfg, _PREVIOUS)

        with engine.connect() as conn:
            assert "templates" not in _columns(conn)
            row = conn.execute(text("SELECT video_template, nfo_template FROM libraries")).one()
        assert row[0] == "{n}"
        assert row[1] == "{link}.nfo"

    @pytest.mark.parametrize(
        ("templates", "expected"),
        [
            # 键不存在 = 用默认值: 新版本建库、或保持默认模板的库长这样. 旧版读空串会报
            # "视频模板解析为库根目录", 因此回滚必须补回默认值.
            ({}, VIDEO_TEMPLATE_DEFAULT),
            # 用户显式保存的空串原样保留: 语义是他的选择, 不由迁移改写.
            ({"video": ""}, ""),
            # 有值当然照搬.
            ({"video": "{number}/{number}.{ext}"}, "{number}/{number}.{ext}"),
        ],
        ids=["键缺失补默认", "显式空串保留", "有值照搬"],
    )
    def test_downgrade_restores_default_video_but_keeps_explicit_blank(
        self, alembic_cfg: Config, templates: dict[str, str], expected: str
    ) -> None:
        """回滚后旧版必须能直接整理: video_template 不能是空串的默认形态."""
        command.upgrade(alembic_cfg, _TARGET)
        url = alembic_cfg.get_main_option("sqlalchemy.url")
        assert url is not None
        engine = create_engine(url)

        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO libraries (name, path, automation, recursive, move_mode, ingest, "
                    "trailer_pattern, min_file_size, link_mode, write_nfo, patterns, "
                    "subtitle_extensions, blacklist_patterns, copy_resources, templates) "
                    "VALUES ('L', '/tmp/x', 'scrape', 1, 'move', 'native', 'x', 0, 'strm', 1, "
                    "'[]', '[]', '[]', '[]', :templates)"
                ),
                {"templates": json.dumps(templates)},
            )

        command.downgrade(alembic_cfg, _PREVIOUS)

        with engine.connect() as conn:
            stored = conn.execute(text("SELECT video_template FROM libraries")).scalar()
        assert stored == expected
