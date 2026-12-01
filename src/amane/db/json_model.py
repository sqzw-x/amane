"""JSON 列里的 Pydantic 值.

SQLAlchemy 的 `JSON` 不认 Pydantic 实例, 直接写入会在序列化时失败; 本类型在绑定与读取时各转换一次,
列内容始终是普通 JSON. 写入用 `exclude_none` / `exclude_defaults`, 与 TOML 持久化口径一致.

接受 `TypeAdapter` 而不是模型类型: 列的值可以是联合 (字面量 | 引用), 判别交给同一适配器.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, TypeAdapter
from sqlalchemy import JSON
from sqlalchemy.types import TypeDecorator


class ModelJSON(TypeDecorator[Any]):
    """把适配器可校验的值存成 JSON."""

    impl = JSON
    cache_ok = True

    def __init__(self, adapter: TypeAdapter[Any], **kwargs: Any) -> None:
        self._adapter = adapter
        super().__init__(**kwargs)

    @classmethod
    def of(cls, annotation: Any, **kwargs: Any) -> ModelJSON:
        return cls(TypeAdapter(annotation), **kwargs)

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None or isinstance(value, dict):
            return value
        model: BaseModel = value
        return model.model_dump(mode="json", exclude_none=True, exclude_defaults=True)

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        return self._adapter.validate_python(value)
