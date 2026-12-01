"""配置预设.

预设是**可被引用的配置片段库**, 不是生效层: 没有绑定表, 也没有层叠与覆盖优先级.
一类配置需要成套切换时, 先把它收拢为一个结构体字段, 再让该字段取 `T | PresetRef[T]`.
复制实体 (如新建媒体库时套用已有配置) 由前端完成, 不属于本模块.

引用只存在于持久化形态. 展开收束在三处 — 写入校验、启动与重建、实体加载 — 之后执行层与业务层
只拿到展开后的结构体; 引用失效一律报错, 不回退默认值, 也不就地展开成字面量.
`PresetRef.id` 是唯一锚点: 改名不影响引用方, `kind` 写入数据库后不可改名.

本模块只导出不依赖具体结构体的部分; 具体类型见 `kinds`.
"""

from .core import (
    Preset,
    PresetKind,
    PresetRef,
    PresetRegistry,
    PresetResolutionError,
    PresetResolver,
    UnknownPresetKindError,
    collect_refs,
    find_cycle,
    iter_refs,
    require_resolved,
)
from .tree import is_ref_field, preset_registry, resolve_tree

__all__ = [
    "Preset",
    "PresetKind",
    "PresetRef",
    "PresetRegistry",
    "PresetResolutionError",
    "PresetResolver",
    "UnknownPresetKindError",
    "collect_refs",
    "find_cycle",
    "is_ref_field",
    "iter_refs",
    "preset_registry",
    "require_resolved",
    "resolve_tree",
]
