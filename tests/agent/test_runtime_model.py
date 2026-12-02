"""Agent 运行时装配与 model_settings 测试. 协议映射在 tests/llm/test_model.py."""

from __future__ import annotations

import pytest

from amane.agent.runtime import build_agent, parse_session_thinking, resolve_model_settings
from amane.config import AgentThinkingMode, LLMEndpoint

RETRY = {"retry_initial_s": 1.0, "retry_max_s": 60.0}


@pytest.mark.parametrize(
    "endpoint",
    [
        LLMEndpoint(api_key=None),
        LLMEndpoint(api_key=""),
    ],
)
def test_build_agent_returns_none_without_api_key(endpoint: LLMEndpoint) -> None:
    assert build_agent(endpoint, **RETRY) is None


def test_build_agent_ignores_legacy_enabled_field() -> None:
    """`enabled` 已从配置移除; 遗留字段不该影响装配."""
    endpoint = LLMEndpoint(api_key="test-key")
    assert build_agent(endpoint, **RETRY) is not None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("medium", AgentThinkingMode.MEDIUM),
        ("off", AgentThinkingMode.OFF),
        ("nope", None),
        (1, None),
    ],
)
def test_parse_session_thinking(raw: object, expected: AgentThinkingMode | None) -> None:
    assert parse_session_thinking(raw) is expected


@pytest.mark.parametrize(
    ("global_thinking", "session_thinking", "expected_thinking"),
    [
        (None, None, None),
        (AgentThinkingMode.LOW, None, "low"),
        (AgentThinkingMode.LOW, AgentThinkingMode.HIGH, "high"),
        (AgentThinkingMode.MEDIUM, AgentThinkingMode.OFF, False),
        (None, AgentThinkingMode.MINIMAL, "minimal"),
    ],
)
def test_resolve_model_settings(
    global_thinking: AgentThinkingMode | None,
    session_thinking: AgentThinkingMode | None,
    expected_thinking: object | None,
) -> None:
    endpoint = LLMEndpoint(thinking=global_thinking, max_tokens=65_536)
    settings = resolve_model_settings(endpoint, session_thinking=session_thinking)
    assert settings.get("max_tokens") == 65_536
    if expected_thinking is None:
        assert "thinking" not in settings
    else:
        assert settings.get("thinking") == expected_thinking
