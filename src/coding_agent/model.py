import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import Any, NoReturn, Protocol

import httpx

from coding_agent.errors import (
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

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class Model(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResponse: ...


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

    async def complete(self, request: ModelRequest) -> ModelResponse:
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

            self._raise_non_retryable(response.status_code)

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
    def _raise_non_retryable(status_code: int) -> NoReturn:
        if status_code in {401, 403}:
            raise ModelAuthenticationError(f"模型鉴权失败: HTTP {status_code}")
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
