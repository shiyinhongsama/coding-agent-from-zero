import asyncio
import json
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, NoReturn, Protocol, runtime_checkable

import httpx

from coding_agent.errors import (
    ContextOverflowError,
    ModelAuthenticationError,
    ModelError,
    ModelRequestError,
    ModelResponseError,
)
from coding_agent.messages import (
    Message,
    ModelRequest,
    ModelResponse,
    ToolCall,
    Usage,
)
from coding_agent.streaming import EmptyStreamError, SSEDecoder, StreamAssembler

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class Model(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResponse: ...


@dataclass(frozen=True, slots=True)
class ModelStreamText:
    text: str

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text:
            raise ValueError("流式文本必须是非空字符串")


@dataclass(frozen=True, slots=True)
class ModelStreamDone:
    response: ModelResponse

    def __post_init__(self) -> None:
        if not isinstance(self.response, ModelResponse):
            raise TypeError("流式结束事件必须包含完整模型响应")


ModelStreamEvent = ModelStreamText | ModelStreamDone


@runtime_checkable
class StreamingModel(Protocol):
    def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]: ...


class _EmptyResponseError(Exception):
    pass


class OpenAICompatibleModel:
    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        max_retries: int = 2,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries 不能为负数")
        self._client = client
        self._max_retries = max_retries
        self._sleep = sleep
        self._jitter = jitter

    def _payload(self, request: ModelRequest, *, stream: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [self._encode_message(message) for message in request.messages],
            "max_tokens": request.max_tokens,
        }
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": dict(tool.parameters),
                    },
                }
                for tool in request.tools
            ]
        if stream:
            payload["stream"] = True
        return payload

    async def complete(self, request: ModelRequest) -> ModelResponse:
        payload = self._payload(request, stream=False)

        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.post("chat/completions", json=payload)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise ModelError(
                        f"模型网络请求在 {attempt + 1} 次尝试后失败"
                    ) from exc
                await self._sleep(self._backoff(attempt, response_headers=None))
                continue

            if response.status_code == 200:
                try:
                    return self._decode(response, request)
                except _EmptyResponseError as exc:
                    if attempt == self._max_retries:
                        raise ModelResponseError("模型持续返回空响应") from exc
                    await self._sleep(self._backoff(attempt, response.headers))
                    continue

            if response.status_code in _RETRYABLE_STATUS:
                if attempt == self._max_retries:
                    raise ModelError(f"模型服务持续不可用: HTTP {response.status_code}")
                await self._sleep(self._backoff(attempt, response.headers))
                continue

            self._raise_non_retryable(response.status_code, response.content)

        raise AssertionError("unreachable")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        payload = self._payload(request, stream=True)
        for attempt in range(self._max_retries + 1):
            decoder = SSEDecoder()
            assembler = StreamAssembler(request_model=request.model)
            try:
                async with self._client.stream(
                    "POST", "chat/completions", json=payload
                ) as response:
                    if response.status_code != 200:
                        if response.status_code in _RETRYABLE_STATUS:
                            if attempt < self._max_retries:
                                await self._sleep(
                                    self._backoff(attempt, response.headers)
                                )
                                continue
                            raise ModelError(
                                f"模型服务持续不可用: HTTP {response.status_code}"
                            )
                        body = await response.aread()
                        self._raise_non_retryable(response.status_code, body)
                    async for chunk in response.aiter_bytes():
                        for data in decoder.feed(chunk):
                            text = assembler.accept(data)
                            if text is not None:
                                yield ModelStreamText(text=text)
                    for data in decoder.finish():
                        text = assembler.accept(data)
                        if text is not None:
                            yield ModelStreamText(text=text)
                    final_response = assembler.finish()
            except EmptyStreamError as exc:
                if attempt == self._max_retries:
                    raise ModelResponseError("模型持续返回空响应") from exc
                await self._sleep(self._backoff(attempt, response.headers))
                continue
            except httpx.TransportError as exc:
                if attempt == self._max_retries or not assembler.retry_safe:
                    raise ModelError("模型流式网络请求失败") from exc
                await self._sleep(self._backoff(attempt, response_headers=None))
                continue
            yield ModelStreamDone(response=final_response)
            return
        raise AssertionError("unreachable")

    @staticmethod
    def _encode_message(message: Message) -> dict[str, Any]:
        encoded: dict[str, Any] = {
            "role": message.role,
            "content": message.content,
        }
        if message.tool_calls:
            encoded["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": call.arguments,
                    },
                }
                for call in message.tool_calls
            ]
        if message.tool_call_id is not None:
            encoded["tool_call_id"] = message.tool_call_id
        return encoded

    @staticmethod
    def _decode_tool_calls(raw_calls: object) -> tuple[ToolCall, ...]:
        if raw_calls is None:
            return ()
        if not isinstance(raw_calls, list):
            raise ModelResponseError("模型响应 tool_calls 必须是数组")

        decoded: list[ToolCall] = []
        ids: set[str] = set()
        for raw_call in raw_calls:
            try:
                if not isinstance(raw_call, dict) or not isinstance(
                    raw_call["function"], dict
                ):
                    raise ModelResponseError("模型响应 tool_call 结构无效")
                function = raw_call["function"]
                call_id = raw_call["id"]
                name = function["name"]
                arguments = function["arguments"]
                if (
                    not isinstance(call_id, str)
                    or not isinstance(name, str)
                    or not isinstance(arguments, str)
                ):
                    raise ModelResponseError("模型响应 tool_call 字段类型无效")
                call = ToolCall(id=call_id, name=name, arguments=arguments)
            except (KeyError, TypeError, ValueError) as exc:
                raise ModelResponseError("模型响应 tool_call 字段无效") from exc
            if call.id in ids:
                raise ModelResponseError("模型响应包含重复的工具调用 id")
            ids.add(call.id)
            decoded.append(call)
        return tuple(decoded)

    @staticmethod
    def _decode(response: httpx.Response, request: ModelRequest) -> ModelResponse:
        try:
            data = response.json()
        except ValueError as exc:
            raise ModelResponseError("模型响应不是有效 JSON") from exc

        try:
            choice = data["choices"][0]
            raw_message = choice["message"]
            if not isinstance(raw_message, dict):
                raise ModelResponseError("模型响应 message 结构无效")
            content = raw_message.get("content")
            tool_calls = OpenAICompatibleModel._decode_tool_calls(
                raw_message.get("tool_calls")
            )
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelResponseError("模型响应缺少 choices/message") from exc

        if content is None:
            content = ""
        if not isinstance(content, str):
            raise ModelResponseError("模型响应 content 必须是字符串或 null")
        if not tool_calls and not content.strip():
            raise _EmptyResponseError("empty model response")

        raw_usage = data.get("usage")
        usage = None
        if raw_usage is not None:
            try:
                usage = Usage(
                    prompt_tokens=int(raw_usage["prompt_tokens"]),
                    completion_tokens=int(raw_usage["completion_tokens"]),
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise ModelResponseError("模型响应 usage 格式无效") from exc

        model = data.get("model", request.model)
        if not isinstance(model, str) or not model.strip():
            raise ModelResponseError("模型响应 model 格式无效")
        stop_reason = choice.get("finish_reason")
        if stop_reason is not None and not isinstance(stop_reason, str):
            raise ModelResponseError("模型响应 finish_reason 格式无效")
        return ModelResponse(
            content=content,
            model=model,
            stop_reason=stop_reason,
            usage=usage,
            tool_calls=tool_calls,
        )

    @staticmethod
    def _raise_non_retryable(status_code: int, content: bytes) -> NoReturn:
        if status_code in {401, 403}:
            raise ModelAuthenticationError(f"模型鉴权失败: HTTP {status_code}")
        if status_code in {400, 413}:
            try:
                payload = json.loads(content)
            except (TypeError, ValueError):
                payload = None
            error = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(error, dict):
                code = error.get("code")
                message = error.get("message")
                if code == "context_length_exceeded" or (
                    isinstance(message, str)
                    and "maximum context length" in message.casefold()
                ):
                    raise ContextOverflowError(
                        f"模型上下文超出窗口: HTTP {status_code}"
                    )
        if 400 <= status_code < 500:
            raise ModelRequestError(f"模型请求无效: HTTP {status_code}")
        raise ModelError(f"模型请求失败: HTTP {status_code}")

    def _backoff(self, attempt: int, response_headers: httpx.Headers | None) -> float:
        if response_headers is not None:
            retry_after = response_headers.get("Retry-After")
            if retry_after is not None:
                try:
                    return min(60.0, max(0.0, float(retry_after)))
                except ValueError:
                    pass
        return min(30.0, 0.25 * (2**attempt) + self._jitter())
