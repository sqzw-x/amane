from __future__ import annotations

from typing import Any, Literal, cast

from pydantic_ai import RunContext
from pydantic_ai.capabilities import Capability

from ..aggregate import compute_merge_updates
from ..db.models import TaskType
from ..db.repo_types import MetadataFields, WriteMode
from ..enums import MetadataField
from ..handlers.models import CacheKind, ScrapePayload
from ..parsing import ContentType
from ..utils.collections import unique_ids
from .tools import TOOL_OK, AgentDeps, require_approval, unknown_field_error

_AGENT_PATCH_KEYS = frozenset(
    {
        "title",
        "actors",
        "studio",
        "publisher",
        "release",
        "runtime",
        "tags",
        "series",
        "plot",
        "directors",
        "poster_urls",
        "thumb_urls",
        "trailer_urls",
        "extrafanart_urls",
        "scores",
        "external_ids",
        "source_urls",
    }
)


def build_metadata_ops_capability() -> Capability[AgentDeps]:
    cap: Capability[AgentDeps] = Capability(
        id="metadata-ops",
    )

    @cap.tool
    async def update_metadata(
        ctx: RunContext[AgentDeps], metadata_id: int, patch: dict[str, Any]
    ) -> str | dict[str, Any]:
        """Patch metadata fields (title, tags, plot, urls, ...). Omits id/number/raw/field_sources."""
        if not patch:
            return {"error": "patch 为空"}
        unknown = sorted(set(patch) - _AGENT_PATCH_KEYS)
        if unknown:
            return unknown_field_error(unknown, _AGENT_PATCH_KEYS)
        row = await ctx.deps.repo.update_metadata(metadata_id, mode=WriteMode.MANUAL, **cast(MetadataFields, patch))
        if row is None:
            return {"error": f"metadata {metadata_id} 不存在"}
        return TOOL_OK

    @cap.tool
    async def set_metadata_locks(
        ctx: RunContext[AgentDeps], metadata_id: int, fields: list[MetadataField]
    ) -> str | dict[str, Any]:
        """Replace the whole lock set; an empty list unlocks every field.

        Rescrape skips locked fields, and update_metadata locks what it writes — unlock here
        before a rescrape can overwrite those fields.
        """
        if await ctx.deps.repo.set_metadata_locks(metadata_id, fields) is None:
            return {"error": f"metadata {metadata_id} 不存在"}
        return TOOL_OK

    @cap.tool
    async def batch_user_tags(
        ctx: RunContext[AgentDeps],
        metadata_ids: list[int],
        user_tag_ids: list[int],
        action: Literal["attach", "detach"] = "attach",
    ) -> str | dict[str, Any]:
        """Apply user tags to metadata rows: attach = union, detach = remove; both idempotent.

        Counts are per metadata row (changed / unchanged / missing). Unknown ids → error; get
        ids from ensure_user_tags, which also creates new tags.
        """
        if not metadata_ids:
            return {"error": "metadata_ids 为空"}
        if not user_tag_ids:
            return {"error": "user_tag_ids 为空"}
        try:
            result = await ctx.deps.repo.apply_metadata_user_tags(metadata_ids, user_tag_ids, action=action)
        except ValueError as exc:
            return {"error": str(exc)}
        return {"changed": result.changed, "unchanged": result.unchanged, "missing": result.missing}

    @cap.tool
    async def merge_metadata(
        ctx: RunContext[AgentDeps], metadata_id: int, selections: dict[str, str]
    ) -> str | dict[str, Any]:
        """Merge fields from raw sources: selections maps field_name -> source_key."""
        if not selections:
            return {"error": "selections 为空"}
        metadata = await ctx.deps.repo.get_metadata(metadata_id)
        if metadata is None:
            return {"error": f"metadata {metadata_id} 不存在"}
        try:
            updates = compute_merge_updates(metadata.raw, metadata.field_sources, selections)
        except ValueError as exc:
            return {"error": str(exc)}
        if not updates:
            return {"error": "无有效合并项"}
        await ctx.deps.repo.update_metadata(metadata_id, mode=WriteMode.MANUAL, **cast(MetadataFields, updates))
        return TOOL_OK

    @cap.tool
    async def enqueue_scrape(
        ctx: RunContext[AgentDeps],
        metadata_ids: list[int],
        use_cache: set[CacheKind] | None = None,
        content_type: ContentType | None = None,
    ) -> dict[str, Any]:
        """Enqueue SCRAPE tasks for metadata ids (by each row's number).

        Returns task_ids in request order; skipped counts duplicate ids and missing counts ids that do not exist.
        content_type: None 用条目已落定的类型, 不重新推断.
        """
        cache_kinds = use_cache if use_cache is not None else {CacheKind.metadata, CacheKind.trans}
        if not metadata_ids:
            return {"error": "metadata_ids 为空"}
        ids = unique_ids(metadata_ids)
        skipped = len(metadata_ids) - len(ids)
        metadata_by_id = {m.id: m for m in await ctx.deps.repo.get_metadata_by_ids(ids) if m.id is not None}
        payloads: list[ScrapePayload] = []
        missing = 0
        for metadata_id in ids:
            metadata = metadata_by_id.get(metadata_id)
            if metadata is None:
                missing += 1
                continue
            payloads.append(
                ScrapePayload(
                    number=metadata.number,
                    content_type=content_type if content_type is not None else metadata.content_type,
                    use_cache=cache_kinds,
                )
            )
        tasks = await ctx.deps.repo.create_tasks(TaskType.SCRAPE, payloads)
        task_ids = [task.id for task in tasks if task.id is not None]
        return {"submitted": len(task_ids), "missing": missing, "skipped": skipped, "task_ids": task_ids}

    @cap.tool
    async def delete_metadata(ctx: RunContext[AgentDeps], metadata_id: int) -> str | dict[str, Any]:
        """Delete one metadata row.

        Media files stay but lose their binding and return to pending; actor / director / tag
        entries survive. Comments and tag links of this row are removed. Not undoable.
        """
        detail = f"删除元数据 id={metadata_id}"
        require_approval(
            ctx,
            sql=detail,
            tool="delete_metadata",
            extra={"metadata_id": metadata_id},
        )
        if not await ctx.deps.repo.delete_metadata(metadata_id):
            return {"error": f"metadata {metadata_id} 不存在"}
        return TOOL_OK

    @cap.tool
    async def batch_delete_metadata(ctx: RunContext[AgentDeps], metadata_ids: list[int]) -> dict[str, Any]:
        """Delete many metadata rows.

        Same cascade as delete_metadata, one transaction. Not undoable.
        """
        if not metadata_ids:
            return {"error": "metadata_ids 为空"}
        detail = f"批量删除元数据 ids={metadata_ids}"
        require_approval(
            ctx,
            sql=detail,
            tool="batch_delete_metadata",
            extra={"metadata_ids": list(metadata_ids)},
        )
        deleted, missing = await ctx.deps.repo.batch_delete_metadata(metadata_ids)
        return {"deleted": deleted, "missing": missing}

    return cap
