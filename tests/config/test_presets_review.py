"""评审指出的边界缺陷: 每条都曾有可复现的失败路径."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from amane.api.models.presets import PresetCreateRequest, PresetUpdateRequest
from amane.config import ColdSettings
from amane.config.manager import ConfigManager, HotSettings, LLMEndpoint
from amane.presets import (
    Preset,
    PresetRef,
    PresetResolutionError,
    resolve_tree,
)


def _preset(preset_id: str, kind: str, content: dict[str, Any]) -> Preset:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return Preset(id=preset_id, kind=kind, name=preset_id, content=content, created_at=now, updated_at=now)


def _cold(tmp_path: Path) -> ColdSettings:
    return ColdSettings(data_dir=tmp_path / "data")


class TestExpansionTypeCheck:
    """引用必须展开成字段声明的那个结构体."""

    def test_cross_kind_ref_rejected(self):
        """output_templates 引用不能填进期望 LLMEndpoint 的字段."""
        hot = HotSettings.model_validate(
            {"llm": {"endpoint": {"kind": "output_templates", "id": "output_templates.1"}}}
        )
        presets = {"output_templates.1": _preset("output_templates.1", "output_templates", {"video": "{n}"})}
        with pytest.raises(PresetResolutionError, match="需要 LLMEndpoint"):
            resolve_tree(hot, presets=presets)

    def test_matching_kind_still_expands(self):
        hot = HotSettings.model_validate({"llm": {"endpoint": {"kind": "llm_endpoint", "id": "llm_endpoint.1"}}})
        presets = {"llm_endpoint.1": _preset("llm_endpoint.1", "llm_endpoint", {"api_key": "sk"})}
        assert resolve_tree(hot, presets=presets).llm.endpoint.api_key == "sk"


class TestSemiReferenceRejected:
    """带多余键的引用必须报错, 不能被联合静默判成字面量."""

    @pytest.mark.parametrize(
        "payload",
        [
            {"kind": "llm_endpoint", "id": "llm_endpoint.1", "model": "m9"},
            {"kind": "llm_endpoint", "id": "llm_endpoint.1", "api_key": "sk"},
        ],
    )
    def test_extra_key_on_ref_fails(self, payload: dict[str, Any]):
        with pytest.raises(ValidationError):
            HotSettings.model_validate({"llm": {"endpoint": payload}})


class TestPatchMergeSemantics:
    """结构体按字段合并, 普通 dict 与引用整体替换."""

    def test_partial_endpoint_patch_keeps_siblings(self, tmp_path: Path):
        mgr = ConfigManager(cold=_cold(tmp_path), raw=HotSettings())
        mgr.update({"llm": {"endpoint": {"api_key": "sk-orig", "model": "m1"}}})
        mgr.update({"llm": {"endpoint": {"model": "m2"}}})
        endpoint = mgr.raw.llm.endpoint
        assert isinstance(endpoint, LLMEndpoint)
        assert endpoint.api_key == "sk-orig"
        assert endpoint.model == "m2"

    def test_empty_dict_clears_keyed_field(self, tmp_path: Path):
        """可增减 key 的字段靠写入空值清空; 递归合并会把旧 key 留下来."""
        mgr = ConfigManager(cold=_cold(tmp_path), raw=HotSettings())
        mgr.update({"llm": {"field_prompts": {"title": "风格A"}}})
        mgr.update({"llm": {"field_prompts": {}}})
        assert mgr.raw.llm.field_prompts == {}

    def test_ref_not_merged_with_literal(self, tmp_path: Path):
        """引用与结构体互斥: 合并两者会得到一份两不像的数据."""
        mgr = ConfigManager(
            cold=_cold(tmp_path),
            raw=HotSettings(),
            presets={"llm_endpoint.1": _preset("llm_endpoint.1", "llm_endpoint", {"api_key": "sk"})},
        )
        mgr.update({"llm": {"endpoint": {"kind": "llm_endpoint", "id": "llm_endpoint.1"}}})
        assert isinstance(mgr.raw.llm.endpoint, PresetRef)
        assert mgr.hot.llm.endpoint.api_key == "sk"


class TestPresetNameConstraints:
    """空白名若进了库, 列表与启动路径都会失败, 而用户没有入口改回来."""

    @pytest.mark.parametrize("name", ["", "   ", "\n\t"])
    def test_create_rejects_blank(self, name: str):
        with pytest.raises(ValidationError):
            PresetCreateRequest.model_validate({"kind": "k", "name": name, "content": {}})

    @pytest.mark.parametrize("name", ["", "   "])
    def test_update_rejects_blank(self, name: str):
        with pytest.raises(ValidationError):
            PresetUpdateRequest.model_validate({"name": name})

    def test_name_is_stripped(self):
        req = PresetCreateRequest.model_validate({"kind": "k", "name": "  名字  ", "content": {}})
        assert req.name == "名字"

    def test_update_allows_absent_name(self):
        assert PresetUpdateRequest.model_validate({"content": {}}).name is None


class TestPresetContentRefs:
    """预设内容也可含引用, 扫描必须覆盖这一处."""

    def test_refs_found_in_preset_content(self):
        from amane.presets import iter_refs

        content = {"video": "{n}", "nested": {"kind": "output_templates", "id": "output_templates.1"}}
        assert [ref.id for _loc, ref in iter_refs(content)] == ["output_templates.1"]
