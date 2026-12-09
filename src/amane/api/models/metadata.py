from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ...config.manager import LANG_METADATA_FIELD_SET
from ...db import Metadata
from ...db.embeddings import EmbeddingKind
from ...enums import ActorGender, Language, MetadataField
from ...handlers import CacheKind
from ...parsing import ContentType, Mosaic
from ...utils.model import anyof_extras, create_partial_model, kv
from .comments import CommentResponse
from .crop import CropBoxRequest
from .media import MediaFileResponse
from .user_tags import UserTagLinksResponse, UserTagResponse

_METADATA_FIELD_VALUES = frozenset(str(field) for field in MetadataField)


class FilePhaseSummary(BaseModel):
    """条目相位聚合; 判定见 ``parsing/file_info.py::summarize_file_phases``, definition 取最高档."""

    has_subtitle: bool = False
    censored: bool = False
    uncensored: bool = False
    mosaics: list[Mosaic] = []
    definition: str | None = None


class MetadataListItem(BaseModel):
    """列表与语义检索的条目: 不含 raw / field_sources, 详情才返回全量."""

    id: int
    number: str
    content_type: ContentType
    title: str | None = None
    actors: list[str] = []
    studio: str | None = None
    publisher: str | None = None
    release: str | None = None
    runtime: int | None = None
    tags: list[str] = []
    series: str | None = None
    plot: str | None = None
    directors: list[str] = []
    poster_url: str | None = None
    thumb_url: str | None = None
    trailer_url: str | None = None
    extrafanart: list[str] = []
    score: float | None = None
    vr: bool = False
    poster_urls: list[str] = []
    thumb_urls: list[str] = []
    trailer_urls: list[str] = []
    extrafanart_urls: dict = {}
    scores: dict[str, float] = {}
    external_ids: dict = {}
    source_urls: dict = {}
    locked_fields: list[MetadataField] = []

    @field_validator("locked_fields", mode="before")
    @classmethod
    def _drop_unknown_locks(cls, value: object) -> object:
        """非法存量锁值忽略."""
        if not isinstance(value, list):
            return []
        return list(dict.fromkeys(item for item in value if isinstance(item, str) and item in _METADATA_FIELD_VALUES))

    file_count: int = 0
    file_phase: FilePhaseSummary = Field(default_factory=FilePhaseSummary)
    is_favorite: bool | None = None
    """收藏态由功能标签表达, 不是条目列; 列表按页一次查完, 详情单独查.

    三态: 只有列表与详情查询会填它, 单条写接口原样回条目而不查标签, 因此留空表示「本次响应不为
    收藏态背书」, 与「明确未收藏」的 false 区分开. 客户端写后一律重取列表, 不按响应回填.
    """
    created_at: datetime | None = None
    updated_at: datetime | None = None


class MetadataResponse(MetadataListItem):
    """详情与单条写接口的全量条目: 在列表项之上补 raw / field_sources."""

    field_sources: dict = {}
    raw: dict = {}


if TYPE_CHECKING:
    type PartialMetadata = Metadata

# 外部可写字段: 排除只读列 (id/number/content_type/时间戳), 仅后端可写字段 (raw/field_sources 由刮削写入) 与锁列 (经 PUT locks 管理).
PartialMetadata = create_partial_model(
    Metadata,
    ignore_fields=(
        "id",
        "number",
        "content_type",
        "created_at",
        "updated_at",
        "raw",
        "field_sources",
        "locked_fields",
    ),
    json_schema_extras={
        "extrafanart_urls": anyof_extras(kv({"v-x-long": True})),
        "release": anyof_extras(
            {
                "description": "发行日 (YYYY-MM-DD); 也可输入带时刻的 ISO 串, 服务端只保留日期",
                "examples": ["2020-01-01"],
            }
        ),
    },
)


class SemanticHitInfo(BaseModel):
    """语义检索的命中图片: 与列表项按 id 对应, 不扩展列表项模型本身."""

    id: int
    kind: EmbeddingKind
    resource_url: str
    """命中图片的资源定位串; 剧照由前端经资源代理渲染."""
    similarity: float
    """同一次查询内的排序分; 跨查询不可比."""


class MetadataListResponse(BaseModel):
    items: list[MetadataListItem]
    total: int
    semantic_hits: list[SemanticHitInfo] = Field(default_factory=list)


class MetadataDetailResponse(BaseModel):
    metadata: MetadataResponse
    files: list[MediaFileResponse]
    user_tags: list[UserTagResponse] = []
    comments: list[CommentResponse] = []
    actor_ids: dict[str, int] = {}
    actor_genders: dict[str, ActorGender] = {}
    director_ids: dict[str, int] = {}
    tag_ids: dict[str, int] = {}
    studio_id: int | None = None
    publisher_id: int | None = None
    series_id: int | None = None


class MergeRequest(BaseModel):
    selections: dict[str, str] = Field(description="field_name -> source_key 映射")


class MetadataMergeEntriesRequest(BaseModel):
    target_id: int = Field(description="合并目标 Metadata ID; 其字段与已有站点快照保持不变")
    source_ids: list[int] = Field(
        min_length=1, max_length=1000, description="待合并的 Metadata ID 列表; 按顺序补入 raw 快照"
    )
    rescrape: bool = Field(
        default=False,
        description="合并后按当前优先级对目标番号入队 SCRAPE, 复用 raw 缓存重新聚合字段",
    )


class MetadataLocksRequest(BaseModel):
    """整体替换锁定字段集合."""

    fields: list[MetadataField] = Field(default_factory=list, description="锁定的字段集合; 空集解除全部锁定")


class CropPosterRequest(CropBoxRequest):
    """从封面图按像素框裁切海报 (相对 thumb 当前本地文件像素; 含就地超分后尺寸)."""


class MetadataBatchScrapeRequest(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000, description="Metadata ID 列表")
    content_type: ContentType | None = Field(
        default=None, description="内容类型; None = 用条目已落定的类型 (不重新推断)"
    )
    use_cache: set[CacheKind] = Field(
        default_factory=lambda: {CacheKind.metadata, CacheKind.trans},
        description="启用的缓存种类 (metadata: 复用 DB per-site 快照; trans: 复用译文). 空集 = 全部强制刷新",
    )


class MetadataBatchScrapeResponse(BaseModel):
    submitted: int = Field(description="成功提交的任务数")
    missing: int = Field(description="不存在的 id 数量")
    skipped: int = Field(default=0, description="请求内重复的 id 数量; 已去重")
    task_ids: list[int] = Field(description="提交的任务 id 列表")


class MetadataBatchAction(StrEnum):
    """影片批量动作; 全部幂等. 新增动作时 ``MetadataBatchResponse`` 的字段按动作解释."""

    FAVORITE = "favorite"
    UNFAVORITE = "unfavorite"
    DELETE = "delete"


class MetadataBatchRequest(BaseModel):
    """对一批影片执行同一动作; 重复 id 去重, 计数以去重后的条目数为准.

    动作信封只有一个 ``ids``: 需要额外参数的动作 (刮削的缓存开关、用户标签的标签 id) 不走这里,
    仍留在各自的端点上.
    """

    ids: list[int] = Field(min_length=1, max_length=1000, description="Metadata ID 列表")
    action: MetadataBatchAction = Field(
        description="favorite 置为已收藏, unfavorite 置为未收藏, delete 删除条目; 三者均幂等"
    )


class MetadataBatchResponse(BaseModel):
    """批量动作的结果计数, 字段按 action 解释; 未定义的结果恒为空."""

    changed: int = 0
    """favorite / unfavorite: 收藏位发生写入的条目数."""
    unchanged: int = 0
    """favorite / unfavorite: 已处于目标态的条目数."""
    deleted: int = 0
    """delete: 实际删除的条目数."""
    missing: int = 0
    """不存在的条目 id 数."""
    skipped: int = 0
    """请求内重复的条目 id 数; 已去重."""


class MetadataUserTagsRequest(BaseModel):
    """用户标签挂载; 标签按 id 指定."""

    ids: list[int] = Field(min_length=1, max_length=1000, description="Metadata ID 列表")
    user_tag_ids: list[int] = Field(min_length=1, max_length=1000, description="用户标签 ID 列表")
    action: Literal["attach", "detach"] = Field(description="attach 为并入, detach 为移除; 两者均幂等")


class MetadataUserTagsResponse(UserTagLinksResponse):
    skipped: int = Field(default=0, description="请求内重复的条目 id 数量; 已去重")


ARRAY_TRANSLATABLE_FIELDS: frozenset[MetadataField] = frozenset(
    {MetadataField.ACTORS, MetadataField.DIRECTORS, MetadataField.TAGS}
)


class MetadataTranslateRequest(BaseModel):
    """单个影片元数据字段的按需翻译请求."""

    field: MetadataField = Field(description="待翻译的元数据字段")
    text: str | None = Field(default=None, description="标量文本字段的原文")
    items: list[str] | None = Field(default=None, description="字符串列表字段的原文列表")
    target: Language | None = Field(default=None, description="目标语言; 省略时取 scraping.field_language 配置")

    @model_validator(mode="after")
    def _validate_field_and_payload(self) -> MetadataTranslateRequest:
        if self.field not in LANG_METADATA_FIELD_SET:
            raise ValueError(f"字段 {self.field} 不支持翻译")
        if self.field in ARRAY_TRANSLATABLE_FIELDS:
            if self.items is None or self.text is not None:
                raise ValueError(f"列表字段 {self.field} 必须且仅提供 items")
        elif self.text is None or self.items is not None:
            raise ValueError(f"文本字段 {self.field} 必须且仅提供 text")
        return self


class MetadataTranslateResponse(BaseModel):
    """按需翻译结果; ``changed`` 为 False 时表示无需翻译 (已是目标语言或内容未变化)."""

    text: str | None = None
    items: list[str] | None = None
    changed: bool = False
