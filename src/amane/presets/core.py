"""配置预设: 可被引用的配置片段库.

预设是可成套切换的配置值, 按 ID 被配置字段引用. 引用只出现在持久化形态里: 写入校验、启动与重建、
实体加载三处把它展开成结构体, 执行层与业务层只接收展开后的值, 不存在运行到一半才解析的位置.
自定义代码 hook 不属于本模块, 它不参与配置字段的类型, 只链在控制流上.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

# ---------------------------------------------------------------------------
# 类型
# ---------------------------------------------------------------------------


class PresetRef[M: BaseModel](BaseModel):
    """配置字段的引用形态: 只携带结构体标识与预设 ID, 不携带任何值.

    字段类型写作 `T | PresetRef[T]`, 展开后只剩 `T`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str = Field(description="结构体标识, 与 PresetKind.key 对应")
    id: str = Field(description="预设 ID, 创建后不可变")

    @field_validator("kind", "id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("字段不能为空")
        return value


class Preset(BaseModel):
    """预设的持久化形态. `content` 按 `kind` 对应的结构体校验, 本类不做校验."""

    model_config = ConfigDict(extra="forbid")

    id: str
    kind: str
    name: str
    content: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    @field_validator("id", "kind")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("字段不能为空")
        return value

    @field_validator("name")
    @classmethod
    def _non_empty_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("预设名称不能为空")
        return stripped


@dataclass(frozen=True)
class PresetKind[M: BaseModel]:
    """一种预设类型. `key` 是持久化标识, 写入数据库后不可改名; `model` 是实现细节, 可替换.

    `upgrade` 把旧结构的内容升级到当前结构, 为 None 表示结构体从未变过. 结构体变更而漏配升级函数时,
    读取按校验失败报错, 因此升级函数缺失会在测试里先暴露.

    不携带展示名: 后端给不出多语言, 界面按 `kind.<key>` 取文案, 名称只由前端维护.
    """

    key: str
    model: type[M]
    upgrade: Callable[[dict[str, Any]], dict[str, Any]] | None = None

    def parse(self, content: dict[str, Any]) -> M:
        """按当前结构校验内容; 结构体变更过时先经 `upgrade`."""
        data = content if self.upgrade is None else self.upgrade(content)
        return self.model.model_validate(data)

    def canonical(self, model: M) -> dict[str, Any]:
        """写入前的规范形: 剔除 None 与默认值, 与 TOML 持久化口径一致."""
        return model.model_dump(mode="json", exclude_none=True, exclude_defaults=True)


# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------


class UnknownPresetKindError(LookupError):
    """`kind` 不在注册表里: 数据库中的该预设不可用, 不退化为 dict."""

    def __init__(self, key: str) -> None:
        super().__init__(f"未知的预设类型: {key}")
        self.key = key


class PresetResolutionError(ValueError):
    """引用无法展开. 携带字段位置, 供接口层直接给出可读原因."""

    def __init__(self, message: str, *, location: str, preset_id: str) -> None:
        super().__init__(message)
        self.location = location
        self.preset_id = preset_id


class PresetRegistry:
    """`kind` 字符串到预设类型的显式映射.

    不扫描模块, 不做运行期字段查找. 新增类型只需往构造参数里加一项; 已发布的 `key` 不允许改名,
    它已写入用户数据库, 改名等于让历史预设失去身份.
    """

    def __init__(self, kinds: tuple[PresetKind[Any], ...] = ()) -> None:
        self._kinds: dict[str, PresetKind[Any]] = {}
        for kind in kinds:
            self.register(kind)

    def register(self, kind: PresetKind[Any]) -> Self:
        if kind.key in self._kinds:
            raise ValueError(f"预设类型重复注册: {kind.key}")
        self._kinds[kind.key] = kind
        return self

    def get(self, key: str) -> PresetKind[Any] | None:
        return self._kinds.get(key)

    def require(self, key: str) -> PresetKind[Any]:
        kind = self._kinds.get(key)
        if kind is None:
            raise UnknownPresetKindError(key)
        return kind

    def kinds(self) -> tuple[PresetKind[Any], ...]:
        return tuple(self._kinds.values())

    def keys(self) -> tuple[str, ...]:
        return tuple(self._kinds)


# ---------------------------------------------------------------------------
# 引用遍历
# ---------------------------------------------------------------------------


def iter_refs(value: object) -> list[tuple[str, PresetRef[Any]]]:
    """遍历任意模型 / 容器, 找出其中的全部引用并给出字段路径.

    删除前的引用扫描与写入校验共用: 引用可以出现在任意深度, 不限于顶层字段.
    """
    found: list[tuple[str, PresetRef[Any]]] = []
    _walk(value, "", found)
    return found


def _walk(value: object, location: str, found: list[tuple[str, PresetRef[Any]]]) -> None:
    if isinstance(value, PresetRef):
        found.append((location, value))
        return
    if isinstance(value, dict) and is_ref_dict(value):
        found.append((location, PresetRef(kind=value["kind"], id=value["id"])))
        return
    if isinstance(value, BaseModel):
        for field_name in type(value).model_fields:
            _walk(getattr(value, field_name), _join(location, field_name), found)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _walk(item, _join(location, str(key)), found)
        return
    if isinstance(value, list | tuple | set | frozenset):
        for index, item in enumerate(value):
            _walk(item, f"{location}[{index}]", found)


def collect_refs(value: object, *, prefix: str = "") -> dict[str, PresetRef[Any]]:
    """模型 / 容器里的全部引用, 键是字段路径.

    与 `iter_refs` 同一份遍历, 区别在形状: 持久化回写需要按路径定位, 因此给 dict.
    `prefix` 非空时路径带上它, 用于把一段子树并入整体.
    """
    refs: dict[str, PresetRef[Any]] = {}
    for location, ref in iter_refs(value):
        refs[_join(prefix, location) if prefix else location] = ref
    return refs


def is_ref_dict(value: dict[Any, Any]) -> bool:
    """预设内容以 JSON 存储, 引用在其中是普通 dict; 只有这两个键且都非空才当作引用."""
    return (
        set(value) <= {"kind", "id"}
        and isinstance(value.get("kind"), str)
        and isinstance(value.get("id"), str)
        and bool(value["kind"])
        and bool(value["id"])
    )


def _join(location: str, name: str) -> str:
    return name if not location else f"{location}.{name}"


# ---------------------------------------------------------------------------
# 展开
# ---------------------------------------------------------------------------


class PresetResolver[M: BaseModel]:
    """把 `T | PresetRef[T]` 展开为 `T`. 同步纯组合: 不读写磁盘、不发起请求、不接触事件循环."""

    def __init__(self, kind: PresetKind[M], presets: dict[str, Preset]) -> None:
        self._kind: PresetKind[M] = kind
        self._presets = presets

    def resolve(self, value: M | PresetRef[M], *, location: str) -> M:
        if isinstance(value, PresetRef):
            return self._resolve_ref(value, location=location)
        return value

    def _resolve_ref(self, ref: PresetRef[M], *, location: str) -> M:
        if ref.kind != self._kind.key:
            raise PresetResolutionError(
                f"{location} 引用的预设类型不匹配: 期望 {self._kind.key}, 实际 {ref.kind}",
                location=location,
                preset_id=ref.id,
            )
        preset = self._presets.get(ref.id)
        if preset is None:
            raise PresetResolutionError(
                f"{location} 引用的预设不存在: {ref.id}",
                location=location,
                preset_id=ref.id,
            )
        try:
            return self._kind.parse(preset.content)
        except ValidationError as exc:
            raise PresetResolutionError(
                f"{location} 引用的预设内容不符合 {self._kind.key}: {exc.error_count()} 处校验失败",
                location=location,
                preset_id=ref.id,
            ) from exc


def require_resolved[M: BaseModel](value: M | PresetRef[M], *, location: str) -> M:
    """断言执行层拿到的是展开值. 引用形态出现在这里说明解析边界被绕过.

    用在拒绝静默降级的场合: 与其按引用对象读出属性失败, 不如直接说明哪一处没有展开.
    """
    if isinstance(value, PresetRef):
        raise PresetResolutionError(
            f"{location} 在执行层仍是未展开的引用: {value.id}",
            location=location,
            preset_id=value.id,
        )
    return value


# ---------------------------------------------------------------------------
# 环检测
# ---------------------------------------------------------------------------


def find_cycle(preset_id: str, content: dict[str, Any], presets: dict[str, Preset]) -> list[str] | None:
    """判定写入 `content` 后是否形成引用环; 有环时返回环上的 ID 序列.

    预设之间的引用不受类型限制, 环检测按 ID 判定: 沿引用深度优先, 命中仍在栈上的 ID 即成环.
    写入的预设尚未落库, 因此 `presets` 是写入前的快照, 当前预设的内容由参数给出.
    """
    return _visit(preset_id, content, presets, stack=[])


def _visit(
    preset_id: str,
    content: dict[str, Any],
    presets: dict[str, Preset],
    *,
    stack: list[str],
) -> list[str] | None:
    if preset_id in stack:
        return [*stack[stack.index(preset_id) :], preset_id]
    stack.append(preset_id)
    for _location, ref in iter_refs(content):
        next_content = presets[ref.id].content if ref.id in presets else {}
        cycle = _visit(ref.id, next_content, presets, stack=stack)
        if cycle is not None:
            stack.pop()
            return cycle
    stack.pop()
    return None
