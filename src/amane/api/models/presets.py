"""预设接口的请求与响应模型."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, StringConstraints

from ...presets import Preset

PresetUsageTarget = Literal["library", "config"]
"""引用所在的位置类别; 新增位置时在此追加, 前端按类别取文案."""


class PresetUsageResponse(BaseModel):
    """一处引用方, 结构化给出"谁在哪".

    展示文案由前端按 `target` 与 `field` 组装: 后端拼接中文句子会绕开 i18n, 也无法翻译.
    """

    target: PresetUsageTarget
    name: str | None = None
    """引用方的用户命名 (如媒体库名); 该位置没有可读名称时为空."""
    field: str
    """被引用字段的路径, 供前端定位与说明."""


def _complete_content(preset: Preset) -> dict[str, Any]:
    """读取时补齐缺省值, 与 `GET /api/config` 同口径: 存储稀疏, 响应完整.

    库里只存用户改过的键 (写入时剔除默认值, 与 TOML 一致). 若把稀疏内容直接返回,
    每个使用方都要自己补全, 前端因此会复制一份默认值副本. 补全在这里做一次.
    """
    from ...presets.kinds import PRESET_REGISTRY

    kind = PRESET_REGISTRY.get(preset.kind)
    if kind is None:
        # 未知类型的内容不可解释; 原样返回, 由使用方按错误处理.
        return preset.content
    return {**kind.defaults(), **preset.content}


class PresetResponse(BaseModel):
    id: str
    kind: str
    name: str
    content: dict[str, Any]
    usage: list[PresetUsageResponse] = []
    """引用方. 由读取时现算, 只用于展示, 不落库."""
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, preset: Preset, *, usages: list[PresetUsageResponse] | None = None) -> PresetResponse:
        return cls(
            id=preset.id,
            kind=preset.kind,
            name=preset.name,
            content=_complete_content(preset),
            usage=usages or [],
            created_at=preset.created_at,
            updated_at=preset.updated_at,
        )


class PresetListResponse(BaseModel):
    items: list[PresetResponse]


class PresetKindResponse(BaseModel):
    """一个可选的预设类型; 内容结构供预设编辑页渲染表单.

    `key` 即展示名的翻译键: 界面按 `kind.<key>` 取文案, 后端不维护名称.
    字段不叫 `schema`: Pydantic 基类已有同名方法, 覆盖它会让类型检查器报不兼容.
    """

    key: str
    content_schema: dict[str, Any]
    defaults: dict[str, Any]
    """该类型的内置默认值; 新建预设时作为表单初值, 让用户从可用起点改而不是从空白填."""


PresetName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
"""命名约束在请求侧就要生效: 空白名若进了库, 列表与启动路径都会在构造 Preset 时抛错,

而那时用户已经没有入口把它改回来."""


class PresetCreateRequest(BaseModel):
    kind: str
    name: PresetName
    content: dict[str, Any]


class PresetUpdateRequest(BaseModel):
    name: PresetName | None = None
    content: dict[str, Any] | None = None
