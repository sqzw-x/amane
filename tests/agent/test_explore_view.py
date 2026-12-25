"""sql_explore create_view / materialize_saved_query 表测试."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import aiosqlite
import pytest
import pytest_asyncio
from pydantic_ai import RunContext

from amane.agent.cache import ResultCache
from amane.agent.executor import QueryExecutor
from amane.agent.sql import ReadonlySqlSandbox
from amane.agent.tools import AgentDeps, build_explore_toolset, materialize_saved_query
from amane.db.models import SavedQueryEntity
from amane.db.repository import Repository


@pytest_asyncio.fixture
async def explore_env(tmp_path: Path, repo: Repository) -> tuple[AgentDeps, Path]:
    db = tmp_path / "explore.db"
    async with aiosqlite.connect(db) as conn:
        await conn.execute("CREATE TABLE metadata (id INTEGER PRIMARY KEY, title TEXT)")
        await conn.executemany("INSERT INTO metadata (title) VALUES (?)", [(f"t{i}",) for i in range(1, 31)])
        await conn.commit()

    session = await repo.create_agent_session(title="explore")
    assert session.id is not None
    sandbox = ReadonlySqlSandbox(db)
    cache = ResultCache(ttl_s=3600, max_entries=16)
    executor = QueryExecutor(sandbox, cache)
    deps = AgentDeps(
        repo=repo,
        executor=executor,
        session_id=session.id,
        sql_timeout_ms=5000,
        sample_limit=5,
    )
    return deps, db


@pytest.mark.asyncio
async def test_materialize_explore_view_not_surfaced(explore_env: tuple[AgentDeps, Path]) -> None:
    """探查视图是行数组: 无 entity、无 id 列要求."""
    deps, _db = explore_env
    result = await deps.executor.run_sql("SELECT title FROM metadata ORDER BY id", timeout_ms=deps.sql_timeout_ms)
    view_id, name, entity_ids = await materialize_saved_query(
        deps,
        sql="SELECT title FROM metadata ORDER BY id",
        entity=None,
        name="probe",
        result=result,
    )
    assert view_id > 0
    assert name == "probe"
    assert entity_ids == []
    assert deps.executor.cache.get(view_id, "SELECT title FROM metadata ORDER BY id") is not None

    query = await deps.repo.get_saved_query(view_id)
    assert query is not None
    assert query.entity == SavedQueryEntity.DATA
    cached = await deps.executor.ensure_cached(query, timeout_ms=deps.sql_timeout_ms)
    assert len(cached.rows) == 30
    assert cached.rows[5:8] == [["t6"], ["t7"], ["t8"]]


@pytest.mark.asyncio
async def test_materialize_deliver_extracts_entity_ids(explore_env: tuple[AgentDeps, Path]) -> None:
    """实体交付: 抽取实体 id 列."""
    deps, _db = explore_env
    result = await deps.executor.run_sql("SELECT id FROM metadata WHERE id <= 3", timeout_ms=deps.sql_timeout_ms)
    _view_id, _name, entity_ids = await materialize_saved_query(
        deps,
        sql="SELECT id FROM metadata WHERE id <= 3",
        entity=SavedQueryEntity.METADATA,
        name=None,
        result=result,
    )
    assert entity_ids == [1, 2, 3]


@pytest.mark.asyncio
async def test_materialize_data_deliver_without_id(explore_env: tuple[AgentDeps, Path]) -> None:
    """data 交付不要求 id 列, 落库 entity=data 并挂芯片."""
    deps, _db = explore_env
    result = await deps.executor.run_sql(
        "SELECT title FROM metadata WHERE id <= 2 ORDER BY id", timeout_ms=deps.sql_timeout_ms
    )
    view_id, _name, entity_ids = await materialize_saved_query(
        deps,
        sql="SELECT title FROM metadata WHERE id <= 2 ORDER BY id",
        entity=None,
        name=None,
        result=result,
    )
    assert entity_ids == []
    query = await deps.repo.get_saved_query(view_id)
    assert query is not None
    assert query.entity == SavedQueryEntity.DATA
    assert query.name == "数据查询"


@pytest.mark.asyncio
async def test_materialize_entity_deliver_requires_id(explore_env: tuple[AgentDeps, Path]) -> None:
    """实体交付契约: 缺 id 列必须报错, 保证列表子查询嵌入可用."""
    deps, _db = explore_env
    result = await deps.executor.run_sql("SELECT title FROM metadata", timeout_ms=deps.sql_timeout_ms)
    with pytest.raises(ValueError, match="id"):
        await materialize_saved_query(
            deps,
            sql="SELECT title FROM metadata",
            entity=SavedQueryEntity.METADATA,
            name=None,
            result=result,
        )


@pytest.mark.asyncio
async def test_explore_without_view_truncates_sample(explore_env: tuple[AgentDeps, Path]) -> None:
    deps, _db = explore_env
    result = await deps.executor.run_sql(
        "SELECT id FROM metadata ORDER BY id", timeout_ms=deps.sql_timeout_ms, max_rows=deps.sample_limit
    )
    assert len(result.rows) == 5
    assert result.row_count == -1


def _deliver_fn() -> Callable[..., Awaitable[dict[str, Any]]]:
    toolset = build_explore_toolset()
    return cast(Callable[..., Awaitable[dict[str, Any]]], toolset.tools["sql_deliver"].function)


@pytest.mark.asyncio
async def test_sql_deliver_reports_row_count_not_id_count(explore_env: tuple[AgentDeps, Path]) -> None:
    """交付的是行集: 重复 id 时计数取行数, 不取去重后的 id 数."""
    deps, db = explore_env
    async with aiosqlite.connect(db) as conn:
        await conn.execute("CREATE TABLE links (metadata_id INTEGER)")
        await conn.executemany("INSERT INTO links (metadata_id) VALUES (?)", [(1,), (1,), (2,)])
        await conn.commit()

    ctx = cast(RunContext[AgentDeps], SimpleNamespace(deps=deps, tool_call_approved=False))
    out = await _deliver_fn()(
        ctx,
        sql="SELECT m.id FROM metadata m JOIN links l ON l.metadata_id = m.id",
        entity=SavedQueryEntity.METADATA,
    )

    assert out["row_count"] == 3
    assert out["saved_query_id"] > 0
    assert (await deps.repo.get_saved_query(out["saved_query_id"])) is not None


@pytest.mark.asyncio
async def test_sql_deliver_stores_description(explore_env: tuple[AgentDeps, Path]) -> None:
    """交付描述落入预设, 首尾空白被去除."""
    deps, _db = explore_env
    ctx = cast(RunContext[AgentDeps], SimpleNamespace(deps=deps, tool_call_approved=False))
    out = await _deliver_fn()(
        ctx,
        sql="SELECT title FROM metadata WHERE id <= 2 ORDER BY id",
        description="  未整理的条目  ",
    )

    query = await deps.repo.get_saved_query(out["saved_query_id"])
    assert query is not None
    assert query.description == "未整理的条目"


def test_explore_tool_docs_explain_sampling_and_full_rows() -> None:
    tools = build_explore_toolset().tools
    explore_doc = tools["sql_explore"].description or ""
    assert "20" in explore_doc
    assert "create_view" in explore_doc
    assert "inspect_result" in explore_doc
    assert "call again" not in explore_doc
    assert "5000" not in explore_doc
    assert "5000" not in (tools["inspect_result"].description or "")


@pytest.mark.asyncio
async def test_inspect_result_limit_is_5000(explore_env: tuple[AgentDeps, Path]) -> None:
    deps, _db = explore_env
    sql = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 5001) SELECT x FROM n"
    result = await deps.executor.run_sql(sql, timeout_ms=deps.sql_timeout_ms)
    assert len(result.rows) == 5001
    view_id, _name, _entity_ids = await materialize_saved_query(deps, sql=sql, entity=None, name=None, result=result)
    inspect_fn = cast(
        Callable[..., Awaitable[dict[str, Any]]],
        build_explore_toolset().tools["inspect_result"].function,
    )
    ctx = cast(RunContext[AgentDeps], SimpleNamespace(deps=deps, tool_call_approved=False))
    out = await inspect_fn(ctx, saved_query_id=view_id, offset=0, limit=5000)
    assert out["total"] == 5001
    assert len(out["rows"]) == 5000
    for invalid_limit in (0, 5001):
        rejected = await inspect_fn(ctx, saved_query_id=view_id, offset=0, limit=invalid_limit)
        assert rejected == {"error": "limit 必须在 1 到 5000 之间"}
