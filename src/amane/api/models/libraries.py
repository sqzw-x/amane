from typing import TYPE_CHECKING, Any, Self

from pydantic import BaseModel, Field, model_validator

from ...db import Library
from ...enums import DownloadableResource, LibraryAutomation, LibraryIngest, LinkMode, MoveMode
from ...library import (
    DEFAULT_SUBTITLE_EXTENSIONS,
    DEFAULT_TRAILER_PATTERN,
    BlacklistPattern,
    MinFileSize,
    SubtitleExtensions,
    TrailerPattern,
    resolve_ingest_cloud_path,
)
from ...organize.path_templates import (
    OUTPUT_TEMPLATE_DEFAULTS,
    PLACEHOLDER_MAP_KEYS,
    PLACEHOLDERS,
    OutputTemplates,
    PathTemplate,
)
from ...organize.strm_content import StrmContentTemplate
from ...presets import PresetRef
from ...utils.model import create_partial_model


class LibraryCreateRequest(BaseModel):
    name: str | None = None
    """显示名; 留空则取路径 basename."""
    path: str
    automation: LibraryAutomation = LibraryAutomation.SCRAPE
    auto_organize: bool = False
    ingest: LibraryIngest = LibraryIngest.NATIVE
    cloud_path: str | None = None
    """CloudDrive 虚拟路径 (POSIX, 如 /115open/云下载). ingest=clouddrive 时必填."""
    recursive: bool = True
    patterns: list[str] = []
    move_mode: MoveMode = MoveMode.MOVE
    templates: OutputTemplates | PresetRef[OutputTemplates] = Field(default_factory=OutputTemplates)
    """路径模板组; 可以是本库的字面量, 也可以是对预设的引用."""
    link_template: PathTemplate | None = None
    link_mode: LinkMode = LinkMode.STRM
    strm_content_template: StrmContentTemplate | None = None
    subtitle_extensions: SubtitleExtensions = Field(default_factory=lambda: list(DEFAULT_SUBTITLE_EXTENSIONS))
    write_nfo: bool = True
    copy_resources: list[DownloadableResource] = Field(default_factory=lambda: list(DownloadableResource))
    trailer_pattern: TrailerPattern = DEFAULT_TRAILER_PATTERN
    blacklist_patterns: list[BlacklistPattern] = []
    """文件名正则列表; 命中任一则扫描/监控跳过, 并作为无效文件进入清理清单."""
    min_file_size: MinFileSize = 0
    """最小视频大小 (字节). 小于此值的扫描视频跳过入库, 并作为无效文件进入清理清单. 0 关闭."""
    scan: bool = True

    @model_validator(mode="after")
    def _cloud_path_for_ingest(self) -> Self:
        self.cloud_path = resolve_ingest_cloud_path(self.ingest, self.cloud_path)
        return self


if TYPE_CHECKING:
    type LibraryUpdateRequest = Library

# 外部可写字段: 除主键 id 外的全部库配置列.
LibraryUpdateRequest = create_partial_model(Library, ignore_fields=("id",), partial_cls_name="LibraryUpdateRequest")


class LibraryTemplatesPreset(BaseModel):
    """引用形态只给标识与展示名: 前端据此判断只读, 不需要展开后的值."""

    id: str
    name: str


class LibraryTemplatesResponse(BaseModel):
    """读写两侧形态不同: 写入接受字面量与引用, 读取按是否引用分两种呈现."""

    preset: LibraryTemplatesPreset | None = None
    """非空表示该库引用预设, 此时 `templates` 为空."""
    templates: OutputTemplates | None = None
    """非空表示该库持有本地的模板组."""

    @model_validator(mode="before")
    @classmethod
    def _from_column(cls, value: Any) -> Any:
        """列值直接传入时折成本结构; `to_resp` 走的就是这条路径."""
        if isinstance(value, OutputTemplates):
            return {"templates": value}
        if isinstance(value, PresetRef):
            return {"preset": {"id": value.id, "name": value.id}}
        return value


class LibraryResponse(BaseModel):
    id: int
    name: str
    path: str
    automation: LibraryAutomation
    auto_organize: bool
    ingest: LibraryIngest
    cloud_path: str | None = None
    recursive: bool
    patterns: list[str] = []
    move_mode: MoveMode
    templates: LibraryTemplatesResponse = Field(default_factory=LibraryTemplatesResponse)
    """引用形态携带预设 ID 与展示名; 字面量形态给出结构体本身. 由 `to_library_response` 构造."""
    link_template: str | None = None
    link_mode: LinkMode
    strm_content_template: str | None = None
    subtitle_extensions: list[str]
    write_nfo: bool
    copy_resources: list[DownloadableResource]
    trailer_pattern: str
    blacklist_patterns: list[str]
    min_file_size: int


class LibraryListResponse(BaseModel):
    items: list[LibraryResponse]


def to_library_response(library: Library, preset_names: dict[str, str]) -> LibraryResponse:
    """把引用形态换成 `{preset: {id, name}}`, 字面量形态原样给出结构体.

    前端据此判断该字段只读; 拿解析后的值回写会静默断开引用, 因此不在这里展开.
    """
    templates = library.templates
    if isinstance(templates, PresetRef):
        templates_field = LibraryTemplatesResponse(
            preset=LibraryTemplatesPreset(id=templates.id, name=preset_names.get(templates.id, templates.id))
        )
    else:
        templates_field = LibraryTemplatesResponse(templates=templates)

    data = library.model_dump(
        exclude={"templates"},
        mode="python",
    )
    return LibraryResponse.model_validate({**data, "templates": templates_field.model_dump()})


class PathTemplatePlaceholder(BaseModel):
    name: str
    map_keys: list[str] = Field(
        default_factory=list,
        description="有闭合取值时列出规范 key, 供 `{name|k=v}` 映射校验与 UI 提示. 空则不校验映射 key.",
    )


class PathTemplateSchemaResponse(BaseModel):
    """与 ORGANIZE 实际使用的默认值同源; 路径模板由 resolve_paths 解析, 剧照文件名模板由写盘阶段渲染."""

    templates_default: OutputTemplates
    placeholders: list[PathTemplatePlaceholder]
    subtitle_extensions_default: list[str]


def path_template_schema() -> PathTemplateSchemaResponse:
    return PathTemplateSchemaResponse(
        templates_default=OUTPUT_TEMPLATE_DEFAULTS,
        placeholders=[
            PathTemplatePlaceholder(name=name, map_keys=list(PLACEHOLDER_MAP_KEYS.get(name, ())))
            for name in PLACEHOLDERS
        ],
        subtitle_extensions_default=list(DEFAULT_SUBTITLE_EXTENSIONS),
    )
