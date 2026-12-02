from typing import Annotated

import structlog
from fastapi import APIRouter, HTTPException, Query

from ...db.models import FAVORITE_FACET_KINDS, SCRAPE_FACET_KINDS, FacetKind, FacetSortField, SortOrder
from ...db.repo_types import FacetBatchResult, FacetItem
from ...utils.model import to_resp
from ..deps import RepoDep
from ..models import (
    FacetBatchAction,
    FacetBatchRequest,
    FacetBatchResponse,
    FacetListResponse,
    FacetMergeRequest,
    FacetRenameRequest,
    FacetResponse,
    FacetRuleBatchRequest,
    FacetRuleBatchResponse,
    FacetRuleListResponse,
    FacetRuleResponse,
    UserTagResponse,
    UserTagsCreateRequest,
    UserTagsCreateResponse,
)

logger = structlog.get_logger()

router = APIRouter(prefix="/facets", tags=["facets"])


def _facet_response(item: FacetItem) -> FacetResponse:
    return FacetResponse(id=item.id, name=item.name, count=item.count, is_favorite=item.is_favorite)


@router.post("/user_tag")
async def create_user_tags(req: UserTagsCreateRequest, repo: RepoDep) -> UserTagsCreateResponse:
    """按名称取回或新建用户标签; 已存在的名称直接复用, 响应与入参同序."""
    tags, created = await repo.ensure_user_tags(req.names)
    logger.info("user tags ensured", requested=len(req.names), created=created)
    return UserTagsCreateResponse(items=[to_resp(UserTagResponse, tag) for tag in tags], created=created)


@router.get("/{kind}")
async def list_facets(
    kind: FacetKind,
    repo: RepoDep,
    search: Annotated[str | None, Query()] = None,
    favorite: Annotated[bool | None, Query(description="Filter by favorite marker")] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 50,
    sort_by: Annotated[FacetSortField, Query(description="Sort field")] = FacetSortField.NAME,
    order: Annotated[SortOrder, Query(description="Sort order")] = SortOrder.ASC,
) -> FacetListResponse:
    # 传了参数就要求该分类支持收藏, 与取值无关; 静默忽略会让调用方以为筛选生效.
    if favorite is not None and kind not in FAVORITE_FACET_KINDS:
        raise HTTPException(status_code=400, detail="该分类不支持收藏")
    items, total = await repo.list_facets(
        kind, search=search, favorite=favorite, offset=offset, limit=limit, sort_by=sort_by, order=order
    )
    return FacetListResponse(items=[_facet_response(i) for i in items], total=total)


@router.get("/{kind}/rules")
async def list_facet_rules(kind: FacetKind, repo: RepoDep) -> FacetRuleListResponse:
    if kind not in SCRAPE_FACET_KINDS:
        raise HTTPException(status_code=400, detail="该分类不支持规则")
    try:
        rules = await repo.list_facet_rules(kind)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return FacetRuleListResponse(
        items=[
            FacetRuleResponse(
                id=r.id or 0,
                kind=str(r.kind),
                source_name=r.source_name,
                action=str(r.action),
                target_name=r.target_name,
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
            for r in rules
        ]
    )


@router.post("/{kind}/rules/batch/delete")
async def batch_delete_facet_rules(
    kind: FacetKind, req: FacetRuleBatchRequest, repo: RepoDep
) -> FacetRuleBatchResponse:
    """批量删除规则, 单个事务; 不回填历史 Metadata.

    规则是独立实体, 因此不并入分类的动作信封. 动作进路径而非 body: 只有删除一种, 与
    ``/media/batch/delete`` 同形. 不存在的 id 与不属于该 kind 的 id 都计入 ``missing`` 而不报 404.
    """
    if kind not in SCRAPE_FACET_KINDS:
        raise HTTPException(status_code=400, detail="该分类不支持规则")
    deleted, missing = await repo.batch_delete_facet_rules(kind, req.rule_ids)
    logger.info("facet rules batch deleted", kind=kind, deleted=deleted, missing=missing)
    return FacetRuleBatchResponse(deleted=deleted, missing=missing)


@router.post("/{kind}/batch")
async def batch_facets(kind: FacetKind, req: FacetBatchRequest, repo: RepoDep) -> FacetBatchResponse:
    """对一批分类执行同一个动作, 单个事务.

    不存在的 id 计入 ``missing`` 而不报 404 — 批量请求里某个 id 已失效不该让整批无结果. 动作语义
    与扩展位见 ``FacetBatchAction``; 收藏类动作要求分类可收藏, 否则 400, 删除不受限.
    """
    if req.action is not FacetBatchAction.DELETE and kind not in FAVORITE_FACET_KINDS:
        raise HTTPException(status_code=400, detail="该分类不支持收藏")
    match req.action:
        case FacetBatchAction.FAVORITE:
            result = await repo.set_facets_favorite(kind, req.facet_ids, is_favorite=True)
        case FacetBatchAction.UNFAVORITE:
            result = await repo.set_facets_favorite(kind, req.facet_ids, is_favorite=False)
        case FacetBatchAction.DELETE:
            changed, missing = await repo.batch_delete_facets(kind, req.facet_ids, add_rule=req.add_rule)
            result = FacetBatchResult(changed=changed, unchanged=0, missing=missing)
    logger.info(
        "facets batch",
        kind=kind,
        action=req.action,
        changed=result.changed,
        unchanged=result.unchanged,
        missing=result.missing,
    )
    return FacetBatchResponse(changed=result.changed, unchanged=result.unchanged, missing=result.missing)


@router.get("/{kind}/{facet_id}")
async def get_facet(kind: FacetKind, facet_id: int, repo: RepoDep) -> FacetResponse:
    item = await repo.get_facet(kind, facet_id)
    if item is None:
        raise HTTPException(status_code=404, detail="分类不存在")
    return _facet_response(item)


@router.post("/{kind}/merge")
async def merge_facets(kind: FacetKind, req: FacetMergeRequest, repo: RepoDep) -> FacetResponse:
    """将 source_ids 合并入 target_id: 关联迁移到 target, source 实体被删除."""
    try:
        item = await repo.merge_facets(kind, req.target_id, req.source_ids)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if item is None:
        raise HTTPException(status_code=404, detail="分类不存在")
    logger.info("facets merged", kind=kind, target_id=req.target_id, source_ids=req.source_ids)
    return _facet_response(item)


@router.patch("/{kind}/{facet_id}")
async def rename_facet(kind: FacetKind, facet_id: int, req: FacetRenameRequest, repo: RepoDep) -> FacetResponse:
    """新名称与另一实体冲突时返回 409 (应使用合并)."""
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="名称不能为空")
    try:
        item = await repo.rename_facet(kind, facet_id, name)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    if item is None:
        raise HTTPException(status_code=404, detail="分类不存在")
    logger.info("facet renamed", kind=kind, facet_id=facet_id, name=name)
    return _facet_response(item)
