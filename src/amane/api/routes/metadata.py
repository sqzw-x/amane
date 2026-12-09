import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING, Annotated, Literal, cast

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import TypeAdapter

from ...aggregate import compute_merge_updates
from ...db.embeddings import EmbeddingKind
from ...db.models import Metadata, MetadataSortField, SavedQueryEntity, SortOrder, TaskType
from ...db.repo_types import WriteMode
from ...db.repos.media import file_phase_of
from ...enums import Language
from ...handlers import ScrapePayload
from ...llm import TranslationError
from ...media import manual_crop_image
from ...parsing import FilePhaseSummary as ParsedFilePhase
from ...parsing import summarize_file_phases
from ...semantic import SemanticUnavailable
from ...utils.collections import unique_ids
from ...utils.dates import normalize_calendar_date
from ...utils.model import to_resp
from ..deps import ConfigDep, RepoDep, RuntimeDep
from ..models import (
    CommentResponse,
    CropPosterRequest,
    FilePhaseSummary,
    MergeRequest,
    MetadataBatchAction,
    MetadataBatchRequest,
    MetadataBatchResponse,
    MetadataBatchScrapeRequest,
    MetadataBatchScrapeResponse,
    MetadataDetailResponse,
    MetadataListItem,
    MetadataListResponse,
    MetadataLocksRequest,
    MetadataMergeEntriesRequest,
    MetadataResponse,
    MetadataTranslateRequest,
    MetadataTranslateResponse,
    MetadataUserTagsRequest,
    MetadataUserTagsResponse,
    PartialMetadata,
    SemanticHitInfo,
    UserTagResponse,
    to_media_file_response,
)
from ..support.feature_tags import favorited_ids
from ..support.metadata_filters import MetadataFilters, parse_metadata_filters, require_known_definition
from .saved_queries import resolve_saved_query_id_subquery

if TYPE_CHECKING:
    from ...db.repo_types import MetadataFields

logger = structlog.get_logger()

router = APIRouter(prefix="/metadata", tags=["metadata"])


async def build_metadata_responses(
    repo: RepoDep, items: Sequence[Metadata], *, config: ConfigDep
) -> list[MetadataListItem]:
    """列表与语义检索共用: 补 file_count / file_phase 聚合与收藏态; 列表项不含 raw / field_sources."""
    summaries = await repo.summarize_media_by_metadata(items)
    favorites = await favorited_ids(repo, config.hot, [m.id for m in items if m.id is not None])
    responses: list[MetadataListItem] = []
    for m in items:
        summary = summaries.get(m.id) if m.id is not None else None
        response = to_resp(MetadataListItem, m).model_copy(
            update={"is_favorite": m.id is not None and m.id in favorites}
        )
        if summary is not None:
            response = response.model_copy(
                update={
                    "file_count": summary.file_count,
                    "file_phase": _file_phase_resp(summary.phase),
                }
            )
        responses.append(response)
    return responses


def _file_phase_resp(summary: ParsedFilePhase) -> FilePhaseSummary:
    return FilePhaseSummary(
        has_subtitle=summary.has_subtitle,
        censored=summary.censored,
        uncensored=summary.uncensored,
        mosaics=list(summary.mosaics),
        definition=summary.definition,
    )


@router.get("/schema")
async def get_metadata_schema() -> dict:
    return TypeAdapter(PartialMetadata).json_schema()


@router.post("/translate")
async def translate_metadata_field(
    req: MetadataTranslateRequest,
    runtime: RuntimeDep,
    config: ConfigDep,
) -> MetadataTranslateResponse:
    """按字段当前输入与目标语言调用 LLM 翻译器; 仅返回译文, 不写库."""
    llm_cfg = config.hot.llm
    translator = runtime.translator
    if translator is None:
        detail = "LLM 翻译未启用" if not llm_cfg.enabled else "未配置 LLM API 密钥"
        raise HTTPException(status_code=503, detail=detail)
    if not llm_cfg.model.strip():
        raise HTTPException(status_code=503, detail="未配置 LLM 模型")

    target = req.target if req.target is not None else config.hot.scraping.field_language.get(req.field, Language.ZH_CN)
    try:
        if req.items is not None:
            if not req.items:
                return MetadataTranslateResponse(items=[], changed=False)
            results = await asyncio.gather(
                *(translator.translate(item, target, req.field, raise_on_error=True) for item in req.items)
            )
            translated_items = [
                translated if translated is not None else orig
                for orig, translated in zip(req.items, results, strict=True)
            ]
            return MetadataTranslateResponse(items=translated_items, changed=translated_items != req.items)

        assert req.text is not None
        translated = await translator.translate(req.text, target, req.field, raise_on_error=True)
        if translated is None:
            return MetadataTranslateResponse(text=req.text, changed=False)
        return MetadataTranslateResponse(text=translated, changed=translated != req.text)
    except TranslationError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("")
async def list_metadata(
    repo: RepoDep,
    runtime: RuntimeDep,
    config: ConfigDep,
    filters: Annotated[MetadataFilters, Depends(parse_metadata_filters)],
    search: Annotated[str | None, Query()] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    sort_by: Annotated[MetadataSortField, Query(description="Sort field")] = MetadataSortField.UPDATED_AT,
    order: Annotated[SortOrder, Query(description="Sort order")] = SortOrder.DESC,
    semantic_query: Annotated[
        str | None, Query(min_length=1, max_length=200, description="按画面描述排序; 提供时忽略 sort_by / order")
    ] = None,
    semantic_kind: Annotated[Literal["all", "cover", "still"], Query(description="参与语义排序的图片来源")] = "all",
    seed: Annotated[
        int | None,
        Query(ge=0, le=0xFFFFFFFF, description="sort_by=random 时的随机种子, 32 位无符号; 该排序必须提供"),
    ] = None,
) -> MetadataListResponse:
    definition = require_known_definition(filters.definition)
    id_subquery_sql = None
    if filters.saved_query_id is not None:
        id_subquery_sql = await resolve_saved_query_id_subquery(repo, filters.saved_query_id, SavedQueryEntity.METADATA)
    if semantic_query is not None:
        return await _semantic_list(
            runtime=runtime,
            repo=repo,
            config=config,
            filters=filters,
            search=search,
            semantic_query=semantic_query,
            semantic_kind=semantic_kind,
            definition=definition,
            id_subquery_sql=id_subquery_sql,
            offset=offset,
            limit=limit,
        )
    # 随机顺序必须由调用方给种子: 每次都换种子会让翻页与滚动加载重复取到同一条.
    # 语义参数出现时排序被接管, 种子即使缺失也不构成错误.
    if sort_by is MetadataSortField.RANDOM and seed is None:
        raise HTTPException(status_code=422, detail="sort_by=random 时必须提供 seed")
    items, total = await repo.list_metadata(
        keyword=search,
        offset=offset,
        limit=limit,
        sort_by=sort_by,
        order=order,
        actor_ids=filters.actor_id,
        director_ids=filters.director_id,
        tag_ids=filters.tag_id,
        studio_ids=filters.studio_id,
        publisher_ids=filters.publisher_id,
        series_ids=filters.series_id,
        user_tag_ids=filters.user_tag_id,
        match_any=filters.match_any,
        library_ids=filters.library_id,
        has_files=filters.has_files,
        has_subtitle=filters.has_subtitle,
        vr=filters.vr,
        mosaic=filters.mosaic,
        uncensored=filters.uncensored,
        definition=definition,
        content_type=filters.content_type,
        id_subquery_sql=id_subquery_sql,
        random_seed=seed,
    )
    return MetadataListResponse(items=await build_metadata_responses(repo, items, config=config), total=total)


async def _semantic_list(
    *,
    runtime: RuntimeDep,
    repo: RepoDep,
    config: ConfigDep,
    filters: MetadataFilters,
    search: str | None,
    semantic_query: str,
    semantic_kind: Literal["all", "cover", "still"],
    definition: str | None,
    id_subquery_sql: str | None,
    offset: int,
    limit: int,
) -> MetadataListResponse:
    """语义参数出现时接管排序: 候选集来自同一套筛选, 返回结构与普通列表一致."""
    service = runtime.semantic
    if service is None or not service.enabled:
        raise HTTPException(status_code=503, detail="语义检索未启用")
    allowed_ids = None
    if filters.active or search:
        allowed_ids = await repo.list_metadata_ids(
            keyword=search,
            actor_ids=filters.actor_id,
            director_ids=filters.director_id,
            tag_ids=filters.tag_id,
            studio_ids=filters.studio_id,
            publisher_ids=filters.publisher_id,
            series_ids=filters.series_id,
            user_tag_ids=filters.user_tag_id,
            match_any=filters.match_any,
            library_ids=filters.library_id,
            has_files=filters.has_files,
            has_subtitle=filters.has_subtitle,
            vr=filters.vr,
            mosaic=filters.mosaic,
            uncensored=filters.uncensored,
            definition=definition,
            content_type=filters.content_type,
            id_subquery_sql=id_subquery_sql,
        )
    kind = None if semantic_kind == "all" else EmbeddingKind(semantic_kind)
    try:
        hits = await service.search(semantic_query, limit, kind, allowed_ids, offset)
        total = await service.count(kind, allowed_ids)
    except SemanticUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not hits:
        return MetadataListResponse(items=[], total=total)
    ids = [hit.metadata_id for hit in hits]
    items, _ = await repo.list_metadata(ids=ids, limit=len(ids))
    by_id = {item.id: item for item in items}
    ordered = [by_id[hit.metadata_id] for hit in hits if hit.metadata_id in by_id]
    responses = {response.id: response for response in await build_metadata_responses(repo, ordered, config=config)}
    return MetadataListResponse(
        items=[responses[hit.metadata_id] for hit in hits if hit.metadata_id in responses],
        total=total,
        semantic_hits=[
            SemanticHitInfo(
                id=hit.metadata_id,
                kind=hit.kind,
                resource_url=hit.resource_url,
                similarity=hit.score,
            )
            for hit in hits
            if hit.metadata_id in responses
        ],
    )


@router.post("/batch")
async def batch_metadata(req: MetadataBatchRequest, repo: RepoDep, config: ConfigDep) -> MetadataBatchResponse:
    """对一批影片执行同一动作; 单个事务; 不存在的 id 计入 missing 而不报 404.

    收藏写入配置 ``feature_tags.favorite`` 名的用户标签, 由服务端现解析名称, 调用方不读配置.
    删除的级联行为与单条删除一致.
    """
    ids = unique_ids(req.ids)
    skipped = len(req.ids) - len(ids)
    match req.action:
        case MetadataBatchAction.FAVORITE | MetadataBatchAction.UNFAVORITE:
            result = await repo.apply_feature_user_tag(
                ids,
                name=config.hot.feature_tags.favorite,
                action="attach" if req.action == MetadataBatchAction.FAVORITE else "detach",
            )
            logger.info(
                "metadata batch favorite",
                action=req.action,
                changed=result.changed,
                unchanged=result.unchanged,
                missing=result.missing,
                skipped=skipped,
            )
            return MetadataBatchResponse(
                changed=result.changed,
                unchanged=result.unchanged,
                missing=result.missing,
                skipped=skipped,
            )
        case MetadataBatchAction.DELETE:
            deleted, missing = await repo.batch_delete_metadata(ids)
            logger.info("metadata batch deleted", deleted=deleted, missing=missing, skipped=skipped)
            return MetadataBatchResponse(deleted=deleted, missing=missing, skipped=skipped)


@router.post("/batch/scrape", status_code=202)
async def batch_scrape_metadata(req: MetadataBatchScrapeRequest, repo: RepoDep) -> MetadataBatchScrapeResponse:
    """以各自 number 重新刮削; 重复 id 去重后只提交一次."""
    ids = unique_ids(req.ids)
    metadata_by_id = {meta.id: meta for meta in await repo.get_metadata_by_ids(ids) if meta.id is not None}
    missing = 0
    payloads: list[ScrapePayload] = []
    for metadata_id in ids:
        metadata = metadata_by_id.get(metadata_id)
        if metadata is None:
            missing += 1
            continue
        payloads.append(
            ScrapePayload(
                number=metadata.number,
                content_type=req.content_type if req.content_type is not None else metadata.content_type,
                use_cache=req.use_cache,
            )
        )
    # 批量提交动辄数百条, 逐条提交会重复付出事务开销
    tasks = await repo.create_tasks(TaskType.SCRAPE, payloads)
    task_ids = [task.id for task in tasks if task.id is not None]
    skipped = len(req.ids) - len(ids)
    logger.info("metadata batch scrape submitted", submitted=len(task_ids), missing=missing, skipped=skipped)
    return MetadataBatchScrapeResponse(submitted=len(task_ids), missing=missing, skipped=skipped, task_ids=task_ids)


@router.post("/batch/user-tags")
async def batch_metadata_user_tags(req: MetadataUserTagsRequest, repo: RepoDep) -> MetadataUserTagsResponse:
    """把一组用户标签应用到一组影片; 未知标签 id 返回 404, 不存在的影片 id 计入 missing."""
    ids = unique_ids(req.ids)
    try:
        result = await repo.apply_metadata_user_tags(ids, req.user_tag_ids, action=req.action)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    skipped = len(req.ids) - len(ids)
    logger.info(
        "metadata user tags applied",
        action=req.action,
        changed=result.changed,
        unchanged=result.unchanged,
        missing=result.missing,
        skipped=skipped,
    )
    return MetadataUserTagsResponse(
        changed=result.changed, unchanged=result.unchanged, missing=result.missing, skipped=skipped
    )


@router.post("/merge-entries")
async def merge_metadata_entries(req: MetadataMergeEntriesRequest, repo: RepoDep) -> MetadataResponse:
    """把来源条目的 raw 快照补入目标并删除来源: 目标字段不变, 关联记录迁入目标.

    ``rescrape`` 要求合并提交后再按目标番号入队 SCRAPE: 只有 raw 已落库, 复用快照的聚合
    才能按当前优先级重建字段与站点级字典.
    """
    try:
        metadata = await repo.merge_metadata_entries(req.target_id, req.source_ids)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if metadata is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    rescrape_task_id: int | None = None
    if req.rescrape:
        task = await repo.create_task(
            TaskType.SCRAPE,
            ScrapePayload(number=metadata.number, content_type=metadata.content_type),
        )
        rescrape_task_id = task.id
    logger.info(
        "metadata entries merged",
        target_id=req.target_id,
        source_ids=req.source_ids,
        rescrape_task_id=rescrape_task_id,
    )
    return to_resp(MetadataResponse, metadata)


@router.get("/{metadata_id}")
async def get_metadata(metadata_id: int, repo: RepoDep, config: ConfigDep) -> MetadataDetailResponse:
    metadata = await repo.get_metadata(metadata_id)
    if metadata is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    # 关联文件 / 用户 tag / 评论 / 分类 id
    files = await repo.get_media_by_metadata_id(metadata_id)
    favorites = await favorited_ids(repo, config.hot, [metadata_id])
    user_tags = await repo.list_metadata_user_tags(metadata_id)
    comments = await repo.list_comments(metadata_id)
    (
        actor_ids,
        actor_genders,
        director_ids,
        tag_ids,
        studio_id,
        publisher_id,
        series_id,
    ) = await repo.resolve_metadata_facet_ids(metadata)
    return MetadataDetailResponse(
        metadata=to_resp(MetadataResponse, metadata).model_copy(
            update={
                "file_count": len(files),
                "file_phase": _file_phase_resp(
                    summarize_file_phases((file_phase_of(f) for f in files), metadata.content_type)
                ),
                "is_favorite": metadata_id in favorites,
            }
        ),
        files=[to_media_file_response(f, metadata.content_type) for f in files],
        user_tags=[to_resp(UserTagResponse, t) for t in user_tags],
        comments=[to_resp(CommentResponse, c) for c in comments],
        actor_ids=actor_ids,
        actor_genders=actor_genders,
        director_ids=director_ids,
        tag_ids=tag_ids,
        studio_id=studio_id,
        publisher_id=publisher_id,
        series_id=series_id,
    )


@router.patch("/{metadata_id}")
async def update_metadata(metadata_id: int, req: PartialMetadata, repo: RepoDep) -> MetadataResponse:
    # exclude_unset 区分省略键与显式 null; 三态见 docs/dev/data-model.md.
    updates = cast("MetadataFields", req.model_dump(exclude_unset=True))
    if not updates:
        raise HTTPException(status_code=422, detail="没有需要修改的字段")
    if "release" in updates and updates["release"] is not None:
        raw_release = updates["release"]
        if isinstance(raw_release, str):
            normalized = normalize_calendar_date(raw_release)
            if normalized is None:
                raise HTTPException(status_code=422, detail="发行日期必须为 YYYY-MM-DD")
            updates["release"] = normalized
        else:
            raise HTTPException(status_code=422, detail="发行日期必须为 YYYY-MM-DD")
    metadata = await repo.update_metadata(metadata_id, mode=WriteMode.MANUAL, **updates)
    if metadata is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    logger.info("metadata updated", metadata_id=metadata_id, fields=list(updates.keys()))
    return to_resp(MetadataResponse, metadata)


@router.put("/{metadata_id}/locks")
async def set_metadata_locks(metadata_id: int, req: MetadataLocksRequest, repo: RepoDep) -> MetadataResponse:
    """整体替换锁定字段集合."""
    metadata = await repo.set_metadata_locks(metadata_id, req.fields)
    if metadata is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    logger.info("metadata locks updated", metadata_id=metadata_id, fields=[str(field) for field in req.fields])
    return to_resp(MetadataResponse, metadata)


@router.delete("/{metadata_id}", status_code=204)
async def delete_metadata(metadata_id: int, repo: RepoDep) -> None:
    deleted = await repo.delete_metadata(metadata_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="影片不存在")
    logger.info("metadata deleted", metadata_id=metadata_id)


@router.post("/{metadata_id}/crop-poster")
async def crop_poster_from_thumb(
    metadata_id: int,
    req: CropPosterRequest,
    repo: RepoDep,
    runtime: RuntimeDep,
) -> MetadataResponse:
    """从封面 (thumb) 按像素框裁切海报, 写入派生 Resource 并更新 poster_urls.

    先按 EXIF 转正、再顺时针旋转 ``req.rotation``, 框相对旋转后的图像.
    """
    metadata = await repo.get_metadata(metadata_id)
    if metadata is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    if not metadata.thumb_urls:
        raise HTTPException(status_code=400, detail="无封面图可裁切")

    # 按像素框裁切封面, 写入派生 Resource
    thumb_url = metadata.thumb_urls[0]
    box = (req.left, req.top, req.right, req.bottom)
    try:
        poster_url = await manual_crop_image(
            thumb_url,
            box,
            runtime.resource_store,
            runtime.web_client,
            runtime.config.hot,
            runtime.config.cold.data_dir,
            subject="封面图",
            rotation=req.rotation,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    # 写回 poster_urls
    updated = await repo.update_metadata(metadata_id, mode=WriteMode.MANUAL, poster_urls=[poster_url])
    assert updated is not None
    logger.info(
        "poster cropped",
        metadata_id=metadata_id,
        box=box,
        rotation=req.rotation,
        poster_url=poster_url,
    )
    return to_resp(MetadataResponse, updated)


@router.post("/{metadata_id}/merge")
async def merge_metadata(metadata_id: int, req: MergeRequest, repo: RepoDep) -> MetadataResponse:
    if not req.selections:
        raise HTTPException(status_code=400, detail="未提供选择项")

    metadata = await repo.get_metadata(metadata_id)
    if metadata is None:
        raise HTTPException(status_code=404, detail="影片不存在")

    # 按 selections 从 raw 合并字段
    try:
        updates = compute_merge_updates(metadata.raw, metadata.field_sources, req.selections)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    if not updates:
        raise HTTPException(status_code=400, detail="没有有效的选择项")

    # 写回元数据
    updated = await repo.update_metadata(metadata_id, mode=WriteMode.MANUAL, **cast("MetadataFields", updates))
    assert updated is not None
    logger.info("metadata merged", metadata_id=metadata_id, selections=req.selections)
    return to_resp(MetadataResponse, updated)
