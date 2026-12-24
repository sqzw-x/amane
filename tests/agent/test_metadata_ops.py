"""metadata-ops Capability / explore toolset 组装表测试."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import aiosqlite
import pytest
import pytest_asyncio
from pydantic_ai import ApprovalRequired
from pydantic_ai.toolsets import FunctionToolset

from amane.agent.cache import ResultCache
from amane.agent.executor import QueryExecutor
from amane.agent.metadata_ops import build_metadata_ops_capability
from amane.agent.runtime import build_agent
from amane.agent.sql import ReadonlySqlSandbox
from amane.agent.tools import TOOL_OK, AgentDeps, build_explore_toolset
from amane.config import AgentConfig
from amane.db.repository import Repository
from amane.enums import MetadataField
from amane.parsing import ContentType
from tests.agent.support import ToolCallContext, cap_toolset, tool_fn


def _ops_toolset() -> FunctionToolset[AgentDeps]:
    return cap_toolset(build_metadata_ops_capability())


def _tool_fn(name: str) -> Callable[..., Awaitable[dict[str, Any]]]:
    return tool_fn(build_metadata_ops_capability(), name)


@pytest_asyncio.fixture
async def write_deps(tmp_path: Path, repo: Repository) -> AgentDeps:
    db = tmp_path / "ops.db"
    async with aiosqlite.connect(db) as conn:
        await conn.execute("CREATE TABLE metadata (id INTEGER PRIMARY KEY, title TEXT)")
        await conn.commit()
    session = await repo.create_agent_session(title="ops")
    assert session.id is not None
    m = await repo.upsert_metadata(number="ZZZ-001", title="Orig")
    assert m.id is not None
    return AgentDeps(
        repo=repo,
        executor=QueryExecutor(ReadonlySqlSandbox(db), ResultCache(ttl_s=60, max_entries=8)),
        session_id=session.id,
        sql_timeout_ms=2000,
        sample_limit=5,
    )


def test_build_agent_wires_explore_and_metadata_ops() -> None:
    agent = build_agent(AgentConfig(api_key="sk-test", model="gpt-4o", base_url="https://example.com/v1"))
    assert agent is not None
    assert any(getattr(c, "id", None) == "metadata-ops" for c in agent.root_capability.capabilities)


def test_explore_toolset_has_core_tools() -> None:
    ts = build_explore_toolset()
    names = set(ts.tools.keys())
    assert {"sql_explore", "sql_deliver", "inspect_result"} <= names


def test_write_tools_not_on_explore_toolset() -> None:
    names = set(build_explore_toolset().tools.keys())
    assert "update_metadata" not in names
    assert "delete_metadata" not in names
    assert "enqueue_scrape" not in names


def test_metadata_ops_capability_tools() -> None:
    names = set(_ops_toolset().tools.keys())
    assert "update_metadata" in names
    assert "delete_metadata" in names
    assert "enqueue_scrape" in names
    assert "batch_user_tags" in names
    assert "set_metadata_locks" in names


@pytest.mark.asyncio
async def test_set_metadata_locks_releases_manual_lock(write_deps: AgentDeps) -> None:
    """助理写入自动上锁, 因此必须有释放的口子: 空列表整体解锁."""
    items, _total = await write_deps.repo.list_metadata(limit=10)
    mid = items[0].id
    assert mid is not None
    assert (
        await _tool_fn("update_metadata")(ToolCallContext(write_deps), metadata_id=mid, patch={"title": "x"}) == TOOL_OK
    )

    released = await _tool_fn("set_metadata_locks")(ToolCallContext(write_deps), metadata_id=mid, fields=[])
    assert released == TOOL_OK
    row = await write_deps.repo.get_metadata(mid)
    assert row is not None and row.locked_fields == []

    await _tool_fn("set_metadata_locks")(
        ToolCallContext(write_deps), metadata_id=mid, fields=[MetadataField.TITLE, MetadataField.PLOT]
    )
    row = await write_deps.repo.get_metadata(mid)
    assert row is not None and row.locked_fields == ["title", "plot"]

    missing = await _tool_fn("set_metadata_locks")(ToolCallContext(write_deps), metadata_id=999999, fields=[])
    assert "error" in missing


@pytest.mark.asyncio
async def test_enqueue_scrape_takes_entry_content_type(write_deps: AgentDeps) -> None:
    """补刮的类型取条目列; 显式传入才覆盖 (硬编码有码会让无码条目走错路由)."""
    meta = await write_deps.repo.upsert_metadata(number="HEYZO-1234")
    assert meta.id is not None

    out = await _tool_fn("enqueue_scrape")(ToolCallContext(write_deps), metadata_ids=[meta.id, meta.id, 999999])
    tasks = await write_deps.repo.list_tasks()
    assert out == {"submitted": 1, "missing": 1, "skipped": 1, "task_ids": [tasks[0].id]}
    await _tool_fn("enqueue_scrape")(
        ToolCallContext(write_deps), metadata_ids=[meta.id], content_type=ContentType.CENSORED
    )

    tasks = await write_deps.repo.list_tasks()
    assert sorted(task.payload["content_type"] for task in tasks) == ["censored", "uncensored"]


@pytest.mark.asyncio
async def test_update_metadata_tool(write_deps: AgentDeps) -> None:
    items, _total = await write_deps.repo.list_metadata(limit=10)
    mid = items[0].id
    assert mid is not None
    out = await _tool_fn("update_metadata")(ToolCallContext(write_deps), metadata_id=mid, patch={"title": "Patched"})
    assert out == TOOL_OK
    row = await write_deps.repo.get_metadata(mid)
    assert row is not None
    assert row.title == "Patched"
    # 助理写入自动加锁.
    assert row.locked_fields == ["title"]


@pytest.mark.asyncio
async def test_update_metadata_tool_ignores_lock(write_deps: AgentDeps) -> None:
    items, _total = await write_deps.repo.list_metadata(limit=10)
    mid = items[0].id
    assert mid is not None
    await write_deps.repo.set_metadata_locks(mid, [MetadataField.TITLE])

    out = await _tool_fn("update_metadata")(ToolCallContext(write_deps), metadata_id=mid, patch={"title": "Agent"})

    assert out == TOOL_OK
    row = await write_deps.repo.get_metadata(mid)
    assert row is not None
    assert row.title == "Agent"
    assert row.locked_fields == ["title"]


@pytest.mark.asyncio
async def test_update_metadata_rejects_unknown_field_with_writable_list(write_deps: AgentDeps) -> None:
    """拒绝未知字段时须一并回可写字段, 否则模型只能反复试探."""
    items, _total = await write_deps.repo.list_metadata(limit=10)
    mid = items[0].id
    assert mid is not None
    out = await _tool_fn("update_metadata")(ToolCallContext(write_deps), metadata_id=mid, patch={"nope": 1})
    assert out["error"].startswith("不允许的字段: nope; 可写字段: ")
    assert "title" in out["error"]


@pytest.mark.asyncio
async def test_delete_metadata_registers_approval(write_deps: AgentDeps) -> None:
    with pytest.raises(ApprovalRequired) as exc:
        await _tool_fn("delete_metadata")(ToolCallContext(write_deps, tool_call_id="tc-del-md"), metadata_id=1)
    meta = exc.value.metadata or {}
    assert meta["tool"] == "delete_metadata"
    assert meta["extra"].get("metadata_id") == 1
    result = await _tool_fn("delete_metadata")(
        ToolCallContext(write_deps, tool_call_id="tc-del-md", tool_call_approved=True), metadata_id=1
    )
    assert result == TOOL_OK
    assert await write_deps.repo.get_metadata(1) is None


@pytest.mark.asyncio
async def test_user_tag_tool_reports_counts_and_names_unknown_tag(write_deps: AgentDeps) -> None:
    """请求级失败须点名出错输入; 已是目标态是幂等命中, 不是第三种失败成因."""
    items, _total = await write_deps.repo.list_metadata(limit=1)
    metadata_id = items[0].id
    assert metadata_id is not None
    tags, _created = await write_deps.repo.ensure_user_tags(["标签"])
    tag = tags[0]
    assert tag.id is not None

    tool = _tool_fn("batch_user_tags")
    assert await tool(ToolCallContext(write_deps), metadata_ids=[metadata_id], user_tag_ids=[9999]) == {
        "error": "用户标签不存在: 9999"
    }
    assert await tool(ToolCallContext(write_deps), metadata_ids=[], user_tag_ids=[tag.id]) == {
        "error": "metadata_ids 为空"
    }
    assert await tool(ToolCallContext(write_deps), metadata_ids=[metadata_id], user_tag_ids=[]) == {
        "error": "user_tag_ids 为空"
    }

    assert await tool(ToolCallContext(write_deps), metadata_ids=[metadata_id], user_tag_ids=[tag.id]) == {
        "changed": 1,
        "unchanged": 0,
        "missing": 0,
    }
    # 已挂载是幂等成功, 不是第三种失败成因
    assert await tool(ToolCallContext(write_deps), metadata_ids=[metadata_id], user_tag_ids=[tag.id]) == {
        "changed": 0,
        "unchanged": 1,
        "missing": 0,
    }
    assert await tool(
        ToolCallContext(write_deps), metadata_ids=[metadata_id, 9999], user_tag_ids=[tag.id], action="detach"
    ) == {
        "changed": 1,
        "unchanged": 0,
        "missing": 1,
    }
