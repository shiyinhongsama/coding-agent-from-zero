# 第 1 章：开发环境与第一次模型调用

## 先跑起来：一个最小 Coding Agent

在正式设计接口之前，我们先用几十行代码做出一个真正能行动的 Agent。它没有框架、没有统一消息类型、没有执行器抽象，只有一个循环：**模型提出命令，程序执行命令，再把结果交还给模型。**

!!! warning "只在可信的临时项目目录中实验"
    这个版本会执行模型生成的命令。当前工作目录只是启动位置，不是安全沙箱。不要让它操作重要文件，也不要在带有不必要凭据的环境中运行。

先同步项目环境：

```bash
uv sync
```

### 先认识 OpenAI Chat Completions 接口

本章先把模型服务当作一个普通的 HTTP 接口：程序发送模型名称和消息历史，服务返回一条助手消息。这里使用 **Chat Completions**，因为它的结构直观，而且许多第三方模型服务也提供兼容端点。

最小脚本只用到下面四个要素：

- **请求地址**：`POST {OPENAI_BASE_URL}/chat/completions`。OpenAI 的默认 Base URL 是 `https://api.openai.com/v1`。
- **鉴权**：请求头 `Authorization: Bearer <API Key>`，API Key 只放在环境变量中。
- **请求体**：`model` 指定模型，`messages` 保存对话历史。`system` 用来设定行为约束，`user` 携带用户输入或环境反馈，`assistant` 保存模型此前的回复。
- **响应**：脚本读取 `choices[0].message.content`，也就是第一个候选回复中的文本。

“OpenAI-compatible”表示其他服务复用了类似的请求和响应格式，不代表它们一定支持全部 OpenAI 参数，实际能力仍以对应服务商的文档为准。完整字段可以查阅 [OpenAI Chat Completions API 参考文档](https://platform.openai.com/docs/api-reference/chat/create)；第一遍阅读时，重点关注 `model`、`messages` 和响应中的 `choices` 即可。

配置 OpenAI-compatible 服务。Linux／macOS（POSIX Shell）：

```bash
export OPENAI_API_KEY="你的 API Key"
export OPENAI_MODEL="你的模型名称"
export OPENAI_BASE_URL="https://api.openai.com/v1"  # 按服务商修改
```

Windows PowerShell：

```powershell
$env:OPENAI_API_KEY = "你的 API Key"
$env:OPENAI_MODEL = "你的模型名称"
$env:OPENAI_BASE_URL = "https://api.openai.com/v1"  # 按服务商修改
```

在仓库根目录创建 `examples/ch01_minimal_agent.py`：

````python
"""A deliberately minimal coding agent, without the project harness."""

import os
import re
import subprocess

import httpx

# 用正则提取模型回复中的第一个 bash 代码块。
COMMAND_PATTERN = re.compile(r"```bash\s*\n(.*?)```", re.DOTALL)
SYSTEM_PROMPT = """你是编码智能体。需要执行命令时，只输出一个 bash 代码块：
```bash
命令
```
任务完成时，直接用普通文本回答，不要再输出 bash 代码块。"""


def main() -> None:
    # 兼容服务使用“Base URL + /chat/completions”作为请求地址。
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")

    # 消息历史会随每轮交互增长，并在下次请求时完整发送给模型。
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": input("任务：")},
    ]

    # 限制最多 8 轮，避免模型与命令执行形成无限循环。
    for _ in range(8):
        # 把当前完整历史发给模型，请求下一条助手消息。
        response = httpx.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={"model": os.environ["OPENAI_MODEL"], "messages": messages},
            timeout=60,
        )
        response.raise_for_status()

        # 本示例只读取第一个候选回复中的文本内容。
        content = response.json()["choices"][0]["message"]["content"]
        print(f"\n{content}")
        messages.append({"role": "assistant", "content": content})

        # 没有 bash 代码块时，把这条回复视为最终答案并结束。
        match = COMMAND_PATTERN.search(content)
        if match is None:
            return

        command = match.group(1).strip()
        print(f"\n$ {command}")

        # Windows 与 Linux／macOS 使用不同的 Shell 启动方式。
        argv = (
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                command,
            ]
            if os.name == "nt"
            else ["/bin/sh", "-c", command]
        )

        # 子进程继承其他环境变量，但不把模型 API Key 暴露给它。
        environment = os.environ.copy()
        environment.pop("OPENAI_API_KEY", None)

        # 捕获退出码、标准输出和标准错误，作为环境返回的观察结果。
        result = subprocess.run(
            argv,
            cwd=os.getcwd(),
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )

        # 把观察结果写回消息历史，让模型据此决定下一步。
        messages.append(
            {
                "role": "user",
                "content": (
                    f"<observation>\nexit_code: {result.returncode}\n"
                    f"<stdout>\n{result.stdout}\n</stdout>\n"
                    f"<stderr>\n{result.stderr}\n</stderr>\n</observation>"
                ),
            }
        )

    print("已达到 8 轮上限，停止。")


if __name__ == "__main__":
    main()
````

!!! note "同一份脚本如何跨平台执行命令"
    `os.name == "nt"` 时，Windows 使用 `powershell.exe -Command`；Linux 和 macOS 都进入另一个分支，使用系统自带的 `/bin/sh -c`。提示词中的 `bash` 代码块只是模型与程序约定的动作标记，不要求 macOS 或 Linux 安装额外 Shell。三个平台的 Python 源码和 `uv run` 命令完全相同。

运行：

```bash
uv run python examples/ch01_minimal_agent.py
```

看到“任务：”后，可以输入：

```text
查看当前目录中的文件，判断这是不是 Python 项目。只做读取，不要修改文件。
```

如果模型先返回一个 Bash 块，程序会执行它；命令输出成为下一轮的用户消息；模型随后可以给出最终回答。你已经看到了 Coding Agent 最基本的数据流：

```text
用户任务 → 模型 → Bash 动作 → 命令执行 → Observation → 模型 → 最终回答
```

!!! tip "Agent 的核心并不神秘"
    模型本身没有执行命令的能力。是外面的循环把文本变成动作，再把环境反馈写回消息历史。后面的工程化工作，都是为了让这个简单闭环更可靠、更安全、更容易测试。

!!! danger "这只是起点，不是可长期使用的工具"
    这段代码会尝试抢救第一个 Bash 块，不能可靠处理多个块和未闭合块；它会直接执行模型命令，输出没有长度预算；网络、鉴权、空响应和重试也没有系统处理。正因为这些省略，下面才需要重新设计模型边界、动作协议和执行器。

> **本章主线**：开篇脚本证明了最小闭环可以很简单；接下来退回模型边界，建立一个可替换、可测试、失败时可诊断的基础。

开篇版本直接使用供应商字典、正则和子进程，因此足够短，也把许多问题留给了运气。本章接下来的任务是退回最小闭环的第一条边：**向模型发送一组消息，得到一个可检查的响应。**

我们会定义统一消息和 `Model` 接口，再实现一个 OpenAI-compatible 适配器。开篇脚本与未来主线都能接入真实模型，但只有后者让后续 Agent 循环不依赖供应商字典，并能注入确定性的 Fake Model。

!!! note "本章地图"
    **统一消息 → Model Protocol → HTTP 适配器 → 错误与重试 → 离线测试**

    这条路线从内向外的依赖方向展开：先确定核心需要什么，再让外部服务适应核心，而不是让供应商的数据结构支配整个项目。

!!! tip "阅读建议"
    第一次阅读时，先沿着图 1-1 理解依赖方向，再运行本章测试。第二次阅读时，重点观察 `_decode()` 和重试循环：真正决定模型层可靠性的，往往是这些“不成功路径”。

**本章关键词**：`ModelRequest`、`ModelResponse`、`Protocol`、异常分类、有限重试、`MockTransport`、Fake Model。

## 学习目标

完成本章后，你将能够：

1. 用几十行代码解释并运行“模型 → 命令 → 观察 → 模型”的最小闭环。
2. 使用 Python 3.12+ 和 uv 建立可复现的项目环境。
3. 定义不依赖具体供应商的消息、请求和响应类型。
4. 实现一个 OpenAI-compatible Chat Completions 适配器。
5. 区分鉴权失败、无效请求、服务暂不可用和响应格式错误。
6. 对明确的瞬态错误进行有限重试，而不是无限重试所有异常。
7. 使用 `MockTransport` 和 Fake Model 离线验证行为。

## 前置知识

你需要：

- 能编写基础 Python，了解类、函数和类型标注。
- 能在命令行中运行程序。
- 了解虚拟环境的基本作用。
- 安装 uv，并能使用 `uv --version` 确认它可用。

不需要提前理解 Agent、Tool Calling、异步编程或 MCP。本章使用同步代码。

## 故障或需求演示

最短的模型调用可能只有几行：

```python
response = client.post("/chat/completions", json=payload)
data = response.json()
answer = data["choices"][0]["message"]["content"]
```

它在理想情况下可以工作，却把大量假设藏在代码里：

- 假设网络永远可用。
- 假设 HTTP 状态一定是 200。
- 假设响应一定是预期 JSON。
- 假设 `choices` 非空，`message.content` 一定是字符串。
- 假设所有错误都值得重试。
- 假设后续所有模块都愿意直接处理供应商字典。

只要其中一个假设不成立，调用者拿到的就可能是 `KeyError`、原始 HTTP 异常，甚至一段无法解释的空内容。如果 Agent 循环直接建立在这些假设上，循环会把协议问题、网络问题和模型行为混在一起。

本章要解决的问题不是“如何多写几个异常捕获”，而是：**调用者到底应该看到怎样的稳定接口？**

## 原理

### 供应商字典不是内部消息

内部消息只表达本项目需要的语义：

```text
Message
├── role: system | user | assistant
└── content: str
```

模型请求和响应也保持供应商无关：

```text
ModelRequest              ModelResponse
├── messages              ├── content
├── model                 ├── model
└── max_tokens            ├── stop_reason
                          └── usage
```

只有在适配器内部，我们才把 `Message` 转成 OpenAI-compatible 字典；也只有适配器知道 `choices[0].message.content` 这种路径。

这样，Agent 循环将来只依赖 `Model` 接口，不依赖某个 HTTP SDK，也不依赖某个供应商的 JSON 结构。

![Agent、Model Protocol、OpenAI-compatible 适配器与外部 API 的依赖方向，以及 Fake Model 的替换位置](../assets/images/chapter-01/model-boundary.svg)

*图 1-1　模型边界。沿着调用方向阅读：统一消息在适配器中才被转换成供应商字典；Fake Model 与真实适配器实现同一接口。*

### 错误要按行动方式分类

错误分类的目的不是让异常名称更漂亮，而是回答“下一步能做什么”：

| 类型 | 例子 | 默认行动 |
| --- | --- | --- |
| 鉴权失败 | 401、403 | 检查凭据，不重试 |
| 无效请求 | 400、404、422 | 修改请求，不重试 |
| 瞬态服务错误 | 429、500、502、503、504 | 有限退避重试 |
| 网络错误 | 连接失败、超时 | 有限退避重试 |
| 响应格式错误 | 非 JSON、缺少 `choices` | 报告协议错误，不盲目重试 |
| 空响应 | 200 但 `content` 为空 | 在明确预算内重试 |

这里把空响应单独列出，是因为它与畸形 JSON 不同：HTTP 和基本结构都有效，只是内容暂时不可用。是否允许某种空响应重试，应是明确策略，而不是意外副作用。

!!! abstract "工程视角｜异常分类也是接口设计"
    设计异常层级时，先写调用者的处理代码，再决定异常名称。如果两种失败需要采取相同行动，它们可以共享一个异常类别；如果一种需要修改凭据、另一种只需稍后重试，就不应把它们都压成笼统的 `RuntimeError`。

### 重试必须有预算

本章的 `max_retries=2` 表示首次请求之后最多再试 2 次，总尝试次数最多为 3。退避优先使用数字形式的 `Retry-After`；否则使用指数退避加抖动，并设置上限。

重试不能解决鉴权失败，也不能修复错误的 JSON Schema。对这些错误立即失败，反而更容易诊断。

![网络错误、HTTP 状态、空响应和响应格式错误的分类动作及调用者看到的结果](../assets/images/chapter-01/error-retry-flow.svg)

*图 1-2　错误分类与有限重试决策表。只有标为“可重试”的路径进入退避；所有路径都受同一个尝试预算约束。*

!!! warning "不要自动重放有副作用的操作"
    本章重试的是一次只读式的模型补全请求。后续章节引入文件写入或 Shell 命令后，不能因为外层模型调用超时就盲目重放整个动作序列；超时并不证明副作用没有发生。

## 实现

### 1. 建立 uv 项目

项目的包目录采用 `src` 布局：

```text
.
├── pyproject.toml
├── src/
│   └── coding_agent/
│       └── __init__.py
└── tests/
    └── unit/
        └── test_smoke.py
```

初始 `pyproject.toml` 可以只包含构建和测试所需配置：

```toml
[project]
name = "coding-agent"
version = "0.1.0"
description = "Build a coding agent from zero, in Python."
requires-python = ">=3.12"
dependencies = []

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

[tool.ruff]
target-version = "py312"
line-length = 88
src = ["src", "tests"]
extend-exclude = ["docs"]

[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP", "SIM"]
```

添加依赖并同步环境：

```bash
uv add httpx
uv add --dev pytest ruff zensical
uv sync
```

httpx 负责 HTTP；pytest 和 Ruff 是开发工具；Zensical 用于构建你正在阅读的书籍。`uv.lock` 记录解析后的依赖版本，应与 `pyproject.toml` 一起保留。

!!! tip "把锁文件当作可复现环境的一部分"
    `pyproject.toml` 表达依赖约束，`uv.lock` 锁定本次解析结果。团队开发或重建环境时使用 `uv sync --frozen`，可以避免命令顺手改写锁文件。依赖同步与测试仍然可以联网，但**测试行为不应依赖真实模型服务**。

给 `src/coding_agent/__init__.py` 添加最小元数据：

```python
"""A coding agent built incrementally alongside an open book."""

__version__ = "0.1.0"
```

再写第一个测试 `tests/unit/test_smoke.py`：

```python
import coding_agent


def test_version() -> None:
    assert coding_agent.__version__ == "0.1.0"
```

运行：

```bash
uv run pytest tests/unit/test_smoke.py -v
```

如果严格采用测试先行，可以先写测试、观察它因缺少 `__version__` 而失败，再添加实现。失败必须来自缺失行为，而不是测试文件写错。

### 2. 定义统一消息

`src/coding_agent/messages.py` 使用不可变数据类。不可变性让一次模型请求中的历史不会被后续步骤悄悄修改。

!!! note "不可变对象不等于不可变历史"
    `frozen=True` 防止修改已经创建的 `Message` 或 `ModelRequest`，但并不会自动让会话历史只追加。历史语义仍取决于外层容器和更新方式；后续会话章节会单独处理这一约束。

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
            raise ValueError("模型请求必须包含至少一条消息")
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

这里有意不加入供应商原始字典。以后如果需要保存供应商元数据，也应通过显式字段扩展，而不是让调用者任意穿透内部结构。

### 3. 定义模型异常

在 `src/coding_agent/errors.py` 中，本章先关注下面的异常层级：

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
```

当前主线文件还包含后续章节使用的动作、执行器和限制异常。逐步实现时，不必在第一章就创建它们。

### 4. 定义 Model 接口

`src/coding_agent/model.py` 先集中声明本章适配器需要的导入。后续代码块都取自同一个文件，不再重复这些导入：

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
```

模型的核心只有一个小接口，另有一个仅供适配器内部重试控制使用的空响应异常：

```python
class Model(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse: ...


class _EmptyResponseError(Exception):
    pass
```

`Protocol` 使用结构化类型：一个类不需要继承 `Model`，只要提供同名、同参数和同返回类型的方法，就可以被当作模型使用。`_EmptyResponseError` 只区分“内容为空、可以重试”这一内部控制流；预算耗尽后，适配器会把它转换为公开的 `ModelResponseError`。

这让真实适配器和测试假模型拥有同一边界。

### 5. 发送 OpenAI-compatible 请求

适配器接收一个外部创建的 `httpx.Client`。这样，调用者负责 base URL、鉴权头和超时，测试则可以注入 `MockTransport`。

```python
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
```

`sleep` 和 `jitter` 可以注入，是为了让重试测试不必真的等待，也不必依赖随机数碰巧取到某个值。

请求字典只在 `complete()` 内生成：

```python
payload = {
    "model": request.model,
    "messages": [
        {"role": message.role, "content": message.content}
        for message in request.messages
    ],
    "max_tokens": request.max_tokens,
}
```

注意客户端调用使用相对路径：

```python
response = self._client.post("chat/completions", json=payload)
```

当 base URL 是 `https://example.com/v1/` 时，最终地址是 `https://example.com/v1/chat/completions`。

### 6. 归一化响应

响应解码负责把供应商结构转换为 `ModelResponse`。当前主线的 `_decode()` 完整实现了以下检查：

```python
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
```

`raise ... from exc` 保留异常链，方便开发时定位根因；对用户展示的异常消息则不带完整响应体，避免把可能敏感的供应商诊断写进日志。

### 7. 加入有限重试

当前主线用 `_RETRYABLE_STATUS` 明确列出可重试状态：

```python
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
```

主循环的关键结构如下：

```python
for attempt in range(self._max_retries + 1):
    try:
        response = self._client.post("chat/completions", json=payload)
    except httpx.TransportError as exc:
        if attempt == self._max_retries:
            raise ModelError(f"模型网络请求在 {attempt + 1} 次尝试后失败") from exc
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
```

非重试错误和退避计算分别是：

```python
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
```

M1 只解析数字秒数形式的 `Retry-After`。HTTP 日期形式可以在确有需求时增加，不必现在扩展。

### 8. 可选：调用真实模型

下面的实践需要你自己的 OpenAI-compatible 服务、模型名称和 API Key。密钥只通过环境变量提供，不要写入源码、测试或书籍。

!!! warning "密钥与在线验证边界"
    不要把真实 API Key 粘贴到代码块、测试夹具、终端记录或问题反馈中，也不要为了“确认它能用”而把在线调用加入默认测试。在线实践可能产生费用，结果还会受网络和供应商状态影响；本章的验收只依赖离线测试。

```python
import os

import httpx

from coding_agent.messages import Message, ModelRequest
from coding_agent.model import OpenAICompatibleModel

api_key = os.environ["OPENAI_API_KEY"]
model_name = os.environ["OPENAI_MODEL"]
base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1/")

with httpx.Client(
    base_url=base_url,
    headers={"Authorization": f"Bearer {api_key}"},
    timeout=60.0,
) as client:
    model = OpenAICompatibleModel(client=client)
    response = model.complete(
        ModelRequest(
            messages=(Message(role="user", content="Reply with OK."),),
            model=model_name,
            max_tokens=16,
        )
    )

print(response.content)
```

这只是可选在线实践。本章的完成不依赖它；如果没有运行，应明确记录“真实模型未验证”。

## 测试

### MockTransport 与 Fake Model 的分工

本章使用两种测试替身：

- `httpx.MockTransport`：代替网络，验证 HTTP 状态、请求 JSON、响应解码和重试。
- `Fake Model`：代替整个模型接口，供后续 Agent 循环编排响应。

不要把二者混为一层。模型适配器测试需要检查 HTTP；Agent 行为测试则不应关心 HTTP。**测试层级越清晰，失败时越容易判断该修哪一层。**

![MockTransport 测试真实 HTTP 适配器，Fake Model 在 Model 接口边界测试 Agent，两者互不依赖](../assets/images/chapter-01/test-doubles.svg)

*图 1-3　测试替身的分工。MockTransport 保留真实适配器代码，Fake Model 则把整个模型实现替换为确定性脚本。*

### 测试成功响应

`tests/unit/test_model.py` 先准备本章示例需要的导入，以及两个可复用的小工厂。`make_request()` 构造统一请求；`success_response()` 构造后续重试测试也会使用的成功响应：

```python
import json

import httpx
import pytest

from coding_agent.errors import ModelAuthenticationError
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
            "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 1},
        },
    )
```

下面的测试既验证输出，也验证发送给供应商的 URL 和 JSON 请求体：

```python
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
```

### 测试鉴权失败不重试

```python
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
```

这里同时验证两件事：只调用一次，以及异常文本不泄露响应体。

### 测试 Retry-After

```python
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
```

测试没有等待 2.5 秒，只记录了适配器要求休眠的时长。时间相关代码因此可以保持确定性。

### 为后续章节准备 Fake Model

`tests/conftest.py` 中的 Fake Model 按脚本返回响应或抛出异常：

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

它保存每次请求，因此后续章节可以断言 Agent 是否把工具观察结果写回历史。

!!! tip "让测试替身“失败得响亮”"
    脚本耗尽时立即抛出 `AssertionError`，比返回一个默认响应更好。默认响应可能掩盖 Agent 多调用了一次模型的问题；明确失败会把编排错误直接暴露在测试中。

### 运行本章测试

本章对应：

- `tests/unit/test_smoke.py`
- `tests/unit/test_messages.py`
- `tests/unit/test_model.py`

常规环境运行：

```bash
uv run pytest \
  tests/unit/test_smoke.py \
  tests/unit/test_messages.py \
  tests/unit/test_model.py \
  -q
```

当前开发机由于 OneDrive 中文路径的可编辑安装兼容问题，实际采用非可编辑安装，并显式从 `src/` 加载源码：

```bash
PYTHONPATH=src uv run --no-sync pytest \
  tests/unit/test_smoke.py \
  tests/unit/test_messages.py \
  tests/unit/test_model.py \
  -q
```

本章测试基线为 **16 项通过**。这个结论来自离线测试，不代表真实模型 API 已验证。

再运行静态检查和格式检查：

```bash
uv run ruff check .
uv run ruff format --check .
```

## 对照实验

### 实验 1：鉴权失败会不会浪费重试预算

把 MockTransport 固定为返回 401，将 `max_retries` 改为 5。预期仍只调用 1 次。如果把所有 HTTP 错误都放进同一个重试分支，这个实验会暴露无意义重试。

### 实验 2：网络错误与畸形 JSON 的区别

分别让 handler：

1. 抛出 `httpx.ConnectError`。
2. 返回 `200` 和 `b"not-json"`。

第一种情况在预算内重试；第二种立即抛出 `ModelResponseError`。不要把两种失败合并成“模型不可用”。

### 实验 3：空响应是否会耗尽预算

让 handler 持续返回：

```json
{"choices": [{"message": {"content": ""}}]}
```

将 `max_retries` 设为 1，预期总调用次数为 2，最后得到“模型持续返回空响应”。这说明空响应恢复也有明确上限。

### 实验 4：错误信息是否泄露响应体

让 500 响应包含一段模拟敏感文本，断言最终异常不包含这段文本。安全测试不一定要攻击复杂系统，检查日志和错误边界同样重要。

## 常见错误

1. **把供应商字典传遍项目**：短期少写几个类，长期让核心与某个协议绑定。
2. **对所有异常无限重试**：鉴权错误和无效请求不会因此自愈。
3. **只测试真实模型**：结果受网络、模型版本和随机性影响，无法稳定回归。
4. **在测试中真实休眠**：重试逻辑因此变慢，且容易不稳定。
5. **把响应体直接放进用户异常**：可能泄露敏感诊断，也不一定包含有用信息。
6. **把 Fake Model 写成另一套 Agent**：它只需要按脚本返回结果，不应复制被测逻辑。
7. **看到测试通过就声称在线调用成功**：MockTransport 证明的是适配器行为，不是供应商当前可用性。

## 练习

### 练习 1：503 的尝试次数

添加一个测试：前两次返回 503，第三次返回成功。设置 `max_retries=2`，断言总调用次数为 3，并记录两次休眠。

### 练习 2：无效 Retry-After

让 429 响应携带 `Retry-After: soon`。注入固定 `jitter=lambda: 0.0`，断言代码使用本地指数退避，而不是抛出 `ValueError`。

### 练习 3：拒绝负数 token 用量

构造 `Usage(prompt_tokens=-1, completion_tokens=0)`，断言得到包含“不能为负数”的 `ValueError`。再思考：为什么这个检查应放在数据对象中，而不是留给 UI？

### 练习 4：空响应与缺失 content

分别测试空字符串和完全缺少 `content` 的响应。前者可以有限重试，后者属于响应格式错误。保持二者异常和调用次数不同。

### 练习 5：画出依赖方向

画出 `Agent → Model → OpenAICompatibleModel → httpx` 的依赖方向，再画出 Fake Model 所在位置。注意 Fake Model 不应依赖 OpenAI-compatible 适配器。

## 开源源码阅读

### mini-SWE-agent

阅读 [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) 时，先关注它如何把模型调用保持在较小边界内，以及最小循环为什么不需要一个大型框架。本章不照搬它的完整配置和运行环境。

### 旧版 kimi-cli

阅读 [MoonshotAI/kimi-cli](https://github.com/MoonshotAI/kimi-cli) 时，可以观察模型相关能力与 Agent 控制流的分层。它包含比本章更多的产品机制；当前只借鉴边界，不提前引入异步、会话和审批系统。

阅读源码时，始终区分三件事：

1. 参考项目实际做了什么。
2. 本项目当前已经实现什么。
3. 哪些能力留到后续章节。

## 本章小结

开篇脚本已经让 Agent 执行动作；本章主线则退回第一步，确定了它最重要的外部边界：

- **统一消息**把核心语义与供应商 JSON 分开。
- **Model Protocol**让真实模型和 Fake Model 可以互换。
- **异常分类与有限预算**让失败可诊断，让重试有明确终点。
- **分层测试替身**让 HTTP 适配器和未来 Agent 闭环都能独立验证。

下一章会在这个边界之上加入动作协议。届时模型返回的不再只是给人阅读的文本，还可能是一条需要解析、执行并反馈结果的命令。

## 本章检查点

完成本章后，确认：

!!! tip "建议的自测顺序"
    先运行离线测试，再完成对照实验，最后核对下面的检查点。如果某一项只能通过真实模型碰巧验证，说明测试边界还需要调整。

- [ ] `uv sync --frozen` 能按锁文件同步环境。
- [ ] `Message` 只接受 `system`、`user`、`assistant`。
- [ ] `ModelRequest` 拒绝空消息、空模型名和非正数 `max_tokens`。
- [ ] Agent 核心可以只依赖 `Model.complete()`，不接触供应商字典。
- [ ] 401／403 和无效请求不重试。
- [ ] 429、指定 5xx、网络错误和空响应具有有限重试预算。
- [ ] `Retry-After` 和退避可以通过注入时钟相关函数进行确定性测试。
- [ ] 错误消息不包含模拟敏感响应体。
- [ ] 本章 16 项离线测试通过，Ruff 和格式检查通过。
- [ ] 如果没有运行真实 API，验证记录明确写“真实模型未验证”。

[下一章：让模型采取行动](02-actions-and-observations.md)，我们会给模型文本增加一个最小动作协议：模型不再只是回答问题，而是请求执行一条 Shell 命令，并读懂命令返回的 Observation。
