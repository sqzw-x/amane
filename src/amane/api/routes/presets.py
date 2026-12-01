"""预设接口.

预设内容与引用关系由不同端点修改: 这里只读写预设本身, 谁引用哪个预设由持有该字段的配置或实体决定.
修改内容后必须触发一次重建, 否则引用方仍使用上一次编译结果.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog
from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from ...presets import PresetKind, UnknownPresetKindError, find_cycle, iter_refs
from ...presets.kinds import PRESET_REGISTRY
from ...presets.schema import annotate_preset_refs
from ..deps import RepoDep, RuntimeDep
from ..models.presets import (
    PresetCreateRequest,
    PresetKindResponse,
    PresetListResponse,
    PresetResponse,
    PresetUpdateRequest,
    PresetUsageResponse,
)

if TYPE_CHECKING:
    from ...app.runtime import AppRuntime
    from ...config import HotSettings
    from ...db.models import Library
    from ...db.repository import Repository
    from ...presets import Preset

logger = structlog.get_logger()

router = APIRouter(prefix="/presets", tags=["presets"])


@router.get("")
async def list_presets(repo: RepoDep, runtime: RuntimeDep) -> PresetListResponse:
    """一次返回全部预设与各自的引用方.

    引用数是扫出来的, 不落库: 它只用于展示, 维护一份计数要跟上每一处写入与删除,
    成本远高于每次从配置与实体列重新算一遍. 预设与实体的数量都是用户手工维护的规模.
    """
    presets = await repo.list_presets()
    usages = await _collect_all_usages(runtime)
    return PresetListResponse(
        items=[
            PresetResponse.of(preset, usages=[usage for usage, ref_id in usages if ref_id == preset.id])
            for preset in presets
        ]
    )


@router.get("/kinds")
async def list_preset_kinds() -> list[PresetKindResponse]:
    """可选类型与各自的 JSON Schema, 供预设编辑页按类型渲染表单."""
    return [
        PresetKindResponse(key=kind.key, content_schema=annotate_preset_refs(kind.model.model_json_schema()))
        for kind in PRESET_REGISTRY.kinds()
    ]


@router.post("", status_code=201)
async def create_preset(req: PresetCreateRequest, repo: RepoDep, runtime: RuntimeDep) -> PresetResponse:
    kind = _require_kind(req.kind)
    content = _validated_content(kind, req.content)

    existing = {preset.id: preset for preset in await repo.list_presets()}
    preset_id = await repo.next_preset_id(kind.key)
    _reject_cycle(preset_id, content, existing)

    preset = await repo.create_preset(kind=kind.key, name=req.name, content=content, preset_id=preset_id)
    logger.info("preset created", preset_id=preset.id, kind=preset.kind)
    await runtime.apply_rebuild()
    return PresetResponse.of(preset)


@router.patch("/{preset_id}")
async def update_preset(
    preset_id: str,
    req: PresetUpdateRequest,
    repo: RepoDep,
    runtime: RuntimeDep,
) -> PresetResponse:
    current = await repo.get_preset(preset_id)
    if current is None:
        raise HTTPException(status_code=404, detail="预设不存在")

    content = _validated_content(_require_kind(current.kind), req.content) if req.content is not None else None
    if content is not None:
        existing = {preset.id: preset for preset in await repo.list_presets()}
        _reject_cycle(preset_id, content, existing)

    updated = await repo.update_preset(preset_id, name=req.name, content=content)
    if updated is None:
        raise HTTPException(status_code=404, detail="预设不存在")
    logger.info("preset updated", preset_id=preset_id, fields=sorted(req.model_fields_set))
    # 引用方使用重建后的编译结果, 不重建则改动不生效.
    await runtime.apply_rebuild()
    return PresetResponse.of(updated)


@router.get("/{preset_id}/usage")
async def preset_usage(preset_id: str, repo: RepoDep, runtime: RuntimeDep) -> list[PresetUsageResponse]:
    if await repo.get_preset(preset_id) is None:
        raise HTTPException(status_code=404, detail="预设不存在")
    return [usage for usage, ref_id in await _collect_all_usages(runtime) if ref_id == preset_id]


@router.delete("/{preset_id}", status_code=204)
async def delete_preset(preset_id: str, repo: RepoDep, runtime: RuntimeDep):
    if await repo.get_preset(preset_id) is None:
        raise HTTPException(status_code=404, detail="预设不存在")
    usages = [usage for usage, ref_id in await _collect_all_usages(runtime) if ref_id == preset_id]
    if usages:
        # 引用失效一律报错, 因此删除在此阻断, 不能把失败推给下一次加载.
        raise HTTPException(
            status_code=409,
            detail={"message": "预设仍被引用", "usages": [usage.model_dump() for usage in usages]},
        )
    await repo.delete_preset(preset_id)
    logger.info("preset deleted", preset_id=preset_id)
    await runtime.apply_rebuild()


# ---------------------------------------------------------------------------
# 校验与引用扫描
# ---------------------------------------------------------------------------


def _require_kind(key: str) -> PresetKind[Any]:
    try:
        return PRESET_REGISTRY.require(key)
    except UnknownPresetKindError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _validated_content(kind: PresetKind[Any], content: dict[str, Any]) -> dict[str, Any]:
    try:
        return kind.canonical(kind.parse(content))
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail=f"预设内容不符合 {kind.key}: {exc.error_count()} 处校验失败"
        ) from exc


def _reject_cycle(preset_id: str, content: dict[str, Any], existing: dict[str, Preset]) -> None:
    cycle = find_cycle(preset_id, content, existing)
    if cycle is not None:
        raise HTTPException(status_code=422, detail=f"预设引用形成环: {' -> '.join(cycle)}")


async def _collect_all_usages(runtime: AppRuntime) -> list[tuple[PresetUsageResponse, str]]:
    """`(引用位置, 预设 ID)` 的全量清单; 引用同时存在于配置与实体列, 两处都扫.

    列表接口与删除前的引用检查共用同一份扫描: 两边各写一套会出现"列表显示未引用、删除却被拒绝".
    位置保持结构化: 后端给出引用方与字段, 文案由前端按 i18n 组装.
    """
    usages = _scan_hot(runtime.config.raw)
    usages.extend(await _scan_libraries(runtime.repo))
    return usages


def _scan_hot(hot: HotSettings) -> list[tuple[PresetUsageResponse, str]]:
    """扫含引用的形态: 展开后的配置里引用已经不存在, 扫它永远得到空结果."""
    return [(PresetUsageResponse(target="config", field=location), ref.id) for location, ref in iter_refs(hot)]


async def _scan_libraries(repo: Repository) -> list[tuple[PresetUsageResponse, str]]:
    usages: list[tuple[PresetUsageResponse, str]] = []
    for library in await repo.list_libraries_stored():
        for location, ref in iter_refs(_library_ref_view(library)):
            usages.append(
                (
                    PresetUsageResponse(
                        target="library",
                        name=library.name,
                        field=location.partition(".")[0],
                    ),
                    ref.id,
                )
            )
    return usages


def _library_ref_view(library: Library) -> dict[str, object]:
    """只取可能带引用的列: 模板组是当前唯一的引用位置, 库其余列都是标量."""
    return {"templates": library.templates}
