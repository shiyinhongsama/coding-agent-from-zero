import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest

from coding_agent.errors import (
    ContextOverflowError,
    ModelAuthenticationError,
    ModelError,
    ModelRequestError,
    ModelResponseError,
)
from coding_agent.messages import Message, ModelRequest
from coding_agent.model import (
    ModelStreamDone,
    ModelStreamText,
    OpenAICompatibleModel,
)


def request() -> ModelRequest:
    return ModelRequest(
        messages=(Message(role="user", content="Say OK"),),
        model="test-model",
        max_tokens=32,
    )


def collect(model: OpenAICompatibleModel) -> list[object]:
    async def run() -> list[object]:
        return [event async for event in model.stream(request())]

    return asyncio.run(run())


def success_payload(text: str = "OK") -> bytes:
    return (
        b'data: {"model":"test-model","choices":[{"delta":{"content":"'
        + text.encode()
        + b'"}}]}\n\n'
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        b"data: [DONE]\n\n"
    )


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )


def test_stream_context_length_400_has_dedicated_error_before_any_event() -> None:
    request_count = 0
    sleeps: list[float] = []

    def handler(http_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "context_length_exceeded",
                    "message": "too long",
                }
            },
        )

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = OpenAICompatibleModel(
        client=client_for(handler), max_retries=3, sleep=sleep
    )

    async def run() -> list[object]:
        events: list[object] = []
        with pytest.raises(ContextOverflowError, match="HTTP 400") as caught:
            async for event in model.stream(request()):
                events.append(event)
        assert "too long" not in str(caught.value)
        return events

    assert asyncio.run(run()) == []
    assert request_count == 1
    assert sleeps == []


class ChunkedStream(httpx.AsyncByteStream):
    def __init__(
        self,
        chunks: list[bytes],
        error: httpx.TransportError | None = None,
    ) -> None:
        self._chunks = chunks
        self._error = error

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk
        if self._error is not None:
            raise self._error


def test_stream_uses_http_sse_and_yields_text_before_final_response() -> None:
    captured: list[httpx.Request] = []
    payload = (
        b'data: {"model":"test-model","choices":[{"delta":{"content":"O"}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":"K"},"finish_reason":"stop"}]}\n\n'
        b"data: [DONE]\n\n"
    )

    def handler(http_request: httpx.Request) -> httpx.Response:
        captured.append(http_request)
        return httpx.Response(200, content=payload)

    events = collect(OpenAICompatibleModel(client=client_for(handler)))

    assert isinstance(events[0], ModelStreamText)
    assert events[0].text == "O"
    assert isinstance(events[1], ModelStreamText)
    assert events[1].text == "K"
    assert isinstance(events[-1], ModelStreamDone)
    assert events[-1].response.content == "OK"
    assert len(captured) == 1
    assert json.loads(captured[0].content)["stream"] is True


def test_stream_and_complete_produce_equivalent_final_response() -> None:
    body = {
        "model": "actual-model",
        "choices": [
            {
                "message": {
                    "content": "working",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": '{"path":"a.txt"}',
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3},
    }
    stream_body = (
        b'data: {"model":"actual-model","choices":[{"delta":{"content":"work"}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":"ing","tool_calls":'
        b'[{"index":0,"id":"call-1","type":"function","function":'
        b'{"name":"read_file","arguments":"{\\"path\\":"}}]}}]}\n\n'
        b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":'
        b'{"arguments":"\\"a.txt\\"}"}}]},"finish_reason":"tool_calls"}]}\n\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":3}}\n\n'
        b"data: [DONE]\n\n"
    )

    def handler(http_request: httpx.Request) -> httpx.Response:
        if json.loads(http_request.content).get("stream"):
            return httpx.Response(200, content=stream_body)
        return httpx.Response(200, json=body)

    async def run():
        model = OpenAICompatibleModel(client=client_for(handler))
        complete_response = await model.complete(request())
        events = [event async for event in model.stream(request())]
        return complete_response, events

    complete_response, events = asyncio.run(run())
    assert isinstance(events[-1], ModelStreamDone)
    assert events[-1].response == complete_response


def test_transport_failure_after_text_is_not_retried() -> None:
    request_count = 0
    sleeps: list[float] = []
    first_frame = b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'

    def handler(http_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(
            200,
            stream=ChunkedStream(
                [first_frame],
                error=httpx.ReadError("broken stream", request=http_request),
            ),
        )

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = OpenAICompatibleModel(
        client=client_for(handler), max_retries=3, sleep=sleep
    )

    async def run() -> list[object]:
        events: list[object] = []
        with pytest.raises(ModelError):
            async for event in model.stream(request()):
                events.append(event)
        return events

    events = asyncio.run(run())
    assert len(events) == 1
    assert isinstance(events[0], ModelStreamText)
    assert events[0].text == "partial"
    assert request_count == 1
    assert sleeps == []


def test_connect_failure_before_bytes_is_retried() -> None:
    request_count = 0
    sleeps: list[float] = []

    def handler(http_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        if request_count == 1:
            raise httpx.ConnectError("offline", request=http_request)
        return httpx.Response(200, content=success_payload())

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = OpenAICompatibleModel(
        client=client_for(handler), max_retries=1, sleep=sleep, jitter=lambda: 0.0
    )
    events = collect(model)
    assert isinstance(events[-1], ModelStreamDone)
    assert events[-1].response.content == "OK"
    assert request_count == 2
    assert len(sleeps) == 1


def test_transport_failure_after_tool_fragment_is_not_retried() -> None:
    request_count = 0
    sleeps: list[float] = []
    tool_frame = (
        b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call-1",'
        b'"function":{"name":"shell","arguments":"{\\"command\\":"}}]}}]}\n\n'
    )

    def handler(http_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(
            200,
            stream=ChunkedStream(
                [tool_frame],
                error=httpx.ReadError("broken stream", request=http_request),
            ),
        )

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = OpenAICompatibleModel(
        client=client_for(handler), max_retries=3, sleep=sleep
    )

    async def run() -> list[object]:
        events: list[object] = []
        with pytest.raises(ModelError):
            async for event in model.stream(request()):
                events.append(event)
        return events

    assert asyncio.run(run()) == []
    assert request_count == 1
    assert sleeps == []


def test_empty_stream_retries_without_mixing_attempt_metadata() -> None:
    request_count = 0
    sleeps: list[float] = []
    empty = (
        b'data: {"model":"stale-model","choices":[],"usage":'
        b'{"prompt_tokens":99,"completion_tokens":99}}\n\ndata: [DONE]\n\n'
    )

    def handler(http_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        if request_count == 1:
            return httpx.Response(200, content=empty)
        return httpx.Response(200, content=success_payload())

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = OpenAICompatibleModel(
        client=client_for(handler), max_retries=1, sleep=sleep, jitter=lambda: 0.0
    )
    events = collect(model)
    assert isinstance(events[-1], ModelStreamDone)
    assert events[-1].response.model == "test-model"
    assert events[-1].response.usage is None
    assert request_count == 2
    assert len(sleeps) == 1


@pytest.mark.parametrize(
    "payload",
    [
        b"data: not-json\n\n",
        b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n',
    ],
)
def test_protocol_failures_are_not_retried(payload: bytes) -> None:
    request_count = 0
    sleeps: list[float] = []

    def handler(http_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(200, content=payload)

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = OpenAICompatibleModel(
        client=client_for(handler), max_retries=3, sleep=sleep
    )
    with pytest.raises(ModelResponseError):
        collect(model)
    assert request_count == 1
    assert sleeps == []


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retryable_statuses_honor_retry_after(status: int) -> None:
    request_count = 0
    sleeps: list[float] = []

    def handler(http_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        if request_count == 1:
            return httpx.Response(status, headers={"Retry-After": "1.25"})
        return httpx.Response(200, content=success_payload())

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = OpenAICompatibleModel(
        client=client_for(handler), max_retries=1, sleep=sleep, jitter=lambda: 0.0
    )
    events = collect(model)
    assert isinstance(events[-1], ModelStreamDone)
    assert request_count == 2
    assert sleeps == [1.25]


@pytest.mark.parametrize(
    ("status", "error_type"),
    [(400, ModelRequestError), (401, ModelAuthenticationError)],
)
def test_non_retryable_statuses_fail_immediately(
    status: int, error_type: type[Exception]
) -> None:
    request_count = 0
    sleeps: list[float] = []

    def handler(http_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(status)

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = OpenAICompatibleModel(
        client=client_for(handler), max_retries=3, sleep=sleep
    )
    with pytest.raises(error_type):
        collect(model)
    assert request_count == 1
    assert sleeps == []


def test_cancellation_closes_response_context_without_retry() -> None:
    async def run() -> None:
        first_text = asyncio.Event()
        closed = asyncio.Event()
        request_count = 0

        class BlockingStream(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                try:
                    yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
                    await asyncio.Event().wait()
                finally:
                    closed.set()

        def handler(http_request: httpx.Request) -> httpx.Response:
            nonlocal request_count
            request_count += 1
            return httpx.Response(200, stream=BlockingStream())

        model = OpenAICompatibleModel(client=client_for(handler), max_retries=3)

        async def collect_async() -> None:
            async for event in model.stream(request()):
                assert isinstance(event, ModelStreamText)
                first_text.set()

        task = asyncio.create_task(collect_async())
        await asyncio.wait_for(first_text.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(closed.wait(), timeout=1)
        assert request_count == 1

    asyncio.run(run())


def test_cancellation_during_backoff_does_not_retry() -> None:
    async def run() -> None:
        sleep_started = asyncio.Event()
        request_count = 0
        sleeps: list[float] = []

        def handler(http_request: httpx.Request) -> httpx.Response:
            nonlocal request_count
            request_count += 1
            return httpx.Response(429, headers={"Retry-After": "60"})

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            sleep_started.set()
            await asyncio.Event().wait()

        model = OpenAICompatibleModel(
            client=client_for(handler), max_retries=3, sleep=sleep
        )

        async def collect_async() -> None:
            async for _ in model.stream(request()):
                pass

        task = asyncio.create_task(collect_async())
        await asyncio.wait_for(sleep_started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert request_count == 1
        assert sleeps == [60.0]

    asyncio.run(run())
