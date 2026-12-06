# 第 17 章：流式交互终端 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 在保留现有单次 CLI、完整模型响应和 JSONL 持久契约的前提下，增加真实 OpenAI-compatible SSE、临时文本事件、轻量行式 REPL、五个 Slash Command、安全渲染和第 17 章中文书籍。

**Architecture:** 纯 `streaming.py` 负责 SSE 字节分帧和完整响应组装，`model.py` 负责 HTTP、重试和取消，`Agent` 只消费统一流式协议并在完整响应校验后沿用原持久化与工具路径。终端由 `terminal.py` 管理会话和输入，由 `terminal_render.py` 消费内存事件；CLI 是组合根，每次会话切换都重建会话相关工具与权限状态。磁盘只保存完整 assistant Message 和既有持久事件，格式版本保持 1。

**Tech Stack:** Python 3.12+、uv、asyncio、httpx AsyncClient streaming、SSE、dataclasses、typing.Protocol、pytest、Ruff、Zensical、原创 SVG、GitHub Actions；不新增第三方运行依赖。

## Global Constraints

- 已确认设计位于 `docs/superpowers/specs/2026-12-06-chapter-17-streaming-terminal-design.md`；实现语义必须与该规格一致。
- 本章使用真实 Chat Completions SSE，不把完整 JSON 响应切片伪装成流式；`Model.complete()` 与现有 Fake Model 必须继续可用。
- `Agent.run(task, *, stream=False)` 默认走旧路径；只有 REPL 请求流式，缺少流式能力时回退 `complete()`。
- 临时 `ModelTextDelta` 只进入 EventDispatcher，不进入 JSONL、SessionTree 内容 kind 或模型消息；`FORMAT_VERSION` 保持 1。
- 完整 assistant Message 和 `ModelResponseReceived` 必须先成功持久化，再执行任何工具；delta 与最终 content 不一致时在持久化和工具执行前失败。
- 只有尚未发布文本且尚未观察工具片段时才允许内部重试；每次 attempt 的组装状态完全独立。
- 只实现 `/help`、`/status`、`/new`、`/resume`、`/exit`，不创建其他 Slash Command 占位符。
- 无 `--prompt` 且 stdin、stdout、stderr 均为 TTY 才进入 REPL；单次模式 stdout、stderr、退出码、权限和网络行为不变。
- 每次成功 `/new` 或 `/resume` 都重建 Workspace 读取授权、ToolRegistry、CommandJournal、FinishTool、Executor、ApprovalService、EventDispatcher、Agent 和 Renderer。
- 不实现全屏 TUI、steer、follow-up、后台任务、上下文压缩、模型切换、stream-json 或公开 Python API。
- 普通测试不访问真实模型、真实用户目录或交互终端；live 测试默认跳过，人工终端结果不得由输入替身冒充。
- 新正文位于 `book/reliability/`，按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织，示例来自最终实现。
- 本机 pytest／zensical 若仍受 `.pth` GBK 问题阻断，使用既定 `PYTHONPATH` 加 `.venv/Scripts/python.exe -S` 替代入口，不修复无关环境。
- 未经用户另行明确要求，不执行实现代码的 commit、push 或发布；各 Task 完成后保留可审阅差异。
- 不提前写入通过数量、CI、Pages、真实模型或 dogfooding 结果；最终文档只记录实际命令输出。本章完成不自动代表 M3 或 M4 验收。

---

## Current State and File Map

计划基线为设计提交 `05d787f`。当前 `OpenAICompatibleModel` 只有 `complete()`，`Agent.run()` 只有完整响应路径，CLI 强制 `--prompt`，终端审批是单次 CLI 的同步 `input()`。当前事件 sequence 在每个 Run 内从 1 开始；崩溃恢复使用该活动 Run 持久记录中的最大 sequence，临时事件造成的磁盘序号间隙不需要格式迁移。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/streaming.py` | 新建：严格 SSE 字节解码、事件分帧、文本／Tool Calling／Usage 累积与最终响应校验；不执行网络 I/O |
| `src/coding_agent/model.py` | 修改：新增 StreamingModel 协议和流式事件，复用请求编码、状态分类和退避，实现 HTTP SSE 与有限重试 |
| `src/coding_agent/events.py` | 修改：新增临时 ModelTextDelta 和内存联合类型 |
| `src/coding_agent/agent.py` | 修改：`stream=False` 参数、流式消费、临时发布和最终 content 一致性检查 |
| `src/coding_agent/terminal_render.py` | 新建：安全文本、去重显示、工具／审批／终态渲染 |
| `src/coding_agent/terminal.py` | 新建：行式 REPL、五个命令、会话切换、运行状态和 REPL 审批适配器 |
| `src/coding_agent/cli.py` | 修改：单次／REPL 分派、完整 TTY 检查、会话相关组件工厂和资源生命周期 |
| `src/coding_agent/sessions.py` | 修改：把写盘 OSError 归为 SessionError，便于 REPL 失败关闭；不改变记录格式 |
| `tests/unit/test_streaming.py` | 新建：纯 SSE 与响应组装确定性测试 |
| `tests/unit/test_streaming_model.py` | 新建：HTTP 流、重试、取消、上下文关闭和 complete 等价性 |
| `tests/unit/test_streaming_agent.py` | 新建：临时事件、持久顺序、回退、失败与取消 |
| `tests/unit/test_terminal_render.py` | 新建：去重、行边界、摘要和控制字符安全 |
| `tests/unit/test_terminal.py` | 新建：连续多轮、命令、切换失败、锁释放和输入替身取消 |
| `tests/unit/test_cli.py` | 修改：无 prompt 分派、原单次模式回归和 REPL 组合根 |
| `tests/unit/test_sessions.py` | 修改：写盘错误分类与关闭行为 |
| `tests/scenarios/test_streaming_terminal.py` | 新建：complete／stream 同场景对照和跨会话证据隔离 |
| `tests/e2e/test_live_model.py` | 修改：默认跳过的真实 SSE 文本与 Tool Calling 测试 |
| `book/reliability/17-streaming-terminal.md` | 新建：第 17 章正文 |
| `book/assets/images/chapter-17/stream-assembly-boundary.svg` | 新建：增量、完整响应、临时事件与持久消息边界 |
| `book/assets/images/chapter-17/repl-state-machine.svg` | 新建：REPL 状态、取消和会话切换 |
| `book/index.md`、`book/roadmap.md`、`zensical.toml` | 修改：M4 导航与第 17 章真实入口，不创建第 18 章页面 |
| `README.md`、`AGENTS.md` | 修改：REPL 用法、安全边界、实际进度与验证记录 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 修改：第 17 章实际进度，不改写旧章节历史事实 |
| `docs/superpowers/specs/2026-12-06-chapter-17-streaming-terminal-design.md` | 修改：只在实现与验证完成后更新状态 |
| `docs/superpowers/plans/2026-12-06-chapter-17-streaming-terminal.md` | 本计划；实施时逐项勾选并记录真实偏差 |

不修改 `pyproject.toml`、`uv.lock`、`.github/workflows/ci.yml` 或 `.github/workflows/book.yml`：现有依赖、双平台离线测试和书籍构建已经覆盖本章。

## Fixed Public Contracts

```python
@dataclass(frozen=True, slots=True)
class ModelStreamText:
    text: str


@dataclass(frozen=True, slots=True)
class ModelStreamDone:
    response: ModelResponse


ModelStreamEvent = ModelStreamText | ModelStreamDone


@runtime_checkable
class StreamingModel(Protocol):
    def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]: ...


class Agent:
    async def run(self, task: str, *, stream: bool = False) -> AgentResult: ...


@dataclass(frozen=True, slots=True)
class ModelTextDelta(StepEvent):
    text: str
```

纯流式组件对模型适配器暴露以下内部契约。`EmptyStreamError` 只用于适配器沿用 complete 的空响应有限重试，不能泄漏为成功响应。

```python
class SSEDecoder:
    def feed(self, chunk: bytes) -> tuple[str, ...]: ...
    def finish(self) -> tuple[str, ...]: ...


class EmptyStreamError(Exception):
    pass


class StreamAssembler:
    def __init__(self, *, request_model: str) -> None: ...

    @property
    def retry_safe(self) -> bool: ...

    def accept(self, data: str) -> str | None: ...
    def finish(self) -> ModelResponse: ...
```

终端组合根依赖以下契约。`AgentFactory` 每次调用必须创建新的 Workspace、Executor、ApprovalService、ToolRegistry、CommandJournal、FinishTool 和 Agent；传入的 EventDispatcher 与 ApprovalHandler 属于本次会话。

```python
AgentFactory = Callable[
    [SessionWriter, EventDispatcher, ApprovalHandler],
    Agent,
]


@dataclass(frozen=True, slots=True)
class TerminalStatus:
    model: str
    permission_mode: str
    executor: str
    workspace: Path


class TerminalRenderer:
    def __init__(self, stream: TextIO, *, max_summary_chars: int = 160) -> None: ...
    def handle(self, event: AgentEvent) -> None: ...
    def before_input(self) -> None: ...


class Terminal:
    def __init__(
        self,
        *,
        store: JsonlSessionStore,
        workspace: Path,
        agent_factory: AgentFactory,
        status: TerminalStatus,
        read_line: Callable[[], str],
        output: TextIO,
    ) -> None: ...

    async def run(self, initial: SessionWriter) -> int: ...
```

### Task 1: 严格 SSE 字节分帧

**Files:**
- Create: `src/coding_agent/streaming.py`
- Create: `tests/unit/test_streaming.py`

**Interfaces:**
- Consumes: 现有 `ModelResponseError`，字节输入可以来自任意网络分片。
- Produces: `SSEDecoder.feed()` 与 `finish()`；后续 Task 3 只消费完整 data 字段，不直接解析网络行。

- [x] **Step 1: 写 CRLF、注释、多行 data 和任意字节切分失败测试**

```python
import json

import pytest

from coding_agent.errors import ModelResponseError
from coding_agent.streaming import SSEDecoder


def decode_in_chunks(payload: bytes, sizes: list[int]) -> tuple[str, ...]:
    decoder = SSEDecoder()
    events: list[str] = []
    offset = 0
    index = 0
    while offset < len(payload):
        size = sizes[index % len(sizes)]
        events.extend(decoder.feed(payload[offset : offset + size]))
        offset += size
        index += 1
    events.extend(decoder.finish())
    return tuple(events)


def test_crlf_comments_and_multiline_data_survive_every_byte_boundary() -> None:
    expected = {"choices": [], "note": "中文"}
    first = '{"choices": [],'
    second = ' "note": "中文"}'
    payload = (
        b": keep-alive\r\n"
        + b"data: "
        + first.encode()
        + b"\r\n"
        + b"data: "
        + second.encode()
        + b"\r\n\r\n"
    )

    events = decode_in_chunks(payload, [1])
    assert events == (first + "\n" + second,)
    assert json.loads(events[0]) == expected


def test_single_line_json_utf8_can_cross_arbitrary_byte_boundaries() -> None:
    encoded = json.dumps({"content": "中文🙂"}, ensure_ascii=False)
    payload = b"data: " + encoded.encode() + b"\n\n"
    assert decode_in_chunks(payload, [1, 2, 7, 3]) == (encoded,)


def test_non_data_events_and_comments_do_not_emit_output() -> None:
    payload = b": comment\nid: 7\nretry: 100\n\ndata: [DONE]\n\n"
    assert decode_in_chunks(payload, [2, 3, 5]) == ("[DONE]",)


def test_invalid_utf8_is_a_model_response_error() -> None:
    decoder = SSEDecoder()
    with pytest.raises(ModelResponseError, match="UTF-8"):
        decoder.feed(b"data: \xff\n\n")


def test_unterminated_data_event_is_rejected_at_eof() -> None:
    decoder = SSEDecoder()
    assert decoder.feed(b"data: [DONE]\n") == ()
    with pytest.raises(ModelResponseError, match="空行"):
        decoder.finish()
```

多行 data 测试在 `json.loads()` 后也必须等于 `expected`，证明插入的换行位于 JSON 允许的空白位置；另用同一 helper 对完整 JSON 的单行 data 以 `[1, 2, 7, 3]` 切分并与整块解码比较。

- [x] **Step 2: 运行测试确认红灯原因**

Run: `uv run pytest tests/unit/test_streaming.py -q`

Expected: FAIL，导入 `coding_agent.streaming` 失败；不是断言碰巧失败，也不先创建空模块掩盖缺失实现。

- [x] **Step 3: 实现最小 SSEDecoder**

```python
from __future__ import annotations

import codecs

from coding_agent.errors import ModelResponseError


class SSEDecoder:
    def __init__(self) -> None:
        self._utf8 = codecs.getincrementaldecoder("utf-8")()
        self._buffer = ""
        self._data: list[str] = []
        self._finished = False

    def feed(self, chunk: bytes) -> tuple[str, ...]:
        if self._finished:
            raise ModelResponseError("SSE 解码器已经结束")
        try:
            self._buffer += self._utf8.decode(chunk)
        except UnicodeError as exc:
            raise ModelResponseError("SSE 不是合法 UTF-8") from exc
        return self._drain_lines()

    def finish(self) -> tuple[str, ...]:
        if self._finished:
            raise ModelResponseError("SSE 解码器重复结束")
        self._finished = True
        try:
            self._buffer += self._utf8.decode(b"", final=True)
        except UnicodeError as exc:
            raise ModelResponseError("SSE 不是合法 UTF-8") from exc
        events = self._drain_lines()
        if self._buffer:
            event = self._consume_line(self._buffer)
            self._buffer = ""
            if event is not None:
                events.append(event)
        if self._data:
            raise ModelResponseError("SSE 事件缺少空行终止")
        return tuple(events)

    def _drain_lines(self) -> list[str]:
        events: list[str] = []
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if line.endswith("\r"):
                line = line[:-1]
            event = self._consume_line(line)
            if event is not None:
                events.append(event)
        return events

    def _consume_line(self, line: str) -> str | None:
        if line == "":
            if not self._data:
                return None
            data = "\n".join(self._data)
            self._data.clear()
            return data
        if line.startswith(":"):
            return None
        if line == "data":
            self._data.append("")
        elif line.startswith("data:"):
            value = line[5:]
            self._data.append(value[1:] if value.startswith(" ") else value)
        return None
```

不要把裸 `\r` 当作本章支持的行分隔符，也不要按网络 chunk 直接 `json.loads()`。EOF 时只处理尚未换行的最后一行；没有用空行 dispatch 的 data 事件必须失败。

- [x] **Step 4: 运行纯分帧测试与现有模型回归**

Run: `uv run pytest tests/unit/test_streaming.py tests/unit/test_model.py -q`

Expected: 新分帧测试和既有 complete 测试全部 PASS；`complete()` 尚未发生行为变化。

### Task 2: 文本、Tool Calling、Usage 与完整响应组装

**Files:**
- Modify: `src/coding_agent/streaming.py`
- Modify: `tests/unit/test_streaming.py`

**Interfaces:**
- Consumes: Task 1 的完整 data 字段，以及 `Message`、`ModelResponse`、`ToolCall`、`Usage` 数据类。
- Produces: `StreamAssembler.accept(data) -> str | None`、`finish() -> ModelResponse`、`retry_safe` 和内部 `EmptyStreamError`。

- [x] **Step 1: 写文本与多工具交错组装失败测试**

```python
import json

import pytest

from coding_agent.errors import ModelResponseError
from coding_agent.streaming import EmptyStreamError, StreamAssembler


def chunk(*, delta=None, finish_reason=None, usage=None, model=None) -> str:
    value = {
        "choices": [
            {
                "delta": {} if delta is None else delta,
                "finish_reason": finish_reason,
            }
        ]
    }
    if usage is not None:
        value["usage"] = usage
    if model is not None:
        value["model"] = model
    return json.dumps(value)


def test_text_tool_arguments_usage_and_done_form_one_response() -> None:
    assembler = StreamAssembler(request_model="requested-model")

    assert assembler.accept(chunk(delta={"content": "你好"}, model="actual-model")) == "你好"
    assert assembler.accept(
        chunk(
            delta={
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call-1",
                        "type": "function",
                        "function": {"name": "shell", "arguments": "{\"command\":"},
                    }
                ]
            }
        )
    ) is None
    assert assembler.retry_safe is False
    assert assembler.accept(
        chunk(
            delta={
                "tool_calls": [
                    {"index": 0, "function": {"arguments": "\"pwd\"}"}}
                ]
            },
            finish_reason="tool_calls",
        )
    ) is None
    assert assembler.accept('{"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":2}}') is None
    assert assembler.accept("[DONE]") is None

    response = assembler.finish()
    assert response.content == "你好"
    assert response.model == "actual-model"
    assert response.stop_reason == "tool_calls"
    assert response.usage is not None
    assert response.usage.prompt_tokens == 4
    assert response.tool_calls[0].arguments == '{"command":"pwd"}'


def test_two_interleaved_calls_never_mix_arguments() -> None:
    assembler = StreamAssembler(request_model="test-model")
    fragments = [
        (0, "call-a", "read_file", "{\"path\":"),
        (1, "call-b", "read_file", "{\"path\":"),
        (0, None, None, "\"a.txt\"}"),
        (1, None, None, "\"b.txt\"}"),
    ]
    for index, call_id, name, arguments in fragments:
        function = {"arguments": arguments}
        if name is not None:
            function["name"] = name
        value = {"index": index, "function": function}
        if call_id is not None:
            value["id"] = call_id
        assembler.accept(chunk(delta={"tool_calls": [value]}))
    assembler.accept(chunk(finish_reason="tool_calls"))
    assembler.accept("[DONE]")

    response = assembler.finish()
    assert [(call.id, call.arguments) for call in response.tool_calls] == [
        ("call-a", '{"path":"a.txt"}'),
        ("call-b", '{"path":"b.txt"}'),
    ]


def test_empty_done_uses_dedicated_retry_signal() -> None:
    assembler = StreamAssembler(request_model="test-model")
    assembler.accept("[DONE]")
    with pytest.raises(EmptyStreamError):
        assembler.finish()
```

- [x] **Step 2: 写协议拒绝与停止原因测试**

使用参数化测试覆盖以下完整输入，所有错误都必须是 `ModelResponseError` 或专用 `EmptyStreamError`，不能出现 KeyError、IndexError 或静默修复：

```python
@pytest.mark.parametrize(
    "events",
    [
        ['{"choices":[]}'],
        ['{"choices":[]}', "[DONE]", '{"choices":[]}'],
        ["not-json", "[DONE]"],
        ['{"model":null,"choices":[]}', "[DONE]"],
        ['{"choices":[{"delta":{"content":7}}]}', "[DONE]"],
        ['{"choices":[{"delta":{"tool_calls":[{"index":true,"function":{}}]}}]}', "[DONE]"],
        ['{"choices":[{"delta":{"tool_calls":[{"index":-1,"function":{}}]}}]}', "[DONE]"],
        ['{"choices":[{"delta":{"tool_calls":[{"index":0,"id":"a","function":{"name":"x","arguments":7}}]}}]}', "[DONE]"],
        ['{"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"x","arguments":"{}"}}]}}]}', "[DONE]"],
    ],
)
def test_invalid_streams_fail_closed(events: list[str]) -> None:
    assembler = StreamAssembler(request_model="test-model")
    with pytest.raises(ModelResponseError):
        for event in events:
            assembler.accept(event)
        assembler.finish()
```

另写三个独立测试：同一 index 的 ID／name 重复出现但冲突时失败；不同 index 最终 ID 重复时失败；`finish_reason="length"` 加任何工具调用时 `finish()` 失败。纯文本 `length` 可以形成响应，由 Agent 返回已生成文本，不在本章增加额外限制。

- [x] **Step 3: 运行组装测试确认红灯**

Run: `uv run pytest tests/unit/test_streaming.py -q`

Expected: Task 1 分帧测试 PASS，新组装测试 FAIL，提示缺少 `StreamAssembler` 或 `EmptyStreamError`。

- [x] **Step 4: 实现独立累积器与严格终态**

在 `streaming.py` 增加以下状态类型和公开入口；异常信息保持简短，不包含完整 arguments 或响应正文。

```python
import json
from dataclasses import dataclass, field

from coding_agent.messages import ModelResponse, ToolCall, Usage


class EmptyStreamError(Exception):
    pass


@dataclass(slots=True)
class _CallState:
    call_id: str | None = None
    name: str | None = None
    arguments: list[str] = field(default_factory=list)


class StreamAssembler:
    def __init__(self, *, request_model: str) -> None:
        self._request_model = request_model
        self._model: str | None = None
        self._content: list[str] = []
        self._calls: dict[int, _CallState] = {}
        self._stop_reason: str | None = None
        self._usage: Usage | None = None
        self._done = False
        self._text_seen = False
        self._tool_seen = False

    @property
    def retry_safe(self) -> bool:
        return not self._text_seen and not self._tool_seen

    def accept(self, data: str) -> str | None:
        if self._done:
            raise ModelResponseError("[DONE] 后收到额外模型数据")
        if data == "[DONE]":
            self._done = True
            return None
        try:
            raw = json.loads(data)
        except ValueError as exc:
            raise ModelResponseError("模型流包含非法 JSON") from exc
        if not isinstance(raw, dict):
            raise ModelResponseError("模型流 chunk 必须是对象")
        if "model" in raw:
            self._accept_model(raw["model"])
        self._accept_usage(raw.get("usage"))
        choices = raw.get("choices")
        if not isinstance(choices, list):
            raise ModelResponseError("模型流 choices 必须是数组")
        if not choices:
            return None
        choice = choices[0]
        if not isinstance(choice, dict):
            raise ModelResponseError("模型流 choice 结构无效")
        finish_reason = choice.get("finish_reason")
        if finish_reason is not None:
            if not isinstance(finish_reason, str):
                raise ModelResponseError("模型流 finish_reason 类型无效")
            self._stop_reason = finish_reason
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            raise ModelResponseError("模型流 delta 必须是对象")
        content = delta.get("content")
        if content is not None and not isinstance(content, str):
            raise ModelResponseError("模型流 content 必须是字符串或 null")
        raw_calls = delta.get("tool_calls")
        if raw_calls is not None:
            self._accept_calls(raw_calls)
        if content:
            self._content.append(content)
            self._text_seen = True
            return content
        return None
```

`_accept_model()` 只在 model 字段缺失时允许最终回退请求模型；字段一旦存在，包括显式 null，都必须通过非空字符串校验。`_accept_usage()` 只在值非 None 时读取 `prompt_tokens` 和 `completion_tokens`，采用 complete 相同的 `int()` 转换、非负 `Usage` 校验及异常包装。`_accept_calls()` 必须满足：

```python
if not isinstance(raw_calls, list):
    raise ModelResponseError("模型流 tool_calls 必须是数组")
for raw_call in raw_calls:
    if not isinstance(raw_call, dict):
        raise ModelResponseError("模型流 tool_call 必须是对象")
    index = raw_call.get("index")
    if type(index) is not int or index < 0:
        raise ModelResponseError("模型流工具 index 必须是非负整数")
    self._tool_seen = True
    state = self._calls.setdefault(index, _CallState())
    call_id = raw_call.get("id")
    if call_id is not None:
        if not isinstance(call_id, str) or not call_id.strip():
            raise ModelResponseError("模型流工具 id 类型无效")
        if state.call_id is not None and state.call_id != call_id:
            raise ModelResponseError("模型流工具 id 冲突")
        state.call_id = call_id
    call_type = raw_call.get("type")
    if call_type is not None and call_type != "function":
        raise ModelResponseError("模型流只支持 function 工具")
    function = raw_call.get("function", {})
    if not isinstance(function, dict):
        raise ModelResponseError("模型流 function 结构无效")
    name = function.get("name")
    if name is not None:
        if not isinstance(name, str) or not name.strip():
            raise ModelResponseError("模型流工具 name 类型无效")
        if state.name is not None and state.name != name:
            raise ModelResponseError("模型流工具 name 冲突")
        state.name = name
    arguments = function.get("arguments")
    if arguments is not None:
        if not isinstance(arguments, str):
            raise ModelResponseError("模型流工具 arguments 类型无效")
        state.arguments.append(arguments)
```

`finish()` 先要求已收到 `[DONE]`，按排序后的 index 构造 ToolCall，检查缺 ID／name 和跨 index 重复 ID；只有空文本且没有工具时抛 `EmptyStreamError`。最终构造如下：

```python
content = "".join(self._content)
calls = tuple(self._final_calls())
if not calls and not content.strip():
    raise EmptyStreamError
if self._stop_reason == "length" and calls:
    raise ModelResponseError("工具调用在 length 停止原因下可能已截断")
return ModelResponse(
    content=content,
    model=self._model or self._request_model,
    stop_reason=self._stop_reason,
    usage=self._usage,
    tool_calls=calls,
)
```

`_final_calls()` 是返回 `list[ToolCall]` 的具体方法：逐个检查 `state.call_id` 和 `state.name` 非空，用 `"".join(state.arguments)` 构造不可变 ToolCall，并用集合拒绝重复 ID；不得在中途修复或解析 arguments JSON。

- [x] **Step 5: 运行完整纯流式测试**

Run: `uv run pytest tests/unit/test_streaming.py -q`

Expected: 任意分帧、usage-only、文本与多工具、非法字段、DONE、空响应和 length 工具截断测试全部 PASS。

### Task 3: HTTP 流式协议、重试与取消

**Files:**
- Modify: `src/coding_agent/model.py:1-96,205-221`
- Create: `tests/unit/test_streaming_model.py`
- Test: `tests/unit/test_model.py`

**Interfaces:**
- Consumes: Task 1／2 的 SSEDecoder、StreamAssembler、EmptyStreamError，以及现有 `_RETRYABLE_STATUS`、`_backoff()`、`_raise_non_retryable()`。
- Produces: `ModelStreamText`、`ModelStreamDone`、`StreamingModel` 和 `OpenAICompatibleModel.stream()`；Task 4 只依赖这些类型。

- [x] **Step 1: 写真实 HTTP SSE 与 complete 等价失败测试**

```python
import asyncio
import json

import httpx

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


def collect(model: OpenAICompatibleModel):
    async def run():
        return [event async for event in model.stream(request())]

    return asyncio.run(run())


def test_stream_uses_http_sse_and_yields_text_before_final_response() -> None:
    captured: list[httpx.Request] = []
    payload = (
        b'data: {"model":"test-model","choices":[{"delta":{"content":"O"}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":"K"},"finish_reason":"stop"}]}\n\n'
        b'data: [DONE]\n\n'
    )

    def handler(http_request: httpx.Request) -> httpx.Response:
        captured.append(http_request)
        return httpx.Response(200, content=payload)

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    events = collect(OpenAICompatibleModel(client=client))

    assert isinstance(events[0], ModelStreamText)
    assert events[0].text == "O"
    assert isinstance(events[1], ModelStreamText)
    assert events[1].text == "K"
    assert isinstance(events[-1], ModelStreamDone)
    assert events[-1].response.content == "OK"
    assert len(captured) == 1
    assert json.loads(captured[0].content)["stream"] is True
```

再写一个等价性测试：同一完整响应的非流式 JSON 与 SSE 分别调用 `complete()` 和 `stream()`，最终 `ModelStreamDone.response == complete_response`；比较包含 content、model、stop_reason、Usage 和 ToolCall，不比较临时事件数量。

- [x] **Step 2: 写重试边界和请求数断言**

```python
import pytest

from coding_agent.errors import ModelError


class ChunkedStream(httpx.AsyncByteStream):
    def __init__(
        self,
        chunks: list[bytes],
        error: httpx.TransportError | None = None,
    ) -> None:
        self._chunks = chunks
        self._error = error

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk
        if self._error is not None:
            raise self._error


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

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
    )
    model = OpenAICompatibleModel(client=client, max_retries=3, sleep=sleep)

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
```

继续用同一实际 `ChunkedStream` 实现以下情况，每个测试都明确断言请求总数和 sleep 次数：

1. 首字节前 `httpx.ConnectError`，第二次成功，请求数为 2。
2. 首文本后 `httpx.ReadError`，max_retries=3 仍只有一次请求，已 yield 文本保持一次。
3. 仅工具参数片段后 `ReadError`，只有一次请求且没有 ToolCall 被执行。
4. 完整 `[DONE]` 空响应按预算重试，第二次非空成功；非法 JSON 和缺失 DONE 均不重试。
5. 429／500／502／503／504 沿用状态分类和 Retry-After，401／400 不重试。
6. 第一次空响应若含 Usage 或 model，第二次成功响应不得混入第一次元数据。

每个测试都明确断言请求总数和 sleep 次数，防止“错误被重试但测试没看到”。

- [x] **Step 3: 写取消与响应上下文关闭测试**

自定义 `BlockingStream` 在第一个文本帧后等待 `asyncio.Event()`，其 `__aiter__()` 的 `finally` 设置 `closed` 事件。启动收集任务，等到第一个 ModelStreamText 后取消：

```python
task = asyncio.create_task(collect_async(model))
await first_text.wait()
task.cancel()
with pytest.raises(asyncio.CancelledError):
    await task
await asyncio.wait_for(closed.wait(), timeout=1)
assert request_count == 1
```

另测退避等待取消：第一次返回 429 并设置 `Retry-After: 60`，sleep 替身记录秒后进入等待；取消任务，请求数保持 1，sleep 任务被取消，不发出第二次请求。

- [x] **Step 4: 运行网络测试确认缺少 stream 协议**

Run: `uv run pytest tests/unit/test_streaming_model.py -q`

Expected: FAIL，导入 ModelStreamText／ModelStreamDone 或调用 stream 失败；既有 complete 测试仍 PASS。

- [x] **Step 5: 实现协议和 HTTP 流**

在 `model.py` 引入 `AsyncIterator`、`runtime_checkable` 和纯流式类型，新增 Fixed Public Contracts 中的两个 frozen dataclass 与 Protocol。`ModelStreamText.__post_init__()` 要求 `text` 是非空字符串；`ModelStreamDone` 要求 response 是 ModelResponse。

把 complete 的 payload 构造提取为 `_payload(request, *, stream: bool)`，两条路径共用模型、消息、max_tokens 和 tools 编码；只有 stream 为 True 时加入 `{"stream": True}`。本章不发送 `stream_options.include_usage`。

`stream()` 的主结构如下，实际代码必须保留每个分支和上下文管理：

```python
async def stream(self, request: ModelRequest):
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
                    self._raise_non_retryable(response.status_code)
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
```

不要在 stream 中捕获 `asyncio.CancelledError`。不要捕获 ModelResponseError 后重试。每次 for attempt 都重新创建 decoder 和 assembler；任何文本 yield 或工具片段观察后，`retry_safe` 为 False。响应上下文必须在正常、错误和取消时退出。

- [x] **Step 6: 运行网络与旧模型全量回归**

Run: `uv run pytest tests/unit/test_streaming_model.py tests/unit/test_model.py -q`

Expected: 全部 PASS；complete 的请求没有 `stream` 字段，stream 的请求有且仅有约定差异，取消没有额外重试。

### Task 4: 临时事件与 Agent 完整响应持久化

**Files:**
- Modify: `src/coding_agent/events.py:12-35,149-162`
- Modify: `src/coding_agent/agent.py:8-30,100-220`
- Create: `tests/unit/test_streaming_agent.py`
- Test: `tests/unit/test_events.py`
- Test: `tests/unit/test_session_records.py`
- Test: `tests/unit/test_agent.py`

**Interfaces:**
- Consumes: Task 3 的 StreamingModel、ModelStreamText、ModelStreamDone，以及现有 SessionSink、EventDispatcher 和 Agent Loop。
- Produces: 临时 ModelTextDelta 与 `Agent.run(..., stream=False)`；Renderer 只消费 AgentEvent，不接触模型协议。

- [x] **Step 1: 写 delta 顺序、磁盘间隙和 complete 回退失败测试**

```python
import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

from coding_agent.agent import Agent, AgentConfig
from coding_agent.events import EventDispatcher, ModelTextDelta
from coding_agent.messages import ModelRequest, ModelResponse
from coding_agent.model import ModelStreamDone, ModelStreamEvent, ModelStreamText
from coding_agent.sessions import JsonlSessionStore
from coding_agent.tools import ToolRegistry


class StreamingFake:
    def __init__(self, response: ModelResponse, fragments: tuple[str, ...]) -> None:
        self.response = response
        self.fragments = fragments
        self.complete_calls = 0

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.complete_calls += 1
        return self.response

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        for fragment in self.fragments:
            yield ModelStreamText(fragment)
        yield ModelStreamDone(self.response)


def test_stream_emits_transient_deltas_but_persists_complete_response(
    tmp_path: Path,
) -> None:
    response = ModelResponse(content="你好，世界", model="fake-model")
    model = StreamingFake(response, ("你好", "，", "世界"))
    events = EventDispatcher()
    observed = []
    events.subscribe(observed.append)
    store = JsonlSessionStore(tmp_path / "data")
    with store.create(tmp_path) as writer:
        agent = Agent(
            model=model,
            tools=ToolRegistry(),
            environment="test",
            config=AgentConfig(model="fake-model"),
            events=events,
            session=writer,
        )
        result = asyncio.run(agent.run("回答", stream=True))

    assert result.answer == "你好，世界"
    assert model.complete_calls == 0
    assert [event.text for event in observed if isinstance(event, ModelTextDelta)] == [
        "你好",
        "，",
        "世界",
    ]
    sequences = [event.sequence for event in observed]
    assert sequences == sorted(sequences)
    assert len(sequences) == len(set(sequences))
    records = [json.loads(line) for line in writer.path.read_text(encoding="utf-8").splitlines()]
    assert all(record["kind"] != "model_text_delta" for record in records)
    persisted_sequences = [
        record["payload"]["sequence"]
        for record in records
        if "sequence" in record["payload"]
    ]
    assert any(
        later > earlier + 1
        for earlier, later in zip(
            persisted_sequences, persisted_sequences[1:], strict=True
        )
    )
    assistant = [record for record in records if record["kind"] == "message"][-1]
    assert assistant["payload"]["content"] == "你好，世界"
```

另写 `FakeModel` 只有 complete 的测试：`run(stream=True)` 回退完整路径、没有 ModelTextDelta、最终 AgentResult 与默认 `run()` 相同。再写默认 `run()` 对同时实现 complete／stream 的替身仍只调用 complete 的测试。

- [x] **Step 2: 写不一致、中途失败、取消和工具前置持久化测试**

使用带单个自定义工具的 ToolRegistry，handler 记录调用数。覆盖：

1. fragments 拼接为 `"abc"`，Done.response.content 为 `"abd"`：抛 ModelResponseError；assistant Message、ModelResponseReceived 和 handler 调用均为 0；RunFailed 持久化。
2. 流先 yield `"partial"` 再抛 ModelError：观察到 RunFailed，磁盘没有半截 assistant Message，没有 ToolResult。
3. 流在首文本后阻塞，取消 Agent Task：观察到 RunCancelled，任务重新抛 CancelledError，磁盘没有半截 assistant Message。
4. Done 带 ToolCall：records 中 assistant message 和 model_response_received 均先于 tool_call_started，handler 只在二者写盘后执行。
5. `stop_reason="length"` 加 ToolCall 已由模型层拒绝；用恶意 Fake 绕过模型层时，Agent 仍在工具前失败，形成双层防线。
6. 直接调用 `event_to_payload(ModelTextDelta(...))` 抛 TypeError，不能静默生成未知 kind。

- [x] **Step 3: 运行 Agent 新测试确认红灯**

Run: `uv run pytest tests/unit/test_streaming_agent.py -q`

Expected: FAIL，缺少 ModelTextDelta 或 Agent.run 不接受 stream；旧 Agent 测试尚未改动。

- [x] **Step 4: 实现临时事件和双发布入口**

在 `events.py` 增加 frozen ModelTextDelta，并加入 AgentEvent 联合；`text` 必须是非空字符串。不要修改 `session_records.py` 的已知 kind 集合或 SessionTree。

在 `Agent.run()` 内保留现有 `publish()`，新增：

```python
def publish_temporary(event: AgentEvent) -> None:
    if self._events is not None:
        self._events.emit(event)
```

临时入口不调用 SessionSink，也不设置持久 `publication_failed`。持久入口顺序不变。模型调用处先生成同一个 ModelRequest，再选择路径：

```python
model_request = ModelRequest(
    messages=tuple(messages),
    model=self._config.model,
    max_tokens=self._config.max_tokens,
    tools=self._tools.definitions,
)
response: ModelResponse | None = None
if stream and isinstance(self._model, StreamingModel):
    fragments: list[str] = []
    done = False
    async for item in self._model.stream(model_request):
        if done:
            raise ModelResponseError("最终流事件后仍有模型输出")
        if isinstance(item, ModelStreamText):
            fragments.append(item.text)
            publish_temporary(
                ModelTextDelta(
                    run_id=run_id,
                    turn_id=turn_id,
                    sequence=next_sequence(),
                    step=active_step,
                    text=item.text,
                )
            )
            continue
        if not isinstance(item, ModelStreamDone):
            raise ModelResponseError("未知模型流事件")
        response = item.response
        done = True
    if response is None:
        raise ModelResponseError("模型流缺少最终响应")
    if "".join(fragments) != response.content:
        raise ModelResponseError("流式文本与最终响应不一致")
    if response.stop_reason == "length" and response.tool_calls:
        raise ModelResponseError("工具调用在 length 停止原因下可能已截断")
else:
    response = await self._model.complete(model_request)
```

`active_step` 在进入 Step 时已设为大于 0 的整数；实现可用局部 `step = steps + 1` 保持类型收窄。校验完成后才执行现有 `steps += 1`、append assistant Message、publish ModelResponseReceived 和工具循环。空响应仍沿用现有连续错误反馈，不因本章改变。

- [x] **Step 5: 运行事件、Agent、会话和恢复回归**

Run: `uv run pytest tests/unit/test_streaming_agent.py tests/unit/test_agent.py tests/unit/test_events.py tests/unit/test_session_records.py tests/unit/test_sessions.py tests/unit/test_recovery.py tests/scenarios/test_session_resume.py tests/scenarios/test_crash_recovery.py -q`

Expected: 全部 PASS；持久 sequence 允许间隙，加载、resume、recover 和 SessionTree 不要求磁盘连续编号。

### Task 5: 有界且控制字符安全的 Renderer

**Files:**
- Create: `src/coding_agent/terminal_render.py`
- Create: `tests/unit/test_terminal_render.py`

**Interfaces:**
- Consumes: AgentEvent、ToolCall、ToolResult 和 TextIO。
- Produces: `TerminalRenderer.handle()`、`before_input()` 和内部单行安全摘要；Terminal 与审批处理器共用 `before_input()`。

- [x] **Step 1: 写三种最终回答去重与行边界失败测试**

```python
import io

from coding_agent.events import (
    ModelResponseReceived,
    ModelTextDelta,
    RunCompleted,
    RunStarted,
    StepStarted,
)
from coding_agent.messages import ModelResponse
from coding_agent.terminal_render import TerminalRenderer


def start(renderer: TerminalRenderer, *, step: int = 1) -> None:
    renderer.handle(RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务"))
    renderer.handle(StepStarted(run_id="run-1", turn_id="turn-1", sequence=2, step=step))


def test_streamed_answer_is_not_repeated_by_response_or_completion() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)
    renderer.handle(ModelTextDelta(run_id="run-1", turn_id="turn-1", sequence=3, step=1, text="你"))
    renderer.handle(ModelTextDelta(run_id="run-1", turn_id="turn-1", sequence=4, step=1, text="好"))
    response = ModelResponse(content="你好", model="fake-model")
    renderer.handle(ModelResponseReceived(run_id="run-1", turn_id="turn-1", sequence=5, step=1, response=response))
    renderer.handle(RunCompleted(run_id="run-1", turn_id="turn-1", sequence=6, answer="你好", steps=1))

    assert output.getvalue().count("你好") == 1


def test_complete_fallback_prints_content_once() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)
    response = ModelResponse(content="完整回答", model="fake-model")
    renderer.handle(ModelResponseReceived(run_id="run-1", turn_id="turn-1", sequence=3, step=1, response=response))
    renderer.handle(RunCompleted(run_id="run-1", turn_id="turn-1", sequence=4, answer="完整回答", steps=1))
    assert output.getvalue().count("完整回答") == 1
```

FinishTool 场景先显示 assistant content `"正在整理结果"`，再以 RunCompleted.answer `"最终报告"` 结束，输出两者各一次。部分文本后分别发送 ToolCallStarted、RunFailed、RunCancelled，断言提示前恰好补一个换行，没有空行无限累积。

- [x] **Step 2: 写工具摘要和控制字符安全测试**

构造 write_file、edit_file、shell、read_file 的 ToolCall：

```python
secret = "SECRET-BODY"
write = ToolCall(
    id="call-write",
    name="write_file",
    arguments=json.dumps({"path": "note.txt", "content": secret}),
)
shell = ToolCall(
    id="call-shell\nforged",
    name="shell",
    arguments=json.dumps({"command": "printf ok\nprintf forged"}),
)
```

断言 ToolCallStarted 摘要包含工具名和 path／command，但不包含 `content`、`old_text`、`new_text`、SECRET-BODY 或原始多行 command。非法 JSON 参数只显示工具名和“参数无效”，不倾倒原 arguments。

对模型 delta、工具结果诊断和 RunFailed 分别注入 `"\x1b[31mred\x1b]0;title\a\r\n"`：

```python
rendered = output.getvalue()
assert "\x1b" not in rendered
assert "\r" not in rendered
assert "\a" not in rendered
assert "red" in rendered
```

另测中文、emoji、组合字符、制表符和 1000 字符摘要：没有编码异常，摘要为单行且不超过构造器的 `max_summary_chars`，模型正文不被按该摘要预算截断。再发送重复 call_id 的 ToolCallStarted、重复 ToolResultReceived 和从未开始的 call_id 结果，分别断言出现“重复工具关联”或“未知工具结果”内部显示诊断，且不能显示伪造成功状态。

- [x] **Step 3: 运行 Renderer 测试确认模块不存在**

Run: `uv run pytest tests/unit/test_terminal_render.py -q`

Expected: FAIL，导入 `coding_agent.terminal_render` 失败。

- [x] **Step 4: 实现安全函数与事件渲染**

```python
from __future__ import annotations

import json
import unicodedata
from typing import TextIO

from coding_agent.events import AgentEvent, ModelResponseReceived, ModelTextDelta, RunCompleted, RunFailed, RunCancelled, RunStarted, StepStarted, ToolCallStarted, ToolResultReceived
from coding_agent.messages import ToolCall


def safe_text(text: str) -> str:
    output: list[str] = []
    for char in text:
        if char in "\n\t" or unicodedata.category(char) != "Cc":
            output.append(char)
        elif char == "\x1b":
            output.append("␛")
        elif char == "\r":
            output.append("␍")
        else:
            output.append("�")
    return "".join(output)


def single_line(text: str, limit: int) -> str:
    value = " ".join(safe_text(text).splitlines())
    return value if len(value) <= limit else value[: max(0, limit - 1)] + "…"
```

`TerminalRenderer` 维护 `_line_open`、当前 Run 的 `_streamed_steps`、`_last_model_content` 和 `_calls`。每次写操作后 flush。`before_input()` 仅在 `_line_open` 为 True 时写一个换行并清标志。

- RunStarted：清空本 Run 显示状态。
- StepStarted：把 `_last_model_content` 设为空，记录当前 step。
- ModelTextDelta：写 `safe_text(text)`，记录 step 已流式显示，并按原始文本末尾是否换行维护 `_line_open`。
- ModelResponseReceived：若 step 不在 `_streamed_steps` 且 content 非空，写一次 content；无论路径都设置 `_last_model_content=response.content`。
- ToolCallStarted：`before_input()` 后写单行有界摘要，并按 call_id 记录工具名。
- ToolResultReceived：`before_input()` 后写成功／失败；失败诊断仅从 JSON `error.message` 提取并截断，否则显示通用失败，不输出完整 ToolResult.content。
- RunCompleted：`before_input()` 后，仅当 `answer != _last_model_content` 时写一次最终回答；随后写完成状态。
- RunFailed／RunCancelled：`before_input()` 后显示有界错误／取消状态，不向模型反馈。

工具摘要解析 arguments 时只读取白名单字段：文件工具的 `path`，shell 的 `command`。write／edit 的正文永不进入摘要。Renderer 跟踪 call_id 的开始与结束状态；重复开始、重复结果和未知 call_id 分别显示“内部显示诊断：重复工具关联”或“内部显示诊断：未知工具结果”，不伪造成功。

- [x] **Step 5: 运行 Renderer 和 Core 回归**

Run: `uv run pytest tests/unit/test_terminal_render.py tests/unit/test_streaming_agent.py -q`

Expected: 全部 PASS；流式、complete 回退和 FinishTool 最终回答无重复，ESC／OSC／CR 不作为控制指令输出。

### Task 6: 行式 REPL、五个命令与会话生命周期

**Files:**
- Create: `src/coding_agent/terminal.py`
- Create: `tests/unit/test_terminal.py`
- Modify: `src/coding_agent/sessions.py:149-159`
- Modify: `tests/unit/test_sessions.py`

**Interfaces:**
- Consumes: Task 4 的 Agent、Task 5 的 Renderer、JsonlSessionStore、SessionWriter、ApprovalHandler 和 Fixed Public Contracts 的 AgentFactory。
- Produces: `Terminal.run()`、`TerminalStatus`、`ReplApprovalHandler`；Task 7 的 CLI 只负责构造依赖和初始 Writer。

- [x] **Step 1: 写连续两轮和五个命令失败测试**

建立脚本输入替身：

```python
import io
from pathlib import Path

import pytest

from coding_agent.terminal import Terminal, TerminalStatus


def scripted_input(lines: list[str], interrupts: set[int] | None = None):
    remaining = list(lines)
    interrupts = set() if interrupts is None else interrupts

    def read() -> str:
        index = len(lines) - len(remaining)
        if index in interrupts:
            interrupts.remove(index)
            raise KeyboardInterrupt
        if not remaining:
            raise EOFError
        return remaining.pop(0)

    return read
```

agent_factory 为每次会话创建新的记录型 Fake Model 和 Agent，并保存 writer、events、model 到 `created` 列表。脚本为 `/help`、`/status`、空行、`第一轮`、`第二轮`、`/exit`：

```python
exit_code = asyncio.run(terminal.run(initial_writer))
assert exit_code == 0
assert len(created) == 1
assert len(created[0].model.requests) == 2
second = created[0].model.requests[1]
assert [message.content for message in second.messages if message.role == "user"] == ["第一轮", "第二轮"]
assert "/help" not in [message.content for message in second.messages]
rendered = output.getvalue()
for command in ("/help", "/status", "/new", "/resume", "/exit"):
    assert command in rendered
```

`/status` 必须包含 fake-model、supervised、local、resolved Workspace、当前 session ID 和 idle 状态。

- [x] **Step 2: 写 new、resume、失败切换和资源释放测试**

分别覆盖：

1. `第一轮`、`/new`、`/second`、`/exit`：创建两个不同 session ID；第二个模型请求不包含第一轮消息；factory 调用两次，证明会话相关组件被重建。
2. `第一轮`、`/resume`、`第二轮`、`/exit`：旧 Writer 先关闭，resume_latest 能选中最近正常完成的同一会话；第二轮包含第一轮历史，Run ID 不同。
3. 最近会话失败或取消：`/resume` 拒绝，active 为 None；后续普通提示不调用模型；`/new` 后恢复可用。
4. 让 `store.resume_latest()` 抛 SessionNotFoundError：旧 Writer 锁释放、旧 JSONL 字节不变、状态显示无活动会话。
5. 多余参数、未知命令和裸 `/`：显示简短错误且不调用模型。
6. EOF 与 `/exit`：Writer、订阅和锁都释放；重复 close 不报错。
7. writer.append_event 抛 OSError／SessionError：REPL 关闭 Writer、进入无会话，普通提示被拒绝，直到显式 `/new` 或 `/resume`。

在 `sessions.py` 的 `_append()` 中用 `except OSError as exc: raise SessionError(f"会话写盘失败: {self.path}") from exc` 包装打开、写入、flush 或 fsync 错误；异常不包含 API Key 或请求正文，内存 tree 仍只在写盘成功后 commit。

- [x] **Step 3: 写运行取消和审批适配器测试**

Fake StreamingModel 在首文本后等待。Terminal 运行任务通过可注入 factory 暴露；取消任务后断言 RunCancelled、磁盘无半截 assistant Message，随后脚本输入的下一提示可继续。

审批处理器使用两个独立输入序列：

```python
# y 或 yes：批准，其他非空输入：拒绝；EOF：拒绝并给出反馈。
# KeyboardInterrupt：抛 asyncio.CancelledError，让 Agent 走 RunCancelled。
```

审批写 stdout，写之前调用 `renderer.before_input()`；摘要用 Task 5 的单行安全函数处理，不显示完整 write／edit 正文。单次 CLI 的 TerminalApprovalHandler 仍写 stderr，不在本任务改动。

- [x] **Step 4: 运行 REPL 测试确认红灯**

Run: `uv run pytest tests/unit/test_terminal.py tests/unit/test_sessions.py -q`

Expected: FAIL，缺少 terminal 模块；既有 sessions 测试除新写盘分类断言外保持原结果。

- [x] **Step 5: 实现 Terminal 状态机与会话切换**

`ReplApprovalHandler` 实现现有 ApprovalHandler Protocol，并在等待审批和执行工具之间显式转换状态：

```python
class ReplApprovalHandler:
    def __init__(
        self,
        *,
        renderer: TerminalRenderer,
        read_line: Callable[[], str],
        output: TextIO,
        state_changed: Callable[[str], None],
    ) -> None:
        self._renderer = renderer
        self._read_line = read_line
        self._output = output
        self._state_changed = state_changed

    async def request(self, request: ApprovalRequest) -> ApprovalResponse:
        self._state_changed("waiting_approval")
        try:
            self._renderer.before_input()
            self._output.write("需要批准工具调用：\n")
            self._output.write(single_line(request.summary, 160) + "\n")
            self._output.write("输入 y 或 yes 批准，其他输入拒绝。\n")
            self._output.flush()
            try:
                answer = self._read_line()
            except EOFError:
                return ApprovalResponse(approved=False, feedback="审批输入不可用")
            except KeyboardInterrupt:
                raise asyncio.CancelledError from None
            approved = answer.strip().casefold() in {"y", "yes"}
            return ApprovalResponse(
                approved=approved,
                feedback="" if approved else "用户拒绝本次调用",
            )
        finally:
            self._state_changed("executing_tool")
```

Terminal 内部 `_ActiveSession` 保存 writer、agent、events、renderer 和两个 unsubscribe。`_activate(writer)` 创建 EventDispatcher、Renderer、ReplApprovalHandler，并把 `self._set_state` 传给审批处理器，再调用 agent_factory；先订阅 renderer，再订阅 `_observe()` 更新状态。`_set_state()` 记录无会话、idle、waiting_model、receiving_response、waiting_approval、executing_tool、completed、failed、cancelled 中的合法状态。`_close_active()` 先把 active 设为 None，再退订并 close Writer，保证关闭失败也不会留下伪健康状态。

主循环采用同步逐行输入和异步 Agent 运行：

```python
async def run(self, initial: SessionWriter) -> int:
    try:
        self._activate(initial)
    except BaseException:
        initial.close()
        raise
    try:
        while True:
            self._write_prompt()
            try:
                line = self._read_line()
            except EOFError:
                return 0
            except KeyboardInterrupt:
                self._output.write("\n")
                continue
            task = line.strip()
            if not task:
                continue
            if task.startswith("/"):
                if await self._command(task):
                    return 0
                continue
            if self._active is None:
                self._output.write("无活动会话；请先执行 /new 或 /resume。\n")
                continue
            try:
                await self._active.agent.run(task, stream=True)
            except asyncio.CancelledError:
                self._state = "idle"
            except (SessionError, OSError) as exc:
                self._output.write(f"会话失败：{safe_text(str(exc))}\n")
                self._close_active()
            except AgentError as exc:
                self._state = "idle"
                if not self._terminal_event_seen:
                    self._output.write(f"运行失败：{safe_text(str(exc))}\n")
    finally:
        self._close_active()
```

`_command()` 用 `partition()` 分离命令和参数，五个命令均拒绝多余参数。`/new` 与 `/resume` 先 `_close_active()`，再分别调用 `store.create(workspace)` 或 `store.resume_latest(workspace)`；打开或 `_activate()` 任一失败都关闭刚打开的 Writer、保持 active None、显示诊断并返回 False。只有 `/exit` 返回 True。`_observe()` 根据 StepStarted、ModelTextDelta、ModelResponseReceived、ToolCallStarted、ToolResultReceived、RunCompleted、RunFailed、RunCancelled 更新状态和终态标志，不从终端文字反推 Core 状态。

- [x] **Step 6: 运行 REPL、会话和取消回归**

Run: `uv run pytest tests/unit/test_terminal.py tests/unit/test_sessions.py tests/scenarios/test_session_lock_processes.py tests/scenarios/test_session_resume.py -q`

Expected: 全部 PASS；切换失败不偷偷创建会话，锁可重新获取，取消后可处理下一提示。

### Task 7: CLI 组合根、完整 TTY 分派与信号边界

**Files:**
- Modify: `src/coding_agent/cli.py:113-128,156-162,222-328`
- Modify: `tests/unit/test_cli.py`

**Interfaces:**
- Consumes: Task 6 的 Terminal、TerminalStatus、AgentFactory，以及现有配置、权限、Executor、Store、模型客户端和恢复参数。
- Produces: 有 prompt 的旧单次路径、无 prompt 的完整 TTY REPL、共享模型客户端和正确的退出清理。

- [x] **Step 1: 写 TTY 分派和单次模式不变失败测试**

用 monkeypatch 替换 `_run_repl()` 为记录型异步函数，分别设置 stdin／stdout／stderr 的 isatty：

```python
@pytest.mark.parametrize(
    ("stdin_tty", "stdout_tty", "stderr_tty"),
    [(False, True, True), (True, False, True), (True, True, False), (False, False, False)],
)
def test_no_prompt_requires_all_terminal_streams(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stdin_tty: bool,
    stdout_tty: bool,
    stderr_tty: bool,
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin_tty)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout_tty)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: stderr_tty)

    assert main([]) == 2
    assert "--prompt" in capsys.readouterr().err
```

三个流都为 True 时调用一次 `_run_repl()`；有 `--prompt` 时即使全 TTY 也走原 `_run_single()`。额外用 `--prompt /help` 验证斜杠文本仍作为普通提示交给模型，不触发 REPL 命令。保留现有 blank prompt、缺少 API Key／model、权限参数、预算、stdout／stderr、退出码和恢复参数测试，不删除旧断言。

- [x] **Step 2: 写组合根重建和客户端复用测试**

模拟 REPL 两轮加 `/new` 后退出，断言：

1. httpx.AsyncClient 构造一次且最终关闭；OpenAICompatibleModel 对象可由多轮复用。
2. AgentFactory 调用两次；每次 Workspace 对象、ToolRegistry、CommandJournal、FinishTool、Executor、ApprovalService、EventDispatcher、Agent、Renderer 都是新对象。
3. 静态 PermissionPolicy、模型名、AgentConfig、Workspace 根路径可复用；旧 writer 不再被 Agent 引用。
4. 初始 `--resume`、`--fork`、`--switch`、`--recover` 仍调用对应 Store 方法，REPL 内没有新增同名扩展命令。
5. REPL 正常输出走 stdout；启动进程级致命诊断走 stderr。单次 TerminalApprovalHandler 仍只写 stderr。

- [x] **Step 3: 运行 CLI 测试确认 required prompt 与新分派冲突**

Run: `uv run pytest tests/unit/test_cli.py -q`

Expected: 新无 prompt 测试 FAIL，argparse 仍强制 --prompt 或缺少 REPL 分派；旧测试必须作为回归基线保留。

- [x] **Step 4: 实现分派和会话工厂**

把 parser 改为 `parser.add_argument("--prompt", help="要完成的任务；省略且完整 TTY 时进入交互终端")`。保留 blank prompt 校验。把现有 `_run()` 主体整理为 `_run_single(args)`，新增薄分派：

```python
async def _run(args: argparse.Namespace) -> int:
    if args.prompt is not None:
        return await _run_single(args)
    if not (sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()):
        raise ConfigurationError("无 --prompt 时需要 stdin/stdout/stderr 均为交互终端")
    return await _run_repl(args)
```

共享配置提取必须保持现有校验顺序和单次行为：环境变量、EVENT_ID、AgentConfig、root、trust、PermissionMode、规则、Executor 选项和 Store。不要在单次路径订阅 Renderer，也不要让单次模式请求 stream。

`_run_repl()` 用一个 `async with httpx.AsyncClient(...)` 包住整个 Terminal 生命周期。初始 Writer 仍按 fork、switch、recover、resume、create 的顺序打开。factory 核心结构为：

```python
def agent_factory(
    writer: SessionWriter,
    events: EventDispatcher,
    approval_handler: ApprovalHandler,
) -> Agent:
    workspace = Workspace(root)
    executor = create_executor(
        backend=args.executor,
        workspace=root,
        docker_image=args.docker_image,
    )
    approvals = ApprovalService(policy, approval_handler)
    tools = build_tools(
        executor=executor,
        workspace=workspace,
        approvals=approvals,
    )
    return Agent(
        model=model,
        tools=tools,
        environment=executor.description,
        config=config,
        events=events,
        session=writer,
    )
```

`build_tools()` 内部每次都会新建 CommandJournal 和 FinishTool，禁止把 tools 或 executor 提升到 REPL 外层复用。TerminalStatus 的 executor 使用 args.executor，Workspace 使用 resolved root。`print_recovery_report()` 在单次模式仍写 stderr，在 REPL 初始打开后写 stdout。模型客户端只在 `_run_repl()` 退出时关闭，Terminal 负责 Writer 和订阅。

- [x] **Step 5: 验证入口、参数和全部 CLI 回归**

Run: `uv run pytest tests/unit/test_cli.py tests/unit/test_terminal.py -q`

Run: `uv run python -m coding_agent --help`

Expected: 测试全部 PASS；help 显示 --prompt 可省略及完整 TTY 条件，四个会话启动参数仍在同一互斥组，单次帮助与错误语义没有意外漂移。

真实 Ctrl+C／Ctrl+D 不在本步骤标记通过，留到 Task 10 人工检查。

### Task 8: 综合场景、证据隔离与真实模型 live 测试

**Files:**
- Create: `tests/scenarios/test_streaming_terminal.py`
- Modify: `tests/e2e/test_live_model.py`
- Test: `tests/scenarios/test_bug_fix.py`
- Test: `tests/scenarios/test_permission_scenarios.py`

**Interfaces:**
- Consumes: Tasks 1–7 的全部公开路径和真实 Workspace／ToolRegistry／JSONL。
- Produces: complete 与 stream 的可比较事实、跨会话证据隔离证据，以及默认跳过的真实 SSE 检查。

- [x] **Step 1: 写 complete／stream 同场景对照**

在两个临时 Git Workspace 中创建相同失败计算器，分别用 complete Fake 与 StreamingFake 驱动“读取源码 → 读取测试 → 失败测试 → 精确编辑 → 成功测试 → finish”。模型响应内容和 ToolCall 完全相同；流式文本只切分 content，不伪造工具终态。

```python
complete_result = asyncio.run(complete_agent.run("复现并修复", stream=False))
stream_result = asyncio.run(stream_agent.run("复现并修复", stream=True))

assert complete_result.answer == stream_result.answer
assert complete_result.steps == stream_result.steps
assert complete_result.messages == stream_result.messages
assert (complete_root / "calculator.py").read_bytes() == (stream_root / "calculator.py").read_bytes()
assert normalized_records(complete_writer.path) == normalized_records(stream_writer.path)
assert any(isinstance(event, ModelTextDelta) for event in stream_events)
assert not any(isinstance(event, ModelTextDelta) for event in complete_events)
```

`normalized_records()` 逐行 json.loads，去掉 event_id、parent_id、run_id、turn_id、timestamp 和 payload.sequence，把 session_header.workspace 归一为固定占位值，再比较 `(kind, payload)` 列表。消息正文、工具调用、权限结果和 Run 终态必须保持完全一致；序号间隙由 Task 4 单独验证。

- [x] **Step 2: 写 /new 后命令证据与读取授权隔离场景**

第一会话读取并修改文件、执行成功验证命令。`/new` 后让模型直接调用 finish，verification_command 与上一会话完全相同：

```python
report = json.loads(tool_messages[-1].content)
assert report["error"]["type"] == "verification_required"
assert result_is_error is True
```

随后让新会话在未 read_file 的情况下覆盖另一文件，断言返回 unread overwrite 错误且文件字节不变。再显式 read_file 后编辑并重新执行同一验证命令，finish 才允许成功。该场景证明 CommandJournal 和 Workspace 读取收据都不是静态全局状态。

- [x] **Step 3: 运行综合场景与 M2／M3 回归**

Run: `uv run pytest tests/scenarios/test_streaming_terminal.py tests/scenarios/test_bug_fix.py tests/scenarios/test_permission_scenarios.py tests/scenarios/test_crash_recovery.py -q`

Expected before implementation: FAIL，缺少流式或 REPL 能力。

Expected after Tasks 1–7: PASS；complete 与 stream 的工具顺序、最终 Workspace 和归一化持久事实一致，新会话不能复用旧验证证据。

- [x] **Step 4: 增加默认跳过的真实流式文本和工具测试**

在 `test_live_model.py` 新增 `_stream()` helper，复用 `_live_settings()`、受控密钥和 AsyncClient 生命周期，收集 ModelStreamEvent：

```python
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
```

文本测试要求最终 Done.content 非空、至少一个 ModelStreamText、文本拼接等于最终 content、Done 是最后一个事件。Tool Calling 测试要求最终恰好一个 shell call、JSON arguments 含非空 command、没有执行任何 handler；不要求 Usage 必须存在，也不要求供应商把文本拆成多个 delta。两个测试都使用现有 live marker 和环境开关，默认测试仍跳过。

- [x] **Step 5: 运行默认隔离检查，条件具备时才运行 live**

Run: `uv run pytest tests/e2e/test_live_model.py -q`

Expected without opt-in: 全部按 live 标记 SKIP，不访问网络。

只有受控环境提供密钥时运行：

Run: `CODING_AGENT_RUN_LIVE_TESTS=1 uv run pytest tests/e2e/test_live_model.py -q -m live`

Expected when executed: 真实 complete 与 stream 文本／工具测试 PASS；记录实际模型、Usage 是否存在和结果。若凭据或供应商能力不可用，记录“真实流式模型未验证”及实际错误分类，不改测试放宽协议。

### Task 9: 第 17 章正文、原创 SVG、导航与项目说明

**Files:**
- Create: `book/reliability/17-streaming-terminal.md`
- Create: `book/assets/images/chapter-17/stream-assembly-boundary.svg`
- Create: `book/assets/images/chapter-17/repl-state-machine.svg`
- Modify: `book/index.md`
- Modify: `book/roadmap.md`
- Modify: `zensical.toml:22-31`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/specs/2026-12-06-chapter-17-streaming-terminal-design.md`

**Interfaces:**
- Consumes: Tasks 1–8 最终实现和实际执行结果。
- Produces: 可构建的第 17 章、项目使用说明和与代码一致的当前状态。

- [x] **Step 1: 按最终代码撰写正文和两张 SVG**

正文九个部分使用真实类名、命令和测试，不把设计代码块直接冒充最终实现。必须解释：

1. 为什么完整响应正确仍有首文本等待、一次性进程和黑盒工具状态问题。
2. SSE 网络 chunk、事件、data、ChatCompletionChunk 和 ModelStreamEvent 是不同层级。
3. 临时 delta 与完整 Message 的边界、磁盘 sequence 间隙和 FORMAT_VERSION=1。
4. 工具片段在完整响应、`[DONE]` 和 length 检查前不能执行。
5. 为什么首输出后不重试，取消为什么不保存半截 assistant Message。
6. REPL 五个命令、无会话状态、会话切换和证据隔离。
7. Renderer 去重、行边界、有界摘要和 ANSI／OSC 控制字符保护。
8. 全屏 TUI、steer、后台任务、压缩和模型切换的后续章节边界。

源码阅读固定到设计 §14 的 Pi、Kimi Code 提交和实际阅读的 OpenAI 页面；Kimi Code 只作为 `/resume` 交互对照，不宣称已核实其流式实现。

`stream-assembly-boundary.svg` 至少标出 SSE bytes、data event、文本／工具增量、临时 ModelTextDelta、完整 ModelResponse、assistant Message、ModelResponseReceived 和工具执行 Gate。`repl-state-machine.svg` 至少标出无会话、idle、model、approval、tool、completed／failed／cancelled、/new、/resume、/exit 和切换失败。两张图使用可读中文、原始 XML，不嵌外部图片或脚本。

- [x] **Step 2: 更新 M4 导航与项目使用说明**

在 `zensical.toml` 的 M3 后新增：

```toml
  { "第四部分：成为日常工具（M4）" = [
    { "第 17 章：流式交互终端" = "reliability/17-streaming-terminal.md" },
  ] },
```

`book/index.md` 和 `book/roadmap.md` 只把第 17 章改为真实链接；第 18 章保持纯文本计划，不创建空页面。README 增加：

```bash
uv run coding-agent
```

以及“需要 stdin／stdout／stderr 均为 TTY；脚本继续使用 --prompt”的说明，列出五个真实命令和 supervised 审批提示。明确 REPL stdout 是人的界面而非 stream-json，单次成功 stdout 仍只有最终回答。

AGENTS 记录本章模块边界、计划路径和实际测试命令；路线规格增加第 17 章记录但保留所有旧章节历史。只有 Task 10 实际完成后才把设计状态改为已实现；真实模型、真实终端、CI 或 Pages 未执行的项目明确写未验证，M3／M4 不自动验收。

- [x] **Step 3: 构建并检查 HTML 与四份 SVG**

Run: `uv run zensical build --clean`

Expected: 构建成功，无 Broken link，`site/reliability/17-streaming-terminal/index.html` 存在，M4 导航可见且没有第 18 章空链接。

Run:

```bash
python -c "from pathlib import Path; import xml.etree.ElementTree as ET; paths=[Path('book/assets/images/chapter-17/stream-assembly-boundary.svg'),Path('book/assets/images/chapter-17/repl-state-machine.svg'),Path('site/assets/images/chapter-17/stream-assembly-boundary.svg'),Path('site/assets/images/chapter-17/repl-state-machine.svg')]; [ET.parse(p) for p in paths]; print('4 SVG files parsed')"
```

Expected: 输出 `4 SVG files parsed`，四份文件均存在且可解析。

### Task 10: 全量回归、真实终端 dogfooding 与最终核对

**Files:**
- Modify: `book/reliability/17-streaming-terminal.md` 的实际检查点
- Modify: `README.md`、`AGENTS.md`、`book/roadmap.md` 的实际验证结果
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/specs/2026-12-06-chapter-17-streaming-terminal-design.md` 的状态
- Modify: `docs/superpowers/plans/2026-12-06-chapter-17-streaming-terminal.md` 的实施记录

**Interfaces:**
- Consumes: 所有先前任务、实际模型环境和用户可操作的真实终端。
- Produces: 可审计的第 17 章完成记录，明确区分离线、真实模型、人工终端、CI 和 Pages。

- [x] **Step 1: 格式化并运行静态检查**

Run: `uv run ruff format .`

Run: `uv run ruff check .`

Run: `uv run ruff format --check .`

Expected: 三次退出 0。若格式化改变代码，之后重新运行全部测试。

- [x] **Step 2: 运行默认和离线全量**

Run: `uv run pytest`

Run: `uv run pytest -m "not live and not docker"`

Expected: 默认全量 PASS，live／docker 按既有标记跳过；离线全量 PASS，live／docker 取消选择。记录本次实际收集、通过、跳过和取消选择数，不沿用第 16 章的 413 项。

本机若 console `.pth` 问题仍存在，使用：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest
```

同一入口分别执行默认和离线筛选；zensical 阻断时使用同一 Python `-S -m zensical build --clean`，不删除用户环境文件。

- [x] **Step 3: 验证入口、秘密边界和变更范围**

Run: `uv run coding-agent --help`

Run: `uv run python -m coding_agent --help`

Expected: 两个入口均成功；help 包含 REPL 条件和五个命令的说明入口。本机 console 若仍被既有 `.pth` 问题阻断，记录实际错误，不宣称通过。

运行：

```bash
git diff --check
git status --short
```

Expected: 无空白错误；变更仅限本计划文件及第 17 章设计文档。扫描差异中的 API Key、Authorization 和常见密钥样式，确认只有环境变量名或占位符；没有临时会话 JSONL、marker、site、真实响应日志或密钥进入变更。

- [ ] **Step 4: 执行低风险 supervised 真实 REPL dogfooding**

只在受控环境已提供密钥且用户可操作真实终端时执行。使用临时 Workspace 和 supervised 模式，不启用无人值守 autonomous：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m coding_agent --permission-mode supervised
```

在同一真实终端依次检查：连续两轮属于同一会话；文本确实增量出现；一次只读或小型文件任务；一次审批；`/status`、`/new`、`/resume`；运行中 Ctrl+C 后可继续；空闲 Ctrl+C 只放弃输入；Ctrl+D 和 `/exit` 均退出并释放锁；中文、行边界和摘要正常。记录实际模型、任务、工具步骤和持久会话检查结果。

若无法操作真实终端或缺少凭据，明确写“真实 REPL dogfooding 未验证”，不得以脚本输入、Fake Model 或 live 单请求冒充。真实 dogfooding 不自动完成 M3／M4 验收。

- [x] **Step 5: 回填实际结果并做最终构建**

把真实通过数、live、人工终端和未验证限制写入正文、README、AGENTS、路线页、设计状态和实施记录。重新执行书籍构建、HTML 检查和四份 SVG 解析；确认第 18 章没有空页面，steer／后台任务／压缩／模型切换没有混入实现。

最终检查：

```bash
git diff --check
git status --short
```

Expected: 无空白错误，所有改动均可解释。实现代码是否提交、推送和发布继续等待用户明确授权；CI 与 Pages 只有实际运行并核对后才记录成功。

## 完成定义核对

- Tasks 1–3 覆盖真实 SSE、完整响应、工具累积、Usage、重试、取消和 complete 兼容。
- Task 4 覆盖临时事件、完整响应持久化、content 一致性、磁盘序号间隙和工具执行 Gate。
- Tasks 5–7 覆盖去重渲染、安全摘要、五个命令、多轮、会话隔离、完整 TTY 和单次 CLI 回归。
- Task 8 覆盖同场景事实对照、跨会话证据隔离和默认跳过的真实模型验证。
- Task 9 覆盖正文、两张 SVG、M4 导航和项目文档。
- Task 10 覆盖全量、Ruff、入口、真实终端、秘密扫描与未验证范围；任何真实结果都以实际执行记录为准。

## 实施记录

- 2026-12-06 已完成 Tasks 1–9 及 Task 10 的离线实现、文档和验证；除真实 REPL dogfooding 外，计划步骤均已执行。代码、正文、两张 SVG、M4 导航和项目说明已落地，未新增运行依赖。
- 默认全量实际收集 505 项，结果 **494 passed, 11 skipped**。跳过为 5 项 Windows 符号链接权限、4 项 live 和 2 项 Docker；真实流式模型未验证。
- 离线全量结果 **494 passed, 5 skipped, 6 deselected**；6 项取消选择为 4 项 live 和 2 项 Docker，5 项跳过均为 Windows 符号链接权限。
- `ruff check .` 与 `ruff format --check .` 通过，85 个文件均已格式化。模块入口 `python -m coding_agent --help` 通过，帮助包含完整 TTY 条件和 `/help` 五命令入口。
- `uv run coding-agent --help` 仍被既有 `.pth` GBK 解码问题阻断，实际错误为 `UnicodeDecodeError: 'gbk' codec can't decode byte 0x8e in position 49`；未修改无关本机环境。
- `zensical build --clean` 报告 `No issues found`。第 17 章 HTML 和 M4 导航存在，第 18 章空页面不存在；源目录与 `site/` 中四份 SVG 均通过 XML 解析。
- 对 `src/`、`tests/`、`book/`、`docs/` 的常见 API Key 与私钥样式扫描无真实秘密命中；未写入用户此前提供的密钥，未生成本次真实响应日志。
- complete／stream 综合场景仅归一化 pytest 输出中的 nondeterministic 耗时字符串；消息正文、ToolCall、权限、Run 终态、JSONL 与文件内容仍严格比较。
- **真实 REPL dogfooding 未验证**；真实流式模型和本机真实 Docker 也未验证。本章不自动验收 M3／M4。
- 实现提交 `b99b33e` 已推送。CI 运行 `47653483080` 的 Ubuntu 与 Windows 作业全部通过，包括两个 CLI 入口、Ruff、离线测试和书籍构建，Ubuntu 真实 Docker 集成测试成功；Publish book 运行 `47653483148` 的构建与 Pages 部署成功，线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。
