# M1 最小闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用 Python 3.12+ 和 uv 构建一个不依赖 Agent 框架、可通过 Fake Model 离线验证的最小 Shell Agent，并同步交付对应中文书籍章节。

**Architecture:** M1 使用同步代码、线性消息列表和显式 Agent 循环。模型每次返回一个 Bash fenced code block 作为命令，或返回不含 Bash block 的最终文本；Core 负责循环和限制，ShellExecutor 负责子进程，CLI 负责环境配置与终端输出。OpenAI-compatible Chat Completions 是首个模型协议，供应商字典不进入 Agent Loop。

**Tech Stack:** Python 3.12+、uv、httpx、pytest、Ruff、Zensical、GitHub Actions。

## Global Constraints

- 工作名称为 `coding-agent`，导入包为 `coding_agent`，技术基线为 Python 3.12+、uv、pytest、Ruff。
- 不使用 LangChain、Agents SDK 或其他现成 Agent 框架实现核心循环。
- M1 只实现模型 API、消息、最小 Shell Agent、限制与异常、Fake Model 测试及对应书籍内容。
- 不提前创建 M2–M7 的 Tool Calling、文件工具、权限矩阵、完整会话树、扩展、MCP、子 Agent、ACP、SSH 或空架构目录。
- Core 不打印终端、不读取键盘；CLI 是唯一处理终端 I/O 的模块。
- 使用同步代码和线性 `Message` 列表；异步事件模型、JSONL 会话树和恢复机制留到 M3。
- Shell 工作目录不是沙箱。M1 只在用户显式传入 `--allow-shell` 后执行模型生成的命令。
- Windows 使用 PowerShell，POSIX 使用 `/bin/sh`；测试不得假设 Bash 存在。
- 子进程使用显式环境白名单，不把 `OPENAI_API_KEY` 等秘密遗传给模型生成的命令。
- 普通测试全部离线；真实 API 测试标记为 `live` 且默认跳过。
- 所有命令通过 `uv run` 执行；提交 `uv.lock`，不提交 `.venv`、缓存、密钥和构建产物。
- 当前仓库未初始化 Git。除非用户另行明确授权，不执行 Git 初始化、提交、推送或其他 Git 写操作；以下检查点均不包含 commit。
- 书籍与代码同步交付；只有实际运行成功的命令才能记录为通过。

## File Map

| 文件 | 职责 |
| --- | --- |
| `pyproject.toml`、`uv.lock` | uv 项目、依赖、脚本入口、pytest 与 Ruff 配置 |
| `src/coding_agent/messages.py` | 供应商无关的消息、请求、响应和用量数据 |
| `src/coding_agent/errors.py` | 可分类处理的公开异常 |
| `src/coding_agent/model.py` | Model 协议、OpenAI-compatible 适配器与有限重试 |
| `src/coding_agent/protocol.py` | 将模型文本解析为命令或最终回答 |
| `src/coding_agent/executor.py` | 跨平台 Shell 子进程、环境白名单、超时和输出截断 |
| `src/coding_agent/agent.py` | 线性消息历史、Agent 循环、步数／时间／连续错误限制 |
| `src/coding_agent/cli.py`、`__main__.py` | 参数、环境变量、显式 Shell 授权和终端输出 |
| `tests/conftest.py` | 可编排的 Fake Model |
| `tests/unit/` | 消息、模型、协议、执行器、循环和 CLI 离线测试 |
| `tests/e2e/test_live_model.py` | 显式启用的真实模型冒烟测试 |
| `book/index.md`、`book/foundations/01-minimal-agent-loop.md` | 中文书籍首页与 M1 章节 |
| `zensical.toml` | 书籍站点配置 |
| `.github/workflows/ci.yml` | Ubuntu／Windows 离线测试、Ruff 和书籍构建 |

## M1 协议与边界

模型响应采用一个有意识保持简单的教学协议：

- 含且仅含一个完整的 ` ```bash ` fenced block：执行 block 内命令。
- 不含 Bash block 且文本非空：把全部文本作为最终回答，允许最终回答包含其他语言的代码块。
- 空响应、多个 Bash block、未闭合 Bash block 或空命令：产生可反馈给模型的协议错误。
- 每次只执行一个命令，命令完成后把退出码、stdout、stderr、超时与截断状态作为新的 user observation 写回线性历史。
- 协议错误、非零退出和命令超时计入连续错误；一次成功命令清零。达到上限即终止。
- 模型适配器只对连接／超时、HTTP 429、HTTP 500／502／503／504 和空响应有限重试；鉴权、无效请求和畸形响应不无意义重试。
- M1 的总时间限制在模型调用之间检查，并用剩余时间约束命令；模型网络调用自身由 httpx timeout 约束。异步取消与完整进程树清理由 M3 处理。

---

### Task 1: 建立可运行的 uv 项目与质量工具

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `src/coding_agent/__init__.py`
- Create: `tests/unit/test_smoke.py`
- Generate: `uv.lock`

**Interfaces:**
- Consumes: 无。
- Produces: `coding_agent.__version__ == "0.1.0"`；后续任务使用 `uv run pytest`、`uv run ruff` 和已安装的 httpx。

- [ ] **Step 1: 写入项目配置、空包和第一个失败测试**

写入 `pyproject.toml`：

```toml
[project]
name = "coding-agent"
version = "0.1.0"
description = "Build a coding agent from zero, in Python."
requires-python = ">=3.12"
dependencies = []

[project.scripts]
coding-agent = "coding_agent.cli:main"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[dependency-groups]
dev = []

[tool.hatch.build.targets.wheel]
packages = ["src/coding_agent"]

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-ra"
markers = [
  "live: requires a real model API and is skipped by default",
]

[tool.ruff]
target-version = "py312"
line-length = 88
src = ["src", "tests"]

[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP", "SIM"]
```

写入 `.gitignore`：

```gitignore
.venv/
__pycache__/
*.py[cod]
.pytest_cache/
.ruff_cache/
.coverage
htmlcov/
site/
.env
.env.*
!.env.example
*.log
```

写入空的 `src/coding_agent/__init__.py`：

```python
```

写入 `tests/unit/test_smoke.py`：

```python
import coding_agent


def test_version() -> None:
    assert coding_agent.__version__ == "0.1.0"
```

- [ ] **Step 2: 安装依赖并确认测试按预期失败**

Run:

```bash
uv add httpx
uv add --dev pytest ruff zensical
uv sync
uv run pytest tests/unit/test_smoke.py -v
```

Expected: 环境同步成功；测试 FAIL，因为空包没有 `__version__`。不要通过删除测试绕过失败。

- [ ] **Step 3: 添加最小包元数据**

将 `src/coding_agent/__init__.py` 完整改为：

```python
"""A coding agent built incrementally alongside an open book."""

__version__ = "0.1.0"
```

- [ ] **Step 4: 验证包与格式工具**

Run:

```bash
uv run pytest tests/unit/test_smoke.py -v
uv run ruff check .
uv run ruff format --check .
```

Expected: 测试 PASS；Ruff 两个命令退出码均为 0。若格式检查失败，运行 `uv run ruff format .` 后重新执行本步骤。

---

### Task 2: 定义供应商无关消息与异常分类

**Files:**
- Create: `src/coding_agent/messages.py`
- Create: `src/coding_agent/errors.py`
- Create: `tests/unit/test_messages.py`

**Interfaces:**
- Consumes: Task 1 的包环境。
- Produces: `Message`、`ModelRequest`、`ModelResponse`、`Usage` 和 `AgentError` 子类；后续模型、执行器和 Agent 只使用这些名称。

- [ ] **Step 1: 写消息验证与异常层级的失败测试**

写入 `tests/unit/test_messages.py`：

```python
import pytest

from coding_agent.errors import ConfigurationError, ModelError
from coding_agent.messages import Message, ModelRequest, ModelResponse, Usage


def test_message_is_immutable() -> None:
    message = Message(role="user", content="hello")

    with pytest.raises(AttributeError):
        message.content = "changed"  # type: ignore[misc]


def test_message_rejects_unknown_role() -> None:
    with pytest.raises(ValueError, match="未知消息角色"):
        Message(role="tool", content="not supported in M1")  # type: ignore[arg-type]


def test_request_requires_messages_and_positive_output_limit() -> None:
    with pytest.raises(ValueError, match="至少一条消息"):
        ModelRequest(messages=(), model="test-model", max_tokens=10)

    with pytest.raises(ValueError, match="max_tokens"):
        ModelRequest(
            messages=(Message(role="user", content="hello"),),
            model="test-model",
            max_tokens=0,
        )


def test_response_carries_normalized_usage() -> None:
    response = ModelResponse(
        content="done",
        model="test-model",
        stop_reason="stop",
        usage=Usage(prompt_tokens=3, completion_tokens=2),
    )

    assert response.usage is not None
    assert response.usage.prompt_tokens == 3
    assert response.usage.completion_tokens == 2


def test_usage_rejects_negative_values() -> None:
    with pytest.raises(ValueError, match="不能为负数"):
        Usage(prompt_tokens=-1, completion_tokens=0)


def test_configuration_error_is_an_agent_error_but_not_a_model_error() -> None:
    assert issubclass(ConfigurationError, Exception)
    assert not issubclass(ConfigurationError, ModelError)
```

- [ ] **Step 2: 运行测试并确认模块尚不存在**

Run:

```bash
uv run pytest tests/unit/test_messages.py -v
```

Expected: collection FAIL，提示无法导入 `coding_agent.messages` 或 `coding_agent.errors`。

- [ ] **Step 3: 实现消息数据与异常分类**

写入 `src/coding_agent/messages.py`：

```python
from dataclasses import dataclass
from typing import Literal

Role = Literal["system", "user", "assistant"]
_VALID_ROLES = {"system", "user", "assistant"}


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str

    def __post_init__(self) -> None:
        if self.role not in _VALID_ROLES:
            raise ValueError(f"未知消息角色: {self.role}")
        if not isinstance(self.content, str):
            raise TypeError("消息 content 必须是字符串")


@dataclass(frozen=True, slots=True)
class ModelRequest:
    messages: tuple[Message, ...]
    model: str
    max_tokens: int = 2048

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValueError("模型请求至少需要一条消息")
        if not self.model.strip():
            raise ValueError("model 不能为空")
        if self.max_tokens <= 0:
            raise ValueError("max_tokens 必须大于 0")


@dataclass(frozen=True, slots=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int

    def __post_init__(self) -> None:
        if self.prompt_tokens < 0 or self.completion_tokens < 0:
            raise ValueError("token 用量不能为负数")


@dataclass(frozen=True, slots=True)
class ModelResponse:
    content: str
    model: str
    stop_reason: str | None = None
    usage: Usage | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.content, str):
            raise TypeError("模型响应 content 必须是字符串")
        if not self.model.strip():
            raise ValueError("响应 model 不能为空")
```

写入 `src/coding_agent/errors.py`：

```python
class AgentError(Exception):
    """Base class for expected, user-facing failures."""


class ConfigurationError(AgentError):
    """Invalid CLI, environment, or runtime configuration."""


class ModelError(AgentError):
    """A model request failed without leaking provider payloads."""


class ModelAuthenticationError(ModelError):
    """Authentication or authorization failed."""


class ModelRequestError(ModelError):
    """The provider rejected a non-retryable request."""


class ModelResponseError(ModelError):
    """The provider returned an unusable response."""


class ActionParseError(AgentError):
    """The model did not follow the M1 response protocol."""


class ExecutorError(AgentError):
    """A child process could not be started or managed."""


class AgentLimitError(AgentError):
    """An Agent safety limit stopped the run."""


class StepLimitExceeded(AgentLimitError):
    """The maximum number of model steps was reached."""


class TimeLimitExceeded(AgentLimitError):
    """The wall-clock budget was exhausted."""


class ConsecutiveErrorLimitExceeded(AgentLimitError):
    """The model did not recover within the consecutive-error budget."""
```

- [ ] **Step 4: 验证消息与异常**

Run:

```bash
uv run pytest tests/unit/test_messages.py tests/unit/test_smoke.py -v
uv run ruff check src/coding_agent/messages.py src/coding_agent/errors.py tests/unit/test_messages.py
```

Expected: 全部测试 PASS，Ruff 退出码为 0。

---

### Task 3: 实现 OpenAI-compatible 模型适配器与有限重试

**Files:**
- Create: `src/coding_agent/model.py`
- Create: `tests/unit/test_model.py`
- Create: `tests/conftest.py`

**Interfaces:**
- Consumes: `Message`、`ModelRequest`、`ModelResponse`、`Usage` 和模型异常。
- Produces: `Model.complete(request) -> ModelResponse`；`OpenAICompatibleModel(client, max_retries=2, sleep=time.sleep, jitter=random.random)`；测试用 `FakeModel(responses)`。

- [ ] **Step 1: 写 Fake Model 与模型协议测试**

写入 `tests/conftest.py`：

```python
from collections.abc import Iterable

from coding_agent.messages import ModelRequest, ModelResponse


class FakeModel:
    def __init__(self, responses: Iterable[ModelResponse | Exception]) -> None:
        self._responses = list(responses)
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("FakeModel 没有剩余响应")
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response
```

写入 `tests/unit/test_model.py`：

```python
import json

import httpx
import pytest

from coding_agent.errors import (
    ModelAuthenticationError,
    ModelError,
    ModelRequestError,
    ModelResponseError,
)
from coding_agent.messages import Message, ModelRequest
from coding_agent.model import OpenAICompatibleModel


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
            "choices": [
                {"message": {"content": "OK"}, "finish_reason": "stop"}
            ],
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
```

- [ ] **Step 2: 确认测试因模型模块缺失而失败**

Run:

```bash
uv run pytest tests/unit/test_model.py -v
```

Expected: collection FAIL，提示无法导入 `coding_agent.model`。

- [ ] **Step 3: 实现模型协议、响应归一化和重试**

写入 `src/coding_agent/model.py`：

```python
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
                        raise ModelResponseError(
                            "模型持续返回空响应"
                        ) from exc
                    self._sleep(self._backoff(attempt, response.headers))
                    continue

            if response.status_code in _RETRYABLE_STATUS:
                if attempt == self._max_retries:
                    raise ModelError(
                        f"模型服务持续不可用: HTTP {response.status_code}"
                    )
                self._sleep(self._backoff(attempt, response.headers))
                continue

            self._raise_non_retryable(response.status_code)

        raise AssertionError("unreachable")

    @staticmethod
    def _decode(
        response: httpx.Response, request: ModelRequest
    ) -> ModelResponse:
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
            raise ModelAuthenticationError(
                f"模型鉴权失败: HTTP {status_code}"
            )
        if 400 <= status_code < 500:
            raise ModelRequestError(f"模型请求无效: HTTP {status_code}")
        raise ModelError(f"模型请求失败: HTTP {status_code}")

    def _backoff(
        self, attempt: int, response_headers: httpx.Headers | None
    ) -> float:
        if response_headers is not None:
            retry_after = response_headers.get("Retry-After")
            if retry_after is not None:
                try:
                    return min(60.0, max(0.0, float(retry_after)))
                except ValueError:
                    pass
        return min(30.0, 0.25 * (2**attempt) + self._jitter())
```

- [ ] **Step 4: 验证全部模型分支**

Run:

```bash
uv run pytest tests/unit/test_model.py tests/unit/test_messages.py -v
uv run ruff check src/coding_agent/model.py tests/conftest.py tests/unit/test_model.py
```

Expected: 鉴权和 400 只调用一次；429、网络错误、空响应按预算重试；全部测试 PASS。

---

### Task 4: 实现单动作响应解析器

**Files:**
- Create: `src/coding_agent/protocol.py`
- Create: `tests/unit/test_protocol.py`

**Interfaces:**
- Consumes: `ActionParseError`。
- Produces: `Action(kind, content)` 与 `parse_action(content) -> Action`；`kind` 仅为 `"command"` 或 `"final"`。

- [ ] **Step 1: 写协议边界测试**

写入 `tests/unit/test_protocol.py`：

```python
import pytest

from coding_agent.errors import ActionParseError
from coding_agent.protocol import parse_action


def test_plain_text_is_final_answer() -> None:
    action = parse_action("这是最终回答。\n\n```python\nprint('ok')\n```")

    assert action.kind == "final"
    assert "print('ok')" in action.content


def test_single_bash_block_is_command() -> None:
    action = parse_action("先查看目录。\n\n```bash\npwd\nls\n```")

    assert action.kind == "command"
    assert action.content == "pwd\nls"


def test_crlf_bash_block_is_supported() -> None:
    action = parse_action("```bash\r\necho ok\r\n```")

    assert action.kind == "command"
    assert action.content == "echo ok"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "空响应"),
        ("```bash\n\n```", "空命令"),
        ("```bash\npwd", "未闭合"),
        ("```bash\npwd\n```\n```bash\nls\n```", "多个"),
    ],
)
def test_invalid_action_is_rejected(content: str, message: str) -> None:
    with pytest.raises(ActionParseError, match=message):
        parse_action(content)
```

- [ ] **Step 2: 确认解析器测试失败**

Run:

```bash
uv run pytest tests/unit/test_protocol.py -v
```

Expected: collection FAIL，提示无法导入 `coding_agent.protocol`。

- [ ] **Step 3: 实现严格的单 Bash block 解析**

写入 `src/coding_agent/protocol.py`：

```python
import re
from dataclasses import dataclass
from typing import Literal

from coding_agent.errors import ActionParseError

_BASH_OPEN = re.compile(r"(?im)^```bash[^\S\r\n]*\r?\n")
_BASH_BLOCK = re.compile(
    r"(?ms)^```bash[^\S\r\n]*\r?\n(.*?)^```[^\S\r\n]*$"
)


@dataclass(frozen=True, slots=True)
class Action:
    kind: Literal["command", "final"]
    content: str


def parse_action(content: str) -> Action:
    openings = list(_BASH_OPEN.finditer(content))
    blocks = list(_BASH_BLOCK.finditer(content))

    if not openings:
        answer = content.strip()
        if not answer:
            raise ActionParseError("空响应不是最终回答")
        return Action(kind="final", content=answer)

    if len(openings) > 1 or len(blocks) > 1:
        raise ActionParseError("一次响应不能包含多个 Bash 动作")
    if len(blocks) != 1:
        raise ActionParseError("Bash 动作未闭合或格式无效")

    command = blocks[0].group(1).strip()
    if not command:
        raise ActionParseError("Bash 动作包含空命令")
    return Action(kind="command", content=command)
```

- [ ] **Step 4: 验证协议行为**

Run:

```bash
uv run pytest tests/unit/test_protocol.py -v
```

Expected: 全部协议测试 PASS；最终回答中的 Python block 不会被当成命令。

---

### Task 5: 实现跨平台 ShellExecutor 与有界 Observation

**Files:**
- Create: `src/coding_agent/executor.py`
- Create: `tests/unit/test_executor.py`

**Interfaces:**
- Consumes: `ExecutorError`。
- Produces: `CommandResult`、`Executor.execute(command, timeout) -> CommandResult`、`ShellExecutor(workspace, max_output_chars=12000)`、`format_observation(result) -> str`；执行器公开 `description: str`。

- [ ] **Step 1: 写真实子进程测试**

写入 `tests/unit/test_executor.py`：

```python
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from coding_agent.errors import ExecutorError
from coding_agent.executor import ShellExecutor, format_observation


def shell_command(parts: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(parts)
    return shlex.join(parts)


def python_command(source: str) -> str:
    return shell_command([sys.executable, "-c", source])


def test_command_runs_in_workspace_and_captures_both_streams(
    tmp_path: Path,
) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(
        python_command(
            "import os, sys; print(os.getcwd()); "
            "print('warning', file=sys.stderr)"
        ),
        timeout=5,
    )

    assert result.exit_code == 0
    assert not result.timed_out
    assert str(tmp_path) in result.stdout
    assert "warning" in result.stderr


def test_command_timeout_is_structured(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(
        python_command("import time; time.sleep(5)"),
        timeout=0.05,
    )

    assert result.timed_out
    assert result.exit_code is None
    observation = format_observation(result)
    assert "timed_out: true" in observation


def test_output_is_truncated_with_total_length(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path, max_output_chars=4)

    result = executor.execute(
        python_command("print('123456')"),
        timeout=5,
    )

    assert result.stdout == "1234"
    assert result.stdout_truncated
    assert result.stdout_length == 7
    observation = format_observation(result)
    assert "omitted 3 of 7 characters" in observation


def test_api_key_is_not_inherited_by_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(
        python_command(
            "import os; print(os.environ.get('OPENAI_API_KEY', 'absent'))"
        ),
        timeout=5,
    )

    assert result.stdout.strip() == "absent"
    assert "must-not-leak" not in result.stdout


def test_missing_workspace_fails_before_spawning(tmp_path: Path) -> None:
    with pytest.raises(ExecutorError, match="工作区不存在"):
        ShellExecutor(workspace=tmp_path / "missing")


def test_empty_success_output_is_explicit(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(python_command("pass"), timeout=5)
    observation = format_observation(result)

    assert "exit_code: 0" in observation
    assert observation.count("(empty)") == 2
```

注意：`print('123456')` 产生 6 个数字加 1 个换行，因此原始长度是 7，截断 4 个字符后省略 3 个字符。

- [ ] **Step 2: 确认执行器测试失败**

Run:

```bash
uv run pytest tests/unit/test_executor.py -v
```

Expected: collection FAIL，提示无法导入 `coding_agent.executor`。

- [ ] **Step 3: 实现 Shell 后端、超时、环境白名单与输出渲染**

写入 `src/coding_agent/executor.py`：

```python
import os
import platform
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class CommandResult:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    stdout_length: int = 0
    stderr_length: int = 0


class Executor(Protocol):
    @property
    def description(self) -> str: ...

    def execute(self, command: str, *, timeout: float) -> CommandResult: ...


class ShellExecutor:
    def __init__(
        self, *, workspace: Path, max_output_chars: int = 12000
    ) -> None:
        resolved = workspace.expanduser().resolve()
        if not resolved.is_dir():
            raise ExecutorError(f"工作区不存在或不是目录: {resolved}")
        if max_output_chars <= 0:
            raise ValueError("max_output_chars 必须大于 0")
        self._workspace = resolved
        self._max_output_chars = max_output_chars

    @property
    def description(self) -> str:
        shell = "PowerShell" if os.name == "nt" else "POSIX /bin/sh"
        return (
            f"OS={platform.system()}; shell={shell}; "
            f"workspace={self._workspace}"
        )

    def execute(self, command: str, *, timeout: float) -> CommandResult:
        if not command.strip():
            raise ValueError("command 不能为空")
        if timeout <= 0:
            raise ValueError("timeout 必须大于 0")

        argv = self._argv(command)
        try:
            completed = subprocess.run(
                argv,
                cwd=self._workspace,
                env=self._child_environment(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return self._result(
                exit_code=None,
                stdout=self._coerce_output(exc.stdout),
                stderr=self._coerce_output(exc.stderr),
                timed_out=True,
            )
        except OSError as exc:
            raise ExecutorError(f"无法启动 Shell 子进程: {exc}") from exc

        return self._result(
            exit_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
            timed_out=False,
        )

    @staticmethod
    def _argv(command: str) -> list[str]:
        if os.name == "nt":
            return [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                command,
            ]
        return ["/bin/sh", "-c", command]

    @staticmethod
    def _child_environment() -> dict[str, str]:
        names = (
            "PATH",
            "HOME",
            "USERPROFILE",
            "SYSTEMROOT",
            "WINDIR",
            "TMPDIR",
            "TEMP",
            "TMP",
            "LANG",
            "LC_ALL",
        )
        environment = {
            name: os.environ[name] for name in names if name in os.environ
        }
        environment["PYTHONIOENCODING"] = "utf-8"
        return environment

    def _result(
        self,
        *,
        exit_code: int | None,
        stdout: str,
        stderr: str,
        timed_out: bool,
    ) -> CommandResult:
        short_stdout, stdout_truncated = self._truncate(stdout)
        short_stderr, stderr_truncated = self._truncate(stderr)
        return CommandResult(
            exit_code=exit_code,
            stdout=short_stdout,
            stderr=short_stderr,
            timed_out=timed_out,
            stdout_truncated=stdout_truncated,
            stderr_truncated=stderr_truncated,
            stdout_length=len(stdout),
            stderr_length=len(stderr),
        )

    def _truncate(self, value: str) -> tuple[str, bool]:
        if len(value) <= self._max_output_chars:
            return value, False
        return value[: self._max_output_chars], True

    @staticmethod
    def _coerce_output(value: str | bytes | None) -> str:
        if value is None:
            return ""
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return value


def format_observation(result: CommandResult) -> str:
    stdout = result.stdout if result.stdout else "(empty)"
    stderr = result.stderr if result.stderr else "(empty)"
    stdout_length = result.stdout_length or len(result.stdout)
    stderr_length = result.stderr_length or len(result.stderr)
    if result.stdout_truncated:
        omitted = stdout_length - len(result.stdout)
        stdout += f"\n[omitted {omitted} of {stdout_length} characters]"
    if result.stderr_truncated:
        omitted = stderr_length - len(result.stderr)
        stderr += f"\n[omitted {omitted} of {stderr_length} characters]"
    exit_code = "none" if result.exit_code is None else str(result.exit_code)
    return (
        "<observation>\n"
        f"exit_code: {exit_code}\n"
        f"timed_out: {str(result.timed_out).lower()}\n"
        f"<stdout>\n{stdout}\n</stdout>\n"
        f"<stderr>\n{stderr}\n</stderr>\n"
        "</observation>"
    )
```

- [ ] **Step 4: 验证本机执行器与全部已有测试**

Run:

```bash
uv run pytest tests/unit/test_executor.py -v
uv run pytest -m "not live"
```

Expected: 成功、失败、超时、截断、空输出和秘密隔离测试 PASS；已有测试无回归。

---

### Task 6: 实现 Agent 循环和三类运行限制

**Files:**
- Create: `src/coding_agent/agent.py`
- Create: `tests/unit/test_agent.py`

**Interfaces:**
- Consumes: `Model`、`Message`、`ModelRequest`、`ModelResponse`、`Action`、`Executor`、`CommandResult` 和全部限制异常。
- Produces: `AgentConfig`、`AgentResult`、`Agent(model, executor, config, clock=time.monotonic).run(task) -> AgentResult`。

- [ ] **Step 1: 写完整离线场景与限制测试**

写入 `tests/unit/test_agent.py`：

```python
from collections.abc import Iterable

import pytest

from coding_agent.agent import Agent, AgentConfig
from coding_agent.errors import (
    ConsecutiveErrorLimitExceeded,
    ModelError,
    StepLimitExceeded,
    TimeLimitExceeded,
)
from coding_agent.executor import CommandResult
from coding_agent.messages import ModelRequest, ModelResponse

from conftest import FakeModel


class StubExecutor:
    description = "OS=test; shell=test; workspace=/tmp/test"

    def __init__(self, results: Iterable[CommandResult] = ()) -> None:
        self._results = list(results)
        self.commands: list[str] = []
        self.timeouts: list[float] = []

    def execute(self, command: str, *, timeout: float) -> CommandResult:
        self.commands.append(command)
        self.timeouts.append(timeout)
        if not self._results:
            raise AssertionError("StubExecutor 没有剩余结果")
        return self._results.pop(0)


def response(content: str) -> ModelResponse:
    return ModelResponse(content=content, model="fake-model")


def success(stdout: str = "ok") -> CommandResult:
    return CommandResult(
        exit_code=0,
        stdout=stdout,
        stderr="",
        timed_out=False,
    )


def failure() -> CommandResult:
    return CommandResult(
        exit_code=1,
        stdout="",
        stderr="failed",
        timed_out=False,
    )


def config(**overrides: object) -> AgentConfig:
    values: dict[str, object] = {
        "model": "fake-model",
        "max_steps": 8,
        "max_seconds": 120.0,
        "command_timeout": 10.0,
        "max_consecutive_errors": 2,
    }
    values.update(overrides)
    return AgentConfig(**values)  # type: ignore[arg-type]


def test_command_observation_then_final_answer() -> None:
    model = FakeModel(
        [response("```bash\npwd\n```"), response("目录已查看。")]
    )
    executor = StubExecutor([success("/tmp/test\n")])
    agent = Agent(model=model, executor=executor, config=config())

    result = agent.run("查看当前目录")

    assert result.answer == "目录已查看。"
    assert result.steps == 2
    assert executor.commands == ["pwd"]
    assert [message.role for message in result.messages] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    second_request = model.requests[1]
    assert "exit_code: 0" in second_request.messages[-1].content
    assert "/tmp/test" in second_request.messages[-1].content


def test_final_answer_does_not_execute_shell() -> None:
    model = FakeModel([response("直接回答")])
    executor = StubExecutor()
    agent = Agent(model=model, executor=executor, config=config())

    result = agent.run("回答问题")

    assert result.answer == "直接回答"
    assert result.steps == 1
    assert executor.commands == []


def test_protocol_error_is_fed_back_and_can_recover() -> None:
    model = FakeModel([response("```bash\npwd"), response("恢复完成")])
    executor = StubExecutor()
    agent = Agent(model=model, executor=executor, config=config())

    result = agent.run("测试恢复")

    assert result.answer == "恢复完成"
    assert result.steps == 2
    assert "协议错误" in model.requests[1].messages[-1].content


def test_repeated_protocol_errors_hit_limit() -> None:
    model = FakeModel([response(""), response("")])
    agent = Agent(
        model=model,
        executor=StubExecutor(),
        config=config(max_consecutive_errors=2),
    )

    with pytest.raises(ConsecutiveErrorLimitExceeded, match="连续错误"):
        agent.run("无法恢复")


def test_repeated_nonzero_commands_hit_limit() -> None:
    model = FakeModel(
        [response("```bash\nfalse\n```"), response("```bash\nfalse\n```")]
    )
    executor = StubExecutor([failure(), failure()])
    agent = Agent(model=model, executor=executor, config=config())

    with pytest.raises(ConsecutiveErrorLimitExceeded, match="连续错误"):
        agent.run("失败命令")


def test_successful_command_resets_consecutive_errors() -> None:
    model = FakeModel(
        [
            response("```bash\nbad\n```"),
            response("```bash\ngood\n```"),
            response("```bash\nbad\n```"),
            response("恢复"),
        ]
    )
    executor = StubExecutor([failure(), success(), failure()])
    agent = Agent(model=model, executor=executor, config=config())

    result = agent.run("重置错误计数")

    assert result.answer == "恢复"
    assert result.steps == 4


def test_step_limit_is_enforced() -> None:
    model = FakeModel([response("```bash\npwd\n```")])
    executor = StubExecutor([success()])
    agent = Agent(
        model=model,
        executor=executor,
        config=config(max_steps=1),
    )

    with pytest.raises(StepLimitExceeded, match="1 步"):
        agent.run("需要另一步")


def test_time_limit_is_checked_before_model_call() -> None:
    ticks = iter([0.0, 121.0])
    model = FakeModel([response("不应调用")])
    agent = Agent(
        model=model,
        executor=StubExecutor(),
        config=config(),
        clock=lambda: next(ticks),
    )

    with pytest.raises(TimeLimitExceeded, match="时间"):
        agent.run("超时")
    assert model.requests == []


def test_command_timeout_uses_remaining_budget() -> None:
    ticks = iter([0.0, 10.0, 110.0, 120.0])
    model = FakeModel([response("```bash\npwd\n```")])
    executor = StubExecutor([success()])
    agent = Agent(
        model=model,
        executor=executor,
        config=config(max_seconds=120.0, command_timeout=30.0),
        clock=lambda: next(ticks),
    )

    with pytest.raises(TimeLimitExceeded):
        agent.run("只剩十秒")

    assert executor.timeouts == [10.0]


def test_model_failure_is_not_silently_swallowed() -> None:
    model = FakeModel([ModelError("offline")])
    agent = Agent(model=model, executor=StubExecutor(), config=config())

    with pytest.raises(ModelError, match="offline"):
        agent.run("网络失败")
```

- [ ] **Step 2: 确认 Agent 测试失败**

Run:

```bash
uv run pytest tests/unit/test_agent.py -v
```

Expected: collection FAIL，提示无法导入 `coding_agent.agent`。

- [ ] **Step 3: 实现线性历史、错误反馈与限制**

写入 `src/coding_agent/agent.py`：

```python
import time
from collections.abc import Callable
from dataclasses import dataclass

from coding_agent.errors import (
    ActionParseError,
    ConsecutiveErrorLimitExceeded,
    StepLimitExceeded,
    TimeLimitExceeded,
)
from coding_agent.executor import Executor, format_observation
from coding_agent.messages import Message, ModelRequest
from coding_agent.model import Model
from coding_agent.protocol import parse_action

_SYSTEM_PROMPT = """你是一个最小编码 Agent。每次响应只能选择一种动作：
1. 要执行命令时，只提供一个完整的 ```bash fenced code block。
2. 任务完成时，直接给出最终文本，不要包含 Bash block。
不要一次提供多个 Bash block。命令观察结果会以 user 消息返回。
工作目录不是安全沙箱；只执行与用户任务直接相关、可读性明确的命令。
当前执行环境：{environment}
"""

_PROTOCOL_FEEDBACK = """协议错误：{error}
请重新响应：要么只提供一个完整且非空的 ```bash block，要么直接给最终回答。
"""


@dataclass(frozen=True, slots=True)
class AgentConfig:
    model: str
    max_tokens: int = 2048
    max_steps: int = 8
    max_seconds: float = 120.0
    command_timeout: float = 20.0
    max_consecutive_errors: int = 2

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("model 不能为空")
        if self.max_tokens <= 0:
            raise ValueError("max_tokens 必须大于 0")
        if self.max_steps <= 0:
            raise ValueError("max_steps 必须大于 0")
        if self.max_seconds <= 0:
            raise ValueError("max_seconds 必须大于 0")
        if self.command_timeout <= 0:
            raise ValueError("command_timeout 必须大于 0")
        if self.max_consecutive_errors <= 0:
            raise ValueError("max_consecutive_errors 必须大于 0")


@dataclass(frozen=True, slots=True)
class AgentResult:
    answer: str
    steps: int
    messages: tuple[Message, ...]


class Agent:
    def __init__(
        self,
        *,
        model: Model,
        executor: Executor,
        config: AgentConfig,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model = model
        self._executor = executor
        self._config = config
        self._clock = clock

    def run(self, task: str) -> AgentResult:
        if not task.strip():
            raise ValueError("task 不能为空")
        started = self._clock()
        messages = [
            Message(
                role="system",
                content=_SYSTEM_PROMPT.format(
                    environment=self._executor.description
                ),
            ),
            Message(role="user", content=task),
        ]
        steps = 0
        consecutive_errors = 0

        while True:
            if steps >= self._config.max_steps:
                raise StepLimitExceeded(
                    f"已达到最大步数限制: {self._config.max_steps} 步"
                )
            remaining = self._remaining(started)
            if remaining <= 0:
                raise TimeLimitExceeded("Agent 已达到总时间限制")

            response = self._model.complete(
                ModelRequest(
                    messages=tuple(messages),
                    model=self._config.model,
                    max_tokens=self._config.max_tokens,
                )
            )
            steps += 1
            messages.append(Message(role="assistant", content=response.content))

            try:
                action = parse_action(response.content)
            except ActionParseError as exc:
                consecutive_errors += 1
                if (
                    consecutive_errors
                    >= self._config.max_consecutive_errors
                ):
                    raise ConsecutiveErrorLimitExceeded(
                        "模型响应达到连续错误限制"
                    ) from exc
                messages.append(
                    Message(
                        role="user",
                        content=_PROTOCOL_FEEDBACK.format(error=exc),
                    )
                )
                continue

            if action.kind == "final":
                return AgentResult(
                    answer=action.content,
                    steps=steps,
                    messages=tuple(messages),
                )

            remaining = self._remaining(started)
            if remaining <= 0:
                raise TimeLimitExceeded("Agent 在命令执行前达到时间限制")
            result = self._executor.execute(
                action.content,
                timeout=min(self._config.command_timeout, remaining),
            )
            messages.append(
                Message(role="user", content=format_observation(result))
            )

            if result.timed_out or result.exit_code != 0:
                consecutive_errors += 1
                if (
                    consecutive_errors
                    >= self._config.max_consecutive_errors
                ):
                    raise ConsecutiveErrorLimitExceeded(
                        "命令或协议达到连续错误限制"
                    )
            else:
                consecutive_errors = 0

    def _remaining(self, started: float) -> float:
        elapsed = self._clock() - started
        return self._config.max_seconds - elapsed
```

- [ ] **Step 4: 验证循环、恢复和限制**

Run:

```bash
uv run pytest tests/unit/test_agent.py -v
uv run pytest -m "not live"
```

Expected: 10 个 Agent 场景全部 PASS；Fake Model 不访问网络，所有历史顺序和限制可重复验证。

---

### Task 7: 接入 CLI、环境配置与显式 Shell 授权

**Files:**
- Create: `src/coding_agent/cli.py`
- Create: `src/coding_agent/__main__.py`
- Create: `tests/unit/test_cli.py`

**Interfaces:**
- Consumes: `Agent`、`AgentConfig`、`OpenAICompatibleModel`、`ShellExecutor`。
- Produces: `main(argv: Sequence[str] | None = None) -> int`；命令 `uv run coding-agent --prompt <任务> --allow-shell`；环境变量 `OPENAI_API_KEY`、`OPENAI_MODEL`、`OPENAI_BASE_URL`。

- [ ] **Step 1: 写 CLI 失败与成功路径测试**

写入 `tests/unit/test_cli.py`：

```python
import pytest

from coding_agent import cli
from coding_agent.errors import StepLimitExceeded
from coding_agent.messages import ModelRequest, ModelResponse


class FinalModel:
    def complete(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(content="CLI 完成", model=request.model)


def set_model_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1/")


def test_shell_requires_explicit_opt_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["--prompt", "查看目录"])

    assert caught.value.code == 2
    assert "--allow-shell" in capsys.readouterr().err


def test_missing_api_key_is_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_MODEL", "test-model")

    exit_code = cli.main(["--prompt", "回答", "--allow-shell"])

    assert exit_code == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_cli_prints_only_final_answer_to_stdout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: FinalModel(),
    )

    exit_code = cli.main(
        ["--prompt", "直接回答，不执行命令", "--allow-shell"]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == "CLI 完成\n"
    assert captured.err == ""


def test_runtime_error_uses_stderr_and_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: FinalModel(),
    )
    monkeypatch.setattr(
        cli.Agent,
        "run",
        lambda self, task: (_ for _ in ()).throw(
            StepLimitExceeded("已达到最大步数限制: 8 步")
        ),
    )

    exit_code = cli.main(["--prompt", "任务", "--allow-shell"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert "最大步数" in captured.err
    assert "test-key" not in captured.err
```

- [ ] **Step 2: 确认 CLI 测试失败**

Run:

```bash
uv run pytest tests/unit/test_cli.py -v
```

Expected: collection FAIL，提示无法导入 `coding_agent.cli`。

- [ ] **Step 3: 实现参数解析、配置校验与终端错误边界**

写入 `src/coding_agent/cli.py`：

```python
import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from coding_agent.agent import Agent, AgentConfig
from coding_agent.errors import AgentError, ConfigurationError
from coding_agent.executor import ShellExecutor
from coding_agent.model import OpenAICompatibleModel


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed


def positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coding-agent",
        description="M1：最小 Shell 编码 Agent（本机执行，不是沙箱）",
    )
    parser.add_argument("--prompt", required=True, help="要完成的任务")
    parser.add_argument(
        "--allow-shell",
        action="store_true",
        help="明确允许模型生成的命令以当前用户权限在本机执行",
    )
    parser.add_argument("--max-steps", type=positive_int, default=8)
    parser.add_argument("--max-seconds", type=positive_float, default=120.0)
    parser.add_argument("--command-timeout", type=positive_float, default=20.0)
    parser.add_argument("--model-timeout", type=positive_float, default=60.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.allow_shell:
        parser.error(
            "M1 会执行模型生成的本机命令；确认风险后显式传入 --allow-shell"
        )

    try:
        if not args.prompt.strip():
            raise ConfigurationError("--prompt 不能为空")
        api_key = os.environ.get("OPENAI_API_KEY")
        model_name = os.environ.get("OPENAI_MODEL")
        if not api_key:
            raise ConfigurationError("缺少环境变量 OPENAI_API_KEY")
        if not model_name:
            raise ConfigurationError("缺少环境变量 OPENAI_MODEL")
        base_url = os.environ.get(
            "OPENAI_BASE_URL", "https://api.openai.com/v1/"
        )

        config = AgentConfig(
            model=model_name,
            max_steps=args.max_steps,
            max_seconds=args.max_seconds,
            command_timeout=args.command_timeout,
        )
        executor = ShellExecutor(workspace=Path.cwd())
        with httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=args.model_timeout,
        ) as client:
            model = OpenAICompatibleModel(client=client)
            agent = Agent(model=model, executor=executor, config=config)
            result = agent.run(args.prompt)
    except ConfigurationError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2
    except AgentError as exc:
        print(f"运行失败: {exc}", file=sys.stderr)
        return 1

    print(result.answer)
    return 0
```

写入 `src/coding_agent/__main__.py`：

```python
from coding_agent.cli import main

raise SystemExit(main())
```

- [ ] **Step 4: 验证 CLI 与脚本入口**

Run:

```bash
uv sync
uv run pytest tests/unit/test_cli.py -v
uv run coding-agent --help
uv run python -m coding_agent --help
uv run pytest -m "not live"
```

Expected: CLI 测试 PASS；两个 help 命令退出码为 0，并显示 `--allow-shell`；未提供真实密钥的测试没有网络请求。

---

### Task 8: 编写 M1 书籍、README 与许可证

**Files:**
- Create: `book/index.md`
- Create: `book/foundations/01-minimal-agent-loop.md`
- Create: `zensical.toml`
- Create: `README.md`
- Create: `LICENSE`
- Create: `LICENSE-docs`
- Modify: `pyproject.toml`

**Interfaces:**
- Consumes: Task 1–7 的真实命令和行为。
- Produces: 可本地构建的中文书籍、M1 学习检查点和双许可证说明。

- [ ] **Step 1: 写书籍配置与首页**

写入 `zensical.toml`：

```toml
[project]
site_name = "从 0 构建编码智能体"
site_description = "用 Python 和 uv 渐进构建一个可长期使用的编码 Agent"
docs_dir = "book"
site_dir = "site"
nav = [
  { "首页" = "index.md" },
  { "基础" = [
    { "M1：最小 Agent 闭环" = "foundations/01-minimal-agent-loop.md" },
  ] },
]
```

写入 `book/index.md`：

````markdown
# 从 0 构建编码智能体

这不是一本只展示最终架构的书。我们将从一个同步模型调用和一个 Shell 动作开始，逐章制造故障、补充测试，再引入解决故障的抽象。

## 当前进度

- M1：模型 API、统一消息、最小 Shell Agent、限制与异常。
- 后续里程碑只在当前版本可运行、可测试后展开。

## 本地阅读

```bash
uv sync
uv run zensical serve
```

构建静态站点：

```bash
uv run zensical build
```

## 安全提示

M1 会把模型生成的 Shell 命令交给当前操作系统用户执行。`--allow-shell` 是一次显式风险确认，不是权限系统；工作目录也不是安全沙箱。请只在临时目录或可信仓库中实验，不要向实验环境注入不必要的凭据。
````

- [ ] **Step 2: 写完整 M1 章节**

写入 `book/foundations/01-minimal-agent-loop.md`，正文使用以下内容：

````markdown
# M1：最小 Agent 闭环

## 学习目标

完成本章后，你将能够解释并实现：统一消息、模型适配器、动作解析、命令观察、线性历史，以及步数、时间和连续错误限制。

## 前置知识

只需要基础 Python、命令行和虚拟环境概念。本章使用同步代码，不要求异步编程经验。

## 故障或需求演示

一次模型调用只能生成建议，不能改变外部环境。把模型输出直接交给 Shell 又会失去控制：模型可能连续失败、反复调用、返回多个动作或产生超长输出。因此最小闭环不仅是 `while True`，还需要明确动作协议和停止条件。

## 原理

本章的状态机是：

```text
task → model → parse action → execute → observation → model → final
```

消息历史是线性列表。模型消息用于下一次模型请求；终端文本只由 CLI 输出。M1 不引入持久事件、Tool Calling 或权限矩阵。

## 实现

模型边界定义在 `src/coding_agent/model.py`：

```python
class Model(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse: ...
```

Agent 只依赖这个协议。OpenAI-compatible 适配器负责 HTTP 和重试，Fake Model 负责离线场景。

动作协议定义在 `src/coding_agent/protocol.py`：一个 Bash block 表示命令，不含 Bash block 的非空文本表示最终回答。每轮最多一个命令，避免一次响应触发不可控的命令序列。

执行器定义在 `src/coding_agent/executor.py`。Windows 使用 PowerShell，POSIX 使用 `/bin/sh`。退出码、stdout、stderr、超时和截断信息共同构成 observation，而不是把异常字符串随意拼回历史。

循环定义在 `src/coding_agent/agent.py`。每次模型调用计为一步；命令只能使用剩余时间预算；协议错误、非零退出和超时连续发生达到上限后终止。

运行方式：

```bash
export OPENAI_API_KEY="你的密钥"
export OPENAI_MODEL="你的模型"
uv run coding-agent --prompt "查看当前目录并说明结构" --allow-shell
```

Windows PowerShell 设置环境变量：

```powershell
$env:OPENAI_API_KEY = "你的密钥"
$env:OPENAI_MODEL = "你的模型"
uv run coding-agent --prompt "查看当前目录并说明结构" --allow-shell
```

`--allow-shell` 只表示用户接受本机执行风险，不提供隔离。

## 测试

```bash
uv run pytest -m "not live" -v
uv run ruff check .
uv run ruff format --check .
```

Fake Model 按脚本返回响应，因此可以确定性验证“命令 → observation → 最终回答”、协议错误恢复和三类限制。真实模型测试默认跳过，不能替代这些行为测试。

## 对照实验

1. 把 `max_steps` 改为 1，让模型先返回命令，观察 `StepLimitExceeded`。
2. 让 Fake Model 连续返回两个未闭合 block，观察连续错误终止。
3. 把执行器输出限制改为 4，确认 observation 标明省略数量和总长度。
4. 移除 `--allow-shell`，确认 CLI 在执行前拒绝运行。

## 常见错误

- 把供应商原始字典传遍整个项目，导致核心无法替换模型。
- 只显示 stdout，遗漏退出码和 stderr。
- 对鉴权失败和无效请求无限重试。
- 把工作目录误称为沙箱。
- 用一次真实模型成功代替确定性测试。

## 练习

1. 增加一个测试：模型先返回错误命令，再返回成功命令，最后回答；验证成功命令会清零连续错误。
2. 修改 observation，使截断标记包含 stdout 与 stderr 各自的总长度。
3. 为空 `--prompt` 添加 CLI 测试，确认它在创建 HTTP 客户端前失败。
4. 画出一次两步执行的五个消息角色，并指出每条消息的来源。

## 开源源码阅读

- mini-SWE-agent：观察最小 Agent 循环、动作解析和限制如何保持小巧。
- Pi：对比其小内核与扩展边界，但不要在 M1 提前复制扩展系统。
- 旧版 kimi-cli：只阅读模型与循环分层，异步、Wire 和审批留到后续章节。

## 本章检查点

- `uv sync --frozen` 成功。
- 不依赖 Agent 框架完成模型调用和 Shell 循环。
- Fake Model 覆盖成功、恢复、步数、时间和连续错误。
- 真实模型调用默认不参与离线测试。
- 书籍明确说明本机 Shell 的安全边界。
````

- [ ] **Step 3: 写 README 和双许可证**

写入 `README.md`：

````markdown
# coding-agent

从 0 构建编码智能体：中文开源书籍与长期个人 Agent 共用同一套 Python 实现。

当前处于 M1：同步模型适配器、线性消息、单 Shell 动作和运行限制。它还不是具备持久会话、统一权限和沙箱的成熟编码工具。

## 环境

- Python 3.12+
- uv

```bash
uv sync
uv run pytest -m "not live"
uv run ruff check .
uv run zensical serve
```

## 运行

设置 `OPENAI_API_KEY` 和 `OPENAI_MODEL`，可选设置 `OPENAI_BASE_URL`，然后：

```bash
uv run coding-agent --prompt "查看当前目录并说明结构" --allow-shell
```

警告：模型生成的命令以当前用户权限在本机运行。`--allow-shell` 不是沙箱或完整审批机制，请只在临时目录或可信仓库中使用。

## 文档

书籍源文件位于 `book/`，M1 设计位于 `docs/superpowers/specs/2026-11-29-coding-agent-book-design.md`，仓库工作约束见 `AGENTS.md`。

## 许可证

代码采用 MIT；书籍与文档采用 CC BY 4.0。
````

写入 `LICENSE`：

```text
MIT License

Copyright (c) 2026 coding-agent contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

写入 `LICENSE-docs`：

```text
本书籍及 book/ 目录中的文档采用 Creative Commons Attribution 4.0
International（CC BY 4.0）许可证发布。

许可证全文：https://creativecommons.org/licenses/by/4.0/legalcode
许可证说明：https://creativecommons.org/licenses/by/4.0/

署名建议：从 0 构建编码智能体 contributors。
```

在 `pyproject.toml` 的 `[project]` 中加入：

```toml
readme = "README.md"
license = "MIT"
```

- [ ] **Step 4: 构建书籍并检查文档命令**

Run:

```bash
uv sync
uv run zensical build
uv run pytest -m "not live"
uv run ruff check .
uv run ruff format --check .
```

Expected: 静态站点写入 `site/`；测试和 Ruff 全部通过。若 Zensical 报告配置或 Markdown 错误，修正后重跑本步骤，不跳过书籍构建。

---

### Task 9: 隔离真实模型测试并建立 Ubuntu／Windows CI

**Files:**
- Create: `tests/e2e/test_live_model.py`
- Create: `.github/workflows/ci.yml`

**Interfaces:**
- Consumes: `OpenAICompatibleModel` 和书籍构建配置。
- Produces: 默认跳过的 `live` 测试；每个变更可运行的跨平台离线 CI。

- [ ] **Step 1: 写显式启用的真实模型冒烟测试**

写入 `tests/e2e/test_live_model.py`：

```python
import os

import httpx
import pytest

from coding_agent.messages import Message, ModelRequest
from coding_agent.model import OpenAICompatibleModel

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("CODING_AGENT_RUN_LIVE_TESTS") != "1",
        reason="设置 CODING_AGENT_RUN_LIVE_TESTS=1 后才访问真实模型",
    ),
]


def test_live_model_returns_normalized_content() -> None:
    api_key = os.environ.get("OPENAI_API_KEY")
    model_name = os.environ.get("OPENAI_MODEL")
    assert api_key, "live 测试需要 OPENAI_API_KEY"
    assert model_name, "live 测试需要 OPENAI_MODEL"
    base_url = os.environ.get(
        "OPENAI_BASE_URL", "https://api.openai.com/v1/"
    )

    with httpx.Client(
        base_url=base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=60.0,
    ) as client:
        model = OpenAICompatibleModel(client=client, max_retries=1)
        response = model.complete(
            ModelRequest(
                messages=(Message(role="user", content="Reply with OK."),),
                model=model_name,
                max_tokens=16,
            )
        )

    assert response.content.strip()
    assert response.model
```

- [ ] **Step 2: 确认默认离线运行不访问真实 API**

Run:

```bash
uv run pytest -m "not live" -v
```

Expected: `tests/e2e/test_live_model.py` 显示 SKIPPED，其余测试 PASS；不需要 `OPENAI_API_KEY`。

- [ ] **Step 3: 添加跨平台 CI**

写入 `.github/workflows/ci.yml`：

```yaml
name: CI

on:
  push:
  pull_request:

jobs:
  test:
    strategy:
      fail-fast: false
      matrix:
        os: [ubuntu-latest, windows-latest]
    runs-on: ${{ matrix.os }}
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
        with:
          python-version: "3.12"
      - run: uv sync --frozen
      - run: uv run ruff check .
      - run: uv run ruff format --check .
      - run: uv run pytest -m "not live" -v
      - run: uv run zensical build
```

CI 只声明工作流，不在本地执行 Git 初始化、提交或推送，也不声称 CI 已实际运行。

- [ ] **Step 4: 执行 M1 离线验收**

Run:

```bash
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run pytest -m "not live" -v
uv run zensical build
```

Expected: 五条命令退出码均为 0；测试中的 live 用例跳过；书籍构建成功。

- [ ] **Step 5: 可选执行真实模型与 CLI 冒烟验证**

仅在用户主动提供自己的环境配置并同意网络调用时运行：

```bash
CODING_AGENT_RUN_LIVE_TESTS=1 uv run pytest tests/e2e/test_live_model.py -m live -v
```

Windows PowerShell 使用：

```powershell
$env:CODING_AGENT_RUN_LIVE_TESTS = "1"
uv run pytest tests/e2e/test_live_model.py -m live -v
```

若未运行，交付结果明确写“真实模型：未验证”；不得用 MockTransport 或 Fake Model 的成功代替真实 API 结论。

CLI 冒烟验证应在仓库内的专用临时目录中启动，提示词使用“只回答 M1 正常，不执行命令”，并仍按要求显式传入 `--allow-shell`。

Bash：

```bash
mkdir -p .tmp/m1-smoke
(
  cd .tmp/m1-smoke
  uv run --project ../.. coding-agent --prompt "只回答 M1 正常，不执行命令" --allow-shell
)
rm -rf .tmp/m1-smoke
```

Windows PowerShell：

```powershell
New-Item -ItemType Directory -Force .tmp/m1-smoke | Out-Null
Push-Location .tmp/m1-smoke
try {
  uv run --project ../.. coding-agent --prompt "只回答 M1 正常，不执行命令" --allow-shell
} finally {
  Pop-Location
}
Remove-Item -Recurse -Force .tmp/m1-smoke
```

Expected: 进程退出码为 0，stdout 只有最终回答，没有执行 Shell 命令。验证后清理该次 shell 环境中的密钥，不把输出中的敏感信息写进书籍或测试。

## M1 完成判据

- uv 能创建并同步环境，`uv.lock` 可复现安装。
- 模型适配器、消息、动作解析和 Shell 循环均由本项目实现，没有 Agent 框架。
- 模型网络错误有有限重试，鉴权和无效请求不无意义重试。
- Agent 有最大步数、总时间和连续错误限制；命令有独立超时和剩余时间约束。
- stdout、stderr、退出码、超时和截断状态进入 observation。
- 子进程不继承模型 API Key。
- Fake Model 离线覆盖完整循环、恢复与限制；真实模型测试默认跳过。
- CLI 必须显式 `--allow-shell`，文档明确本机执行不等于沙箱。
- Ubuntu／Windows CI 配置包含 Ruff、离线测试和书籍构建；本地实际执行结果与 CI 状态分别报告。
- M1 章节包含目标、前置知识、故障、原理、实现、测试、对照实验、常见错误、练习、源码阅读和检查点。
- 未创建 M2–M7 的预留模块，也未执行未经授权的 Git 写操作。
