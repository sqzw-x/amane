"""兼容端点的非标准 OpenAI 响应.

Chat 流式工具调用的 ID 只在首个增量中提供. 逐增量补写 ID 会覆盖端点提供的值.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from openai.types import responses
from pydantic_ai.models.openai import (
    LenientChatCompletion,
    OpenAIChatModel,
    OpenAIResponsesModel,
    OpenAIResponsesStreamedResponse,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from openai.types import chat
    from pydantic_ai.messages import ModelResponse, ModelResponseStreamEvent
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.models.openai import OpenAIResponsesModelSettings

logger = logging.getLogger(__name__)


def _normalize_tool_call(tool_call: dict[str, Any]) -> bool:
    """补齐工具字段. 同批调用按 ID 绑定结果, 缺失时需要生成唯一值."""
    changed = False
    if not tool_call.get("id"):
        tool_call["id"] = f"call_{uuid4().hex}"
        changed = True
    function = tool_call.get("function")
    if isinstance(function, dict):
        if tool_call.get("type") == "":
            tool_call["type"] = "function"
            changed = True
        if function.get("arguments") is None:
            function["arguments"] = "{}"
            changed = True
    return changed


def _normalize_completion(raw: dict[str, Any]) -> bool:
    """补齐非流式工具调用字段, 返回是否修改过响应."""
    changed = False
    for choice in raw.get("choices") or []:
        message = choice.get("message") or {}
        for tool_call in message.get("tool_calls") or []:
            if _normalize_tool_call(tool_call):
                changed = True
    return changed


class TolerantChatModel(OpenAIChatModel):
    def validate_completion(self, response: chat.ChatCompletion) -> LenientChatCompletion:
        data = response.model_dump(warnings=False)
        if _normalize_completion(data):
            logger.warning("上游 %s 的工具调用缺少必需字段, 已按协议补齐", self.system)
        return LenientChatCompletion.model_validate(data)


class _TolerantResponsesStream(OpenAIResponsesStreamedResponse):
    def _map_event(self, chunk: responses.ResponseStreamEvent) -> Iterator[ModelResponseStreamEvent]:
        # 上游在结束事件中拼接参数, 增量或初始值为 null 会导致拼接失败.
        match chunk:
            case responses.ResponseFunctionCallArgumentsDeltaEvent() if chunk.delta is None:
                chunk.delta = ""
                logger.warning("上游 %s 的流式工具参数增量缺失, 已按空串处理", self.provider_name)
            case responses.ResponseOutputItemAddedEvent() | responses.ResponseOutputItemDoneEvent():
                if isinstance(chunk.item, responses.ResponseFunctionToolCall) and chunk.item.arguments is None:
                    chunk.item.arguments = ""
                    logger.warning("上游 %s 的流式工具参数缺失, 已按空串处理", self.provider_name)
        return super()._map_event(chunk)


class TolerantResponsesModel(OpenAIResponsesModel):
    @property
    def _streamed_response_cls(self) -> type[OpenAIResponsesStreamedResponse]:
        return _TolerantResponsesStream

    def _process_response(
        self,
        response: responses.Response,
        model_settings: OpenAIResponsesModelSettings,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        if isinstance(response, responses.Response) and response.output is None:
            response.output = []
            logger.warning("上游 %s 的响应缺少 output, 已按空结果处理", self.system)
        return super()._process_response(response, model_settings, model_request_parameters)
