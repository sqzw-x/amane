"""schema 上的引用标记: 界面据此渲染预设选择器, 不靠猜联合类型."""

from __future__ import annotations

from amane.config import HotSettings
from amane.presets.schema import PRESET_KIND_MARKER, annotate_preset_refs


class TestAnnotatePresetRefs:
    def test_marks_endpoint_field(self):
        """`T | PresetRef[T]` 的联合在 schema 上带 kind, 前端无需额外声明."""
        schema = annotate_preset_refs(HotSettings.model_json_schema())
        endpoint = schema["$defs"]["LLMConfig"]["properties"]["endpoint"]
        assert endpoint[PRESET_KIND_MARKER] == "llm_endpoint"

    def test_leaves_plain_fields_alone(self):
        """只有联合里出现引用时才标记, 普通字段不受影响."""
        schema = annotate_preset_refs(HotSettings.model_json_schema())
        llm = schema["$defs"]["LLMConfig"]["properties"]
        assert PRESET_KIND_MARKER not in llm["enabled"]
        assert PRESET_KIND_MARKER not in llm["field_prompts"]

    def test_unknown_ref_not_marked(self):
        """结构体未注册时不给标记, 避免前端展示一个后端无法展开的引用."""
        schema = annotate_preset_refs({"anyOf": [{"$ref": "#/$defs/Unknown"}, {"$ref": "#/$defs/PresetRef_Unknown_"}]})
        assert PRESET_KIND_MARKER not in schema

    def test_does_not_mutate_definition_targets(self):
        """标记只加在联合节点上, 不污染 `$defs` 里的结构体本身."""
        schema = annotate_preset_refs(HotSettings.model_json_schema())
        assert PRESET_KIND_MARKER not in schema["$defs"]["LLMEndpoint"]
