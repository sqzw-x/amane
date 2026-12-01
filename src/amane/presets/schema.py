"""schema 上的引用标记.

字段类型写成 `T | PresetRef[T]` 后, JSON Schema 出现 `anyOf: [T, PresetRef_T_]`. 前端无法从这个
形状稳定认出引用, 因此在 schema 上补两条标记: `x-preset-kind` 标出可引用字段, `x-preset-ref`
标出联合里表示引用的那一支. 两者都由注册表推出, 不在字段上重复声明.

补标记发生在 schema 出口 (OpenAPI 生成与接口响应), 不在每个字段上: 同一份 schema 既要描述
运行时响应, 又要生成前端类型, 两处不一致会让界面看到与后端不同的字段结构.
"""

from __future__ import annotations

from typing import Any

PRESET_KIND_MARKER = "x-preset-kind"
PRESET_REF_MARKER = "x-preset-ref"


def annotate_preset_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """给含引用的联合节点补标记, 就地修改并返回同一 dict."""
    from ..presets.kinds import PRESET_REGISTRY

    by_def = {f"PresetRef_{kind.model.__name__}_": kind.key for kind in PRESET_REGISTRY.kinds()}
    if not by_def:
        return schema
    _walk(schema, by_def)
    return schema


def _walk(node: Any, by_def: dict[str, str]) -> None:
    if isinstance(node, list):
        for item in node:
            _walk(item, by_def)
        return
    if not isinstance(node, dict):
        return

    branches = node.get("anyOf")
    if isinstance(branches, list) and PRESET_KIND_MARKER not in node:
        for branch in branches:
            if not isinstance(branch, dict):
                continue
            ref = branch.get("$ref")
            if isinstance(ref, str) and ref.rsplit("/", 1)[-1] in by_def:
                node[PRESET_KIND_MARKER] = by_def[ref.rsplit("/", 1)[-1]]
                branch[PRESET_REF_MARKER] = True
                break

    for key, value in node.items():
        if key == PRESET_KIND_MARKER:
            continue
        _walk(value, by_def)
