from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Unpack

from pydantic import TypeAdapter, ValidationError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from ...enums import DownloadableResource, LibraryAutomation, LibraryIngest, LinkMode, MoveMode
from ...library import (
    DEFAULT_SUBTITLE_EXTENSIONS,
    DEFAULT_TRAILER_PATTERN,
    cloud_paths_overlap,
    normalize_subtitle_extensions,
    resolve_ingest_cloud_path,
    validate_blacklist_pattern,
    validate_min_file_size,
    validate_trailer_pattern,
)
from ...organize.path_templates import (
    OutputTemplates,
    normalize_link_template,
    validate_extrafanart_name_template,
    validate_path_template,
)
from ...organize.strm_content import normalize_strm_content_template, validate_strm_content_template
from ...presets import PresetRef, PresetResolutionError, PresetResolver, resolve_tree
from ...presets.kinds import OUTPUT_TEMPLATES, PRESET_REGISTRY
from ...utils.path import resolved_path
from ..models import Library, MediaFile, PresetRow
from ..repo_types import LibraryUpdates
from .base import RepositoryMixinBase
from .presets import preset_from_row

_TEMPLATES_ADAPTER: TypeAdapter[OutputTemplates | PresetRef[OutputTemplates]] = TypeAdapter(
    OutputTemplates | PresetRef[OutputTemplates]
)

if TYPE_CHECKING:
    from ...presets import Preset


def _path_template_or_none(value: str | None) -> str | None:
    return None if value is None else validate_path_template(value)


def _extrafanart_name_or_none(value: str | None) -> str | None:
    """空白文件名模板按未设置处理, 交给默认值."""
    if value is None:
        return None
    stripped = value.strip()
    return None if not stripped else validate_extrafanart_name_template(stripped)


def _strm_content_or_none(value: str | None) -> str | None:
    normalized = normalize_strm_content_template(value)
    return None if normalized is None else validate_strm_content_template(normalized)


async def _reject_overlapping_cloud_path(
    session: AsyncSession,
    cloud_path: str,
    *,
    exclude_id: int | None = None,
) -> None:
    stmt = select(Library).where(Library.ingest == LibraryIngest.CLOUDDRIVE)
    if exclude_id is not None:
        stmt = stmt.where(col(Library.id) != exclude_id)
    others = (await session.exec(stmt)).all()
    for other in others:
        if other.cloud_path is not None and cloud_paths_overlap(cloud_path, other.cloud_path):
            raise ValueError("cloud_path 与已有 CloudDrive 媒体库重叠")


class LibrariesRepoMixin(RepositoryMixinBase):
    async def create_library(
        self,
        name: str,
        path: str,
        automation: LibraryAutomation = LibraryAutomation.SCRAPE,
        auto_organize: bool = False,
        ingest: LibraryIngest = LibraryIngest.NATIVE,
        cloud_path: str | None = None,
        recursive: bool = True,
        patterns: list[str] | None = None,
        move_mode: MoveMode = MoveMode.MOVE,
        templates: OutputTemplates | PresetRef[OutputTemplates] | dict[str, Any] | None = None,
        link_template: str | None = None,
        link_mode: LinkMode = LinkMode.STRM,
        strm_content_template: str | None = None,
        subtitle_extensions: list[str] | None = None,
        write_nfo: bool = True,
        copy_resources: list[DownloadableResource] | None = None,
        trailer_pattern: str | None = None,
        blacklist_patterns: list[str] | None = None,
        min_file_size: int = 0,
    ) -> Library:
        min_file_size = validate_min_file_size(min_file_size)
        cloud_path = resolve_ingest_cloud_path(ingest, cloud_path)
        link_template = _path_template_or_none(normalize_link_template(link_template))
        strm_content_template = _strm_content_or_none(strm_content_template)
        async with self._session() as session:
            if cloud_path is not None:
                await _reject_overlapping_cloud_path(session, cloud_path)
            lib = Library(
                name=name,
                path=str(resolved_path(path)),
                automation=automation,
                auto_organize=auto_organize,
                ingest=ingest,
                cloud_path=cloud_path,
                recursive=recursive,
                patterns=patterns if patterns is not None else [],
                move_mode=move_mode,
                templates=await self._normalized_templates(session, templates),
                link_template=normalize_link_template(link_template),
                link_mode=link_mode,
                strm_content_template=strm_content_template,
                subtitle_extensions=normalize_subtitle_extensions(
                    list(subtitle_extensions) if subtitle_extensions is not None else list(DEFAULT_SUBTITLE_EXTENSIONS)
                ),
                write_nfo=write_nfo,
                copy_resources=list(copy_resources) if copy_resources is not None else list(DownloadableResource),
                trailer_pattern=validate_trailer_pattern(
                    trailer_pattern if trailer_pattern is not None else DEFAULT_TRAILER_PATTERN
                ),
                blacklist_patterns=[validate_blacklist_pattern(p) for p in (blacklist_patterns or [])],
                min_file_size=min_file_size,
            )
            session.add(lib)
            await session.commit()
            await session.refresh(lib)
            return lib

    async def list_libraries(self, watch_only: bool = False) -> list[Library]:
        """与 `get_library` 同一口径: 返回前展开模板组引用."""
        async with self._session() as session:
            stmt = select(Library)
            if watch_only:
                stmt = stmt.where(Library.automation != LibraryAutomation.NONE)
            libraries = list((await session.exec(stmt)).all())
            presets = await self._presets_in(session)
            return [self._resolve_library(library, presets) for library in libraries]

    async def get_library(self, library_id: int) -> Library | None:
        """读出时展开模板组引用: 执行层只接收展开后的结构体, 不存在运行到一半才解析的位置.

        引用失效一律报错, 不回退默认值: 静默改变行为比失败更难排查.
        """
        async with self._session() as session:
            library = await session.get(Library, library_id)
            if library is None:
                return None
            return self._resolve_library(library, await self._presets_in(session))

    async def get_library_stored(self, library_id: int) -> Library | None:
        """不展开模板组引用: 接口层需要展示引用形态本身, 展开后引用关系就丢失了."""
        async with self._session() as session:
            return await session.get(Library, library_id)

    async def list_libraries_stored(self) -> list[Library]:
        """与 `get_library_stored` 同一口径: 供接口层与引用扫描使用."""
        async with self._session() as session:
            return list((await session.exec(select(Library))).all())

    async def _normalized_templates(
        self, session: AsyncSession, templates: object
    ) -> OutputTemplates | PresetRef[OutputTemplates]:
        """归一 templates 并校验引用可展开.

        校验放在仓储而不是路由: 写库的入口不止 HTTP —— 智能体工具、插件与将来的批量导入
        都直接调这里, 挂在路由上的校验只能覆盖其中一条.
        """
        if templates is None:
            return OutputTemplates()
        try:
            normalized = _TEMPLATES_ADAPTER.validate_python(templates)
        except ValidationError as exc:
            raise PresetResolutionError(f"templates 无法归一: {exc}", location="templates", preset_id="") from exc
        if isinstance(normalized, PresetRef):
            presets = await self._presets_in(session)
            PresetResolver(OUTPUT_TEMPLATES, presets).resolve(normalized, location="templates")
        return normalized

    async def _presets_in(self, session: AsyncSession) -> dict[str, Preset]:
        rows = (await session.exec(select(PresetRow))).all()
        return {row.id: preset_from_row(row) for row in rows}

    def _resolve_library(self, library: Library, presets: dict[str, Preset]) -> Library:
        """展开库列上的引用: 引用形态不再传出仓储, 调用方拿到的永远是结构体.

        遍历与字段无关, 因此新增可引用的库列不需要改这里.
        """
        return resolve_tree(library, presets=presets, registry=PRESET_REGISTRY, location=f"library:{library.id}")

    async def get_library_names(self, library_ids: Sequence[int]) -> dict[int, str]:
        """不存在的 id 不出现在结果中."""
        ids = list(dict.fromkeys(int(i) for i in library_ids if i))
        if not ids:
            return {}
        async with self._session() as session:
            rows = (await session.exec(select(Library.id, Library.name).where(col(Library.id).in_(ids)))).all()
            return {int(i): str(n) for i, n in rows if i is not None}

    async def get_library_for_path(self, file_path: str) -> Library | None:
        """最长前缀匹配. 仅迁移或无法解析归属时使用, 不是入库归属真值."""
        best: Library | None = None
        for lib in await self.list_libraries():
            if file_path.startswith(lib.path) and (best is None or len(lib.path) > len(best.path)):
                best = lib
        return best

    async def delete_library(self, library_id: int) -> int:
        """须同时删除归属 MediaFile, 否则留下悬空非空 FK. 返回被级联删除的文件数."""
        async with self._session() as session:
            lib = await session.get(Library, library_id)
            if lib is None:
                return 0
            stmt = select(MediaFile).where(MediaFile.library_id == library_id)
            result = await session.exec(stmt)
            media_files = list(result.all())
            for mf in media_files:
                await session.delete(mf)
            # 未声明 ORM relationship, UoW 不会排序删除顺序; 须先 flush 子表.
            await session.flush()
            await session.delete(lib)
            await session.commit()
            return len(media_files)

    async def update_library(self, library_id: int, **updates: Unpack[LibraryUpdates]) -> Library | None:
        async with self._session() as session:
            lib = await session.get(Library, library_id)
            if lib is None:
                return None
            # 显式赋值, 禁止 setattr; 字段集由 LibraryUpdates 与 Library 静态对齐.
            if "name" in updates:
                lib.name = updates["name"]
            # 值未变时不改写形式: 老库的库路径可能还没解析为真实路径, 而索引行都是与它同一形式的写法,
            # 仅仅重新保存一次就把库根换成另一种写法, 会把同一个文件算成两条索引.
            if "path" in updates and updates["path"] != lib.path:
                lib.path = str(resolved_path(updates["path"]))
            if "automation" in updates:
                lib.automation = updates["automation"]
            if "auto_organize" in updates:
                lib.auto_organize = updates["auto_organize"]
            if "ingest" in updates:
                lib.ingest = updates["ingest"]
            if "cloud_path" in updates:
                lib.cloud_path = updates["cloud_path"]
            lib.cloud_path = resolve_ingest_cloud_path(lib.ingest, lib.cloud_path)
            if lib.cloud_path is not None:
                await _reject_overlapping_cloud_path(session, lib.cloud_path, exclude_id=library_id)
            if "recursive" in updates:
                lib.recursive = updates["recursive"]
            if "patterns" in updates:
                patterns = updates["patterns"]
                lib.patterns = patterns if patterns is not None else []
            if "move_mode" in updates:
                lib.move_mode = updates["move_mode"]
            if "templates" in updates:
                lib.templates = await self._normalized_templates(session, updates["templates"])
            if "link_template" in updates:
                lib.link_template = _path_template_or_none(normalize_link_template(updates["link_template"]))
            if "link_mode" in updates:
                lib.link_mode = updates["link_mode"]
            if "strm_content_template" in updates:
                lib.strm_content_template = _strm_content_or_none(updates["strm_content_template"])
            if "subtitle_extensions" in updates:
                extensions = updates["subtitle_extensions"]
                lib.subtitle_extensions = normalize_subtitle_extensions(
                    list(extensions) if extensions is not None else []
                )
            if "write_nfo" in updates:
                lib.write_nfo = updates["write_nfo"]
            if "copy_resources" in updates:
                resources = updates["copy_resources"]
                lib.copy_resources = resources if resources is not None else []
            if "trailer_pattern" in updates:
                lib.trailer_pattern = validate_trailer_pattern(updates["trailer_pattern"])
            if "blacklist_patterns" in updates:
                patterns = updates["blacklist_patterns"]
                lib.blacklist_patterns = [validate_blacklist_pattern(p) for p in (patterns or [])]
            if "min_file_size" in updates:
                lib.min_file_size = validate_min_file_size(updates["min_file_size"])
            session.add(lib)
            await session.commit()
            await session.refresh(lib)
            return lib
