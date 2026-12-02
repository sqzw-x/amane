from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from ..enums import ActorGender, MoveMode
from ..parsing import FileInfo, SubtitleIndex, parse_file_info
from ..utils.path import is_any_descendant, is_name_surrogate_dir, resolved_path
from ..utils.threads import in_thread
from .file import PlaceOutcome, execute_organize
from .path_templates import resolve_subtitle_path

if TYPE_CHECKING:
    from ..db.models import Library, Metadata

logger = structlog.get_logger()


@in_thread
def discover_subtitles(video_path: Path, extensions: Sequence[str]) -> list[Path]:
    """视频同层 (不递归) 的关联字幕; 空扩展名列表不发现.

    判定见 `parsing.file_info.SubtitleIndex`, 与中字标记同源. 字幕只解析文件名 (`text=` 入参),
    否则 `chs.srt` 会被当成番号. 多个字幕全部返回, 不挑主字幕.
    """
    exts = {e.lower() for e in extensions}
    if not exts:
        return []
    parent = video_path.parent
    if not parent.is_dir():
        return []

    siblings = [child for child in parent.iterdir() if child.is_file()]
    matched = SubtitleIndex([child.name for child in siblings], exts).find(video_path)
    found = [parent / name for name in matched]
    found.sort(key=lambda p: p.name.casefold())
    return found


class SubtitleSource:
    """每个整理任务按需索引一次补齐目录."""

    def __init__(self, directory: str, extensions: Sequence[str], safe_dirs: Sequence[Path] | None) -> None:
        self.directory = directory
        self.extensions = {ext.lower() for ext in extensions}
        self.safe_dirs = safe_dirs

    @cached_property
    def paths_by_name(self) -> dict[str, list[Path]]:
        entries: dict[str, list[Path]] = defaultdict(list)
        root = resolved_path(Path(self.directory).expanduser())
        if self.safe_dirs is not None and not is_any_descendant(root, *self.safe_dirs):
            logger.warning("subtitle source outside safe directories", path=str(root))
            return entries

        def log_walk_error(error: OSError) -> None:
            logger.warning("subtitle source unreadable", path=error.filename or str(root), error=str(error))

        for directory, children, files in root.walk(on_error=log_walk_error):
            children[:] = [name for name in children if not is_name_surrogate_dir(directory / name)]
            for name in files:
                path = directory / name
                if path.suffix.lower() not in self.extensions or not path.is_file(follow_symlinks=False):
                    continue
                entries[name].append(path)
        return entries

    @cached_property
    def index(self) -> SubtitleIndex:
        return SubtitleIndex(self.paths_by_name, self.extensions)


@in_thread
def find_source_subtitles(source: SubtitleSource, video_path: Path) -> list[Path]:
    # 补齐目录只按番号关联; SubtitleIndex 对有番号的视频只查同番号字幕.
    if not source.extensions or parse_file_info(text=video_path.name).number is None:
        return []
    found = [path for name in source.index.find(video_path) for path in source.paths_by_name[name]]
    return sorted(found, key=lambda path: (path.name.casefold(), str(path)))


@dataclass(frozen=True, slots=True)
class SubtitleConflict:
    """一条未落盘的字幕: 源路径 + 被占用的目标路径."""

    source: Path
    target: Path


@in_thread
def place_subtitles(
    sources: Sequence[Path],
    video_source: Path,
    video_dest: Path,
    library: Library,
    metadata: Metadata,
    file_info: FileInfo,
    mode: MoveMode,
    safe_dirs: Sequence[Path] | None,
    link_dir: Path | None = None,
    link_name: str | None = None,
    actor_genders: Mapping[str, ActorGender] | None = None,
) -> list[SubtitleConflict]:
    """失败与冲突只记日志, 不抛异常; 返回被占用而跳过的字幕源与其目标."""
    conflicted: list[SubtitleConflict] = []
    for sub in sources:
        dest = resolve_subtitle_path(
            library,
            metadata,
            sub,
            video_dir=video_dest.parent,
            link_dir=link_dir,
            video_name=video_dest.stem,
            video_dest=video_dest,
            link_name=link_name,
            source_path=video_source,
            file_info=file_info,
            safe_dirs=safe_dirs,
            actor_genders=actor_genders,
        )
        result = execute_organize.sync(
            source=sub,
            target_dir=dest.parent,
            target_stem=dest.stem,
            mode=mode,
            suffix=dest.suffix,
        )
        match result.outcome:
            case PlaceOutcome.PLACED:
                pass
            case PlaceOutcome.CONFLICT:
                logger.warning("subtitle target occupied", source=str(sub), dest=str(dest))
                conflicted.append(SubtitleConflict(source=sub, target=dest))
            case PlaceOutcome.FAILED:
                logger.warning("subtitle organize failed", source=str(sub), dest=str(dest), error=result.error)
    return conflicted
