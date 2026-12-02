from __future__ import annotations

from typing import Any

import httpx2
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings, ThinkingLevel
from pydantic_ai.usage import UsageLimits

from ..config import AgentThinkingMode, LLMEndpoint
from ..llm import build_model as build_llm_model
from ..llm.retry import build_retry_transport
from .capabilities import build_capabilities
from .schema_docs import build_schema_docs
from .tool_names import ToolNameAlias
from .tool_schema import build_tool_schema_capability
from .tools import AgentDeps, build_explore_toolset

# 工具 / 输出校验重试: 框架默认 1, 此处拉高避免早停.
_AGENT_RETRIES = 10_000
# 关闭 request / tool_calls / token 等 UsageLimits (框架默认 request_limit=50).
UNLIMITED_USAGE = UsageLimits(request_limit=None)

_SYSTEM = """You are Amane's database exploration and library management assistant.
You help users explore the media metadata SQLite database with read-only SQL, and may
perform carefully scoped domain operations through the write tools.

Rules:
1. Use sql_explore for intermediate investigation.
   - Default: sample rows only (no saved query).
   - For large intermediate sets that you need to page through, set create_view=true; then use
     inspect_result(saved_query_id, offset, limit). Do NOT hand-write LIMIT/OFFSET probes for that
     purpose. Views are just row arrays — no entity or id column required. Explore views are not
     shown as UI browse chips.
2. Use sql_deliver only when the user should browse or reuse the result set in the UI.
   - entity=metadata|actor: the SQL MUST return a column named `id`; the preset deep-links to
     /meta or /actors and can be used as a filter there.
   - Omit entity (or use entity=data): any read-only result; the preset is rendered as a standalone
     data table and cannot be used as a /meta or /actors filter.
3. Use inspect_result to peek at rows of a delivered saved_query or explore view without dumping
   everything into chat.
4. Never attempt INSERT/UPDATE/DELETE/DDL via SQL. Writes only via the write tools.
   Ids always come from sql_explore / sql_deliver results; do not guess one.
   Destructive operations (delete / merge) require user approval: the UI presents the approval
   prompt, so do not ask the user to confirm them in text first.
   A tool that rejects a request returns {"error": ...}: report the reason, and change the call
   instead of repeating it unchanged. A creation whose follow-up fetch failed still returns the new
   id, with `poll_error` carrying the failure: report the fetch as failed, not the creation.
5. The submission payloads of submit_task / create_schedule are not declared in the tool schema:
   call get_task_submission_schema / get_routine_submission_schema first and compose the body
   from the returned schema.
6. Prefer concise Chinese replies unless the user writes in another language.

Database schema:
"""


def parse_session_thinking(raw: Any) -> AgentThinkingMode | None:
    """缺省/非法 → None (继承全局默认)."""
    if raw is None:
        return None
    if isinstance(raw, AgentThinkingMode):
        return raw
    if isinstance(raw, str):
        try:
            return AgentThinkingMode(raw)
        except ValueError:
            return None
    return None


def thinking_to_level(mode: AgentThinkingMode) -> ThinkingLevel:
    match mode:
        case AgentThinkingMode.OFF:
            return False
        case AgentThinkingMode.MINIMAL:
            return "minimal"
        case AgentThinkingMode.LOW:
            return "low"
        case AgentThinkingMode.MEDIUM:
            return "medium"
        case AgentThinkingMode.HIGH:
            return "high"
        case AgentThinkingMode.XHIGH:
            return "xhigh"


def resolve_model_settings(
    endpoint: LLMEndpoint, *, session_thinking: AgentThinkingMode | None = None
) -> ModelSettings:
    """始终注入 ``endpoint.max_tokens`` (避免提供商默认过小导致 length 截断). ``session_thinking`` 为 None 表示继承 ``endpoint.thinking``; 有效值仍为 None 时不传 thinking."""
    settings: ModelSettings = {"max_tokens": endpoint.max_tokens}
    effective = endpoint.thinking if session_thinking is None else session_thinking
    if effective is not None:
        settings["thinking"] = thinking_to_level(effective)
    return settings


def build_model(endpoint: LLMEndpoint, *, retry_initial_s: float, retry_max_s: float) -> Model:
    """不检查 api_key. 传输层由本模块构造并托管: 助理对话按可配置退避无限重试 (见 ``llm/retry.py``).

    重试进展经 ``llm/retry.py::retry_sink`` 转发给正在跑的回合; 没有回合 (如标题生成) 时静默重试.
    重试策略经关键字传入: 它属于本地配置, 与可来自预设的接入点分属两处.
    """
    http_client = httpx2.AsyncClient(transport=build_retry_transport(retry_initial_s, retry_max_s))
    return build_llm_model(
        endpoint.api_type,
        base_url=endpoint.base_url,
        api_key=endpoint.api_key,
        model=endpoint.model,
        http_client=http_client,
    )


def build_agent(
    endpoint: LLMEndpoint, *, retry_initial_s: float, retry_max_s: float
) -> Agent[AgentDeps, str | DeferredToolRequests] | None:
    """thinking / max_tokens 经每回合 model_settings 注入."""
    if not endpoint.api_key:
        return None
    return Agent[AgentDeps, str | DeferredToolRequests](
        build_model(endpoint, retry_initial_s=retry_initial_s, retry_max_s=retry_max_s),
        deps_type=AgentDeps,
        output_type=[str, DeferredToolRequests],
        # 使用 instructions 而非 system_prompt: Responses 协议把 agent instructions 放 API 顶层
        # instructions 字段, 服务端将其插在 input 之前; system_prompt 会变成 input 里的 system
        # 消息, 落到 capability 指令之后 —— 身份定位出现在各域注意事项之后.
        instructions=_SYSTEM + build_schema_docs(),
        retries=_AGENT_RETRIES,
        toolsets=[build_explore_toolset()],
        capabilities=[ToolNameAlias(), build_tool_schema_capability(), *build_capabilities()],
    )
