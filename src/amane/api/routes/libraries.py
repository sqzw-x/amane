from pathlib import Path
from typing import TYPE_CHECKING, cast

import structlog
from fastapi import APIRouter, HTTPException, Response

from ...db.models import TaskType
from ...handlers import RefreshPayload, ScanMode
from ..deps import RepoDep, RuntimeDep
from ..models import (
    LibraryCreateRequest,
    LibraryListResponse,
    LibraryResponse,
    LibraryUpdateRequest,
    PathTemplateSchemaResponse,
    path_template_schema,
    to_library_response,
)
from ..support.path_validation import validate_directory_path

if TYPE_CHECKING:
    from ...db.repository import Repository

from ...organize.path_templates import OutputTemplates
from ...presets import PresetRef, PresetResolutionError, PresetResolver
from ...presets.kinds import OUTPUT_TEMPLATES

if TYPE_CHECKING:
    from ...db.repo_types import LibraryUpdates

logger = structlog.get_logger()

router = APIRouter(prefix="/libraries", tags=["libraries"])


async def _preset_names(repo: Repository) -> dict[str, str]:
    """响应里展示预设名称; 引用按 ID 定位, 名称只用于显示."""
    return {preset.id: preset.name for preset in await repo.list_presets()}


async def _ensure_templates_resolvable(
    templates: OutputTemplates | PresetRef[OutputTemplates] | None,
    repo: Repository,
) -> None:
    """写入前展开一次: 引用必须存在且内容可校验, 否则拒绝写入.

    展开结果不落库: 库里保留引用形态, 读取与执行时再展开.
    """
    if templates is None or not isinstance(templates, PresetRef):
        return
    presets = {preset.id: preset for preset in await repo.list_presets()}
    try:
        PresetResolver(OUTPUT_TEMPLATES, presets).resolve(templates, location="templates")
    except PresetResolutionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/path-template-schema")
async def get_path_template_schema() -> PathTemplateSchemaResponse:
    """与 ORGANIZE 实际使用的默认值同源."""
    return path_template_schema()


@router.get("")
async def list_libraries(repo: RepoDep) -> LibraryListResponse:
    items = await repo.list_libraries_stored()
    preset_names = await _preset_names(repo)
    return LibraryListResponse(items=[to_library_response(lib, preset_names) for lib in items])


@router.post("", status_code=201)
async def create_library(req: LibraryCreateRequest, repo: RepoDep, runtime: RuntimeDep) -> LibraryResponse:
    await _ensure_templates_resolvable(req.templates, repo)
    # 校验路径: 须存在、是目录、位于 safe_dirs 内
    await validate_directory_path(req.path, runtime.safe_dirs)

    name = req.name or Path(req.path).name

    try:
        lib = await repo.create_library(
            name=name,
            path=req.path,
            automation=req.automation,
            auto_organize=req.auto_organize,
            ingest=req.ingest,
            cloud_path=req.cloud_path,
            recursive=req.recursive,
            patterns=req.patterns,
            move_mode=req.move_mode,
            templates=req.templates,
            link_template=req.link_template,
            link_mode=req.link_mode,
            strm_content_template=req.strm_content_template,
            subtitle_extensions=req.subtitle_extensions,
            write_nfo=req.write_nfo,
            copy_resources=req.copy_resources,
            trailer_pattern=req.trailer_pattern,
            blacklist_patterns=req.blacklist_patterns,
            min_file_size=req.min_file_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    assert lib.id is not None

    logger.info(
        "library created",
        library_id=lib.id,
        name=name,
        path=req.path,
        automation=req.automation,
        ingest=req.ingest,
    )

    if runtime.watcher_service:
        runtime.watcher_service.sync_library(lib)

    # 提交初始 Refresh 任务
    if req.scan:
        await repo.create_task(
            TaskType.REFRESH,
            RefreshPayload(
                library_id=lib.id,
                recursive=req.recursive,
                patterns=req.patterns,
                # 用落库后的路径: 入口已把库路径解析为真实路径, 首次扫描必须与它同一形式.
                path=lib.path,
                scan={ScanMode.add},
                scrape=set(),
            ),
        )

    return to_library_response(lib, await _preset_names(repo))


@router.get("/{library_id}")
async def get_library(library_id: int, repo: RepoDep) -> LibraryResponse:
    lib = await repo.get_library_stored(library_id)
    if lib is None:
        raise HTTPException(status_code=404, detail="媒体库不存在")
    return to_library_response(lib, await _preset_names(repo))


@router.patch("/{library_id}")
async def update_library(
    library_id: int,
    req: LibraryUpdateRequest,
    repo: RepoDep,
    runtime: RuntimeDep,
) -> LibraryResponse:
    updates = cast("LibraryUpdates", req.model_dump(exclude_unset=True))
    if not updates:
        raise HTTPException(status_code=422, detail="没有需要修改的字段")

    # 仅 path 被显式更新时才校验
    if "path" in updates and updates["path"] is not None:
        await validate_directory_path(updates["path"], runtime.safe_dirs)
    if "templates" in updates:
        await _ensure_templates_resolvable(updates["templates"], repo)

    try:
        lib = await repo.update_library(library_id, **updates)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if lib is None:
        raise HTTPException(status_code=404, detail="媒体库不存在")
    logger.info("library updated", library_id=library_id, fields=list(updates.keys()))

    watch_fields = {
        "automation",
        "ingest",
        "cloud_path",
        "path",
        "recursive",
        "patterns",
        "trailer_pattern",
        "blacklist_patterns",
        "min_file_size",
    }
    if runtime.watcher_service and watch_fields & updates.keys():
        runtime.watcher_service.sync_library(lib)
    # 清单记录生成时的库根: 路径改掉后按新库根重解释相对路径会删错文件.
    if "path" in updates:
        runtime.inventory_store.drop_library(library_id)

    return to_library_response(lib, await _preset_names(repo))


@router.delete("/{library_id}", status_code=204)
async def delete_library(library_id: int, repo: RepoDep, runtime: RuntimeDep):
    """级联删除该库 MediaFile (library_id 非空 FK). 仅删除数据库索引, 不动磁盘文件."""
    existing = await repo.list_libraries()
    if not any(lib.id == library_id for lib in existing):
        raise HTTPException(status_code=404, detail="媒体库不存在")

    # 先停止监控, 避免删库后 watcher 仍为已删库 id 创建悬空 MediaFile
    if runtime.watcher_service:
        runtime.watcher_service.remove_library(library_id)

    deleted_media = await repo.delete_library(library_id)
    runtime.inventory_store.drop_library(library_id)
    logger.info("library deleted", library_id=library_id, deleted_media=deleted_media)
    return Response(status_code=204)
