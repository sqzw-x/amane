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
    find_cycle,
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


class TestCycle:
    def test_self_reference_is_cycle(self):
        cycle = find_cycle("other.1", {"next": _ref_dict("other.1")}, {})
        assert cycle == ["other.1", "other.1"]

    def test_two_presets_cycle(self):
        # other.1 已经引用 other.2; 再让 other.2 引用 other.1 就成环.
        presets = {"other.1": _preset("other.1", "other", {"next": _ref_dict("other.2")})}
        cycle = find_cycle("other.2", {"next": _ref_dict("other.1")}, presets)
        assert cycle == ["other.2", "other.1", "other.2"]

    def test_diamond_is_not_cycle(self):
        presets = {"other.1": _preset("other.1", "other", {"value": "a"})}
        content = {"left": _ref_dict("other.1"), "right": _ref_dict("other.1")}
        assert find_cycle("other.2", content, presets) is None

    def test_no_cycle_returns_none(self):
        assert find_cycle("other.1", {"value": "x"}, {}) is None
