"""写入校验在仓储层收口: 任何入口 (HTTP / 智能体工具 / 插件) 都受同一约束."""

from __future__ import annotations

from pathlib import Path

import pytest

from amane.db.repository import Repository
from amane.presets import PresetResolutionError
from amane.presets.templates import OutputTemplates

pytestmark = pytest.mark.asyncio


class TestRepoWriteValidation:
    async def test_create_rejects_dangling_ref(self, repo: Repository, tmp_path: Path):
        with pytest.raises(PresetResolutionError, match="不存在"):
            await repo.create_library(
                name="L",
                path=str(tmp_path / "x"),
                templates={"kind": "output_templates", "id": "output_templates.99"},
            )

    async def test_update_rejects_dangling_ref(self, repo: Repository, tmp_path: Path):
        """智能体工具直接调仓储, 绕过路由; 校验必须在仓储层."""
        library = await repo.create_library(name="L", path=str(tmp_path / "x"))
        assert library.id is not None
        with pytest.raises(PresetResolutionError, match="不存在"):
            await repo.update_library(library.id, templates={"kind": "output_templates", "id": "output_templates.99"})

    async def test_rejects_cross_kind_ref(self, repo: Repository, tmp_path: Path):
        """llm_endpoint 引用不能填进期望 OutputTemplates 的库列."""
        preset = await repo.create_preset(
            kind="llm_endpoint", name="p", content={"api_key": "sk"}, preset_id="llm_endpoint.1"
        )
        library = await repo.create_library(name="L", path=str(tmp_path / "x"))
        assert library.id is not None
        with pytest.raises(PresetResolutionError):
            await repo.update_library(library.id, templates={"kind": "llm_endpoint", "id": preset.id})

    async def test_literal_templates_accepted(self, repo: Repository, tmp_path: Path):
        library = await repo.create_library(name="L", path=str(tmp_path / "x"))
        assert library.id is not None
        updated = await repo.update_library(library.id, templates=OutputTemplates(video="{number}/{number}.{ext}"))
        assert updated is not None
        assert isinstance(updated.templates, OutputTemplates)
