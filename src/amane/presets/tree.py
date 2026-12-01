"""模型树上的引用展开: 位置无关, 由字段注解驱动.

新增一个可引用字段只需要两步: 字段类型改成 `T | PresetRef[T]`, 注册表加一行 kind.
遍历逻辑不认字段名, 也不认引用出现在第几层.
"""

from __future__ import annotations

import types
from typing import Any, Union, get_args, get_origin

from pydantic import BaseModel

from .core import Preset, PresetRef, PresetRegistry, PresetResolutionError


def preset_registry() -> PresetRegistry:
    """进程内唯一的类型清单, 延迟取: `kinds` 要引用各结构体, 那些模块又依赖本模块.

    在函数里导入是这条单向依赖的唯一实现方式; 模块级导入会成环.
    """
    from .kinds import PRESET_REGISTRY

    return PRESET_REGISTRY


def is_ref_field(annotation: Any) -> bool:
    """注解允许出现引用的位置: 自身是 `T | PresetRef[T]`, 或容器元素是.

    判定只看注解, 不看值的形状: 同为 `{"kind", "id"}` 的字典可能是普通配置项.
    """
    if _is_ref_class(annotation):
        return True
    if get_origin(annotation) is None:
        return False
    args = get_args(annotation)
    if get_origin(annotation) is dict:
        args = args[-1:]
    return any(is_ref_field(arg) for arg in args)


def _is_ref_class(annotation: Any) -> bool:
    target = get_origin(annotation) or annotation
    return isinstance(target, type) and issubclass(target, PresetRef)


def _is_union(annotation: Any) -> bool:
    return get_origin(annotation) in (types.UnionType, Union)


def resolve_tree[M: BaseModel](
    model: M,
    *,
    presets: dict[str, Preset],
    registry: PresetRegistry | None = None,
    location: str = "",
) -> M:
    """把模型里每个引用换成为其 kind 对应的具体值, 返回同类型模型.

    不修改传入对象: 展开失败时调用方已持有的配置保持原样.
    """
    return _resolve_model(model, presets=presets, registry=registry or preset_registry(), location=location)


def _resolve_model[M: BaseModel](
    model: M,
    *,
    presets: dict[str, Preset],
    registry: PresetRegistry,
    location: str,
) -> M:
    updates: dict[str, Any] = {}
    for name, field in type(model).model_fields.items():
        value = getattr(model, name)
        path = _join(location, name)
        allow_ref = is_ref_field(field.annotation)
        resolved = _resolve_value(value, presets=presets, registry=registry, location=path, allow_ref=allow_ref)
        if resolved is not value:
            updates[name] = resolved
    if not updates:
        return model
    # 展开值已由 kind 对应的结构体校验过, 不再重跑一遍本模型的校验器.
    return model.model_copy(update=updates)


def _resolve_value(
    value: Any,
    *,
    presets: dict[str, Preset],
    registry: PresetRegistry,
    location: str,
    allow_ref: bool,
) -> Any:
    """递归展开嵌套模型、列表与 dict 里的引用; 标量原样返回.

    返回入参本身表示没有改动, 调用方据此跳过重建.
    """
    if isinstance(value, PresetRef):
        if not allow_ref:
            return value
        return _resolve_value(
            _expand_ref(value, presets=presets, registry=registry, location=location),
            presets=presets,
            registry=registry,
            location=location,
            allow_ref=True,
        )
    if isinstance(value, BaseModel):
        return _resolve_model(value, presets=presets, registry=registry, location=location)
    if isinstance(value, list):
        items = [
            _resolve_value(
                item,
                presets=presets,
                registry=registry,
                location=f"{location}[{index}]",
                allow_ref=allow_ref,
            )
            for index, item in enumerate(value)
        ]
        return value if all(a is b for a, b in zip(items, value, strict=True)) else items
    if isinstance(value, dict):
        entries = {
            key: _resolve_value(
                item,
                presets=presets,
                registry=registry,
                location=_join(location, str(key)),
                allow_ref=allow_ref,
            )
            for key, item in value.items()
        }
        return value if all(entries[key] is value[key] for key in value) else entries
    return value


def _expand_ref(
    ref: PresetRef[Any],
    *,
    presets: dict[str, Preset],
    registry: PresetRegistry,
    location: str,
) -> BaseModel:
    """引用换成预设内容; 内容里的引用由调用方继续展开."""
    kind = registry.get(ref.kind)
    if kind is None:
        raise PresetResolutionError(
            f"{location} 引用的预设类型未知: {ref.kind}",
            location=location,
            preset_id=ref.id,
        )
    preset = presets.get(ref.id)
    if preset is None:
        raise PresetResolutionError(
            f"{location} 引用的预设不存在: {ref.id}",
            location=location,
            preset_id=ref.id,
        )
    try:
        return kind.parse(preset.content)
    except Exception as exc:
        raise PresetResolutionError(
            f"{location} 引用的预设内容不符合 {ref.kind}",
            location=location,
            preset_id=ref.id,
        ) from exc


def _join(location: str, name: str) -> str:
    return name if not location else f"{location}.{name}"
