# 第 6 章：从文本动作到原生 Tool Calling Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 将主线 Agent 从 Bash fenced block 文本协议迁移到原生 Tool Calling，用统一消息、供应商适配器、工具注册表和 Schema 校验实现可测试的结构化调用，并完成第 6 章中文书籍与配图。

**Architecture:** `messages.py` 保存供应商无关的 `ToolCall`、消息与模型请求／响应；`tools.py` 负责工具定义、注册、参数校验和同步顺序调度；`model.py` 独占 OpenAI-compatible 字典编解码；`agent.py` 只处理通用调用与运行预算；`cli.py` 是组合根，注册唯一 Shell 工具并传入执行环境。主循环不保留文本协议运行时 fallback，`protocol.py` 仅作为前序章节的已发布历史实现保留。

**Tech Stack:** Python 3.12+、uv、dataclasses、httpx、jsonschema、pytest、Ruff、Zensical、原创 SVG。

## Global Constraints

- 只完成 M2 第 6 章；不得提前实现 `list_files`、`read_file`、`search_text`、文件写入、Workspace 路径安全、权限矩阵或后续里程碑骨架。
- 使用 Python 3.12+ 和 uv；核心循环、工具调度、上下文及会话机制自行实现，不引入现成 Agent 框架。
- 主线只有一套实现；不维护“教程版”和“产品版”两条运行路径。
- Core 不依赖 OpenAI 原始字典，不读取终端；供应商格式只存在于 `model.py`。
- 工具参数必须在 handler 之前完成 JSON、对象类型和 JSON Schema 校验；未知工具与非法参数均不得产生副作用。
- 同一模型响应中的多个工具调用按返回顺序执行，不引入并行调度；每个 `tool` 消息用 `tool_call_id` 关联原调用。
- 任一步骤中只要有一个工具结果失败，该步骤就计为一次连续错误；全部成功才清零。
- 保留步数、总时间、连续错误和命令超时限制；每个工具执行前重新检查总剩余时间。
- `--allow-shell` 继续是唯一 Shell 启动授权；工作目录不是安全沙箱，本章不引入新权限模型。
- Windows 使用 PowerShell，POSIX 使用 `/bin/sh`；子进程继续使用 UTF-8、环境白名单和输出截断。
- 所有核心测试默认离线；不访问真实模型。真实模型 API 仍须标为“未验证”，除非本轮实际运行。
- 书籍按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织，示例必须来自最终实现。
- 本章完成只表示“M2 进行中，第 6 章完成”，不能宣称 M2 已验收。
- 未经用户明确要求，不执行 `git add`、`git commit`、`git push`、`git reset`、`git rebase` 或其他 Git 写操作；本计划不设置提交步骤。

## Current State and File Map

当前 `main` 与 `origin/main` 同步，工作区干净。M1 的 `Agent` 仍从 assistant 文本解析 Bash block，并把 Observation 作为 `user` 消息回传。`jsonschema` 当前不在项目依赖和本机 `.venv` 中，因此 Task 2 必须同时更新声明、锁文件和依赖环境。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/messages.py` | 通用 `ToolCall`、带调用与关联 ID 的消息、携带工具定义的请求、结构化响应 |
| `src/coding_agent/tools.py` | 新建：工具定义、结果、执行上下文、注册表、Schema 校验与调度 |
| `src/coding_agent/model.py` | OpenAI-compatible 请求／响应和通用结构之间的双向转换 |
| `src/coding_agent/agent.py` | 原生 Tool Calling 主循环，删除文本动作解析依赖 |
| `src/coding_agent/cli.py` | 注册 Shell 工具并组装新的 Agent 依赖 |
| `src/coding_agent/protocol.py` | 不改；前序章节的历史文本协议实现 |
| `tests/unit/test_messages.py` | 消息不变量、调用结构和工具请求测试 |
| `tests/unit/test_tools.py` | 新建：注册、未知工具、JSON／Schema 错误、零副作用和上下文测试 |
| `tests/unit/test_model.py` | 请求编码、响应归一化、空内容规则、结构错误不重试 |
| `tests/unit/test_agent.py` | 单调用、多调用、错误恢复、关联 ID 与全部预算测试 |
| `tests/unit/test_cli.py` | 新组合根接口、Shell 注册、既有 CLI 契约 |
| `pyproject.toml`、`uv.lock` | 声明并锁定 `jsonschema` |
| `book/foundations/06-native-tool-calling.md` | 新建第 6 章正文 |
| `book/assets/images/chapter-06/text-vs-native-tools.svg` | 新建：文本协议与原生调用对比图 |
| `book/assets/images/chapter-06/tool-call-flow.svg` | 新建：请求、调用关联、校验与结果反馈图 |
| `zensical.toml`、`book/index.md`、`README.md` | 发布导航、当前能力与未验证边界 |
| `AGENTS.md`、`docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 当前阶段和章节状态同步 |

---

### Task 1: 扩展供应商无关的消息契约

**Files:**
- Modify: `tests/unit/test_messages.py`
- Modify: `src/coding_agent/messages.py`

**Interfaces:**
- Produces: `ToolCall(id: str, name: str, arguments: str)`。
- Produces: `Message(role, content, tool_calls=(), tool_call_id=None)`；`Role` 增加 `"tool"`。
- Produces: `ModelRequest(messages, model, max_tokens=2048, tools=())`。
- Produces: `ModelResponse(content, model, stop_reason=None, usage=None, tool_calls=())`。

- [x] **Step 1: 写入失败的消息不变量测试**

在 `tests/unit/test_messages.py` 增加导入和测试；把“拒绝 tool 角色”的旧测试改为“校验 tool 关联 ID”：

```python
from coding_agent.messages import (
    Message,
    ModelRequest,
    ModelResponse,
    ToolCall,
    Usage,
)


def test_tool_call_requires_identity_and_raw_json_arguments() -> None:
    call = ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}')
    assert call.arguments == '{"command":"pwd"}'

    with pytest.raises(ValueError, match="id"):
        ToolCall(id="", name="shell", arguments="{}")
    with pytest.raises(ValueError, match="name"):
        ToolCall(id="call-1", name="", arguments="{}")
    with pytest.raises(TypeError, match="arguments"):
        ToolCall(id="call-1", name="shell", arguments={})  # type: ignore[arg-type]


def test_tool_message_requires_matching_id_and_rejects_nested_calls() -> None:
    call = ToolCall(id="call-1", name="shell", arguments="{}")
    message = Message(role="tool", content="ok", tool_call_id="call-1")
    assert message.tool_call_id == "call-1"

    with pytest.raises(ValueError, match="tool_call_id"):
        Message(role="tool", content="missing id")
    with pytest.raises(ValueError, match="assistant"):
        Message(role="tool", content="nested", tool_call_id="call-1", tool_calls=(call,))
    with pytest.raises(ValueError, match="tool_call_id"):
        Message(role="user", content="wrong", tool_call_id="call-1")


def test_assistant_message_and_response_can_carry_tool_calls() -> None:
    call = ToolCall(id="call-1", name="shell", arguments="{}")
    message = Message(role="assistant", content="", tool_calls=(call,))
    response = ModelResponse(content="", model="fake", tool_calls=(call,))
    request = ModelRequest(
        messages=(message,),
        model="fake",
        tools=(),
    )
    assert message.tool_calls == (call,)
    assert response.tool_calls == (call,)
    assert request.tools == ()


def test_non_assistant_message_cannot_carry_calls() -> None:
    call = ToolCall(id="call-1", name="shell", arguments="{}")
    with pytest.raises(ValueError, match="assistant"):
        Message(role="user", content="", tool_calls=(call,))
```

- [x] **Step 2: 运行测试并确认因接口尚未存在而失败**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_messages.py -q`

Expected: FAIL；导入 `ToolCall` 失败，或新角色／参数断言失败。

- [x] **Step 3: 实现最小消息契约**

将 `src/coding_agent/messages.py` 改为以下完整实现：

```python
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from coding_agent.tools import ToolDefinition

Role = Literal["system", "user", "assistant", "tool"]
_VALID_ROLES = {"system", "user", "assistant", "tool"}


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("工具调用 id 不能为空")
        if not self.name.strip():
            raise ValueError("工具调用 name 不能为空")
        if not isinstance(self.arguments, str):
            raise TypeError("工具调用 arguments 必须保留为 JSON 字符串")


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None

    def __post_init__(self) -> None:
        if self.role not in _VALID_ROLES:
            raise ValueError(f"未知消息角色: {self.role}")
        if not isinstance(self.content, str):
            raise TypeError("消息 content 必须是字符串")
        if self.tool_calls and self.role != "assistant":
            raise ValueError("只有 assistant 消息可以携带 tool_calls")
        if self.role == "tool" and not self.tool_call_id:
            raise ValueError("tool 消息必须包含 tool_call_id")
        if self.role != "tool" and self.tool_call_id is not None:
            raise ValueError("只有 tool 消息可以包含 tool_call_id")


@dataclass(frozen=True, slots=True)
class ModelRequest:
    messages: tuple[Message, ...]
    model: str
    max_tokens: int = 2048
    tools: tuple[ToolDefinition, ...] = ()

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
    tool_calls: tuple[ToolCall, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.content, str):
            raise TypeError("模型响应 content 必须是字符串")
        if not self.model.strip():
            raise ValueError("响应 model 不能为空")
```

- [x] **Step 4: 运行消息测试**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_messages.py -q`

Expected: PASS。`TYPE_CHECKING` 避免 `messages.py` 与后续 `tools.py` 的运行时循环导入。

---

### Task 2: 建立注册表和参数零副作用边界

**Files:**
- Modify: `pyproject.toml`
- Modify: `uv.lock`
- Create: `tests/unit/test_tools.py`
- Create: `src/coding_agent/tools.py`

**Interfaces:**
- Consumes: `ToolCall(id, name, arguments)`。
- Produces: `ToolDefinition(name, description, parameters)`、`ToolResult(content, is_error=False)`、`ToolContext(timeout)`。
- Produces: `ToolRegistry.register(definition, handler) -> None`、`ToolRegistry.definitions -> tuple[ToolDefinition, ...]`、`ToolRegistry.dispatch(call, context=...) -> ToolResult`。
- Handler signature: `(arguments: dict[str, Any], context: ToolContext) -> ToolResult`。

- [x] **Step 1: 声明并安装 JSON Schema 校验器**

Run:

```bash
uv add --no-sync "jsonschema>=4.25.0"
uv sync --no-install-project
uv run --no-sync python -c "import jsonschema; print(jsonschema.__version__)"
```

Expected: `pyproject.toml` 和 `uv.lock` 包含 `jsonschema`；最后一条命令打印实际版本。`--no-install-project` 避开本机 editable install 权限问题，不改变项目源码。

- [x] **Step 2: 写入注册、校验和零副作用失败测试**

创建 `tests/unit/test_tools.py`：

```python
import json

import pytest

from coding_agent.messages import ToolCall
from coding_agent.tools import (
    ToolContext,
    ToolDefinition,
    ToolRegistry,
    ToolResult,
)


def definition() -> ToolDefinition:
    return ToolDefinition(
        name="shell",
        description="Run a command",
        parameters={
            "type": "object",
            "properties": {"command": {"type": "string", "minLength": 1}},
            "required": ["command"],
            "additionalProperties": False,
        },
    )


def context() -> ToolContext:
    return ToolContext(timeout=5.0)


def test_registry_defines_and_dispatches_valid_call() -> None:
    registry = ToolRegistry()
    observed: list[tuple[dict[str, object], float]] = []

    def handler(arguments: dict[str, object], context: ToolContext) -> ToolResult:
        observed.append((arguments, context.timeout))
        return ToolResult(content="ok")

    registry.register(definition(), handler)
    result = registry.dispatch(
        ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
        context=context(),
    )

    assert result == ToolResult(content="ok")
    assert observed == [({"command": "pwd"}, 5.0)]
    assert registry.definitions == (definition(),)


def test_duplicate_tool_name_is_rejected() -> None:
    registry = ToolRegistry()
    registry.register(definition(), lambda arguments, context: ToolResult("first"))
    with pytest.raises(ValueError, match="重复"):
        registry.register(definition(), lambda arguments, context: ToolResult("second"))


def test_invalid_schema_is_rejected_at_registration() -> None:
    registry = ToolRegistry()
    invalid = ToolDefinition(name="bad", description="bad", parameters={"type": 42})
    with pytest.raises(ValueError, match="Schema"):
        registry.register(invalid, lambda arguments, context: ToolResult("never"))


@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        ("missing", "{}", "未知工具"),
        ("shell", "not-json", "JSON"),
        ("shell", "[]", "对象"),
        ("shell", "{}", "command"),
        ("shell", '{"command":1}', "string"),
        ("shell", '{"command":"pwd","extra":true}', "extra"),
    ],
)
def test_invalid_call_never_runs_handler(name: str, arguments: str, message: str) -> None:
    registry = ToolRegistry()
    calls: list[dict[str, object]] = []
    registry.register(
        definition(),
        lambda arguments, context: calls.append(arguments) or ToolResult("unexpected"),
    )

    result = registry.dispatch(
        ToolCall(id="call-1", name=name, arguments=arguments),
        context=context(),
    )

    assert result.is_error is True
    assert message in result.content
    assert calls == []


def test_error_content_is_json_for_consistent_tool_feedback() -> None:
    registry = ToolRegistry()
    registry.register(definition(), lambda arguments, context: ToolResult("unused"))
    result = registry.dispatch(
        ToolCall(id="call-1", name="shell", arguments="{}"),
        context=context(),
    )
    payload = json.loads(result.content)
    assert payload["error"]["type"] == "invalid_arguments"
    assert "command" in payload["error"]["message"]
```

- [x] **Step 3: 运行测试并确认模块缺失**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_tools.py -q`

Expected: FAIL，`ModuleNotFoundError: coding_agent.tools`。

- [x] **Step 4: 实现聚焦的工具模块**

创建 `src/coding_agent/tools.py`：

```python
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

from coding_agent.messages import ToolCall


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolResult:
    content: str
    is_error: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.content, str):
            raise TypeError("工具结果 content 必须是字符串")


@dataclass(frozen=True, slots=True)
class ToolContext:
    timeout: float

    def __post_init__(self) -> None:
        if self.timeout <= 0:
            raise ValueError("工具 timeout 必须大于 0")


ToolHandler = Callable[[dict[str, Any], ToolContext], ToolResult]


class ToolRegistry:
    def __init__(self) -> None:
        self._definitions: dict[str, ToolDefinition] = {}
        self._handlers: dict[str, ToolHandler] = {}
        self._validators: dict[str, Draft202012Validator] = {}

    @property
    def definitions(self) -> tuple[ToolDefinition, ...]:
        return tuple(self._definitions.values())

    def register(self, definition: ToolDefinition, handler: ToolHandler) -> None:
        if not definition.name.strip():
            raise ValueError("工具 name 不能为空")
        if not definition.description.strip():
            raise ValueError("工具 description 不能为空")
        if definition.name in self._definitions:
            raise ValueError(f"工具名称重复: {definition.name}")
        try:
            Draft202012Validator.check_schema(dict(definition.parameters))
        except SchemaError as exc:
            raise ValueError(f"工具 JSON Schema 无效: {definition.name}") from exc
        self._definitions[definition.name] = definition
        self._handlers[definition.name] = handler
        self._validators[definition.name] = Draft202012Validator(definition.parameters)

    def dispatch(self, call: ToolCall, *, context: ToolContext) -> ToolResult:
        definition = self._definitions.get(call.name)
        if definition is None:
            return self._error("unknown_tool", f"未知工具: {call.name}")
        try:
            arguments = json.loads(call.arguments)
        except json.JSONDecodeError as exc:
            return self._error("invalid_json", f"工具参数不是有效 JSON: {exc.msg}")
        if not isinstance(arguments, dict):
            return self._error("invalid_arguments", "工具参数顶层必须是 JSON 对象")
        try:
            self._validators[call.name].validate(arguments)
        except ValidationError as exc:
            return self._error("invalid_arguments", exc.message)
        return self._handlers[call.name](arguments, context)

    @staticmethod
    def _error(error_type: str, message: str) -> ToolResult:
        content = json.dumps(
            {"error": {"type": error_type, "message": message}},
            ensure_ascii=False,
        )
        return ToolResult(content=content, is_error=True)
```

- [x] **Step 5: 运行工具与消息测试**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_tools.py tests/unit/test_messages.py -q`

Expected: PASS；每个非法用例的 handler 记录均为空。handler 自身的编程异常不在本层静默吞掉。

---

### Task 3: 隔离 OpenAI-compatible 编解码

**Files:**
- Modify: `tests/unit/test_model.py`
- Modify: `src/coding_agent/model.py`

**Interfaces:**
- Consumes: `Message`、`ModelRequest`、`ToolCall`、`ToolDefinition`、`ModelResponse`。
- Produces: 请求 `tools=[{"type":"function","function":...}]`；assistant `tool_calls`；tool `tool_call_id`；归一化响应 `ModelResponse.tool_calls`。

- [x] **Step 1: 写入双向转换和结构错误测试**

在 `tests/unit/test_model.py` 导入 `ToolCall`，并新增：

```python
from coding_agent.messages import Message, ModelRequest, ToolCall
from coding_agent.tools import ToolDefinition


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
            json={"choices": [{"message": {"content": None, "tool_calls": tool_calls}}]},
        )

    client = httpx.Client(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, sleep=lambda _: None)
    with pytest.raises(ModelResponseError):
        model.complete(make_request())
    assert calls == 1
```

- [x] **Step 2: 运行测试并确认当前适配器失败**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_model.py -q`

Expected: FAIL；旧请求没有工具字段，旧解码器拒绝 `content=None`。

- [x] **Step 3: 实现供应商边界**

保留重试、退避和 HTTP 错误分类代码，在 `model.py` 增加 `Any` 与 `ToolCall` 导入，并用以下方法替换 payload 构造和 `_decode`：

```python
from typing import Any, NoReturn, Protocol
from coding_agent.messages import Message, ModelRequest, ModelResponse, ToolCall, Usage


def complete(self, request: ModelRequest) -> ModelResponse:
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
    # 后续保持现有 for attempt、HTTP 重试和 _decode 调用不变。


@staticmethod
def _encode_message(message: Message) -> dict[str, Any]:
    encoded: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        encoded["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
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
            if not isinstance(raw_call, dict) or not isinstance(raw_call["function"], dict):
                raise ModelResponseError("模型响应 tool_call 结构无效")
            function = raw_call["function"]
            call = ToolCall(
                id=raw_call["id"],
                name=function["name"],
                arguments=function["arguments"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ModelResponseError("模型响应 tool_call 字段无效") from exc
        if call.id in ids:
            raise ModelResponseError("模型响应包含重复的工具调用 id")
        ids.add(call.id)
        decoded.append(call)
    return tuple(decoded)
```

`_decode` 的消息部分使用以下完整逻辑，usage、model 和 finish_reason 校验保持原实现：

```python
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

return ModelResponse(
    content=content,
    model=model,
    stop_reason=stop_reason,
    usage=usage,
    tool_calls=tool_calls,
)
```

- [x] **Step 4: 运行适配器测试**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_model.py -q`

Expected: PASS；只有空内容且无调用的响应进入既有 `_EmptyResponseError` 有限重试，结构错误和非法调用只请求一次。

---

### Task 4: 用结构化调用替换 Agent 文本协议

**Files:**
- Modify: `tests/unit/test_agent.py`
- Modify: `src/coding_agent/agent.py`

**Interfaces:**
- Consumes: `ToolRegistry`、`ToolDefinition`、`ToolResult`、`ToolContext`、`ToolCall`。
- Produces: `Agent(model, tools, environment, config, clock=time.monotonic)`；`ModelRequest.tools` 每步取注册表定义。
- Removes from main loop: `Executor` 构造参数、`parse_action()`、`ActionParseError` 和文本 `_PROTOCOL_FEEDBACK` 的 Bash 规则。

- [x] **Step 1: 迁移控制流测试并增加多调用场景**

重写 `tests/unit/test_agent.py`，保留 Fake Model 和 Stub Executor 思路，使用以下辅助函数把 Executor 包装成 Shell 工具：

```python
def tool_response(*calls: ToolCall) -> ModelResponse:
    return ModelResponse(content="", model="fake-model", tool_calls=calls)


def shell_call(command: str, call_id: str = "call-1") -> ToolCall:
    encoded = json.dumps({"command": command})
    return ToolCall(id=call_id, name="shell", arguments=encoded)


def registry_for(executor: StubExecutor) -> ToolRegistry:
    registry = ToolRegistry()

    def shell(arguments: dict[str, object], context: ToolContext) -> ToolResult:
        result = executor.execute(str(arguments["command"]), timeout=context.timeout)
        return ToolResult(
            content=format_observation(result),
            is_error=result.timed_out or result.exit_code != 0,
        )

    registry.register(
        ToolDefinition(
            name="shell",
            description="Run a shell command",
            parameters={
                "type": "object",
                "properties": {"command": {"type": "string", "minLength": 1}},
                "required": ["command"],
                "additionalProperties": False,
            },
        ),
        shell,
    )
    return registry


def make_agent(model: FakeModel, executor: StubExecutor, **overrides: object) -> Agent:
    return Agent(
        model=model,
        tools=registry_for(executor),
        environment=executor.description,
        config=config(**overrides),
    )
```

核心可观察断言必须包含：

```python
def test_tool_observation_then_final_answer() -> None:
    model = FakeModel([tool_response(shell_call("pwd")), response("目录已查看。")])
    executor = StubExecutor([success("/tmp/test\n")])
    result = make_agent(model, executor).run("查看当前目录")

    assert result.answer == "目录已查看。"
    assert result.steps == 2
    assert executor.commands == ["pwd"]
    assert [message.role for message in result.messages] == [
        "system", "user", "assistant", "tool", "assistant"
    ]
    assert result.messages[2].tool_calls[0].id == "call-1"
    assert result.messages[3].tool_call_id == "call-1"
    assert "exit_code: 0" in model.requests[1].messages[-1].content
    assert model.requests[0].tools[0].name == "shell"


def test_multiple_calls_run_in_order_and_keep_result_ids() -> None:
    model = FakeModel(
        [
            tool_response(shell_call("first", "a"), shell_call("second", "b")),
            response("两个命令完成"),
        ]
    )
    executor = StubExecutor([success("one"), success("two")])
    result = make_agent(model, executor).run("依次执行")

    assert executor.commands == ["first", "second"]
    tool_messages = result.messages[3:5]
    assert [message.tool_call_id for message in tool_messages] == ["a", "b"]
    assert [message.content for message in tool_messages] != ["", ""]


def test_unknown_tool_is_feedback_and_never_calls_executor() -> None:
    model = FakeModel(
        [
            tool_response(ToolCall(id="x", name="missing", arguments="{}")),
            response("已报告未知工具"),
        ]
    )
    executor = StubExecutor()
    result = make_agent(model, executor).run("未知工具")

    assert result.answer == "已报告未知工具"
    assert executor.commands == []
    feedback = model.requests[1].messages[-1]
    assert feedback.role == "tool"
    assert feedback.tool_call_id == "x"
    assert "未知工具" in feedback.content


def test_empty_response_is_fed_back_and_can_recover() -> None:
    model = FakeModel([response(""), response("恢复完成")])
    result = make_agent(model, StubExecutor()).run("测试恢复")
    assert result.answer == "恢复完成"
    assert "没有工具调用" in model.requests[1].messages[-1].content
```

把原“非零命令”“成功清零”“步数”“模型调用前时间”“命令剩余预算”“模型异常”测试迁移到 `tool_response(shell_call(...))`。另写一步内部分失败的测试：

```python
def test_any_failed_result_marks_whole_step_as_failed() -> None:
    responses = [
        tool_response(shell_call("ok-1", "a"), shell_call("bad-1", "b")),
        tool_response(shell_call("ok-2", "c"), shell_call("bad-2", "d")),
    ]
    executor = StubExecutor([success(), failure(), success(), failure()])
    with pytest.raises(ConsecutiveErrorLimitExceeded, match="连续错误"):
        make_agent(FakeModel(responses), executor).run("统计失败步骤")
    assert executor.commands == ["ok-1", "bad-1", "ok-2", "bad-2"]
```

- [x] **Step 2: 运行 Agent 测试并确认旧接口失败**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_agent.py -q`

Expected: FAIL；`Agent.__init__` 不接受 `tools` 和 `environment`，旧响应仍被送入文本解析器。

- [x] **Step 3: 实现单一原生调用主循环**

将 `src/coding_agent/agent.py` 的导入、提示词、构造器和 `run()` 改为：

```python
from coding_agent.errors import (
    ConsecutiveErrorLimitExceeded,
    StepLimitExceeded,
    TimeLimitExceeded,
)
from coding_agent.messages import Message, ModelRequest
from coding_agent.tools import ToolContext, ToolRegistry

_SYSTEM_PROMPT = """你是一个最小编码 Agent。通过已注册工具完成需要本机操作的任务。
任务完成时，直接给出最终文本；不要编造工具结果。
工作目录不是安全沙箱；只执行与用户任务直接相关、可读性明确的命令。
当前执行环境：{environment}
"""

_EMPTY_RESPONSE_FEEDBACK = """响应既没有工具调用，也没有最终回答。
请调用一个已注册工具，或直接给出非空最终回答。
"""


def __init__(
    self,
    *,
    model: Model,
    tools: ToolRegistry,
    environment: str,
    config: AgentConfig,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    self._model = model
    self._tools = tools
    self._environment = environment
    self._config = config
    self._clock = clock


def run(self, task: str) -> AgentResult:
    if not task.strip():
        raise ValueError("task 不能为空")
    started = self._clock()
    messages = [
        Message(
            role="system",
            content=_SYSTEM_PROMPT.format(environment=self._environment),
        ),
        Message(role="user", content=task),
    ]
    steps = 0
    consecutive_errors = 0

    while True:
        if steps >= self._config.max_steps:
            raise StepLimitExceeded(f"已达到最大步数限制: {self._config.max_steps} 步")
        if self._remaining(started) <= 0:
            raise TimeLimitExceeded("Agent 已达到总时间限制")

        response = self._model.complete(
            ModelRequest(
                messages=tuple(messages),
                model=self._config.model,
                max_tokens=self._config.max_tokens,
                tools=self._tools.definitions,
            )
        )
        steps += 1
        messages.append(
            Message(
                role="assistant",
                content=response.content,
                tool_calls=response.tool_calls,
            )
        )

        if not response.tool_calls:
            if response.content.strip():
                return AgentResult(
                    answer=response.content,
                    steps=steps,
                    messages=tuple(messages),
                )
            consecutive_errors += 1
            if consecutive_errors >= self._config.max_consecutive_errors:
                raise ConsecutiveErrorLimitExceeded("模型响应达到连续错误限制")
            messages.append(Message(role="user", content=_EMPTY_RESPONSE_FEEDBACK))
            continue

        step_failed = False
        for call in response.tool_calls:
            remaining = self._remaining(started)
            if remaining <= 0:
                raise TimeLimitExceeded("Agent 在工具执行前达到时间限制")
            result = self._tools.dispatch(
                call,
                context=ToolContext(
                    timeout=min(self._config.command_timeout, remaining)
                ),
            )
            messages.append(
                Message(
                    role="tool",
                    content=result.content,
                    tool_call_id=call.id,
                )
            )
            step_failed = step_failed or result.is_error

        if step_failed:
            consecutive_errors += 1
            if consecutive_errors >= self._config.max_consecutive_errors:
                raise ConsecutiveErrorLimitExceeded("工具或响应达到连续错误限制")
        else:
            consecutive_errors = 0
```

- [x] **Step 4: 运行 Agent 与工具测试**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_agent.py tests/unit/test_tools.py -q`

Expected: PASS；多个调用顺序稳定、ID 一一对应，既有预算行为不退化。

---

### Task 5: 更新 CLI 组合根，保持用户契约

**Files:**
- Modify: `tests/unit/test_cli.py`
- Modify: `src/coding_agent/cli.py`

**Interfaces:**
- Consumes: `Agent(model, tools, environment, config)`。
- Produces: CLI 内部 Shell `ToolDefinition` 和 handler；handler 把 `CommandResult` 转为 `ToolResult`。
- Preserves: `--allow-shell`、预算参数、stdout／stderr、退出码、UTF-8 修复、环境变量与当前工作目录。

- [x] **Step 1: 更新组合根测试并增加 Shell 定义断言**

把 `RecordingAgent` 改为以下接口，并保留所有已有 CLI 测试：

```python
class RecordingAgent:
    def __init__(self, *, model, tools, environment, config) -> None:
        self.model = model
        self.tools = tools
        self.environment = environment
        self.config = config
        created.append(self)

    def run(self, task: str) -> AgentResult:
        self.task = task
        return AgentResult(answer="参数完成", steps=1, messages=())
```

在原工作区断言后增加：

```python
assert str(Path.cwd().resolve()) in created[0].environment
assert [tool.name for tool in created[0].tools.definitions] == ["shell"]
schema = created[0].tools.definitions[0].parameters
assert schema["required"] == ["command"]
```

- [x] **Step 2: 运行 CLI 测试并确认构造接口失败**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_cli.py -q`

Expected: FAIL；CLI 仍传入 `executor`，尚未传入 `tools` 与 `environment`。

- [x] **Step 3: 在组合根注册唯一 Shell 工具**

在 `cli.py` 导入 `format_observation` 和工具类型，新增：

```python
from coding_agent.executor import ShellExecutor, format_observation
from coding_agent.tools import ToolContext, ToolDefinition, ToolRegistry, ToolResult


def build_tools(executor: ShellExecutor) -> ToolRegistry:
    registry = ToolRegistry()

    def shell(arguments: dict[str, object], context: ToolContext) -> ToolResult:
        result = executor.execute(str(arguments["command"]), timeout=context.timeout)
        return ToolResult(
            content=format_observation(result),
            is_error=result.timed_out or result.exit_code != 0,
        )

    registry.register(
        ToolDefinition(
            name="shell",
            description="在当前工作目录执行一条 Shell 命令；Windows 使用 PowerShell，其他系统使用 /bin/sh。",
            parameters={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "minLength": 1,
                        "description": "要执行的完整命令",
                    }
                },
                "required": ["command"],
                "additionalProperties": False,
            },
        ),
        shell,
    )
    return registry
```

把帮助与授权错误中的阶段文字改为 `M2`，把 Agent 构造改为：

```python
agent = Agent(
    model=model,
    tools=build_tools(executor),
    environment=executor.description,
    config=config,
)
```

- [x] **Step 4: 运行 CLI 和模块入口检查**

Run:

```bash
PYTHONPATH=src uv run --no-sync pytest tests/unit/test_cli.py -q
PYTHONPATH=src uv run --no-sync python -m coding_agent --help
```

Expected: CLI 测试 PASS；帮助输出包含 `M2`、`--allow-shell`，中文正常。已安装脚本入口不在这台有路径编码／权限问题的开发机上宣称通过。

---

### Task 6: 编写第 6 章、原创配图并同步项目状态

**Files:**
- Create: `book/foundations/06-native-tool-calling.md`
- Create: `book/assets/images/chapter-06/text-vs-native-tools.svg`
- Create: `book/assets/images/chapter-06/tool-call-flow.svg`
- Modify: `zensical.toml`
- Modify: `book/index.md`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`

**Interfaces:**
- Consumes: 最终 `messages.py`、`tools.py`、`model.py`、`agent.py`、`cli.py` 的真实代码和测试。
- Produces: 可构建、可导航、与主线代码一致的第 6 章；项目状态变为“M1 已验收，M2 进行中，第 6 章完成”。

- [x] **Step 1: 核验外部资料并区分事实与设计决策**

读取 OpenAI 官方 function calling 指南与 API 参考；读取 Pi 和 Kimi Code 的真实源码或官方仓库文档。正文只写本轮实际打开并核对的接口、字段和源码观察，每项附来源链接。未核对的行为不写为事实，真实模型调用仍写“未验证”。

- [x] **Step 2: 绘制两张原创 SVG**

`text-vs-native-tools.svg` 对比两条链路：

```text
文本路线：assistant content → 正则／代码块解析 → Action → Executor → user Observation
原生路线：assistant tool_calls → ToolCall → Registry + Schema → ToolResult → tool message
```

`tool-call-flow.svg` 展示：

```text
ModelRequest(messages + tools)
  → assistant(id=call-1, name=shell, arguments=JSON string)
  → 注册检查 → JSON 解析 → 对象检查 → JSON Schema
  → handler(ToolContext.timeout)
  → ToolResult(content, is_error)
  → tool(role, tool_call_id=call-1, content)
```

所有 SVG 使用仓库现有章节的浅色背景、深色正文、明确箭头和中文标签；图中不加入文件工具或未来权限能力。

- [x] **Step 3: 写完整章节**

正文依次包含：

1. 目标与前置知识：承接第 5 章真实 Windows 编码回归和 M1 已验收事实。
2. 故障：多代码块、半结构文本、Observation 角色混淆、非法参数在执行后才发现。
3. 原理：Tool Schema 是能力契约，`arguments` 保留原始 JSON 字符串，Core／适配器／Registry 的职责边界。
4. 实现：依次引用最终消息、工具、模型、Agent、CLI 代码；不展示未运行的输出。
5. 测试：非法 JSON、非对象、缺字段、错误类型、额外字段、未知工具零副作用；多调用顺序和 ID；空响应、时间、步数和连续错误。
6. 实验：制造非法参数并检查 handler 计数为零；把两个调用放入同一响应观察顺序；将 `content=null` 与 `tool_calls` 配对。
7. 练习：新增一个无文件副作用的 `echo` 工具及测试；为 Schema 增加约束；解释为什么不在 Core 写 `function.arguments`。
8. 源码阅读：OpenAI 官方接口、Pi 与 Kimi Code 的实际来源，以及本项目作出的不同取舍。
9. 检查点：结构化调用、供应商无关 Core、非法参数零副作用、预算保留；明确真实 API 和已安装脚本入口的本机验证边界。

章节保留技术书籍提示框、关键词、学习目标、故障演示、图注、测试命令、练习答案提示和下一章预告。

- [x] **Step 4: 同步导航和状态文档**

- `zensical.toml` 新增第 6 章导航，保持既有中文标题。
- `book/index.md` 将第 6 章移入“当前章节”，下一章只预告第 7 章。
- `README.md` 增加原生 Tool Calling、Registry、JSON Schema 和实际测试基线；删除“等待进入 M2”。
- `AGENTS.md` 改为“M1 已验收，M2 进行中；第 6 章完成”，说明主循环不再使用文本协议，后续仍不得提前实现第 7 章能力。
- 路线文档只更新第 6 章状态和实际完成说明，不重排后续章节。

- [x] **Step 5: 运行全量质量检查**

Run:

```bash
PYTHONPATH=src uv run --no-sync python -m coding_agent --help
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
PYTHONPATH=src uv run --no-sync pytest -q
PYTHONPATH=src uv run --no-sync pytest -m "not live" -q
uv run --no-sync zensical build --clean
git diff --check
git status --short --branch
```

Expected: 两个入口中的模块帮助成功；Ruff 和格式无差异；默认 pytest 只有 live 测试跳过，marker 运行只有 live 测试被排除；Zensical 构建成功；`git diff --check` 无输出。把实际测试数量写入最终说明和文档，不预设数量。

- [x] **Step 6: 最终自审**

逐项核对路线第 6 章检查点、消息／工具／适配器接口一致性、非法参数零副作用、所有旧预算测试、书籍代码与真实实现一致性。确认没有新增第 7 章文件工具，没有真实 API 调用，没有 Git 写操作，没有把本章完成扩大为 M2 验收。
