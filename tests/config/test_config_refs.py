"""配置里的引用: 位置无关, 新增字段只需改注解与注册表."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from amane.config import HotSettings
from amane.config.manager import ConfigManager, LLMEndpoint
from amane.enums import ApiType
from amane.presets import Preset, PresetKind, PresetRef, PresetRegistry, resolve_tree


def _preset(preset_id: str, kind: str, content: dict[str, Any]) -> Preset:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return Preset(id=preset_id, kind=kind, name=preset_id, content=content, created_at=now, updated_at=now)


ENDPOINT = _preset(
    "llm_endpoint.1",
    "llm_endpoint",
    {"api_key": "sk-1", "api_type": "anthropic", "base_url": "https://api.test/v1", "model": "m1"},
)


class TestConfigRefs:
    def test_endpoint_ref_expands(self):
        """顶层 section 内的引用同样展开: 遍历不认位置."""
        hot = HotSettings.model_validate({"llm": {"endpoint": {"kind": "llm_endpoint", "id": "llm_endpoint.1"}}})
        assert isinstance(hot.llm.endpoint, PresetRef)

        resolved = resolve_tree(hot, presets={ENDPOINT.id: ENDPOINT})
        assert isinstance(resolved.llm.endpoint, LLMEndpoint)
        assert resolved.llm.endpoint.api_type is ApiType.ANTHROPIC
        assert resolved.llm.endpoint.api_key == "sk-1"

    def test_missing_preset_reports_field_path(self):
        hot = HotSettings.model_validate({"llm": {"endpoint": {"kind": "llm_endpoint", "id": "llm_endpoint.9"}}})
        with pytest.raises(Exception, match=r"llm\.endpoint"):
            resolve_tree(hot, presets={})

    def test_registry_has_one_entry_per_kind(self):
        """新增可引用字段的第二步: 注册表加一行. 未注册的 kind 无法展开."""
        registry = PresetRegistry((PresetKind("llm_endpoint", LLMEndpoint),))
        hot = HotSettings.model_validate({"llm": {"endpoint": {"kind": "llm_endpoint", "id": "llm_endpoint.1"}}})
        resolved = resolve_tree(hot, presets={ENDPOINT.id: ENDPOINT}, registry=registry)
        assert isinstance(resolved.llm.endpoint, LLMEndpoint)

        with pytest.raises(Exception, match="类型未知"):
            resolve_tree(hot, presets={ENDPOINT.id: ENDPOINT}, registry=PresetRegistry())


class TestConfigManagerRefs:
    def test_patch_keeps_ref_in_raw_and_expands_in_hot(self, tmp_path):
        """补丁写入引用: 磁盘与 raw 保留引用, hot 给展开值."""
        mgr = ConfigManager.with_cold(_cold(tmp_path), presets={ENDPOINT.id: ENDPOINT})
        mgr.update({"llm": {"endpoint": {"kind": "llm_endpoint", "id": ENDPOINT.id}}})

        assert isinstance(mgr.raw.llm.endpoint, PresetRef)
        assert mgr.hot.llm.endpoint.api_key == "sk-1"
        assert "llm_endpoint.1" in (tmp_path / "data" / "config.toml").read_text()

    def test_unrelated_patch_keeps_existing_ref(self, tmp_path):
        """更新别的字段不能把已有引用换成展开值 —— 这是合并到展开形态会犯的错."""
        mgr = ConfigManager.with_cold(_cold(tmp_path), presets={ENDPOINT.id: ENDPOINT})
        mgr.update({"llm": {"endpoint": {"kind": "llm_endpoint", "id": ENDPOINT.id}}})
        mgr.update({"network": {"proxy": "socks5://127.0.0.1:7890"}})

        assert isinstance(mgr.raw.llm.endpoint, PresetRef)
        assert mgr.hot.llm.endpoint.api_key == "sk-1"
        assert "socks5://127.0.0.1:7890" in (tmp_path / "data" / "config.toml").read_text()

    def test_ref_survives_reload(self, tmp_path):
        """重启后仍从磁盘读到引用, 而不是某次更新留下的展开值."""
        mgr = ConfigManager.with_cold(_cold(tmp_path), presets={ENDPOINT.id: ENDPOINT})
        mgr.update({"llm": {"endpoint": {"kind": "llm_endpoint", "id": ENDPOINT.id}}})

        reloaded = ConfigManager.with_cold(_cold(tmp_path), presets={ENDPOINT.id: ENDPOINT})
        assert isinstance(reloaded.raw.llm.endpoint, PresetRef)
        assert reloaded.hot.llm.endpoint.api_key == "sk-1"

    def test_preset_content_change_takes_effect(self, tmp_path):
        """预设内容变更后经 set_presets 重新展开: 展开值不缓存到磁盘."""
        mgr = ConfigManager.with_cold(_cold(tmp_path), presets={ENDPOINT.id: ENDPOINT})
        mgr.update({"llm": {"endpoint": {"kind": "llm_endpoint", "id": ENDPOINT.id}}})

        updated = ENDPOINT.model_copy(update={"content": {"api_key": "sk-2", "model": "m2"}})
        mgr.set_presets({updated.id: updated})

        assert mgr.hot.llm.endpoint.api_key == "sk-2"
        assert mgr.hot.llm.endpoint.model == "m2"

    def test_concrete_value_replaces_ref(self, tmp_path):
        """写入具体值时引用消失: 回写的是值, 不再回读预设."""
        mgr = ConfigManager.with_cold(_cold(tmp_path), presets={ENDPOINT.id: ENDPOINT})
        mgr.update({"llm": {"endpoint": {"kind": "llm_endpoint", "id": ENDPOINT.id}}})
        mgr.update({"llm": {"endpoint": {"api_key": "sk-local"}}})

        endpoint = mgr.raw.llm.endpoint
        assert isinstance(endpoint, LLMEndpoint)
        assert endpoint.api_key == "sk-local"
        assert isinstance(mgr.raw.llm.endpoint, LLMEndpoint)

    def test_dangling_ref_blocks_write(self, tmp_path):
        """引用不存在时整次写入被拒, 不落盘半有效配置."""
        mgr = ConfigManager.with_cold(_cold(tmp_path), presets={})
        with pytest.raises(Exception, match="不存在"):
            mgr.update({"llm": {"endpoint": {"kind": "llm_endpoint", "id": "llm_endpoint.9"}}})

        assert "llm_endpoint.9" not in (tmp_path / "data" / "config.toml").read_text()

    def test_legacy_flat_endpoint_migrates(self, tmp_path):
        """旧 TOML 的平铺接入点字段读入后归位到 endpoint."""
        path = tmp_path / "data"
        path.mkdir(parents=True)
        (path / "config.toml").write_text('[llm]\napi_key = "sk-old"\nmodel = "old"\n')

        mgr = ConfigManager.with_cold(_cold(tmp_path))

        assert isinstance(mgr.raw.llm.endpoint, LLMEndpoint)
        assert mgr.raw.llm.endpoint.api_key == "sk-old"
        assert mgr.raw.llm.endpoint.model == "old"


def _cold(tmp_path):
    from amane.config import ColdSettings

    return ColdSettings(data_dir=tmp_path / "data")
