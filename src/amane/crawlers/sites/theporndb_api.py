"""TPDB REST API (OpenAPI v3.24.805) 的响应模型. 只声明实际用到的字段.

端点与类型一一对应: `/scenes` 只回 `Scene`, `/movies` 只回 `Movie`, `/jav` 只回 `JAV`.
三个端点的检索参数相同, 应答同构, 因此共用一套模型. `type` 仍要读: 它决定详情页地址.
"""

from pydantic import Field, ValidationError

from ...net.errors import parse_detail
from ..models import ResponseModel


class _Site(ResponseModel):
    """片商 / 站点."""

    id: int | None = None
    name: str = ""
    short_name: str = ""


class _PerformerExtra(ResponseModel):
    """性别在 `extra.gender`, 首字母大写 (Female / Male); 条目常为空."""

    gender: str = ""


class _Performer(ResponseModel):
    id: str = ""
    name: str = ""
    extra: _PerformerExtra | None = None


class _Named(ResponseModel):
    name: str = ""


class _Media(ResponseModel):
    """背景图 / 海报的多尺寸; 部分尺寸的键可能不出现."""

    full: str = ""
    large: str = ""
    medium: str = ""
    small: str = ""


class _Link(ResponseModel):
    """条目上的外链; 厂商官网就在其中, 供通用官网源使用."""

    url: str = ""


class SceneRecord(ResponseModel):
    """检索与详情共用的条目; 检索应答已含全部字段, 不必再按 id 取一次."""

    id: str = ""
    title: str = ""
    type: str = ""
    slug: str = ""
    external_id: str = ""
    description: str = ""
    date: str = ""
    duration: int | None = None
    rating: float | None = None
    url: str = ""
    image: str = ""
    poster: str = ""
    trailer: str | None = None
    site: _Site | None = None
    performers: list[_Performer] = Field(default_factory=list)
    tags: list[_Named] = Field(default_factory=list)
    directors: list[_Named] = Field(default_factory=list)
    background: _Media | None = None
    posters: _Media | None = None
    urls: list[_Link] = Field(default_factory=list)


class ParseOutcome(ResponseModel):
    """应答的解析结果. `unreadable` 非空说明整表结构不对, `dropped` 是逐条跳过的字段路径."""

    records: list[SceneRecord] = Field(default_factory=list)
    unreadable: str = ""
    dropped: list[str] = Field(default_factory=list)


def parse_records(payload: object) -> ParseOutcome:
    """应答 → 解析结果; 丢弃的字段路径交出去, 由调用方决定怎么记日志.

    单条校验失败只跳过该条: 检索池里一条脏数据不该毁掉整次检索. 但整表 schema 变更与
    「池里真没这条」同形, 所以要留下可记录的痕迹.
    """
    if not isinstance(payload, dict):
        return ParseOutcome(unreadable="payload is not an object")
    data = payload.get("data")
    if not isinstance(data, list):
        return ParseOutcome(unreadable="data is not an array")
    outcome = ParseOutcome()
    for item in data:
        if not isinstance(item, dict):
            outcome.dropped.append(f"<{type(item).__name__}>")
            continue
        try:
            outcome.records.append(SceneRecord.model_validate(item))
        except ValidationError as exc:
            outcome.dropped.append(parse_detail(exc))
    return outcome
