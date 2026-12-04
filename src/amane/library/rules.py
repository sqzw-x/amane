from __future__ import annotations

import os
import re
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from pydantic import AfterValidator

from ..parsing.file_info import has_subtitle_in_dir
from ..utils.path import path_forms
from ..utils.threads import in_thread

if TYPE_CHECKING:
    from re import Pattern

MEDIA_EXTENSIONS = frozenset(
    {
        ".mp4",
        ".mkv",
        ".avi",
        ".wmv",
        ".flv",
        ".mov",
        ".ts",
        ".iso",
        ".strm",
    }
)

# 与默认 trailer 模板文件名 `{link_dir}/trailer.mp4` 对齐; 空串表示不跳过.
DEFAULT_TRAILER_PATTERN = "(?i)trailer"

# 空列表关闭字幕发现. 不纳入 MEDIA_EXTENSIONS (字幕不是正片).
DEFAULT_SUBTITLE_EXTENSIONS: tuple[str, ...] = (".srt", ".ass", ".ssa", ".vtt", ".sub")

_SUBTITLE_EXT_RE = re.compile(r"^\.[a-z0-9]+$")

# 固定保留名. 路径任一深度含此目录名则不入库.
TRASH_DIRNAME = ".amane_trash"

POINTER_EXTENSIONS = frozenset({".strm"})
"""路径指针: 在扫描扩展名里 (当正片入口), 但内容是地址而不是视频字节, 大小过滤不按它算."""


def compile_skip_patterns(patterns: Sequence[str | None] | None) -> list[Pattern[str]] | None:
    """逐条编译, 不能用 `|` 拼接: 用户书写的全局旗标 (如 `(?i)ads`) 出现在拼接中间会导致整体编译失败.
    空列表/全是空串返回 None (不跳过). 非法模式跳过该项.
    """
    compiled: list[Pattern[str]] = []
    for p in patterns or []:
        if not p or not p.strip():
            continue
        try:
            compiled.append(re.compile(p))
        except re.error:
            continue
    return compiled or None


def validate_regex_pattern(pattern: str, field: str) -> str:
    """校验用户输入的正则; 空串合法 (关闭)."""
    if pattern.strip():
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"invalid {field}: {exc}") from exc
    return pattern


def validate_trailer_pattern(pattern: str) -> str:
    return validate_regex_pattern(pattern, "trailer_pattern")


def validate_blacklist_pattern(pattern: str) -> str:
    return validate_regex_pattern(pattern, "blacklist_pattern")


def validate_subtitle_extension(value: str) -> str:
    """规范化字幕扩展名: 小写、补前导点. 空串/路径分隔符/非字母数字非法."""
    stripped = value.strip().lower()
    if not stripped:
        raise ValueError("subtitle extension must not be empty")
    if not stripped.startswith("."):
        stripped = f".{stripped}"
    if "/" in stripped or "\\" in stripped or _SUBTITLE_EXT_RE.fullmatch(stripped) is None:
        raise ValueError(f"invalid subtitle extension: {value!r}")
    return stripped


def normalize_subtitle_extensions(values: list[str]) -> list[str]:
    """逐项规范化并去重 (保序). 空列表合法, 表示关闭字幕发现."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        ext = validate_subtitle_extension(raw)
        if ext not in seen:
            seen.add(ext)
            out.append(ext)
    return out


def validate_min_file_size(value: int) -> int:
    """字节阈值; 0 关闭. 负数非法."""
    if value < 0:
        raise ValueError("min_file_size must be >= 0")
    return value


TrailerPattern = Annotated[str, AfterValidator(validate_trailer_pattern)]
BlacklistPattern = Annotated[str, AfterValidator(validate_blacklist_pattern)]
SubtitleExtensions = Annotated[list[str], AfterValidator(normalize_subtitle_extensions)]
MinFileSize = Annotated[int, AfterValidator(validate_min_file_size)]


def is_video_media(path: Path, media_extensions: frozenset[str] | None = None) -> bool:
    extensions = MEDIA_EXTENSIONS if media_extensions is None else media_extensions
    return path.suffix.lower() in extensions


@in_thread
def media_file_size(path: Path, *, entry_stat: os.stat_result | None = None) -> int | None:
    if path.suffix.lower() in POINTER_EXTENSIONS:
        return None
    if entry_stat is not None and not stat.S_ISLNK(entry_stat.st_mode):
        return entry_stat.st_size if stat.S_ISREG(entry_stat.st_mode) else None
    for candidate in path_forms(path):
        try:
            target_stat = candidate.stat()
        except FileNotFoundError:
            continue
        except OSError:
            return None
        return target_stat.st_size if stat.S_ISREG(target_stat.st_mode) else None
    return None


def is_undersized_video(path: Path, min_file_size: int, media_extensions: frozenset[str] | None = None) -> bool:
    """低于阈值的视频文件.

    - min_file_size <= 0 视为关闭.
    - 只对扫描视频扩展名判定; 图片 / nfo / 字幕等后缀一律不算.
    - .strm 是路径指针, 大小无意义, 不参与过滤.
    - 符号链接跟随目标, 比目标文件字节, 不是链接节点本身.
    - stat 失败 (含悬空链接) 视为不匹配, 不能把读不到的正片当广告丢弃.
    """
    if min_file_size <= 0:
        return False
    suffix = path.suffix.lower()
    if suffix in POINTER_EXTENSIONS:
        return False
    if not is_video_media(path, media_extensions):
        return False
    try:
        return path.stat(follow_symlinks=True).st_size < min_file_size
    except OSError:
        return False


def is_skipped_media(path: Path, pattern: str | None) -> bool:
    """只匹配文件名 (含扩展名), 不匹配目录段."""
    compiled = compile_skip_patterns([pattern])
    if compiled is None:
        return False
    return any(r.search(path.name) for r in compiled)


def is_in_trash(path: Path) -> bool:
    """路径任一深度组件为 `.amane_trash` 则视为回收目录内容: 不入库、不触发监控事件."""
    return any(part == TRASH_DIRNAME for part in path.parts)


@in_thread
def has_companion_subtitle(video_path: Path, subtitle_extensions: Sequence[str]) -> bool:
    """视频同目录 (不递归) 是否存在与它关联的字幕文件.

    口径见 `parsing.file_info.has_subtitle_in_dir`: 同目录其它影片的字幕不算命中.
    空扩展名列表关闭发现; 目录读不到 (不存在 / 无权限) 按无字幕处理.
    """
    extensions = {f".{ext.lower().lstrip('.')}" for ext in subtitle_extensions}
    if not extensions:
        return False
    try:
        if video_path.suffix.lower() in extensions:
            return True
        names = [entry.name for entry in os.scandir(video_path.parent) if entry.is_file()]
    except OSError:
        return False
    return has_subtitle_in_dir(video_path, names, extensions)
