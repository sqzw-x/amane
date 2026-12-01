from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from ..enums import ActorGender, MoveMode
from ..parsing import FileInfo, parse_file_info
from ..utils.path import is_any_descendant, is_name_surrogate_dir, resolved_path
from ..utils.threads import in_thread
from .file import PlaceOutcome, execute_organize
from .path_templates import resolve_subtitle_path

if TYPE_CHECKING:
    from ..db.models import Library, Metadata

logger = structlog.get_logger()


@in_thread
def discover_subtitles(video_path: Path, extensions: Sequence[str], video: FileInfo) -> list[Path]:
    """只检查直接父目录, 不递归; 扩展名大小写不敏感. 空扩展名列表不发现. 多个字幕全部返回, 不挑主字幕.

    字幕只解析文件名 (`parse_file_info(text=...)`, 不依据目录、不使用路径回退).
    解析出番号时必须与当前视频番号相同 (忽略大小写), 再按分集配对;
    解析不出番号时回退独立目录规则: 有分集标记的跟当前视频同号, 解析不出的跟无分集或 CD1.
    """
    exts = {e.lower() for e in extensions}
    if not exts:
        return []
    parent = video_path.parent
    if not parent.is_dir():
        return []

    found: list[Path] = []
    for child in parent.iterdir():
        if not child.is_file() or child == video_path:
            continue
        if child.suffix.lower() not in exts:
            continue
        if _belongs(video, parse_file_info(text=child.name)):
            found.append(child)
    found.sort(key=lambda p: p.name.casefold())
    return found


class SubtitleSource:
    """每个整理任务按需索引一次补齐目录, 只收录带番号的字幕."""

    def __init__(self, directory: str, extensions: Sequence[str], safe_dirs: Sequence[Path] | None) -> None:
        self.directory = directory
        self.extensions = {ext.lower() for ext in extensions}
        self.safe_dirs = safe_dirs

    @cached_property
    def by_number(self) -> dict[str, list[tuple[Path, FileInfo]]]:
        entries: dict[str, list[tuple[Path, FileInfo]]] = defaultdict(list)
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
                info = parse_file_info(text=name)
                if info.number is not None:
                    entries[info.number.casefold()].append((path, info))
        return entries


@in_thread
def find_source_subtitles(source: SubtitleSource, video: FileInfo) -> list[Path]:
    if not source.extensions or video.number is None:
        return []
    found = [path for path, info in source.by_number.get(video.number.casefold(), []) if _belongs(video, info)]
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


def _belongs(video: FileInfo, sub: FileInfo) -> bool:
    if sub.number is not None and (video.number is None or sub.number.casefold() != video.number.casefold()):
        return False
    return _cd_belongs(video.cd, sub.cd)


def _cd_belongs(video_cd: int | None, sub_cd: int | None) -> bool:
    if sub_cd == video_cd:
        return True
    return video_cd == 1 and sub_cd is None
