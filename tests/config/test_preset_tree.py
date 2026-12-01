"""模型树展开: 位置无关, 由字段注解驱动."""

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


class _Inner(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = "https://example.com/v1"
    key: str = ""


INNER = PresetKind("inner", _Inner)


class _Outer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "x"
    inner: _Inner | PresetRef[_Inner] = _Inner()
    inners: list[_Inner] = []
    nested: dict[str, _Inner] = {}


_INNER_REF = PresetRef[_Inner]
REGISTRY = PresetRegistry((INNER,))


def _preset(preset_id: str, content: dict[str, Any], kind: str = "inner") -> Preset:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return Preset(id=preset_id, kind=kind, name=preset_id, content=content, created_at=now, updated_at=now)


class TestIsRefField:
    def test_union_with_ref(self):
        assert is_ref_field(_Inner | PresetRef[_Inner]) is True

    def test_plain_model(self):
        assert is_ref_field(_Inner) is False

    def test_plain_union_without_ref(self):
        assert is_ref_field(_Inner | None) is False

    @pytest.mark.parametrize(
        ("annotation", "expected"),
        [
            (list[PresetRef[_Inner]], True),
            (list[_Inner | PresetRef[_Inner]], True),
            (dict[str, PresetRef[_Inner]], True),
            (dict[str, _Inner | PresetRef[_Inner]], True),
            (list[list[_Inner | PresetRef[_Inner]]], True),
            (list[_Inner], False),
            (dict[str, _Inner], False),
            (str, False),
        ],
    )
    def test_container_annotations(self, annotation: Any, expected: bool):
        assert is_ref_field(annotation) is expected


class TestResolveTree:
    def test_literal_passes_through(self):
        model = _Outer()
        assert resolve_tree(model, presets={}, registry=REGISTRY) is model

    def test_top_level_ref_expands(self):
        model = _Outer(inner=PresetRef(kind="inner", id="inner.1"))
        presets = {"inner.1": _preset("inner.1", {"url": "https://api.test/v1", "key": "sk-1"})}
        resolved = resolve_tree(model, presets=presets, registry=REGISTRY)
        assert isinstance(resolved.inner, _Inner)
        assert resolved.inner.url == "https://api.test/v1"
        assert resolved.inner.key == "sk-1"

    def test_original_model_is_untouched(self):
        model = _Outer(inner=PresetRef(kind="inner", id="inner.1"))
        presets = {"inner.1": _preset("inner.1", {"key": "sk-1"})}
        resolve_tree(model, presets=presets, registry=REGISTRY)
        assert isinstance(model.inner, PresetRef)

    def test_nested_models_resolved_recursively(self):
        """没有直接引用时也继续向下, 保证任意深度的引用都能展开."""
        model = _Outer(nested={"a": _Inner(key="deep")})
        assert resolve_tree(model, presets={}, registry=REGISTRY) is model

    def test_container_refs_expand(self):
        class _Bag(BaseModel):
            model_config = ConfigDict(extra="forbid")

            items: list[_Inner | PresetRef[_Inner]] = []
            named: dict[str, _Inner | PresetRef[_Inner]] = {}

        presets = {"inner.1": _preset("inner.1", {"key": "sk-1"})}
        bag = _Bag(
            items=[PresetRef(kind="inner", id="inner.1"), _Inner(key="local")],
            named={"a": PresetRef(kind="inner", id="inner.1")},
        )
        resolved = resolve_tree(bag, presets=presets, registry=REGISTRY)
        assert [item.key for item in resolved.items] == ["sk-1", "local"]
        assert resolved.named["a"].key == "sk-1"
        assert isinstance(bag.items[0], PresetRef)

    def test_missing_preset_reports_location(self):
        model = _Outer(inner=PresetRef(kind="inner", id="inner.9"))
        with pytest.raises(PresetResolutionError, match="不存在") as excinfo:
            resolve_tree(model, presets={}, registry=REGISTRY)
        assert excinfo.value.location == "inner"

    def test_unknown_kind_reports_location(self):
        model = _Outer(inner=PresetRef(kind="nope", id="inner.1"))
        with pytest.raises(PresetResolutionError, match="类型未知"):
            resolve_tree(model, presets={}, registry=REGISTRY)

    def test_invalid_content_rejected(self):
        model = _Outer(inner=PresetRef(kind="inner", id="inner.1"))
        presets = {"inner.1": _preset("inner.1", {"unknown": 1})}
        with pytest.raises(PresetResolutionError, match="不符合"):
            resolve_tree(model, presets=presets, registry=REGISTRY)
