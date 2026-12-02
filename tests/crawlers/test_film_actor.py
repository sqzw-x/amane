"""FilmActor 收旧 list[str]; 名字在构造时归为落库取值; 非法 gender 拒绝."""

import pytest
from pydantic import ValidationError

from amane.crawlers.actor.models import ActorMetadata
from amane.crawlers.models import FilmActor, MediaMetadata
from amane.enums import ActorGender


def test_coerce_string_list_to_unknown_gender() -> None:
    meta = MediaMetadata.model_validate({"number": "X", "actors": ["A", "B"]})
    assert meta.actors == [
        FilmActor(name="A", gender=ActorGender.UNKNOWN),
        FilmActor(name="B", gender=ActorGender.UNKNOWN),
    ]


def test_reject_invalid_gender() -> None:
    with pytest.raises(ValidationError):
        MediaMetadata.model_validate({"number": "X", "actors": [{"name": "A", "gender": "other"}]})


def test_actor_name_normalized_on_construction() -> None:
    """取值规则由解析层测; 这里只钉住「模型的构造路径也走到归一」, 以及两个模型口径一致."""
    assert FilmActor(name="七嶋 舞", gender=ActorGender.FEMALE).name == "七嶋舞"
    assert MediaMetadata.model_validate({"number": "X", "actors": ["七嶋 舞"]}).actors[0].name == "七嶋舞"
    assert ActorMetadata(name="結希真琴(無碼)", aliases=["  "]).name == "結希真琴"
    assert ActorMetadata(name="結希真琴(無碼)", aliases=["  "]).aliases == []
