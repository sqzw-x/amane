from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from ..enums import ActorGender, LinkMode
from ..parsing.file_info import FileInfo
from ..presets.core import require_resolved
from ..utils.path import is_descendant, path_key
from .template import PLACEHOLDER_MAP_KEYS as PLACEHOLDER_MAP_KEYS
from .template import PLACEHOLDERS as PLACEHOLDERS
from .template import TEMPLATE_WIDGET as TEMPLATE_WIDGET
from .template import Parser, PathEngine, TemplateContext

if TYPE_CHECKING:
    from ..db.models import Library, Metadata


@dataclass
class ResolvedPaths:
    video: Path
    thumb: Path
    poster: Path
    fanart: Path
    extrafanart_dir: Path
    nfo: Path
    trailer: Path
    link: Path | None = None
    context: TemplateContext | None = None
    """渲染剧照文件名需要的同一份取值 (含 ``{video_*}`` / ``{link_*}``); 手工构造时可为 None."""


VIDEO_TEMPLATE_DEFAULT = "{studio}/{number}/{number}[-CD{cd?}][-{sub?}].{ext}"
THUMB_TEMPLATE_DEFAULT = "{link_dir}/thumb.jpg"
POSTER_TEMPLATE_DEFAULT = "{link_dir}/poster.jpg"
FANART_TEMPLATE_DEFAULT = "{link_dir}/fanart.jpg"
EXTRAFANART_TEMPLATE_DEFAULT = "{link_dir}/extrafanart"
EXTRAFANART_NAME_TEMPLATE_DEFAULT = "{index}.jpg"
"""剧照文件名, 写盘时逐张渲染. 补零宽度取数量位数, 见 `render_extrafanart_names`."""
# 媒体服务器按视频文件名匹配 NFO, 所以默认跟随 {video_name} (含 CD / 中字段).
NFO_TEMPLATE_DEFAULT = "{link_dir}/{video_name}.nfo"
TRAILER_TEMPLATE_DEFAULT = "{link_dir}/trailer.mp4"
SUBTITLE_TEMPLATE_DEFAULT = "{link_dir}/{raw_srt_name}.{ext}"


def normalize_link_template(value: str | None) -> str | None:
    """空白 link_template 视为未设置 (不创建链接)."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def validate_path_template(value: str) -> str:
    """空串合法."""
    Parser(value).parse()
    return value


# 常规取值含目录分隔符的占位符. `{raw_relpath}` / `{video_relpath}` 在源文件与链接都不在本库时是空串,
# 但按取值逐个判断不值得: 静态拒绝一条规则就够, 运行时检查兜住剩下的.
_PATH_VALUED_PLACEHOLDERS = ("video_dir", "link_dir", "video_relpath", "raw_relpath")

_INDEX_PLACEHOLDERS = ("index", "index_padded")
_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")


def _extrafanart_index_placeholder(template: str) -> str | None:
    engine = PathEngine(template)
    return next((name for name in _INDEX_PLACEHOLDERS if engine.uses(name)), None)


def _unsupported_index_placeholder(template: str) -> str | None:
    """带宽度写法的序号占位符 (`{index:02}`), 名字本身不是可用占位符."""
    for body in _PLACEHOLDER_RE.findall(template):
        name = body.partition("|")[0].strip()
        if name.startswith("index") and name not in _INDEX_PLACEHOLDERS:
            return name
    return None


def validate_extrafanart_name_template(value: str) -> str:
    """剧照文件名必须落在目录内, 且带序号占位符, 否则多张剧照写成一个文件. 空串表示用默认值."""
    if not value.strip():
        return value
    Parser(value).parse()
    if "/" in value or "\\" in value:
        raise ValueError("剧照文件名模板只能是文件名, 不能含目录分隔符")
    unsupported = _unsupported_index_placeholder(value)
    if unsupported is not None:
        raise ValueError(f"剧照文件名模板不支持 {{{unsupported}}}: 补零用 {{index_padded}}, 宽度按张数自动推导")
    if _extrafanart_index_placeholder(value) is None:
        raise ValueError("剧照文件名模板必须含 {index} 或 {index_padded}")
    engine = PathEngine(value)
    busy = next((name for name in _PATH_VALUED_PLACEHOLDERS if engine.uses(name)), None)
    if busy is not None:
        raise ValueError(f"剧照文件名模板不能使用 {{{busy}}}: 它的取值是路径, 写不出文件名")
    return value


PathTemplate = Annotated[
    str, AfterValidator(validate_path_template), Field(json_schema_extra={"x-widget": TEMPLATE_WIDGET})
]
ExtrafanartNameTemplate = Annotated[
    str, AfterValidator(validate_extrafanart_name_template), Field(json_schema_extra={"x-widget": TEMPLATE_WIDGET})
]


class OutputTemplates(BaseModel):
    """整理写出的路径模板组: 一次成套切换的一组值.

    定义在本模块而不是 `amane.presets`: 模板字段的校验器在这里, 放到 presets 会让两边互相导入.
    库列与预设结构体共用同一个模型, 因此预设内容可以直接写进库列, 不需要两层类型.

    九个字段都非空: 缺省值就是实际生效值, 使用方不再各自回落. 旧数据里的 `null` 由下面的
    归一校验器补成缺省值 —— 它曾经表示「用默认」, 而不是「不生成」.
    """

    model_config = ConfigDict(extra="forbid")

    video: PathTemplate = VIDEO_TEMPLATE_DEFAULT
    thumb: PathTemplate = THUMB_TEMPLATE_DEFAULT
    poster: PathTemplate = POSTER_TEMPLATE_DEFAULT
    fanart: PathTemplate = FANART_TEMPLATE_DEFAULT
    extrafanart: PathTemplate = EXTRAFANART_TEMPLATE_DEFAULT
    extrafanart_name: ExtrafanartNameTemplate = EXTRAFANART_NAME_TEMPLATE_DEFAULT
    """剧照文件名; 空白取缺省值, 它必须是文件名而不是目录."""
    nfo: PathTemplate = NFO_TEMPLATE_DEFAULT
    trailer: PathTemplate = TRAILER_TEMPLATE_DEFAULT
    subtitle: PathTemplate = SUBTITLE_TEMPLATE_DEFAULT

    @model_validator(mode="before")
    @classmethod
    def _null_means_default(cls, data: Any) -> Any:
        """把旧数据里的 `null` 补成缺省值.

        字段曾经可空, 且空表示「用默认」; 现在缺省值即实际值, 归一后使用方不必再回落.
        只补 `None`, 空串是用户显式写的值 (模板校验允许空串), 语义不同.
        """
        if not isinstance(data, dict):
            return data
        defaults = _TEMPLATE_DEFAULTS
        return {key: (defaults.get(key) if value is None else value) for key, value in data.items()}

    @field_validator("extrafanart_name")
    @classmethod
    def _blank_name_is_default(cls, value: str) -> str:
        """空白取缺省值: 该字段只能是文件名, 空串没有可表达的语义."""
        return value.strip() or EXTRAFANART_NAME_TEMPLATE_DEFAULT


_TEMPLATE_DEFAULTS: dict[str, str] = {
    "video": VIDEO_TEMPLATE_DEFAULT,
    "thumb": THUMB_TEMPLATE_DEFAULT,
    "poster": POSTER_TEMPLATE_DEFAULT,
    "fanart": FANART_TEMPLATE_DEFAULT,
    "extrafanart": EXTRAFANART_TEMPLATE_DEFAULT,
    "extrafanart_name": EXTRAFANART_NAME_TEMPLATE_DEFAULT,
    "nfo": NFO_TEMPLATE_DEFAULT,
    "trailer": TRAILER_TEMPLATE_DEFAULT,
    "subtitle": SUBTITLE_TEMPLATE_DEFAULT,
}


def render_extrafanart_names(template: str, context: TemplateContext | None, count: int) -> list[str]:
    """按 1..count 渲染文件名; 宽度取数量位数, 同目录内字典序与序号一致.

    宽度按本轮数量算, 数量跨位数时全部名字变宽, 旧名字成为孤儿.
    结果不含目录: 由调用方拼到 ``ResolvedPaths.extrafanart_dir`` 上.
    """
    if count <= 0:
        return []
    if context is None:
        raise ValueError("剧照文件名需要路径渲染上下文")
    engine = PathEngine(template)
    width = len(str(count))
    names: list[str] = []
    for index in range(1, count + 1):
        variables = {**context.variables, "index": str(index), "index_padded": f"{index:0{width}d}"}
        name = engine.render(TemplateContext.from_mapping(variables))
        # 隐藏文件与无主干的名字媒体服务器不认, 分隔符会写到目录之外.
        if not name or name.startswith(".") or "/" in name or "\\" in name:
            raise ValueError(f"剧照文件名模板 {template!r} 渲染结果不是合法的文件名: {name!r}")
        if name in names:
            # 映射语法可以把不同序号映到同一个名字, 静默覆盖会让剧照少几张.
            raise ValueError(f"剧照文件名模板 {template!r} 渲染出重复名字: {name!r} (第 {index} 张)")
        names.append(name)
    return names


def render_path_template(template: str, variables: dict[str, str]) -> str:
    return PathEngine(template).render(TemplateContext.from_mapping(variables))


def resolve_paths(
    library: Library,
    metadata: Metadata,
    ext: str = "",
    cd: int | None = None,
    source_path: Path | None = None,
    file_info: FileInfo | None = None,
    safe_dirs: Sequence[Path] | None = (),
    actor_genders: Mapping[str, ActorGender] | None = None,
) -> ResolvedPaths:
    """``safe_dirs is None`` 时不限制绝对模板写出的路径; 相对模板仍须在 base_path 下."""
    base_path = Path(library.path)
    ctx = TemplateContext.from_metadata(
        metadata,
        ext=ext,
        source_path=source_path,
        file_info=file_info,
        cd=cd,
        actor_genders=actor_genders,
        library_root=base_path,
    )

    templates = require_resolved(library.templates, location=f"library:{library.id}.templates")

    # 先渲染视频, 注入 `{video_*}` 后再渲染链接与刮削产物.
    video = PathEngine(templates.video).resolve(ctx, base_path, safe_dirs)
    if path_key(video) == path_key(base_path):
        # 空模板或唯一占位符取值落空时, 视频路径退化为库根目录; 后续会以与原因无关的错误失败, 或按库根名在库外落盘.
        raise ValueError(f"视频模板解析为库根目录: {templates.video!r}")
    ctx.apply_video(video, base_path)
    link = _resolve_link_path(library, ctx, base_path, safe_dirs)
    ctx.apply_link(link)

    thumb = PathEngine(templates.thumb).resolve(ctx, base_path, safe_dirs)
    poster = PathEngine(templates.poster).resolve(ctx, base_path, safe_dirs)
    fanart = PathEngine(templates.fanart).resolve(ctx, base_path, safe_dirs)
    extrafanart_dir = PathEngine(templates.extrafanart).resolve(ctx, base_path, safe_dirs)
    nfo = PathEngine(templates.nfo).resolve(ctx, base_path, safe_dirs)
    trailer = PathEngine(templates.trailer).resolve(ctx, base_path, safe_dirs)

    return ResolvedPaths(
        video=video,
        thumb=thumb,
        poster=poster,
        fanart=fanart,
        extrafanart_dir=extrafanart_dir,
        nfo=nfo,
        trailer=trailer,
        link=link,
        context=ctx,
    )


def _resolve_link_path(
    library: Library,
    ctx: TemplateContext,
    base_path: Path,
    safe_dirs: Sequence[Path] | None,
) -> Path | None:
    """结果必须在库外: 库外指链接文件自身所在的位置, 判定只解析父目录链.

    链接文件已指向库内视频时, 判定的是文件落在哪里, 不是它指向的视频, 因此仍然通过校验.
    此时 `{video_dir}` / `{video_name}` / `{video_relpath}` 已注入, `{link_dir}` / `{link_name}` 尚未注入.
    """
    template = normalize_link_template(library.link_template)
    if template is None:
        return None
    link = PathEngine(template).resolve(ctx, base_path, safe_dirs)
    if library.link_mode == LinkMode.STRM:
        link = link.with_suffix(".strm")
    if is_descendant(link.parent, base_path):
        raise ValueError(f"链接模板必须解析到库根之外: {link} 位于 {base_path} 之下")
    return link


def resolve_subtitle_path(
    library: Library,
    metadata: Metadata,
    subtitle_source: Path,
    *,
    video_dir: Path,
    link_dir: Path | None = None,
    video_name: str = "",
    video_dest: Path | None = None,
    link_name: str | None = None,
    source_path: Path | None = None,
    file_info: FileInfo | None = None,
    safe_dirs: Sequence[Path] | None = (),
    actor_genders: Mapping[str, ActorGender] | None = None,
) -> Path:
    """`{ext}` / `{raw_srt_name}` 取自该字幕源文件; `{raw_name}` / `{raw_dir}` / `{raw_relpath}` 仍是视频源.
    `{video_dir}` / `{video_name}` 为整理后视频父目录与文件名 (不含扩展名);
    `{video_relpath}` 为整理后视频相对库根目录的路径 (`video_dest` 未传时为空);
    `{link_dir}` / `{link_name}` 为链接父目录与文件名 (未设置链接时分别与视频侧相同).
    默认模板保持原文件名与扩展名.
    """
    base_path = Path(library.path)
    ctx = TemplateContext.from_metadata(
        metadata,
        source_path=source_path,
        file_info=file_info,
        actor_genders=actor_genders,
        library_root=base_path,
    )
    if video_dest is not None:
        ctx.apply_video(video_dest, base_path)
    else:
        ctx.variables["video_dir"] = str(video_dir)
        ctx.variables["video_name"] = video_name
        ctx.variables["video_relpath"] = ""
    ctx.apply_link(None)
    if link_dir is not None:
        ctx.variables["link_dir"] = str(link_dir)
    if link_name is not None:
        ctx.variables["link_name"] = link_name
    ctx.apply_subtitle(subtitle_source)
    templates = require_resolved(library.templates, location=f"library:{library.id}.templates")
    return PathEngine(templates.subtitle).resolve(ctx, base_path, safe_dirs)
