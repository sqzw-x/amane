"""迁移: 评分按来源满分归一到十分制, raw 补齐 score_max."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from tests.helpers import alembic_config

_PREVIOUS = "140a67ab3526"
_TARGET = "e23ae9ca4a36"


@pytest.fixture
def alembic_cfg(tmp_path: Path) -> Config:
    return alembic_config(tmp_path / "migrate.db")


_INSERT = text(
    "INSERT INTO metadata (number, title, actors, directors, tags, studio, publisher, series, "
    "poster_urls, thumb_urls, trailer_urls, extrafanart_urls, scores, external_ids, source_urls, "
    "field_sources, raw, created_at, updated_at) "
    "VALUES (:number, NULL, '[]', '[]', '[]', NULL, NULL, NULL, "
    " '[]', '[]', '[]', '{}', :scores, '{}', '{}', "
    " '{}', :raw, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
)


def _insert(cfg: Config, number: str, raw: dict[str, object], scores: dict[str, float]) -> None:
    url = cfg.get_main_option("sqlalchemy.url")
    assert url is not None
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(_INSERT, {"number": number, "raw": json.dumps(raw), "scores": json.dumps(scores)})
    engine.dispose()


def _fetch(cfg: Config, number: str) -> tuple[dict[str, Any], dict[str, float]]:
    url = cfg.get_main_option("sqlalchemy.url")
    assert url is not None
    engine = create_engine(url)
    with engine.connect() as conn:
        row = conn.execute(text("SELECT raw, scores FROM metadata WHERE number = :number"), {"number": number}).one()
    engine.dispose()
    raw = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    scores = json.loads(row[1]) if isinstance(row[1], str) else row[1]
    return raw, scores


def test_scores_normalized_and_raw_gets_scale(alembic_cfg: Config) -> None:
    """五分制来源补 score_max=5 并把 scores 换算成十分制; 已知十分制与未知来源保持口径."""
    command.upgrade(alembic_cfg, _PREVIOUS)
    _insert(
        alembic_cfg,
        "MIG-SCORE-1",
        {
            "javdb": {"score": 4.54},
            "dmm": {"score": 4.0},
            "javlibrary": {"score": 8.0},
            "example.source": {"score": 7.0},
        },
        {"javdb": 4.54, "dmm": 4.0, "javlibrary": 8.0, "example.source": 7.0},
    )

    command.upgrade(alembic_cfg, _TARGET)

    raw, scores = _fetch(alembic_cfg, "MIG-SCORE-1")
    assert raw["javdb"] == {"score": 4.54, "score_max": 5.0}
    assert raw["dmm"] == {"score": 4.0, "score_max": 5.0}
    assert raw["javlibrary"] == {"score": 8.0, "score_max": 10.0}
    # 第三方来源量表未知: 不补满分, 也不搬动原分.
    assert raw["example.source"] == {"score": 7.0}
    assert scores == {"javdb": 9.08, "dmm": 8.0, "javlibrary": 8.0, "example.source": 7.0}


def test_missing_score_and_existing_scale_kept(alembic_cfg: Config) -> None:
    """没有这个值的站点不写 scores; raw 键带语言后缀时仍按站点段查表; 已有 score_max 不覆盖."""
    command.upgrade(alembic_cfg, _PREVIOUS)
    _insert(
        alembic_cfg,
        "MIG-SCORE-2",
        {
            "javdb:zh_cn": {"score": 3.5},
            "dmm": {"number": "MIG-SCORE-2", "score_max": 10.0},
        },
        {},
    )

    command.upgrade(alembic_cfg, _TARGET)

    raw, scores = _fetch(alembic_cfg, "MIG-SCORE-2")
    assert raw["javdb:zh_cn"] == {"score": 3.5, "score_max": 5.0}
    # 站点快照已带满分时不覆盖.
    assert raw["dmm"]["score_max"] == 10.0
    # 键集是字段链的产物, 迁移不新增站点.
    assert scores == {}


def test_scores_keep_chain_key_order(alembic_cfg: Config) -> None:
    """scores 的键集与顺序由字段链决定: 只重换算其中的站点, 顺序照旧, 不把 raw 里其余站点补进来."""
    command.upgrade(alembic_cfg, _PREVIOUS)
    _insert(
        alembic_cfg,
        "MIG-SCORE-3",
        {"javdb": {"score": 4.0}, "dmm": {"score": 2.0}, "javlibrary": {"score": 6.0}},
        {"javlibrary": 6.0, "dmm": 2.0},
    )

    command.upgrade(alembic_cfg, _TARGET)

    raw, scores = _fetch(alembic_cfg, "MIG-SCORE-3")
    assert raw["javdb"] == {"score": 4.0, "score_max": 5.0}
    assert list(scores) == ["javlibrary", "dmm"]
    assert scores == {"javlibrary": 6.0, "dmm": 4.0}
