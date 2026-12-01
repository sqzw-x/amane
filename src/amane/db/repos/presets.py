"""预设配置的读写. 内容校验与引用展开不属于仓储, 由 `amane.presets` 与接口层完成."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func
from sqlmodel import col, select

from ...presets.core import Preset
from ..models import PresetRow
from .base import RepositoryMixinBase


def preset_from_row(row: PresetRow) -> Preset:
    return Preset(
        id=row.id,
        kind=row.kind,
        name=row.name,
        content=row.content,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class PresetsRepoMixin(RepositoryMixinBase):
    async def list_presets(self) -> list[Preset]:
        """按类型与名称排序, 供选择器直接展示."""
        async with self._session() as session:
            rows = (await session.exec(select(PresetRow).order_by(col(PresetRow.kind), col(PresetRow.name)))).all()
            return [preset_from_row(row) for row in rows]

    async def get_preset(self, preset_id: str) -> Preset | None:
        async with self._session() as session:
            row = await session.get(PresetRow, preset_id)
            return None if row is None else preset_from_row(row)

    async def create_preset(self, *, kind: str, name: str, content: dict[str, Any], preset_id: str) -> Preset:
        """`preset_id` 由调用方按 `<kind>.<序号>` 生成; 冲突由主键约束拒绝."""
        async with self._session() as session:
            row = PresetRow(id=preset_id, kind=kind, name=name, content=content)
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return preset_from_row(row)

    async def update_preset(
        self,
        preset_id: str,
        *,
        name: str | None = None,
        content: dict[str, Any] | None = None,
    ) -> Preset | None:
        """`id` 与 `kind` 不可改: 它们是引用方与结构体之间的唯一锚点."""
        async with self._session() as session:
            row = await session.get(PresetRow, preset_id)
            if row is None:
                return None
            if name is not None:
                row.name = name.strip()
            if content is not None:
                row.content = content
            row.updated_at = _now()
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return preset_from_row(row)

    async def delete_preset(self, preset_id: str) -> bool:
        async with self._session() as session:
            row = await session.get(PresetRow, preset_id)
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True

    async def next_preset_id(self, kind: str) -> str:
        """`<kind>.<序号>`; 顺序取该类型现有数量 + 1, 撞号时顺延."""
        async with self._session() as session:
            used = set((await session.exec(select(col(PresetRow.id)))).all())
            count = (
                await session.exec(select(func.count()).select_from(PresetRow).where(col(PresetRow.kind) == kind))
            ).one()
        sequence = int(count) + 1
        while f"{kind}.{sequence}" in used:
            sequence += 1
        return f"{kind}.{sequence}"


def _now() -> datetime:
    return datetime.now(UTC)
