"""预设: 注册表、展开与环检测."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from amane.organize.path_templates import OutputTemplates
from amane.presets import (
    Preset,
    PresetKind,
    PresetRef,
    PresetRegistry,
    PresetResolutionError,
    PresetResolver,
    UnknownPresetKindError,
    iter_refs,
    require_resolved,
)
from amane.presets.kinds import OUTPUT_TEMPLATES

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


class _Other(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = "x"


OTHER = PresetKind("other", _Other)


def _preset(preset_id: str, kind: str, content: dict[str, Any]) -> Preset:
    return Preset(
        id=preset_id,
        kind=kind,
        name=preset_id,
        content=content,
        created_at=_NOW,
        updated_at=_NOW,
    )


class TestRegistry:
    def test_require_unknown_kind(self):
        registry = PresetRegistry((OTHER,))
        assert registry.get("other") is OTHER
        with pytest.raises(UnknownPresetKindError):
            registry.require("missing")

    def test_duplicate_kind_rejected(self):
        registry = PresetRegistry((OTHER,))
        with pytest.raises(ValueError, match="重复注册"):
            registry.register(OTHER)

    def test_kinds_preserve_registration_order(self):
        registry = PresetRegistry((OUTPUT_TEMPLATES, OTHER))
        assert registry.keys() == ("output_templates", "other")


class TestResolve:
    def test_literal_passes_through(self):
        value = OutputTemplates(video="{number}.mp4")
        resolver = PresetResolver(OUTPUT_TEMPLATES, {})
        assert resolver.resolve(value, location="templates") is value

    def test_ref_expands_to_content(self):
        preset = _preset("output_templates.1", "output_templates", {"video": "{studio}/{number}.mp4"})
        resolver = PresetResolver(OUTPUT_TEMPLATES, {preset.id: preset})
        resolved = resolver.resolve(
            PresetRef[OutputTemplates](kind="output_templates", id=preset.id), location="templates"
        )
        assert resolved.video == "{studio}/{number}.mp4"

    @pytest.mark.parametrize(
        ("ref", "message"),
        [
            (PresetRef[OutputTemplates](kind="other", id="output_templates.1"), "类型不匹配"),
            (PresetRef[OutputTemplates](kind="output_templates", id="missing"), "不存在"),
        ],
    )
    def test_invalid_ref_reports_location(self, ref: PresetRef[OutputTemplates], message: str):
        preset = _preset("output_templates.1", "output_templates", {"video": "{number}.mp4"})
        resolver = PresetResolver(OUTPUT_TEMPLATES, {preset.id: preset})
        with pytest.raises(PresetResolutionError, match=message) as excinfo:
            resolver.resolve(ref, location="library:3.templates")
        assert excinfo.value.location == "library:3.templates"

    def test_broken_content_reports_error(self):
        preset = _preset("output_templates.1", "output_templates", {"video": "{number}].mp4"})
        resolver = PresetResolver(OUTPUT_TEMPLATES, {preset.id: preset})
        with pytest.raises(PresetResolutionError, match="不符合"):
            resolver.resolve(PresetRef[OutputTemplates](kind="output_templates", id=preset.id), location="templates")

    def test_require_resolved_rejects_ref(self):
        with pytest.raises(PresetResolutionError, match="未展开"):
            require_resolved(
                PresetRef[OutputTemplates](kind="output_templates", id="output_templates.1"),
                location="templates",
            )

    def test_require_resolved_returns_value(self):
        value = OutputTemplates()
        assert require_resolved(value, location="templates") is value


class TestKindUpgrade:
    def test_upgrade_runs_before_validation(self):
        kind = PresetKind("other", _Other, upgrade=lambda data: {"value": str(data.get("legacy", "x"))})
        assert kind.parse({"legacy": "v"}).value == "v"

    def test_missing_upgrade_surfaces_as_validation_error(self):
        with pytest.raises(ValidationError):
            OTHER.parse({"unknown": 1})

    def test_canonical_drops_defaults(self):
        assert OTHER.canonical(_Other()) == {}


class TestIterRefs:
    def test_finds_nested_refs_with_path(self):
        ref = PresetRef[OutputTemplates](kind="output_templates", id="a")
        found = iter_refs({"one": ref, "two": {"inner": ref}})
        assert [location for location, _ in found] == ["one", "two.inner"]

    def test_ignores_literals(self):
        assert iter_refs(OutputTemplates(video="{number}.mp4")) == []


def _ref_dict(preset_id: str) -> dict[str, str]:
    return PresetRef[_Other](kind="other", id=preset_id).model_dump()


class TestNoNestedRefs:
    """预设内容当前不得含引用: 注册表里没有带可引用字段的结构体.

    环检测因此不可达, 已随该能力一起撤掉. 真有嵌套需求时再连同 `find_cycle` 接上.
    """

    def test_content_ref_is_rejected_by_parse(self):
        with pytest.raises(ValidationError):
            OUTPUT_TEMPLATES.parse({"video": _ref_dict("other.1")})
