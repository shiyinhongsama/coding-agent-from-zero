import asyncio
import json

import httpx
import pytest

from coding_agent.errors import (
    ContextOverflowError,
    ModelAuthenticationError,
    ModelError,
    ModelRequestError,
    ModelResponseError,
)
from coding_agent.messages import Message, ModelRequest, ModelResponse, ToolCall
from coding_agent.model import OpenAICompatibleModel
from coding_agent.permissions import ToolAccess
from coding_agent.tools import ToolDefinition


def complete(
    model: OpenAICompatibleModel,
    request: ModelRequest,
) -> ModelResponse:
    return asyncio.run(model.complete(request))


async def no_sleep(seconds: float) -> None:
    pass


def make_request() -> ModelRequest:
    return ModelRequest(
        messages=(Message(role="user", content="Say OK"),),
        model="test-model",
        max_tokens=32,
    )


def test_context_length_400_has_dedicated_error_without_body_or_retry() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "context_length_exceeded",
                    "message": "too long",
                }
            },
        )

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, max_retries=3, sleep=no_sleep)

    with pytest.raises(ContextOverflowError, match="HTTP 400") as caught:
        complete(model, make_request())

    assert calls == 1
    assert "too long" not in str(caught.value)


def test_other_400_error_codes_remain_generic_request_errors() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"code": "invalid_schema", "message": "bad tools"}},
        )

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, sleep=no_sleep)

    with pytest.raises(ModelRequestError) as caught:
        complete(model, make_request())

    assert not isinstance(caught.value, ContextOverflowError)
    assert "bad tools" not in str(caught.value)


def success_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "test-model",
            "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 1},
        },
    )


def test_complete_normalizes_openai_compatible_response() -> None:
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return success_response(request)

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client)

    response = complete(model, make_request())

    assert response.content == "OK"
    assert response.model == "test-model"
    assert response.stop_reason == "stop"
    assert response.usage is not None
    assert response.usage.prompt_tokens == 4
    assert str(captured[0].url) == "https://example.test/v1/chat/completions"
    payload = json.loads(captured[0].content)
    assert payload == {
        "model": "test-model",
        "messages": [{"role": "user", "content": "Say OK"}],
        "max_tokens": 32,
    }


@pytest.mark.parametrize("status", [401, 403])
def test_authentication_failure_is_not_retried(status: int) -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"error": "secret provider payload"})

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, sleep=no_sleep)

    with pytest.raises(ModelAuthenticationError) as caught:
        complete(model, make_request())

    assert calls == 1
    assert "secret provider payload" not in str(caught.value)


def test_bad_request_is_not_retried() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": "bad request"})

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, sleep=no_sleep)

    with pytest.raises(ModelRequestError, match="HTTP 400"):
        complete(model, make_request())

    assert calls == 1


def test_rate_limit_honors_retry_after_then_succeeds() -> None:
    calls = 0
    sleeps: list[float] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "2.5"})
        return success_response(request)

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(
        client=client,
        max_retries=1,
        sleep=record_sleep,
        jitter=lambda: 0.0,
    )

    assert complete(model, make_request()).content == "OK"
    assert calls == 2
    assert sleeps == [2.5]


def test_transport_failure_is_retried() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("offline", request=request)
        return success_response(request)

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(
        client=client,
        max_retries=1,
        sleep=no_sleep,
        jitter=lambda: 0.0,
    )

    assert complete(model, make_request()).content == "OK"
    assert calls == 2


def test_empty_response_is_retried() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": ""}}]},
            )
        return success_response(request)

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(
        client=client,
        max_retries=1,
        sleep=no_sleep,
        jitter=lambda: 0.0,
    )

    assert complete(model, make_request()).content == "OK"
    assert calls == 2


def test_malformed_response_is_not_retried() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"not-json")

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, sleep=no_sleep)

    with pytest.raises(ModelResponseError, match="JSON"):
        complete(model, make_request())

    assert calls == 1


def test_retry_budget_is_bounded_and_error_hides_response_body() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, text="private provider diagnostics")

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(
        client=client,
        max_retries=1,
        sleep=no_sleep,
        jitter=lambda: 0.0,
    )

    with pytest.raises(ModelError) as caught:
        complete(model, make_request())

    assert calls == 2
    assert "private provider diagnostics" not in str(caught.value)


def test_complete_encodes_tool_definitions_and_message_links() -> None:
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return success_response(request)

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client)
    call = ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}')
    request = ModelRequest(
        messages=(
            Message(role="assistant", content="", tool_calls=(call,)),
            Message(role="tool", content="result", tool_call_id="call-1"),
        ),
        model="test-model",
        tools=(
            ToolDefinition(
                name="shell",
                description="Run a command",
                parameters={"type": "object"},
                access=ToolAccess.SHELL,
            ),
        ),
    )

    complete(model, request)

    payload = json.loads(captured[0].content)
    assert payload["messages"] == [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {
                        "name": "shell",
                        "arguments": '{"command":"pwd"}',
                    },
                }
            ],
        },
        {"role": "tool", "content": "result", "tool_call_id": "call-1"},
    ]
    assert payload["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "shell",
                "description": "Run a command",
                "parameters": {"type": "object"},
            },
        }
    ]


def test_complete_decodes_tool_call_with_null_content() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "test-model",
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": "shell",
                                        "arguments": "not-json-is-preserved",
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
            },
        )

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    response = complete(OpenAICompatibleModel(client=client), make_request())

    assert response.content == ""
    assert response.tool_calls == (
        ToolCall(
            id="call-1",
            name="shell",
            arguments="not-json-is-preserved",
        ),
    )


@pytest.mark.parametrize(
    "tool_calls",
    [
        [{"id": "call-1", "function": {"name": "shell"}}],
        [{"id": "call-1", "function": {"name": "shell", "arguments": {}}}],
        [
            {"id": "same", "function": {"name": "a", "arguments": "{}"}},
            {"id": "same", "function": {"name": "b", "arguments": "{}"}},
        ],
    ],
)
def test_malformed_tool_calls_are_not_retried(tool_calls: list[object]) -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "ignored", "tool_calls": tool_calls}}
                ]
            },
        )

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, sleep=no_sleep)
    with pytest.raises(ModelResponseError):
        complete(model, make_request())
    assert calls == 1


def test_cancelling_in_flight_request_propagates_without_retry() -> None:
    async def scenario() -> None:
        request_started = asyncio.Event()
        release_request = asyncio.Event()
        calls = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            request_started.set()
            await release_request.wait()
            return success_response(request)

        async with httpx.AsyncClient(
            base_url="https://example.test/v1/",
            transport=httpx.MockTransport(handler),
        ) as client:
            model = OpenAICompatibleModel(client=client, max_retries=3)
            task = asyncio.create_task(model.complete(make_request()))
            await asyncio.wait_for(request_started.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert calls == 1

    asyncio.run(scenario())


def test_cancelling_retry_sleep_does_not_issue_second_request() -> None:
    async def scenario() -> None:
        sleep_started = asyncio.Event()
        release_sleep = asyncio.Event()
        calls = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(429, headers={"Retry-After": "10"})

        async def sleep(seconds: float) -> None:
            assert seconds == 10.0
            sleep_started.set()
            await release_sleep.wait()

        async with httpx.AsyncClient(
            base_url="https://example.test/v1/",
            transport=httpx.MockTransport(handler),
        ) as client:
            model = OpenAICompatibleModel(
                client=client,
                max_retries=3,
                sleep=sleep,
                jitter=lambda: 0.0,
            )
            task = asyncio.create_task(model.complete(make_request()))
            await asyncio.wait_for(sleep_started.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert calls == 1

    asyncio.run(scenario())
