"""TPDB REST API (OpenAPI v3.24.805) 的响应模型. 只声明实际用到的字段.

端点与类型一一对应: `/scenes` 只回 `Scene`, `/movies` 只回 `Movie`, `/jav` 只回 `JAV`.
三个端点的检索参数相同, 应答同构, 因此共用一套模型. `type` 仍要读: 它决定详情页地址.
"""

from pydantic import Field, ValidationError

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


def parse_records(payload: object) -> list[SceneRecord]:
    """应答 → 条目列表; 结构不符给空表, 由调用方按未命中处理.

    单条校验失败只跳过该条: 检索池里一条脏数据不该毁掉整次检索, 而候选本来就要逐条判定.
    """
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    records: list[SceneRecord] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            records.append(SceneRecord.model_validate(item))
        except ValidationError:
            continue
    return records
