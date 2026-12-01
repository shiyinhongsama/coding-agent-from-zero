import json

import httpx
import pytest

from coding_agent.errors import (
    ModelAuthenticationError,
    ModelError,
    ModelRequestError,
    ModelResponseError,
)
from coding_agent.messages import Message, ModelRequest, ToolCall
from coding_agent.model import OpenAICompatibleModel
from coding_agent.tools import ToolDefinition


def make_request() -> ModelRequest:
    return ModelRequest(
        messages=(Message(role="user", content="Say OK"),),
        model="test-model",
        max_tokens=32,
    )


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

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return success_response(request)

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client)

    response = model.complete(make_request())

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

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"error": "secret provider payload"})

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, sleep=lambda _: None)

    with pytest.raises(ModelAuthenticationError) as caught:
        model.complete(make_request())

    assert calls == 1
    assert "secret provider payload" not in str(caught.value)


def test_bad_request_is_not_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": "bad request"})

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, sleep=lambda _: None)

    with pytest.raises(ModelRequestError, match="HTTP 400"):
        model.complete(make_request())

    assert calls == 1


def test_rate_limit_honors_retry_after_then_succeeds() -> None:
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "2.5"})
        return success_response(request)

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(
        client=client,
        max_retries=1,
        sleep=sleeps.append,
        jitter=lambda: 0.0,
    )

    assert model.complete(make_request()).content == "OK"
    assert calls == 2
    assert sleeps == [2.5]


def test_transport_failure_is_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("offline", request=request)
        return success_response(request)

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(
        client=client,
        max_retries=1,
        sleep=lambda _: None,
        jitter=lambda: 0.0,
    )

    assert model.complete(make_request()).content == "OK"
    assert calls == 2


def test_empty_response_is_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": ""}}]},
            )
        return success_response(request)

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(
        client=client,
        max_retries=1,
        sleep=lambda _: None,
        jitter=lambda: 0.0,
    )

    assert model.complete(make_request()).content == "OK"
    assert calls == 2


def test_malformed_response_is_not_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"not-json")

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, sleep=lambda _: None)

    with pytest.raises(ModelResponseError, match="JSON"):
        model.complete(make_request())

    assert calls == 1


def test_retry_budget_is_bounded_and_error_hides_response_body() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, text="private provider diagnostics")

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(
        client=client,
        max_retries=1,
        sleep=lambda _: None,
        jitter=lambda: 0.0,
    )

    with pytest.raises(ModelError) as caught:
        model.complete(make_request())

    assert calls == 2
    assert "private provider diagnostics" not in str(caught.value)


def test_complete_encodes_tool_definitions_and_message_links() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return success_response(request)

    client = httpx.Client(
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
            ),
        ),
    )

    model.complete(request)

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
    def handler(request: httpx.Request) -> httpx.Response:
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

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    response = OpenAICompatibleModel(client=client).complete(make_request())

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

    def handler(request: httpx.Request) -> httpx.Response:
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

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, sleep=lambda _: None)
    with pytest.raises(ModelResponseError):
        model.complete(make_request())
    assert calls == 1
