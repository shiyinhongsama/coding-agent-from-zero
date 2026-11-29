import random
import time
from collections.abc import Callable
from typing import NoReturn, Protocol

import httpx

from coding_agent.errors import (
    ModelAuthenticationError,
    ModelError,
    ModelRequestError,
    ModelResponseError,
)
from coding_agent.messages import ModelRequest, ModelResponse, Usage

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class Model(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse: ...


class _EmptyResponseError(Exception):
    pass


class OpenAICompatibleModel:
    def __init__(
        self,
        *,
        client: httpx.Client,
        max_retries: int = 2,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries 不能为负数")
        self._client = client
        self._max_retries = max_retries
        self._sleep = sleep
        self._jitter = jitter

    def complete(self, request: ModelRequest) -> ModelResponse:
        payload = {
            "model": request.model,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ],
            "max_tokens": request.max_tokens,
        }

        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.post("chat/completions", json=payload)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise ModelError(
                        f"模型网络请求在 {attempt + 1} 次尝试后失败"
                    ) from exc
                self._sleep(self._backoff(attempt, response_headers=None))
                continue

            if response.status_code == 200:
                try:
                    return self._decode(response, request)
                except _EmptyResponseError as exc:
                    if attempt == self._max_retries:
                        raise ModelResponseError("模型持续返回空响应") from exc
                    self._sleep(self._backoff(attempt, response.headers))
                    continue

            if response.status_code in _RETRYABLE_STATUS:
                if attempt == self._max_retries:
                    raise ModelError(f"模型服务持续不可用: HTTP {response.status_code}")
                self._sleep(self._backoff(attempt, response.headers))
                continue

            self._raise_non_retryable(response.status_code)

        raise AssertionError("unreachable")

    @staticmethod
    def _decode(response: httpx.Response, request: ModelRequest) -> ModelResponse:
        try:
            data = response.json()
        except ValueError as exc:
            raise ModelResponseError("模型响应不是有效 JSON") from exc

        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelResponseError("模型响应缺少 choices/message/content") from exc

        if not isinstance(content, str):
            raise ModelResponseError("M1 只支持字符串 message.content")
        if not content.strip():
            raise _EmptyResponseError("empty model content")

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
