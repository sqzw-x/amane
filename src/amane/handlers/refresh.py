from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from ..db import TaskType
from ..library import MEDIA_EXTENSIONS, InventoryStore, LibraryHit, LibraryScan, OrphanScan, scan_inventory
from ..library.rules import POINTER_EXTENSIONS
from ..parsing import parse_file_info
from ..utils.path import nfc_path, path_is_under, path_key
from ..utils.threads import path_exists, path_is_dir
from ._common import register_media_file
from .models import RefreshPayload, RefreshResult, ScanMode, ScrapePayload
from .protocol import FollowupTask, TaskHandler, TaskResult

if TYPE_CHECKING:
    from ..db.models import MediaFile
    from ..db.repo_types import MediaFileUpdates
    from ..db.repository import Repository

logger = structlog.get_logger()

_WALK_LOG_EVERY = 500


class RefreshHandler(TaskHandler[RefreshPayload, RefreshResult]):
    """扫描增删 MediaFile; 整库范围时顺带把清理清单写入清单存放."""

    def __init__(
        self,
        repo: Repository,
        media_extensions: Sequence[str] | None = None,
        inventory_store: InventoryStore | None = None,
    ):
        super().__init__(payload_t=RefreshPayload, result_t=RefreshResult)
        self._repo = repo
        self._media_extensions = frozenset(media_extensions) if media_extensions else MEDIA_EXTENSIONS
        self._inventory_store = inventory_store

    async def handle(self, payload: RefreshPayload) -> TaskResult[RefreshResult]:
        scan_dir = Path(payload.path)
        if not await path_is_dir(scan_dir):
            return TaskResult(success=False, error=f"不是目录: {payload.path}")

        library = await self._repo.get_library(payload.library_id)
        scan = LibraryScan(
            patterns=payload.patterns,
            trailer_pattern=library.trailer_pattern if library is not None else None,
            blacklist_patterns=library.blacklist_patterns if library is not None else None,
            min_file_size=library.min_file_size if library is not None else 0,
            media_extensions=self._media_extensions,
            subtitle_extensions=library.subtitle_extensions if library is not None else None,
        )

        added = removed = scrape = subtitles = 0

        existing = await self._repo.list_media_files(library_id=payload.library_id, limit=None)
        existing_by_path = {nfc_path(f.path): f for f in existing}
        recursive = payload.recursive is not False
        scope_key = path_key(scan_dir)

        if payload.scan:
            want_add = ScanMode.add in payload.scan
            want_remove = ScanMode.remove in payload.scan
            # 仅 remove 时逐条检查库内记录, 不遍历磁盘树.
            seen: set[str] | None = set() if want_add and want_remove else None

            # 扫描磁盘并注册未见过的媒体.
            if want_add:
                logger.info("scan walking started", path=payload.path)
                walked = 0
                library_root = Path(library.path) if library is not None else scan_dir
                # 与清理清单共用一趟遍历: 媒体命中用于增删, 无效文件与空目录顺手进清单.
                inventory = await scan_inventory(
                    scan_dir,
                    library_id=payload.library_id,
                    library_root=library_root,
                    recursive=recursive,
                    patterns=payload.patterns or [],
                    scan=scan,
                    collect_media=True,
                    orphan_scan=(
                        OrphanScan.from_library(
                            library_root=library_root,
                            scope_dir=scan_dir,
                            subtitle_extensions=library.subtitle_extensions,
                            trailer_pattern=library.trailer_pattern,
                            patterns=payload.patterns or [],
                            media_extensions=self._media_extensions,
                        )
                        if library is not None
                        else None
                    ),
                )
                if library is not None and self._inventory_store is not None and inventory.scope_path is None:
                    # 子目录范围的巡检不代表整库, 因此不覆盖面板用的清单.
                    self._inventory_store.put(inventory)
                for hit in inventory.media_hits:
                    file_path = hit.path
                    file_key = nfc_path(str(file_path))
                    walked += 1
                    if seen is not None:
                        seen.add(file_key)
                    if walked % _WALK_LOG_EVERY == 0:
                        logger.info("scan walking", path=payload.path, seen=walked, added=added)
                    if file_key not in existing_by_path:
                        media = await register_media_file(self._repo, payload.library_id, file_path, scan_hit=hit)
                        existing_by_path[file_key] = media
                        added += 1
                    else:
                        subtitles += await self._sync_media_file(existing_by_path[file_key], hit)
                if added:
                    logger.info("new files discovered", path=payload.path, count=added)

            if want_remove:
                if seen is not None:
                    # 遍历只覆盖指定范围, 范围外未命中的记录不参与差集.
                    missing = [
                        f
                        for f in existing
                        if nfc_path(f.path) not in seen
                        and path_is_under(f.path, scan_dir)
                        and (recursive or path_key(Path(f.path).parent) == scope_key)
                    ]
                else:
                    missing = []
                    for f in existing:
                        still_there = await path_exists(Path(f.path))
                        if not still_there:
                            missing.append(f)
                if missing:
                    logger.info("remove invalid db entries", count=len(missing))
                    for media in missing:
                        assert media.id is not None
                        await self._repo.delete_media_file(media.id)
                    removed += len(missing)

        media_files = await self._repo.list_media_files(
            library_id=payload.library_id, status=payload.scrape, limit=None
        )
        # 候选范围与扫描范围一致: 递归含子孙目录, 非递归仅直属文件.
        media_files = [
            f
            for f in media_files
            if path_is_under(f.path, scan_dir) and (recursive or path_key(Path(f.path).parent) == scope_key)
        ]

        # 扇出 SCRAPE; 只描述后继, 由完成事务创建.
        followups = []
        for f in media_files:
            parsed = parse_file_info(f.path)
            assert f.id is not None
            assert parsed.number is not None
            followups.append(
                FollowupTask(
                    key=f"scrape:{f.id}",
                    task_type=TaskType.SCRAPE,
                    payload=ScrapePayload(
                        media_file_id=f.id,
                        number=parsed.number,
                        content_type=parsed.content_type,
                        use_cache=payload.use_cache,
                    ).model_dump(mode="json"),
                )
            )
            scrape += 1

        logger.info(
            "scan completed", path=payload.path, added=added, removed=removed, scrape=scrape, subtitles=subtitles
        )

        return TaskResult(True, result=RefreshResult(added=added, removed=removed, scrape=scrape), followups=followups)

    async def _sync_media_file(self, media: MediaFile, hit: LibraryHit) -> int:
        updates: MediaFileUpdates = {}
        if media.has_external_subtitle != hit.has_companion_subtitle:
            updates["has_external_subtitle"] = hit.has_companion_subtitle
        if media.size != hit.size and (hit.size is not None or hit.path.suffix.lower() in POINTER_EXTENSIONS):
            updates["size"] = hit.size
        if media.definition is not None:
            definition = parse_file_info(hit.path).definition
            if definition != media.definition:
                updates["definition"] = definition
        if not updates:
            return 0
        assert media.id is not None
        updated = await self._repo.update_media_file(media.id, **updates)
        return int(updated is not None and "has_external_subtitle" in updates)
