from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypedDict

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator
from sqlalchemy import UnaryExpression, asc, desc, exists, func, literal, or_
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col, select
from sqlmodel.sql.expression import SelectOfScalar

from ..enums import ActorGender, DownloadableResource, LibraryAutomation, LibraryIngest, LinkMode, MoveMode
from ..parsing import ContentType, Mosaic
from ..utils.dates import normalize_calendar_date
from .models import (
    ActorSortField,
    FacetSortField,
    MediaFile,
    MediaFileStatus,
    MediaSortField,
    Metadata,
    MetadataSortField,
    RoutineType,
    SortOrder,
    Task,
    TaskSortField,
    has_subtitle_predicate,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Mapped


def _utcnow() -> datetime:
    return datetime.now(UTC)


# 显式枚举 → Column. 禁止 getattr 反射: 类型检查须能验证列存在;
# 新增枚举值未映射须 KeyError, 禁止静默. FILE_COUNT 与 SCORE 不在此表, 见 _metadata_primary_order.
_METADATA_SORT_COLUMNS: dict[MetadataSortField, Mapped[Any]] = {
    MetadataSortField.NUMBER: col(Metadata.number),
    MetadataSortField.TITLE: col(Metadata.title),
    MetadataSortField.STUDIO: col(Metadata.studio),
    MetadataSortField.RELEASE: col(Metadata.release),
    MetadataSortField.CREATED_AT: col(Metadata.created_at),
    MetadataSortField.UPDATED_AT: col(Metadata.updated_at),
}

_MEDIA_SORT_COLUMNS: dict[MediaSortField, Mapped[Any]] = {
    MediaSortField.NUMBER: col(MediaFile.number),
    MediaSortField.PATH: col(MediaFile.path),
    MediaSortField.STATUS: col(MediaFile.status),
    MediaSortField.SIZE: col(MediaFile.size),
    MediaSortField.CREATED_AT: col(MediaFile.created_at),
    MediaSortField.UPDATED_AT: col(MediaFile.updated_at),
}

_TASK_SORT_COLUMNS: dict[TaskSortField, Mapped[Any]] = {
    TaskSortField.TYPE: col(Task.type),
    TaskSortField.STATUS: col(Task.status),
    TaskSortField.PRIORITY: col(Task.priority),
    TaskSortField.CREATED_AT: col(Task.created_at),
    TaskSortField.STARTED_AT: col(Task.started_at),
    TaskSortField.FINISHED_AT: col(Task.finished_at),
}


def _order_clause[T](column: Mapped[T], order: SortOrder) -> UnaryExpression[T]:
    # 用列上的方法而非独立函数: 后者返回 OrderByList | UnaryExpression, 收窄不掉.
    return column.asc() if order == SortOrder.ASC else column.desc()


def _metadata_file_count_expr() -> ColumnElement[int]:
    return (
        select(func.count())
        .select_from(MediaFile)
        .where(col(MediaFile.metadata_id) == col(Metadata.id))
        .correlate(Metadata)
        .scalar_subquery()
    )


def _metadata_score_expr() -> ColumnElement[Any]:
    """评分排序键: ``scores`` 首值而非最大值, 与 `Metadata.score` 同口径.

    json_each 按 JSON 文档顺序产出, 与 dict 插入顺序一致; 无评分的行键为 NULL, 不被排除.
    """
    scores = func.json_each(col(Metadata.scores)).table_valued("value")
    return select(scores.c.value).correlate(Metadata).limit(1).scalar_subquery()


def _metadata_primary_order(
    sort_by: MetadataSortField,
    order: SortOrder,
    *,
    random_seed: int | None = None,
) -> ColumnElement[Any]:
    """FILE_COUNT 与 SCORE 无对应列, 改用计算表达式; RANDOM 的键由种子决定, 与升降序无关."""
    if sort_by is MetadataSortField.FILE_COUNT:
        expr: ColumnElement[Any] = _metadata_file_count_expr()
    elif sort_by is MetadataSortField.SCORE:
        expr = _metadata_score_expr()
    elif sort_by is MetadataSortField.RANDOM:
        if random_seed is None:
            raise ValueError("random 排序缺少种子")
        return _metadata_random_order(random_seed)
    else:
        return _order_clause(_METADATA_SORT_COLUMNS[sort_by], order)
    return asc(expr) if order == SortOrder.ASC else desc(expr)


_MASK_16 = 0xFFFF
_MASK_32 = 0xFFFFFFFF
"""SQLite 整数是 64 位且溢出即转浮点, 因此 32 位乘法要拆成两半做, 每步结果都留在 int64 内."""


def _mix32(value: ColumnElement[Any], multiplier: int, shift: int) -> ColumnElement[Any]:
    """一轮 32 位散列: 乘常数后折回高位.

    折回用加法而不是异或: SQLite 不支持异或, 而 SQL 里模拟异或会把表达式展开成四份, 规模随之膨胀.
    加法折回的代价是相邻 id 的顺位不独立, 见 _metadata_random_order.
    """
    low = (value.op("&")(literal(_MASK_16)) * literal(multiplier)).op("&")(literal(_MASK_32))
    high = value.op(">>")(literal(16)).op("&")(literal(_MASK_16))
    high = (high * literal(multiplier)).op("&")(literal(_MASK_16)) * literal(_MASK_16 + 1)
    product = (low + high).op("&")(literal(_MASK_32))
    return (product + (product.op(">>")(literal(shift)))).op("&")(literal(_MASK_32))


def _scramble_seed(seed: int) -> int:
    """先打散种子: 相邻种子不能给出相近的顺位, 否则「换一批」看起来没换."""

    def _round(value: int, multiplier: int, shift: int) -> int:
        product = (value * multiplier) & _MASK_32
        return (product + (product >> shift)) & _MASK_32

    return _round(_round(seed & _MASK_32, 0x9E3779B1, 16), 0x85EBCA6B, 13)


def _metadata_random_order(seed: int) -> ColumnElement[Any]:
    """按种子给每条固定一个伪随机键: 同一 URL 翻页稳定, 换种子即换顺序.

    保证的是「顺序稳定且看起来打散」, 不是无偏置换: 折回用加法, 相邻 id 的键差近似常数,
    因此相邻 id 不会落在相邻顺位. 需要无偏抽样时不能依赖这个排序.

    同键的行由调用方追加的 id 次序兜底. 深页代价随 offset 线性增长: 计算列上没有索引,
    ORDER BY 每次都全表扫描, 见 docs/dev/api.md.
    """
    mix = (col(Metadata.id) + literal(_scramble_seed(seed))).op("&")(literal(_MASK_32))
    mix = _mix32(mix, 0x9E3779B1, 16)
    mix = _mix32(mix, 0x85EBCA6B, 13)
    mix = _mix32(mix, 0xC2B2AE35, 16)
    return asc(mix)


def _metadata_has_files_clause(*, has_files: bool) -> ColumnElement[bool]:
    file_exists = exists().where(col(MediaFile.metadata_id) == col(Metadata.id))
    return file_exists if has_files else ~file_exists


def _media_file_entry_type_predicate(content_type: ContentType) -> ColumnElement[bool]:
    """文件列表按类型筛的是所属条目, 未绑定条目的文件不命中任何类型."""
    return exists().where(col(Metadata.id) == col(MediaFile.metadata_id), col(Metadata.content_type) == content_type)


def _media_file_uncensored_predicate() -> ColumnElement[bool]:
    """文件视角的无码: 所属条目类型为无码, 或这一份文件带无码标记.

    两侧都要空值安全: ``mosaic`` 可空, 用 ``=`` 时 NULL 参与 ``OR`` 会让整个条件求值为 NULL, 取反后把没有标记
    的文件一起排除; 子查询写成 ``IN`` 时未绑定条目 (``metadata_id IS NULL``) 同样求值为 NULL.
    """
    entry_uncensored = exists().where(
        col(Metadata.id) == col(MediaFile.metadata_id), col(Metadata.content_type) == ContentType.UNCENSORED
    )
    return or_(col(MediaFile.mosaic).is_(Mosaic.UNCENSORED), entry_uncensored)


def _apply_media_phase_filters(
    stmt: SelectOfScalar[MediaFile],
    *,
    has_subtitle: bool | None = None,
    mosaic: Mosaic | None = None,
    uncensored: bool | None = None,
    definition: str | None = None,
    content_type: ContentType | None = None,
) -> SelectOfScalar[MediaFile]:
    """None 表示该相位不过滤; content_type 按所属条目筛."""
    if has_subtitle is not None:
        flag = has_subtitle_predicate()
        stmt = stmt.where(flag if has_subtitle else ~flag)
    if mosaic is not None:
        stmt = stmt.where(col(MediaFile.mosaic) == mosaic)
    if uncensored is not None:
        flag = _media_file_uncensored_predicate()
        stmt = stmt.where(flag if uncensored else ~flag)
    if definition is not None:
        stmt = stmt.where(col(MediaFile.definition) == definition)
    if content_type is not None:
        stmt = stmt.where(_media_file_entry_type_predicate(content_type))
    return stmt


def _metadata_linked_file_exists(*extra: ColumnElement[bool]) -> ColumnElement[bool]:
    return exists().where(col(MediaFile.metadata_id) == col(Metadata.id), *extra)


def _metadata_uncensored_predicate() -> ColumnElement[bool]:
    """条目无码: 类型为无码, 或存在带无码标记的文件. 没有挂载文件也成立."""
    return or_(
        col(Metadata.content_type) == ContentType.UNCENSORED,
        _metadata_linked_file_exists(col(MediaFile.mosaic) == Mosaic.UNCENSORED),
    )


def _facet_primary_order(sort_by: FacetSortField, order: SortOrder, *, name_col: Any, count_expr: Any) -> Any:
    primary = name_col if sort_by == FacetSortField.NAME else count_expr
    return asc(primary) if order == SortOrder.ASC else desc(primary)


class FacetItem(BaseModel):
    id: int
    name: str
    count: int
    #: 不支持收藏的分类恒为假.
    is_favorite: bool = False


class ActorBrowseItem(BaseModel):
    """列表行不含简介/别名/源字典; 那些字段仅详情填充."""

    id: int
    name: str
    count: int
    aliases: list[str] = []
    gender: ActorGender = ActorGender.UNKNOWN
    birthday: str | None = None
    birthplace: str | None = None
    height: int | None = None
    bust: int | None = None
    waist: int | None = None
    hip: int | None = None
    cup: str | None = None
    overview: str | None = None
    tagline: str | None = None
    image_urls: list[str] = []
    provider_ids: dict[str, str] = {}
    source_urls: dict[str, str] = {}
    field_sources: dict[str, str] = {}
    updated_at: datetime | None = None


class ActorBrowseParams(BaseModel):
    search: str | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=1000)
    sort_by: ActorSortField = ActorSortField.NAME
    order: SortOrder = SortOrder.ASC
    has_person: bool | None = Field(default=None, description="是否已有人物标量/简介")
    has_image: bool | None = Field(default=None, description="是否已有头像 URL")
    gender: list[ActorGender] | None = Field(default=None, description="性别多选 (可重复)")
    birthday_min: str | None = Field(default=None, description="生日下界 YYYY-MM-DD")
    birthday_max: str | None = Field(default=None, description="生日上界 YYYY-MM-DD")
    height_min: int | None = Field(default=None, ge=0, description="身高下界 cm")
    height_max: int | None = Field(default=None, ge=0, description="身高上界 cm")
    bust_min: int | None = Field(default=None, ge=0, description="胸围下界 cm")
    bust_max: int | None = Field(default=None, ge=0, description="胸围上界 cm")
    waist_min: int | None = Field(default=None, ge=0, description="腰围下界 cm")
    waist_max: int | None = Field(default=None, ge=0, description="腰围上界 cm")
    hip_min: int | None = Field(default=None, ge=0, description="臀围下界 cm")
    hip_max: int | None = Field(default=None, ge=0, description="臀围上界 cm")
    cup_min: str | None = Field(default=None, description="罩杯下界 (字母序, 大小写不敏感)")
    cup_max: str | None = Field(default=None, description="罩杯上界")
    birthplace: str | None = Field(default=None, description="出生地包含匹配")
    ids: list[int] | None = Field(default=None, description="限制为这些演员主键")
    user_tag_ids: list[int] | None = Field(default=None, description="按用户标签筛选; 多值为 AND")
    saved_query_id: int | None = Field(
        default=None, description="Saved query preset id; AND with other filters via SQL subquery"
    )

    @field_validator("search", "birthplace", mode="before")
    @classmethod
    def _strip_blank(cls, value: object) -> object:
        if isinstance(value, str):
            text = value.strip()
            return text or None
        return value

    @field_validator("birthday_min", "birthday_max", mode="after")
    @classmethod
    def _normalize_birthday(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        normalized = normalize_calendar_date(value)
        if normalized is None:
            raise ValueError(f"{info.field_name} must be YYYY-MM-DD")
        return normalized

    @field_validator("cup_min", "cup_max", mode="after")
    @classmethod
    def _normalize_cup(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip().upper()
        return text or None

    @field_validator("gender", mode="after")
    @classmethod
    def _dedupe_gender(cls, value: list[ActorGender] | None) -> list[ActorGender] | None:
        if not value:
            return None
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def _reject_inverted_ranges(self) -> ActorBrowseParams:
        def inverted_str(lo: str | None, hi: str | None) -> bool:
            return lo is not None and hi is not None and lo > hi

        def inverted_int(lo: int | None, hi: int | None) -> bool:
            return lo is not None and hi is not None and lo > hi

        checks: tuple[tuple[str, bool], ...] = (
            ("birthday", inverted_str(self.birthday_min, self.birthday_max)),
            ("height", inverted_int(self.height_min, self.height_max)),
            ("bust", inverted_int(self.bust_min, self.bust_max)),
            ("waist", inverted_int(self.waist_min, self.waist_max)),
            ("hip", inverted_int(self.hip_min, self.hip_max)),
            ("cup", inverted_str(self.cup_min, self.cup_max)),
        )
        for name, bad in checks:
            if bad:
                raise ValueError(f"{name}_min must be <= {name}_max")
        return self


class MetadataFields(TypedDict, total=False):
    title: str | None
    actors: list[str]
    studio: str | None
    publisher: str | None
    release: str | None
    runtime: int | None
    tags: list[str]
    series: str | None
    plot: str | None
    directors: list[str]
    poster_urls: list[str]
    thumb_urls: list[str]
    trailer_urls: list[str]
    extrafanart_urls: dict[str, list[str]]
    scores: dict[str, float]
    external_ids: dict[str, str]
    source_urls: dict[str, str]
    field_sources: dict[str, str]
    raw: dict[str, dict[str, object]]


class MediaFileUpdates(TypedDict, total=False):
    path: str
    number: str | None
    oshash: str | None
    size: int | None
    duration: float | None
    codec: str | None
    status: MediaFileStatus
    metadata_id: int | None
    has_external_subtitle: bool


class LibraryUpdates(TypedDict, total=False):
    name: str
    path: str
    automation: LibraryAutomation
    auto_organize: bool
    ingest: LibraryIngest
    cloud_path: str | None
    recursive: bool
    patterns: list[str]
    move_mode: MoveMode
    video_template: str
    link_template: str | None
    link_mode: LinkMode
    strm_content_template: str | None
    thumb_template: str | None
    poster_template: str | None
    fanart_template: str | None
    extrafanart_template: str | None
    extrafanart_name_template: str | None
    nfo_template: str | None
    trailer_template: str | None
    subtitle_template: str | None
    subtitle_extensions: list[str]
    write_nfo: bool
    copy_resources: list[DownloadableResource]
    trailer_pattern: str
    blacklist_patterns: list[str]
    min_file_size: int


class ScheduleUpdates(TypedDict, total=False):
    name: str | None
    cron: str
    task_type: RoutineType
    payload: dict[str, object]
    enabled: bool
    last_run: datetime | None
    next_run: datetime | None


class FeedUpdates(TypedDict, total=False):
    name: str
    url: str
    group: str
    enabled: bool
    auto_enqueue: bool
    interval_seconds: int
    number_pattern: str | None
    content_type: ContentType | None
    use_cache: list[str]
    ignore_keywords: list[str]
    etag: str | None
    last_modified: str | None
    next_fetch_at: datetime | None
    last_fetched_at: datetime | None
    last_error: str | None
    last_enqueued: int


class ActorPersonFields(TypedDict, total=False):
    """人物可写字段; 不含 name/id."""

    aliases: list[str]
    gender: ActorGender
    birthday: str | None
    birthplace: str | None
    height: int | None
    bust: int | None
    waist: int | None
    hip: int | None
    cup: str | None
    overview: str | None
    tagline: str | None
    image_urls: list[str]
    provider_ids: dict[str, str]
    source_urls: dict[str, str]
    field_sources: dict[str, str]
    raw: dict[str, dict[str, object]]


class CommentUpdates(TypedDict, total=False):
    body: str


class SavedQueryUpdates(TypedDict, total=False):
    """查询预设的内容字段; 类型 / 归属 / 保留态不经此更新."""

    name: str
    description: str
    sql: str


class UserTagUpdates(TypedDict, total=False):
    name: str


class WriteMode(StrEnum):
    """Metadata / Actor 字段写入策略: ``AUTO`` 供自动刮削, ``MANUAL`` 供手动与助理写入.

    默认 ``AUTO``: 自动写入者漏传策略时只会未加锁, 不会误加锁.
    语义见 docs/dev/data-model.md「字段锁定」.
    """

    AUTO = "auto"
    MANUAL = "manual"


type UserTagLinkAction = Literal["attach", "detach"]


class UserTagLinkResult(NamedTuple):
    """用户标签挂载/卸载的结果计数, 三个字段均以条目 id 为单位.

    ``changed`` 为至少一处挂载关系发生变更的条目数, ``unchanged`` 为已处于目标态的条目数,
    ``missing`` 为不存在的条目 id 数; 三者之和等于去重后的条目数.
    """

    changed: int
    unchanged: int
    missing: int


class FacetBatchResult(NamedTuple):
    """分类批量动作的结果计数, 三个字段均以条目 id 为单位.

    ``changed`` 为收藏位确实发生写入的条目数, ``unchanged`` 为已处于目标取值的条目数,
    ``missing`` 为不存在的条目 id 数; 三者之和等于去重后的条目数.
    """

    changed: int
    unchanged: int
    missing: int
