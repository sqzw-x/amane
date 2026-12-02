"""注解形态 × 展开结果: 一张表覆盖全部容器形态.

单独列一张表而不是逐个补用例: M1 → M1' → N1 三次都是同一个不变式只修在被报告的那个形态上.
凡是"注解说支持什么"与"展开真的做什么"必须一致的地方, 都该用穷举表守着.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from amane.presets import (
    Preset,
    PresetKind,
    PresetRef,
    PresetRegistry,
    PresetResolutionError,
    is_ref_field,
    resolve_tree,
)
from amane.presets.tree import _ref_target


class _Expected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = ""


class _Other(BaseModel):
    model_config = ConfigDict(extra="forbid")

    other: str = ""


EXPECTED_KIND = PresetKind("expected", _Expected)
OTHER_KIND = PresetKind("other", _Other)
REGISTRY = PresetRegistry((EXPECTED_KIND, OTHER_KIND))


def _preset(preset_id: str, kind: str, content: dict[str, Any]) -> Preset:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return Preset(id=preset_id, kind=kind, name=preset_id, content=content, created_at=now, updated_at=now)


_GOOD = _preset("expected.1", "expected", {"value": "x"})
_WRONG_KIND = _preset("other.1", "other", {"other": "y"})


def _holder(annotation: Any) -> type[BaseModel]:
    return type("Holder", (BaseModel,), {"__annotations__": {"field": annotation}})


# 注解形态 → 名字. 名称同时用于下两张表, 保证三张表覆盖同一批形态.
_ANNOTATIONS: dict[str, Any] = {
    "裸联合": _Expected | PresetRef[_Expected],
    "引用在前": PresetRef[_Expected] | _Expected,
    "列表元素": list[PresetRef[_Expected]],
    "列表联合": list[_Expected | PresetRef[_Expected]],
    "元组": tuple[PresetRef[_Expected], ...],
    "嵌套列表": list[list[_Expected | PresetRef[_Expected]]],
    "dict 取值": dict[str, PresetRef[_Expected]],
    "dict 取值联合": dict[str, _Expected | PresetRef[_Expected]],
}

_FORMS = list(_ANNOTATIONS)


@pytest.mark.parametrize("name", _FORMS)
def test_annotation_recognized_and_target_extracted(name: str) -> None:
    """凡 is_ref_field 认作可引用, _ref_target 就必须取得到目标类型."""
    annotation = _ANNOTATIONS[name]
    assert is_ref_field(annotation) is True
    assert _ref_target(annotation) is _Expected


def _cross_kind_payload(name: str) -> Any:
    """按形态构造一份"引用指向别的 kind"的值."""
    ref = {"kind": "other", "id": "other.1"}
    return {
        "裸联合": ref,
        "引用在前": ref,
        "列表元素": [ref],
        "列表联合": [ref],
        "元组": (ref,),
        "嵌套列表": [[ref]],
        "dict 取值": {"k": ref},
        "dict 取值联合": {"k": ref},
    }[name]


def _matching_payload(name: str) -> Any:
    ref = {"kind": "expected", "id": "expected.1"}
    return {
        "裸联合": ref,
        "引用在前": ref,
        "列表元素": [ref],
        "列表联合": [ref],
        "元组": (ref,),
        "嵌套列表": [[ref]],
        "集合": (ref,),
        "dict 取值": {"k": ref},
        "dict 取值联合": {"k": ref},
    }[name]


@pytest.mark.parametrize("name", _FORMS)
def test_cross_kind_ref_rejected_in_every_container(name: str) -> None:
    """容器里的引用同样要做类型比对 —— 三次返工都出在这条线上."""
    model = _holder(_ANNOTATIONS[name])
    holder = model.model_validate({"field": _cross_kind_payload(name)})
    with pytest.raises(PresetResolutionError, match="需要"):
        resolve_tree(holder, presets={"other.1": _WRONG_KIND}, registry=REGISTRY)


@pytest.mark.parametrize("name", _FORMS)
def test_matching_kind_expands_in_every_container(name: str) -> None:
    model = _holder(_ANNOTATIONS[name])
    resolved = resolve_tree(
        model.model_validate({"field": _matching_payload(name)}),
        presets={"expected.1": _GOOD},
        registry=REGISTRY,
    )
    assert _all_values(resolved.field) == ["x"]


def _all_values(value: Any) -> list[str]:
    """把嵌套容器里的结构体摊平成 value 字段列表."""
    if isinstance(value, _Expected):
        return [value.value]
    if isinstance(value, dict):
        return [item for child in value.values() for item in _all_values(child)]
    if isinstance(value, list | tuple | set | frozenset):
        return [item for child in value for item in _all_values(child)]
    return []
