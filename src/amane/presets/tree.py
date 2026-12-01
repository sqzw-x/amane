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
        resolved = _resolve_value(
            value,
            presets=presets,
            registry=registry,
            location=path,
            allow_ref=allow_ref,
            expected=_ref_target(field.annotation),
        )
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
    expected: type[BaseModel] | None = None,
) -> Any:
    """递归展开嵌套模型、列表与 dict 里的引用; 标量原样返回.

    返回入参本身表示没有改动, 调用方据此跳过重建.
    """
    if isinstance(value, PresetRef):
        if not allow_ref:
            return value
        return _resolve_value(
            _expand_ref(value, presets=presets, registry=registry, location=location, expected=expected),
            presets=presets,
            registry=registry,
            location=location,
            allow_ref=True,
            expected=expected,
        )
    if isinstance(value, BaseModel):
        # 不转发 expected: 嵌套模型自己从字段注解重新取, 传下来反而会串到无关字段上.
        return _resolve_model(value, presets=presets, registry=registry, location=location)
    # 容器要与 is_ref_field 认的那几种对齐: 只处理 list 而漏掉 tuple 时,
    # 引用在序列化边界上会以未展开的形态漏过去.
    if isinstance(value, list | tuple | set | frozenset):
        items = [
            _resolve_value(
                item,
                presets=presets,
                registry=registry,
                location=f"{location}[{index}]",
                allow_ref=allow_ref,
                expected=expected,
            )
            for index, item in enumerate(value)
        ]
        if all(a is b for a, b in zip(items, value, strict=True)):
            return value
        # 保持容器种类: tuple 若变成 list, 下游按定长处理的代码会改变行为.
        return type(value)(items)
    if isinstance(value, dict):
        entries = {
            key: _resolve_value(
                item,
                presets=presets,
                registry=registry,
                location=_join(location, str(key)),
                allow_ref=allow_ref,
                expected=expected,
            )
            for key, item in value.items()
        }
        return value if all(entries[key] is value[key] for key in value) else entries
    return value


def _ref_target(annotation: Any) -> type[BaseModel] | None:
    """从字段注解里取出 PresetRef[X] 的 X.

    与 is_ref_field 走同一条递归: 那边认容器, 这边也必须认, 否则容器里的引用于是可以跨类型
    展开 —— "能引用但类型不校验"是最难排查的组合.
    """
    if get_origin(annotation) is dict:
        return _ref_target(get_args(annotation)[-1])
    origin = get_origin(annotation)
    if origin is list or origin is tuple or origin is set or origin is frozenset:
        for arg in get_args(annotation):
            found = _ref_target(arg)
            if found is not None:
                return found
        return None
    if _is_union(annotation):
        for arg in get_args(annotation):
            found = _ref_target(arg)
            if found is not None:
                return found
        return None
    return _ref_arg(annotation)


def _ref_arg(annotation: Any) -> type[BaseModel] | None:
    """PresetRef[X] 的 X. PEP 695 的泛型别名对 get_origin 不可见, 只能读 Pydantic 记录的元信息."""
    metadata = getattr(annotation, "__pydantic_generic_metadata__", None)
    if not isinstance(metadata, dict):
        return None
    origin = metadata.get("origin")
    if not (isinstance(origin, type) and issubclass(origin, PresetRef)):
        return None
    args = metadata.get("args") or ()
    return args[0] if args and isinstance(args[0], type) else None


def _expand_ref(
    ref: PresetRef[Any],
    *,
    presets: dict[str, Preset],
    registry: PresetRegistry,
    location: str,
    expected: type[BaseModel] | None = None,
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
    if expected is not None and not issubclass(kind.model, expected):
        raise PresetResolutionError(
            f"{location} 需要 {expected.__name__}, 但引用的是 {kind.key}",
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
