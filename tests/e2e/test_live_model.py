import asyncio
import json
import os

import httpx
import pytest

from coding_agent.messages import Message, ModelRequest
from coding_agent.model import (
    ModelStreamDone,
    ModelStreamText,
    OpenAICompatibleModel,
)
from coding_agent.permissions import ToolAccess
from coding_agent.tools import ToolDefinition

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("CODING_AGENT_RUN_LIVE_TESTS") != "1",
        reason="设置 CODING_AGENT_RUN_LIVE_TESTS=1 后才访问真实模型",
    ),
]


def _live_settings() -> tuple[str, str, str]:
    api_key = os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("OPENAI_API_KEY")
    assert api_key, "live 测试需要 DEEPSEEK_API_KEY 或 OPENAI_API_KEY"
    if os.environ.get("DEEPSEEK_API_KEY"):
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.deepseek.com")
        model_name = os.environ.get("OPENAI_MODEL", "deepseek-flash")
    else:
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1/")
        model_name = os.environ.get("OPENAI_MODEL", "")
        assert model_name, "使用 OPENAI_API_KEY 时需要 OPENAI_MODEL"
    return api_key, base_url, model_name


async def _complete(request_messages: tuple[Message, ...], **overrides: object):
    api_key, base_url, model_name = _live_settings()
    request = ModelRequest(
        messages=request_messages,
        model=model_name,
        max_tokens=256,
        **overrides,
    )
    async with httpx.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=60.0,
    ) as client:
        model = OpenAICompatibleModel(client=client, max_retries=1)
        return await model.complete(request)


def test_live_model_returns_normalized_content() -> None:
    response = asyncio.run(_complete((Message(role="user", content="Reply with OK."),)))

    assert response.content.strip()
    assert response.model


def test_live_model_returns_normalized_tool_call_without_execution() -> None:
    shell = ToolDefinition(
        name="shell",
        description="Execute one shell command in the current workspace.",
        parameters={
            "type": "object",
            "properties": {"command": {"type": "string", "minLength": 1}},
            "required": ["command"],
            "additionalProperties": False,
        },
        access=ToolAccess.SHELL,
    )
    response = asyncio.run(
        _complete(
            (
                Message(
                    role="user",
                    content=(
                        "Call the shell tool exactly once with a harmless read-only "
                        "command that prints the current working directory. "
                        "Do not answer with plain text."
                    ),
                ),
            ),
            tools=(shell,),
        )
    )

    assert len(response.tool_calls) == 1
    call = response.tool_calls[0]
    assert call.id
    assert call.name == "shell"
    arguments = json.loads(call.arguments)
    assert set(arguments) == {"command"}
    assert isinstance(arguments["command"], str)
    assert arguments["command"].strip()


async def _stream(request_messages: tuple[Message, ...], **overrides: object):
    api_key, base_url, model_name = _live_settings()
    request = ModelRequest(
        messages=request_messages,
        model=model_name,
        max_tokens=256,
        **overrides,
    )
    async with httpx.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=60.0,
    ) as client:
        model = OpenAICompatibleModel(client=client, max_retries=1)
        return [event async for event in model.stream(request)]


def test_live_stream_returns_incremental_text_and_matching_done() -> None:
    events = asyncio.run(
        _stream((Message(role="user", content="Reply with a short greeting."),))
    )
    assert isinstance(events[-1], ModelStreamDone)
    fragments = [event.text for event in events if isinstance(event, ModelStreamText)]
    assert fragments
    assert "".join(fragments) == events[-1].response.content
    assert events[-1].response.content.strip()


def test_live_stream_returns_tool_call_without_execution() -> None:
    shell = ToolDefinition(
        name="shell",
        description="Execute one shell command in the current workspace.",
        parameters={
            "type": "object",
            "properties": {"command": {"type": "string", "minLength": 1}},
            "required": ["command"],
            "additionalProperties": False,
        },
        access=ToolAccess.SHELL,
    )
    events = asyncio.run(
        _stream(
            (
                Message(
                    role="user",
                    content=(
                        "Call the shell tool exactly once with a harmless read-only "
                        "command that prints the current working directory. "
                        "Do not answer with plain text."
                    ),
                ),
            ),
            tools=(shell,),
        )
    )
    assert isinstance(events[-1], ModelStreamDone)
    response = events[-1].response
    assert len(response.tool_calls) == 1
    call = response.tool_calls[0]
    assert call.id
    assert call.name == "shell"
    arguments = json.loads(call.arguments)
    assert set(arguments) == {"command"}
    assert isinstance(arguments["command"], str)
    assert arguments["command"].strip()
