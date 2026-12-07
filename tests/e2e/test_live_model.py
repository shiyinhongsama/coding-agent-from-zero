import asyncio
import json
import os

import httpx
import pytest

from coding_agent.agent import Agent, AgentConfig
from coding_agent.context_budget import ContextBudget, estimate_request
from coding_agent.messages import Message, ModelRequest, ModelResponse
from coding_agent.model import (
    ModelStreamDone,
    ModelStreamText,
    OpenAICompatibleModel,
)
from coding_agent.permissions import ToolAccess
from coding_agent.sessions import JsonlSessionStore
from coding_agent.tools import ToolDefinition, ToolRegistry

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


def test_live_threshold_compaction_preserves_raw_history(tmp_path) -> None:
    class RecordingModel:
        def __init__(self, model: OpenAICompatibleModel) -> None:
            self._model = model
            self.requests: list[ModelRequest] = []

        async def complete(self, request: ModelRequest) -> ModelResponse:
            self.requests.append(request)
            return await self._model.complete(request)

    async def run() -> None:
        api_key, base_url, model_name = _live_settings()
        async with httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=120.0,
        ) as client:
            model = RecordingModel(OpenAICompatibleModel(client=client, max_retries=1))
            session = JsonlSessionStore(tmp_path / "sessions").create(tmp_path)
            with session:
                first = Agent(
                    model=model,
                    tools=ToolRegistry(),
                    environment="live-test",
                    config=AgentConfig(model=model_name, max_tokens=1600),
                    session=session,
                )
                old = await first.run(
                    "围绕‘上下文压缩’写一段不少于 1100 个汉字、"
                    "不超过 1400 个汉字的连续说明，只输出正文。"
                )
                model.requests.clear()
                budget = ContextBudget(
                    context_window_tokens=1800,
                    safety_margin_tokens=64,
                    keep_recent_tokens=100,
                    summary_max_tokens=192,
                    minimum_savings_tokens=16,
                )
                second = Agent(
                    model=model,
                    tools=ToolRegistry(),
                    environment="live-test",
                    config=AgentConfig(
                        model=model_name,
                        max_tokens=512,
                        context_budget=budget,
                    ),
                    session=session,
                )
                result = await second.run("用一句话说明下一步，不要调用工具")

                records = [
                    json.loads(line)
                    for line in session.path.read_text(encoding="utf-8").splitlines()
                ]
                compactions = [item for item in records if item["kind"] == "compaction"]
                if not compactions:
                    request = model.requests[0]
                    estimated = estimate_request(
                        request.messages[0].content,
                        request.messages[1:],
                        request.tools,
                    )
                    input_budget = budget.input_budget(512)
                    raise AssertionError(
                        "真实旧回答未触发本地阈值压缩："
                        f"estimated={estimated}, input_budget={input_budget}, "
                        f"old_answer_chars={len(old.answer)}"
                    )
                assert len(compactions) == 1
                assert model.requests[0].tools == ()
                assert model.requests[0].max_tokens == 192
                assert len(model.requests) >= 2
                synthetic = model.requests[1].messages[1]
                assert "上下文压缩摘要" in synthetic.content
                assert "上下文压缩" in synthetic.content
                assert model.requests[1].messages[-1].content == (
                    "用一句话说明下一步，不要调用工具"
                )
                assert result.answer.strip()
                assert any(
                    message.content == old.answer for message in session.messages
                )
                assert any(
                    message.content == "用一句话说明下一步，不要调用工具"
                    for message in session.messages
                )

    # 这只触发本地小预算，不断言服务商窗口，也不把普通 400 当作溢出。
    asyncio.run(run())
