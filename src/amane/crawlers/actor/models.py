from pydantic import BaseModel, Field, field_validator

from ...enums import ActorGender
from ...parsing.actor_name import normalize_actor_name
from ...utils.dates import normalize_calendar_date


class ActorMetadata(BaseModel):
    """演员档案. ``name`` 与 ``aliases`` 写入时收成落库取值, 与影片出演者同一口径."""

    name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    gender: ActorGender | None = None
    birthday: str | None = None
    birthplace: str | None = None
    height: int | None = None
    bust: int | None = None
    waist: int | None = None
    hip: int | None = None
    cup: str | None = None
    overview: str | None = None
    tagline: str | None = None
    image_urls: list[str] = Field(default_factory=list)
    provider_ids: dict[str, str] = Field(default_factory=dict)
    source_url: str | None = None
    # 源站相对路径; 存入 raw 便于溯源, 不参与聚合标量.
    content_path: str | None = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str | None) -> str | None:
        return None if value is None else normalize_actor_name(value)

    @field_validator("aliases")
    @classmethod
    def _clean_aliases(cls, value: list[str]) -> list[str]:
        # 与 ``FilmActor`` 同一判空口径: 归一后为空的名字不进入列表.
        return [name for alias in value if (name := normalize_actor_name(alias))]

    @field_validator("birthday", mode="before")
    @classmethod
    def _normalize_birthday(cls, value: object) -> str | None:
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            msg = "birthday must be a string"
            raise TypeError(msg)
        return normalize_calendar_date(value)
