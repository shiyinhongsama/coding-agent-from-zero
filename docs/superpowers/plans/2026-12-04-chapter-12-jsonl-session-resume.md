# 第 12 章：JSONL 会话与断点恢复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans in the current session to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Do not use subagents for this repository task.

**Goal:** 为现有异步 Agent 增加版本化、只追加的 JSONL 会话，使正常完成的会话能够在进程退出后按当前工作区恢复，并以跨平台写锁拒绝并发写入；交付确定性测试、两个独立进程的恢复场景、第 12 章中文正文和两张原创 SVG。

**Architecture:** 新增 `session_records.py` 负责显式 JSON 编解码，新增 `sessions.py` 负责用户数据目录、会话发现、锁文件和追加写入。`Agent` 通过窄小的 `SessionSink` 同时记录运行事件与模型消息，但恢复模型上下文时只读取 `message` 记录；二者仍是不同数据类型。CLI 默认创建新会话，`--resume` 恢复当前工作区最近修改且上一个 Run 正常完成的会话，再为新提示创建新的 Run／Turn，而不是续跑旧进程中的模型请求或工具。

**Tech Stack:** Python 3.12+、uv、asyncio、dataclasses、typing.Protocol、json、pathlib、os、datetime、uuid、pytest、Ruff、Zensical、原创 SVG；只使用标准库实现持久化与锁，不新增运行依赖、Agent 框架、SQLite、文件锁库或 pytest 异步插件。

## Global Constraints

- 只完成第 12 章“JSONL 会话与断点恢复”。不提前实现第 13 章分叉／分支切换、第 14 章统一权限、第 15 章 Executor 多后端／Docker、第 16 章崩溃恢复与副作用不重放，也不实现压缩、扩展事件、MCP、子 Agent、ACP 或 SSH。
- 不引入现成 Agent 框架。核心循环、序列化、恢复和锁由本仓库实现，不增加第三方运行依赖。
- 原始 JSONL 只追加。正常读写路径不得重写、截断、排序后回写或自动“修复”既有会话文件。
- 运行事件与模型消息分离。`message` 记录用于恢复模型上下文，运行事件记录用于事实审计；不得把 `AgentEvent` 直接放入 `ModelRequest.messages`。
- 每个会话首行是 `format_version = 1` 的版本头。首版只接受版本 1；遇到其他版本或未知记录类型直接报 `SessionFormatError`，不自动迁移，不静默忽略。
- 每行都有唯一 `event_id`。本章的 `parent_id` 只表示线性追加链：版本头的 `parent_id = null`，之后每行指向上一行的 `event_id`；不计算活动叶、不建立树索引、不提供分叉或切换 API。
- `run_id`、`turn_id` 和运行内 `sequence` 保留第 11 章语义。恢复历史后调用 `Agent.run()` 会生成新的 Run／Turn ID，旧 ID 不被复用。
- 本章“恢复”指进程退出后加载完整消息历史并提交一个新提示，不指继续执行中断的模型请求或工具。最近会话最后必须是 `run_completed`；`run_failed`、`run_cancelled` 或缺少终态时抛出 `SessionRecoveryError`，不自动重放任何调用。
- 每次 CLI 调用默认创建新会话。`--resume` 只选择当前工作区最近修改的会话；没有匹配会话时抛出 `SessionNotFoundError`。本章不增加指定会话 ID、列表、重命名、导出或删除命令。
- 同一时刻只允许一个 `SessionWriter` 写入同一会话。使用相邻锁文件的原子独占创建拒绝第二个写入者；锁不自动判定过期、不根据 PID 猜测安全性、不自动删除遗留锁。
- 会话数据默认位于平台用户数据目录，并统一支持 `CODING_AGENT_DATA_DIR` 覆盖。所有测试必须通过显式临时目录或该环境变量隔离，不读写真实用户会话目录。
- JSONL 使用 UTF-8、每行一个 JSON 对象、`ensure_ascii=False`、`\n` 换行。写入后 `flush()` 并 `os.fsync()`；不宣称目录项已经在所有文件系统上崩溃持久，也不在本章实现损坏末行修复。
- 会话可能包含提示词、代码、文件内容、工具参数、命令输出和工作区绝对路径。它们未脱敏，API Key 不得主动写入；文档必须提醒读者不要直接公开会话文件。
- `AgentResult` 字段不变；无 SessionSink 时既有 Agent 和测试行为不变。CLI 成功时 stdout 仍只有最终回答，会话 ID 和诊断不混入 stdout。
- 保留第 9–11 章的 finish、命令证据、异步取消、进程清理、事件顺序、监听器异常与多消费者契约。同步持久化失败属于发布失败，原样传播，不另发伪造的 `RunFailed`／`RunCancelled`。
- 默认测试继续使用 Fake Model、Stub Executor、临时目录和本机 Python 子进程，不需要真实模型、网络或 API Key。真实模型、CI、Pages 只有实际执行后才能记录结果。
- 本机既有 `.pth` GBK 解码问题只使用既定替代命令绕过，不在本章修复无关环境问题。
- 第 6–11 章仍保留在 `book/foundations/`；第 12 章按路线约定新建 `book/core/12-jsonl-session-resume.md`，不迁移旧章节，不创建后续章节空页面。
- 书籍按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织。示例来自最终实现，检查点只记录实际执行结果。
- 未经用户另行明确要求，不执行项目仓库的 commit、push 或其他 Git 写操作。下文提交检查点均为可选步骤，不构成本计划自带的提交授权。

---

## Current State and File Map

计划写入前已确认工作区干净，最新提交为 `498db5889709c7c27f520e4546b21d50cbcf5fe4`。第 11 章实现、CI 和 Pages 已发布，但这些历史结果不属于第 12 章。第 12 章当前没有存储实现、正文或测试结果；第 11 章真实模型未验证，本机 console 入口仍受既有 `.pth` GBK 问题阻断。

当前 `Agent.run()` 每次从新的 system／user 消息开始；`ModelResponseReceived` 携带完整响应，空响应后追加的内部 user 反馈也进入模型历史。CLI 只支持必需 `--prompt` 和既有授权／预算参数，没有用户数据目录或会话生命周期。因而本章不能只序列化八类事件后粗略投影消息：必须在每条实际模型消息追加点写入独立 `message` 记录，否则空响应反馈会在恢复后丢失。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/session_records.py` | 新建：版本化信封、消息／响应／工具结果／八类事件的显式 JSON 编解码 |
| `src/coding_agent/sessions.py` | 新建：`SessionSink`、用户数据目录、锁、JSONL Writer、最近会话发现与稳定边界检查 |
| `src/coding_agent/errors.py` | 修改：新增会话错误的 `AgentError` 子类 |
| `src/coding_agent/agent.py` | 修改：可选 SessionSink、恢复历史、在所有真实消息追加点记录消息、在事件发布点记录事件 |
| `src/coding_agent/events.py` | 不改；继续使用现有八类不可变事件和同步 Dispatcher |
| `src/coding_agent/messages.py`、`model.py` | 不改；继续提供统一消息和完整响应契约 |
| `src/coding_agent/cli.py` | 修改：新增 `--resume`，组装 Store／Writer，并保证正常、失败和取消路径释放锁 |
| `tests/unit/test_session_records.py` | 新建：版本、信封、全事件与消息 round-trip、非法载荷 |
| `tests/unit/test_sessions.py` | 新建：平台目录、追加链、锁、关闭、最近会话、工作区隔离和恢复边界 |
| `tests/unit/test_agent.py` | 修改：恢复历史、空响应反馈、运行事件与消息同时持久化、无 Session 回归 |
| `tests/unit/test_cli.py` | 修改：`--resume`、stdout 契约、错误与取消时锁释放、测试替身构造参数 |
| `tests/scenarios/test_session_resume.py` | 新建：两个独立 Python 进程创建并恢复同一会话 |
| `tests/conftest.py` | 修改：自动把 `CODING_AGENT_DATA_DIR` 指向每个测试的临时目录 |
| `book/core/12-jsonl-session-resume.md` | 新建第 12 章正文 |
| `book/assets/images/chapter-12/jsonl-append-resume.svg` | 新建：版本头、消息／事件追加与重启后新 Run 的数据流 |
| `book/assets/images/chapter-12/session-lock-boundary.svg` | 新建：单写入者锁、用户数据目录和恢复边界 |
| `book/index.md`、`book/roadmap.md`、`zensical.toml` | 更新第 12 章正文链接、M3 当前进度和第三部分导航 |
| `README.md`、`AGENTS.md` | 更新真实会话能力、数据位置、恢复限制和仅实际完成的验证记录 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 更新第 12 章实际进度，不宣称第 13–16 章或整个 M3 已完成 |
| `docs/superpowers/plans/2026-12-04-chapter-12-jsonl-session-resume.md` | 本计划；实施时逐项勾选并记录真实偏差与验证结果 |
| `pyproject.toml`、`uv.lock`、`.github/workflows/*.yml` | 不改；沿用现有依赖与 Ubuntu／Windows CI 矩阵 |

## Fixed Public Contracts

### 版本化 JSONL 信封

所有记录统一为：

```text
format_version: 1
session_id: str
event_id: str
parent_id: str | null
run_id: str | null
turn_id: str | null
timestamp: ISO 8601 UTC str
kind: str
payload: JSON object
```

版本头示例：

```json
{"format_version":1,"session_id":"session-1","event_id":"event-1","parent_id":null,"run_id":null,"turn_id":null,"timestamp":"2026-12-04T12:00:00+00:00","kind":"session_header","payload":{"workspace":"/tmp/project"}}
```

用户消息示例：

```json
{"format_version":1,"session_id":"session-1","event_id":"event-3","parent_id":"event-2","run_id":"run-1","turn_id":"turn-1","timestamp":"2026-12-04T12:00:01+00:00","kind":"message","payload":{"role":"user","content":"继续修复","tool_calls":[],"tool_call_id":null}}
```

运行事件使用 `run_started`、`step_started`、`model_response_received`、`tool_call_started`、`tool_result_received`、`run_completed`、`run_failed`、`run_cancelled` 作为 `kind`。完整响应中的 `model`、`stop_reason`、`usage` 和 `tool_calls` 必须保留；工具结果中的 `is_error` 和 `final_answer` 也必须保留。消息记录中的 `tool_calls` 是数组，读回后恢复为 tuple。

### 数据目录与公开签名

```text
CODING_AGENT_DATA_DIR 未覆盖时：
Windows: %LOCALAPPDATA%/coding-agent
macOS:   ~/Library/Application Support/coding-agent
Linux:   $XDG_DATA_HOME/coding-agent，未设置时为 ~/.local/share/coding-agent

实际会话： <data-dir>/sessions/<session-id>.jsonl
写锁：     <data-dir>/sessions/<session-id>.jsonl.lock
```

公共接口固定为：

```python
class SessionSink(Protocol):
    @property
    def messages(self) -> tuple[Message, ...]: ...

    def append_message(
        self, message: Message, *, run_id: str, turn_id: str
    ) -> None: ...

    def append_event(self, event: AgentEvent) -> None: ...


class JsonlSessionStore:
    def __init__(
        self,
        data_dir: Path,
        *,
        id_factory: Callable[[], str] = _new_id,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None: ...

    def create(self, workspace: Path) -> SessionWriter: ...

    def resume_latest(self, workspace: Path) -> SessionWriter: ...


class SessionWriter(SessionSink):
    session_id: str
    workspace: Path
    path: Path

    @property
    def messages(self) -> tuple[Message, ...]: ...

    @property
    def records(self) -> tuple[SessionRecord, ...]: ...

    def append_message(
        self, message: Message, *, run_id: str, turn_id: str
    ) -> None: ...

    def append_event(self, event: AgentEvent) -> None: ...
    def close(self) -> None: ...
    def __enter__(self) -> SessionWriter: ...
    def __exit__(self, *exception: object) -> None: ...


class Agent:
    def __init__(
        self,
        *,
        model: Model,
        tools: ToolRegistry,
        environment: str,
        config: AgentConfig,
        clock: Callable[[], float] = time.monotonic,
        events: EventDispatcher | None = None,
        id_factory: Callable[[], str] = _new_id,
        session: SessionSink | None = None,
    ) -> None: ...
```

### 写入与恢复顺序

新 Run 的关键记录顺序如下；`E` 表示运行事件，`M` 表示消息记录：

```text
E run_started
M user(task)
E step_started
M assistant(response)
E model_response_received
M tool(result)                 # 如果存在工具
E tool_result_received
M user(empty-response feedback) # 只有空响应恢复路径存在
...
E run_completed
```

每次 `append_*` 只有在单行写入、flush 和 fsync 成功后才更新内存中的末行 ID 与消息列表。任何写入异常都原样抛出，Writer 不自动重试；CLI 的 `with session` 负责释放锁。恢复时逐行检查版本、session_id、event_id 唯一性和线性 parent 链，从 `message` 记录重建消息，从运行事件确认最后边界。版本头之后没有 Run 是空会话，可以恢复；一旦存在 Run，最后一个 Run 必须以 `run_completed` 结束。

---

## Task 1: 定义版本化信封与显式编解码

**Files:**
- Create: `src/coding_agent/session_records.py`
- Modify: `src/coding_agent/errors.py`
- Create: `tests/unit/test_session_records.py`

**Interfaces:**
- Consumes: 现有 `Message`、`ModelResponse`、`Usage`、`ToolCall`、`ToolResult` 和八类 `AgentEvent`。
- Produces: `FORMAT_VERSION`、`SessionRecord`、`record_to_json()`、`record_from_json()`、`encode_message()`、`decode_message()`、`event_to_payload()`、`event_from_record()`，以及会话异常基类。

- [x] **Step 1: 写版本头、完整消息和全事件 round-trip 失败测试**

创建 `tests/unit/test_session_records.py`，先加入以下测试与构造数据：

```python
import json

import pytest

from coding_agent.errors import SessionFormatError
from coding_agent.events import (
    ModelResponseReceived,
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunStarted,
    StepStarted,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.messages import Message, ModelResponse, ToolCall, Usage
from coding_agent.session_records import (
    FORMAT_VERSION,
    SessionRecord,
    decode_message,
    encode_message,
    event_from_record,
    event_to_payload,
    record_from_json,
    record_to_json,
)
from coding_agent.tools import ToolResult


def record(kind: str, payload: dict[str, object]) -> SessionRecord:
    return SessionRecord(
        format_version=FORMAT_VERSION,
        session_id="session-test",
        event_id="event-test",
        parent_id=None,
        run_id="run-test" if kind != "session_header" else None,
        turn_id="turn-test" if kind != "session_header" else None,
        timestamp="2026-12-04T12:00:00+00:00",
        kind=kind,
        payload=payload,
    )


def test_header_json_is_single_line_utf8_and_versioned() -> None:
    encoded = record_to_json(
        record("session_header", {"workspace": "C:\\项目"}),
    )

    assert "\n" not in encoded
    assert "项目" in encoded
    decoded = record_from_json(encoded)
    assert decoded.format_version == 1
    assert decoded.kind == "session_header"
    assert decoded.run_id is None
    assert decoded.payload == {"workspace": "C:\\项目"}


def test_message_round_trip_preserves_calls_and_tool_result_id() -> None:
    messages = [
        Message(role="user", content="中文任务"),
        Message(
            role="assistant",
            content="",
            tool_calls=(ToolCall(id="call-1", name="shell", arguments="{}"),),
        ),
        Message(role="tool", content="ok", tool_call_id="call-1"),
    ]

    for message in messages:
        assert decode_message(encode_message(message)) == message


def complete_response() -> ModelResponse:
    return ModelResponse(
        content="完成",
        model="fake-model",
        stop_reason="stop",
        usage=Usage(prompt_tokens=3, completion_tokens=2),
        tool_calls=(ToolCall(id="call-1", name="shell", arguments="{}"),),
    )


def all_events() -> list[object]:
    call = ToolCall(id="call-1", name="shell", arguments="{}")
    common = {"run_id": "run-test", "turn_id": "turn-test", "sequence": 1}
    return [
        RunStarted(**common, task="任务"),
        StepStarted(**common, step=1),
        ModelResponseReceived(**common, step=1, response=complete_response()),
        ToolCallStarted(**common, step=1, call=call),
        ToolResultReceived(
            **common,
            step=1,
            call_id="call-1",
            result=ToolResult(content="done", final_answer="完成"),
        ),
        RunCompleted(**common, answer="完成", steps=1),
        RunFailed(**common, error_type="ModelError", message="offline"),
        RunCancelled(**common, step=1),
    ]


@pytest.mark.parametrize("event", all_events())
def test_every_runtime_event_round_trips(event: object) -> None:
    kind, payload = event_to_payload(event)
    restored = event_from_record(record(kind, payload))
    assert restored == event


def test_unknown_version_kind_and_non_object_payload_fail() -> None:
    unknown_version = json.loads(
        record_to_json(record("session_header", {"workspace": "/tmp/project"}))
    )
    unknown_version["format_version"] = 99
    with pytest.raises(SessionFormatError, match="版本"):
        record_from_json(json.dumps(unknown_version))

    with pytest.raises(SessionFormatError, match="未知"):
        event_from_record(record("future_event", {}))
```

再添加父链所需的基本校验：空 `session_id`／`event_id`、空 `kind`、非字典 `payload`、非整数版本均抛 `ValueError` 或 `SessionFormatError`；`sequence` 为布尔值时不得被当作整数接受。

- [x] **Step 2: 运行新测试并确认 RED**

Run: `uv run pytest tests/unit/test_session_records.py -q`

Expected: 收集失败，提示无法导入 `coding_agent.session_records`；不得用 skip 绕过。

- [x] **Step 3: 添加明确的会话异常**

在 `errors.py` 的 `AgentError` 之后增加：

```python
class SessionError(AgentError):
    """Base class for expected session storage and recovery failures."""


class SessionFormatError(SessionError):
    """A session record is invalid or uses an unsupported format."""


class SessionNotFoundError(SessionError):
    """No session matches the requested workspace."""


class SessionLockError(SessionError):
    """A session already has a writer or its lock cannot be managed."""


class SessionRecoveryError(SessionError):
    """A session is not at a boundary supported by this chapter."""
```

这些异常让 CLI 沿用现有 `except AgentError`，且不暴露 API Key 或供应商响应。

- [x] **Step 4: 实现信封、JSON 与消息编解码**

创建 `session_records.py`，导入 `json`、`dataclasses`、`typing.Any/cast`、消息类型、事件类型和 `ToolResult`。信封与消息部分使用以下实现：

```python
FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True)
class SessionRecord:
    format_version: int
    session_id: str
    event_id: str
    parent_id: str | None
    run_id: str | None
    turn_id: str | None
    timestamp: str
    kind: str
    payload: dict[str, Any]

    def __post_init__(self) -> None:
        if type(self.format_version) is not int:
            raise TypeError("format_version 必须是整数")
        for name in ("session_id", "event_id", "timestamp", "kind"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} 不能为空")
        for name in ("parent_id", "run_id", "turn_id"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, str) or not value.strip()
            ):
                raise ValueError(f"{name} 必须为 None 或非空字符串")
        if not isinstance(self.payload, dict):
            raise TypeError("payload 必须是字典")


def record_to_json(record: SessionRecord) -> str:
    return json.dumps(
        {
            "format_version": record.format_version,
            "session_id": record.session_id,
            "event_id": record.event_id,
            "parent_id": record.parent_id,
            "run_id": record.run_id,
            "turn_id": record.turn_id,
            "timestamp": record.timestamp,
            "kind": record.kind,
            "payload": record.payload,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def record_from_json(line: str) -> SessionRecord:
    try:
        raw = json.loads(line)
    except json.JSONDecodeError as exc:
        raise SessionFormatError(f"会话记录不是有效 JSON: {exc.msg}") from exc
    if not isinstance(raw, dict):
        raise SessionFormatError("会话记录顶层必须是 JSON 对象")
    try:
        version = raw["format_version"]
        if type(version) is not int:
            raise TypeError
        if version != FORMAT_VERSION:
            raise SessionFormatError(f"不支持的会话格式版本: {version}")
        payload = raw["payload"]
        if not isinstance(payload, dict):
            raise TypeError
        return SessionRecord(
            format_version=version,
            session_id=raw["session_id"],
            event_id=raw["event_id"],
            parent_id=raw["parent_id"],
            run_id=raw["run_id"],
            turn_id=raw["turn_id"],
            timestamp=raw["timestamp"],
            kind=raw["kind"],
            payload=payload,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("会话记录信封字段无效") from exc


def encode_message(message: Message) -> dict[str, Any]:
    return {
        "role": message.role,
        "content": message.content,
        "tool_calls": [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in message.tool_calls
        ],
        "tool_call_id": message.tool_call_id,
    }


def decode_message(payload: dict[str, Any]) -> Message:
    try:
        calls = tuple(
            ToolCall(id=call["id"], name=call["name"], arguments=call["arguments"])
            for call in payload["tool_calls"]
        )
        role = payload["role"]
        if role not in {"system", "user", "assistant", "tool"}:
            raise ValueError("未知消息角色")
        return Message(
            role=cast(Role, role),
            content=payload["content"],
            tool_calls=calls,
            tool_call_id=payload["tool_call_id"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("会话消息格式无效") from exc
```

文件顶部从 `coding_agent.messages` 直接导入 `Role`，与 `Message`、`ModelRequest` 等现有类型放在同一导入组。

- [x] **Step 5: 实现八类事件的完整显式编解码**

在同一文件中增加响应和结果辅助函数，字段名保持如下：

```python
def _encode_response(response: ModelResponse) -> dict[str, Any]:
    return {
        "content": response.content,
        "model": response.model,
        "stop_reason": response.stop_reason,
        "usage": None
        if response.usage is None
        else {
            "prompt_tokens": response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
        },
        "tool_calls": [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in response.tool_calls
        ],
    }


def _decode_response(raw: dict[str, Any]) -> ModelResponse:
    try:
        usage = raw["usage"]
        return ModelResponse(
            content=raw["content"],
            model=raw["model"],
            stop_reason=raw["stop_reason"],
            usage=None
            if usage is None
            else Usage(
                prompt_tokens=usage["prompt_tokens"],
                completion_tokens=usage["completion_tokens"],
            ),
            tool_calls=tuple(
                ToolCall(id=call["id"], name=call["name"], arguments=call["arguments"])
                for call in raw["tool_calls"]
            ),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("模型响应记录格式无效") from exc
```

`event_to_payload()` 和 `event_from_record()` 使用以下完整分派；文件顶部直接导入 `AgentEvent`，不要依赖 `dataclasses.asdict()` 或 pickle：

```python
def _encode_call(call: ToolCall) -> dict[str, Any]:
    return {"id": call.id, "name": call.name, "arguments": call.arguments}


def _decode_call(raw: dict[str, Any]) -> ToolCall:
    try:
        return ToolCall(id=raw["id"], name=raw["name"], arguments=raw["arguments"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("工具调用记录格式无效") from exc


def _encode_result(result: ToolResult) -> dict[str, Any]:
    return {
        "content": result.content,
        "is_error": result.is_error,
        "final_answer": result.final_answer,
    }


def _decode_result(raw: dict[str, Any]) -> ToolResult:
    try:
        return ToolResult(
            content=raw["content"],
            is_error=raw["is_error"],
            final_answer=raw["final_answer"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("工具结果记录格式无效") from exc


def event_to_payload(event: AgentEvent) -> tuple[str, dict[str, Any]]:
    payload: dict[str, Any] = {"sequence": event.sequence}
    if isinstance(event, RunStarted):
        kind = "run_started"
        payload["task"] = event.task
    elif isinstance(event, StepStarted):
        kind = "step_started"
        payload["step"] = event.step
    elif isinstance(event, ModelResponseReceived):
        kind = "model_response_received"
        payload.update(step=event.step, response=_encode_response(event.response))
    elif isinstance(event, ToolCallStarted):
        kind = "tool_call_started"
        payload.update(step=event.step, call=_encode_call(event.call))
    elif isinstance(event, ToolResultReceived):
        kind = "tool_result_received"
        payload.update(
            step=event.step,
            call_id=event.call_id,
            result=_encode_result(event.result),
        )
    elif isinstance(event, RunCompleted):
        kind = "run_completed"
        payload.update(answer=event.answer, steps=event.steps)
    elif isinstance(event, RunFailed):
        kind = "run_failed"
        payload.update(error_type=event.error_type, message=event.message)
    elif isinstance(event, RunCancelled):
        kind = "run_cancelled"
        payload["step"] = event.step
    else:
        raise TypeError(f"不支持的运行事件: {type(event).__name__}")
    return kind, payload


def event_from_record(record: SessionRecord) -> AgentEvent:
    known = {
        "run_started",
        "step_started",
        "model_response_received",
        "tool_call_started",
        "tool_result_received",
        "run_completed",
        "run_failed",
        "run_cancelled",
    }
    if record.kind not in known:
        raise SessionFormatError(f"未知会话事件类型: {record.kind}")
    if not record.run_id or not record.turn_id:
        raise SessionFormatError("运行事件必须包含 run_id 和 turn_id")
    try:
        payload = record.payload
        sequence = payload["sequence"]
        if type(sequence) is not int:
            raise TypeError("sequence 必须是整数")
        common = {
            "run_id": record.run_id,
            "turn_id": record.turn_id,
            "sequence": sequence,
        }
        if record.kind == "run_started":
            return RunStarted(**common, task=payload["task"])
        if record.kind == "step_started":
            return StepStarted(**common, step=payload["step"])
        if record.kind == "model_response_received":
            return ModelResponseReceived(
                **common,
                step=payload["step"],
                response=_decode_response(payload["response"]),
            )
        if record.kind == "tool_call_started":
            return ToolCallStarted(
                **common,
                step=payload["step"],
                call=_decode_call(payload["call"]),
            )
        if record.kind == "tool_result_received":
            return ToolResultReceived(
                **common,
                step=payload["step"],
                call_id=payload["call_id"],
                result=_decode_result(payload["result"]),
            )
        if record.kind == "run_completed":
            return RunCompleted(
                **common, answer=payload["answer"], steps=payload["steps"]
            )
        if record.kind == "run_failed":
            return RunFailed(
                **common,
                error_type=payload["error_type"],
                message=payload["message"],
            )
        return RunCancelled(**common, step=payload["step"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError(f"会话事件字段无效: {record.kind}") from exc
```

`RunCancelled.step` 保留 `None`；`RunFailed.message` 允许空字符串；`ModelResponseReceived` 保留完整响应。`_encode_response()` 中的工具调用列表也改用 `_encode_call()`，避免两套字段映射漂移。

- [x] **Step 6: 运行测试、静态检查与检查点**

Run: `uv run pytest tests/unit/test_session_records.py -q`

Expected: 所有新增测试通过，八类事件和消息均保持相等。

Run: `uv run ruff check src/coding_agent/session_records.py src/coding_agent/errors.py tests/unit/test_session_records.py`

Expected: 通过。

仅当用户已明确授权 Git 提交时执行：

```bash
git add src/coding_agent/session_records.py src/coding_agent/errors.py tests/unit/test_session_records.py docs/superpowers/plans/2026-12-04-chapter-12-jsonl-session-resume.md
git commit -m "Add versioned session record codec"
```

未获授权时只运行 `git diff --check`。

---

## Task 2: 实现用户目录、只追加 Writer 与会话锁

**Files:**
- Create: `src/coding_agent/sessions.py`
- Create: `tests/unit/test_sessions.py`
- Modify: `tests/conftest.py`

**Interfaces:**
- Consumes: Task 1 的 `SessionRecord` 与编解码函数、Session 异常。
- Produces: `user_data_dir()`、`SessionSink`、`JsonlSessionStore`、`SessionWriter`、锁与稳定边界检查。

- [x] **Step 1: 全局隔离测试用户目录**

在 `tests/conftest.py` 导入 `pathlib.Path` 和 `pytest`，添加自动 fixture：

```python
@pytest.fixture(autouse=True)
def isolate_user_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CODING_AGENT_DATA_DIR", str(tmp_path / "user-data"))
```

此 fixture 不改变现有 FakeModel；它保证包括 CLI 测试在内的所有测试默认不会写真实用户目录。

- [x] **Step 2: 写目录、锁和追加链失败测试**

创建 `tests/unit/test_sessions.py`，使用固定 ID／时间和临时目录：

```python
from datetime import datetime, timezone
import json
import os
from pathlib import Path

import pytest

from coding_agent.errors import (
    SessionFormatError,
    SessionLockError,
    SessionNotFoundError,
    SessionRecoveryError,
)
from coding_agent.events import RunCancelled, RunCompleted, RunStarted
from coding_agent.messages import Message
from coding_agent.sessions import JsonlSessionStore, SessionWriter, user_data_dir


def fixed_time() -> datetime:
    return datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def store_for(tmp_path: Path, ids: list[str]) -> JsonlSessionStore:
    values = iter(ids)
    return JsonlSessionStore(
        tmp_path / "data",
        id_factory=lambda: next(values),
        clock=fixed_time,
    )


def start_and_finish(writer: SessionWriter) -> None:
    writer.append_event(
        RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
    )
    writer.append_message(
        Message(role="user", content="任务"), run_id="run-1", turn_id="turn-1"
    )
    writer.append_event(
        RunCompleted(
            run_id="run-1", turn_id="turn-1", sequence=2, answer="完成", steps=1
        )
    )


def test_platform_data_directories_and_override(tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert user_data_dir(
        environ={}, platform="win32", home=home
    ) == home / "AppData" / "Local" / "coding-agent"
    assert user_data_dir(
        environ={"LOCALAPPDATA": str(tmp_path / "local")},
        platform="win32",
        home=home,
    ) == tmp_path / "local" / "coding-agent"
    assert user_data_dir(
        environ={}, platform="darwin", home=home
    ) == home / "Library" / "Application Support" / "coding-agent"
    assert user_data_dir(
        environ={}, platform="linux", home=home
    ) == home / ".local" / "share" / "coding-agent"
    assert user_data_dir(
        environ={"XDG_DATA_HOME": str(tmp_path / "xdg")},
        platform="linux",
        home=home,
    ) == tmp_path / "xdg" / "coding-agent"
    override = tmp_path / "portable"
    assert user_data_dir(
        environ={"CODING_AGENT_DATA_DIR": str(override)},
        platform="linux",
        home=home,
    ) == override


def test_append_only_records_form_a_linear_parent_chain(tmp_path: Path) -> None:
    store = store_for(
        tmp_path, ["session-1", "event-1", "event-2", "event-3", "event-4"]
    )
    with store.create(tmp_path) as writer:
        start_and_finish(writer)
        path = writer.path

    first_bytes = path.read_bytes()
    assert first_bytes.endswith(b"\n")
    records = [json.loads(line) for line in first_bytes.decode("utf-8").splitlines()]
    assert len(records) == 4
    assert [item["parent_id"] for item in records] == [
        None, "event-1", "event-2", "event-3"
    ]
    with store.resume_latest(tmp_path) as restored:
        assert restored.messages == (Message(role="user", content="任务"),)
    assert path.read_bytes() == first_bytes


def test_second_writer_is_rejected_and_close_releases_lock(tmp_path: Path) -> None:
    store = store_for(tmp_path, ["session-1", "event-1"])
    writer = store.create(tmp_path)
    try:
        with pytest.raises(SessionLockError, match="写入者"):
            store.resume_latest(tmp_path)
    finally:
        writer.close()
        writer.close()

    with store.resume_latest(tmp_path) as restored:
        assert restored.session_id == "session-1"
    assert not Path(str(writer.path) + ".lock").exists()


def test_unfinished_run_is_not_auto_resumed(tmp_path: Path) -> None:
    store = store_for(tmp_path, ["session-1", "event-1", "event-2"])
    with store.create(tmp_path) as writer:
        writer.append_event(
            RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
        )
    with pytest.raises(SessionRecoveryError, match="未完成"):
        store.resume_latest(tmp_path)


def test_cancelled_run_is_not_auto_resumed(tmp_path: Path) -> None:
    store = store_for(tmp_path, ["session-1", "event-1", "event-2", "event-3"])
    with store.create(tmp_path) as writer:
        writer.append_event(
            RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
        )
        writer.append_event(
            RunCancelled(run_id="run-1", turn_id="turn-1", sequence=2, step=1)
        )
    with pytest.raises(SessionRecoveryError, match="正常完成"):
        store.resume_latest(tmp_path)
```

- [x] **Step 3: 写最近会话与损坏链失败测试**

增加三个独立测试：

```python
def test_latest_session_is_scoped_to_normalized_workspace(tmp_path: Path) -> None:
    first_root = tmp_path / "first"
    other_root = tmp_path / "other"
    first_root.mkdir()
    other_root.mkdir()
    older_store = store_for(tmp_path, ["session-a", "event-a"])
    with older_store.create(first_root) as writer:
        older_path = writer.path
    newer_store = store_for(tmp_path, ["session-b", "event-b"])
    with newer_store.create(first_root) as writer:
        newer_path = writer.path
    other_store = store_for(tmp_path, ["session-c", "event-c"])
    with other_store.create(other_root) as writer:
        other_path = writer.path

    os.utime(older_path, ns=(1_000_000_000, 1_000_000_000))
    os.utime(newer_path, ns=(2_000_000_000, 2_000_000_000))
    os.utime(other_path, ns=(3_000_000_000, 3_000_000_000))
    with newer_store.resume_latest(first_root) as restored:
        assert restored.session_id == "session-b"

    os.utime(older_path, ns=(4_000_000_000, 4_000_000_000))
    os.utime(newer_path, ns=(4_000_000_000, 4_000_000_000))
    with newer_store.resume_latest(first_root) as restored:
        assert restored.session_id == "session-b"
    with pytest.raises(SessionNotFoundError):
        newer_store.resume_latest(first_root / "missing")


def test_missing_match_has_explicit_error(tmp_path: Path) -> None:
    store = store_for(tmp_path, [])
    with pytest.raises(SessionNotFoundError, match="当前工作区"):
        store.resume_latest(tmp_path)


def test_broken_parent_chain_is_not_silently_accepted(tmp_path: Path) -> None:
    store = store_for(
        tmp_path, ["session-1", "event-1", "event-2", "event-3", "event-4"]
    )
    with store.create(tmp_path) as writer:
        start_and_finish(writer)
        path = writer.path
    lines = path.read_text(encoding="utf-8").splitlines()
    last = json.loads(lines[-1])
    last["parent_id"] = "missing-parent"
    lines[-1] = json.dumps(last, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(SessionFormatError, match="parent_id"):
        store.resume_latest(tmp_path)
```

工作区比较使用 `Path.resolve()`；同纳秒时以 `session_id` 倒序作为确定性 tie-break。测试只在临时文件中手工制造损坏，绝不修改真实会话。

- [x] **Step 4: 运行存储测试并确认 RED**

Run: `uv run pytest tests/unit/test_sessions.py -q`

Expected: 收集失败，提示无法导入 `coding_agent.sessions`。

- [x] **Step 5: 实现平台目录与原子锁**

创建 `sessions.py`。目录函数完整实现为：

```python
def user_data_dir(
    *,
    environ: Mapping[str, str] | None = None,
    platform: str | None = None,
    home: Path | None = None,
) -> Path:
    env = os.environ if environ is None else environ
    system = sys.platform if platform is None else platform
    home_dir = Path.home() if home is None else home
    override = env.get("CODING_AGENT_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if system == "win32":
        base = Path(env["LOCALAPPDATA"]) if env.get("LOCALAPPDATA") else (
            home_dir / "AppData" / "Local"
        )
    elif system == "darwin":
        base = home_dir / "Library" / "Application Support"
    else:
        base = Path(env["XDG_DATA_HOME"]) if env.get("XDG_DATA_HOME") else (
            home_dir / ".local" / "share"
        )
    return base / "coding-agent"
```

内部 `_SessionLock` 在 `acquire()` 中先 `mkdir(parents=True, exist_ok=True)`，再以 `open("x", encoding="utf-8")` 创建 `.jsonl.lock`，写入 `pid=<os.getpid()>` 并关闭。`FileExistsError` 转为 `SessionLockError("会话已有写入者或遗留锁: <path>")`。`release()` 幂等，先标记关闭再 `unlink(missing_ok=True)`；不自动清理由其他进程持有的锁。锁文件内容只用于诊断，不能当作存活证明。

- [x] **Step 6: 实现 Writer 的追加、flush、fsync 与内存回滚边界**

定义 `SessionSink` Protocol 和 `SessionWriter`。Writer 保存 `_records`、`_messages`、`_parent_id`、`_closed` 和锁对象。共同追加方法为：

```python
    def _append(self, record: SessionRecord) -> None:
        if self._closed:
            raise SessionError("会话 Writer 已关闭")
        line = record_to_json(record) + "\n"
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
        self._records.append(record)
        self._parent_id = record.event_id
```

`append_message()` 拒绝 `role == "system"`，构造 `kind="message"` 的记录，先 `_append()` 成功再把 `decode_message(encode_message(message))` 加入 `_messages`。`append_event()` 调用 `event_to_payload()`，从事件对象取 `run_id` 和 `turn_id`。两种记录都用 Store 注入的 `id_factory` 和 `clock().astimezone(timezone.utc).isoformat()`；`parent_id=self._parent_id`。

`close()` 幂等并释放锁；`__enter__()` 返回 self；`__exit__()` 调用 close，不吞异常。`messages` 返回 tuple。写失败时不推进 `_parent_id` 或 `_messages`，但也不重试可能已部分写入的行；本章调用者必须中止运行，损坏诊断留待第 16 章深化。

- [x] **Step 7: 实现创建、严格加载与最近会话恢复**

`JsonlSessionStore.create()` 依次执行：解析工作区、创建 sessions 目录、生成 session_id、获取锁、用 `"x"` 创建 JSONL、写版本头并 fsync。任何头部写入失败都关闭文件、释放锁并原样抛出；不得覆盖已有同名文件。

加载函数逐行 `record_from_json()`，检查：

```python
if not records or records[0].kind != "session_header":
    raise SessionFormatError("会话首行必须是版本头")
if records[0].parent_id is not None:
    raise SessionFormatError("版本头 parent_id 必须为 null")
seen: set[str] = set()
previous_id: str | None = None
for record in records:
    if record.session_id != session_id or record.event_id in seen:
        raise SessionFormatError("会话 ID 不一致或 event_id 重复")
    if record.parent_id != previous_id:
        raise SessionFormatError("会话 parent_id 线性链断裂")
    seen.add(record.event_id)
    previous_id = record.event_id
```

同时检查非版本头的 `run_id／turn_id` 非空，header 的 workspace 为非空字符串。遍历运行事件：新 `run_started` 时不得已有活动 Run；终态必须匹配当前 run_id；结束时若活动 Run 非空则抛 `SessionRecoveryError("会话包含未完成的 Run")`，若最后一个 Run 是 `run_failed` 或 `run_cancelled` 则抛 `SessionRecoveryError("本章只自动恢复最后正常完成的会话")`。只有 `message` 记录进入 messages，并调用 `decode_message()`；其余事件用 `event_from_record()` 做类型校验。

`resume_latest()` 先按 `(st_mtime_ns, session_id)` 倒序枚举 `.jsonl`，只选 header workspace 等于当前 resolved workspace 的文件。选择后先获取锁，再完整加载，避免返回仍可被另一写入者修改的 Writer。完整加载必须放在 `try／except BaseException` 中，失败时先 `lock.release()` 再裸 `raise`，因此格式错误和恢复边界错误也不会遗留新锁。没有匹配项抛 `SessionNotFoundError("当前工作区没有可恢复会话")`。发现过程遇到无效版本头时抛带文件路径的 `SessionFormatError`，不静默跳过。

- [x] **Step 8: 运行存储测试与回归**

Run: `uv run pytest tests/unit/test_sessions.py tests/unit/test_session_records.py -q`

Expected: 全部通过；目录、锁、线性 parent 链、只追加、最近会话和恢复边界都有断言。

Run: `uv run pytest tests/unit/test_cli.py -q`

Expected: 既有 CLI 测试仍通过；自动 fixture 已阻止真实用户目录写入。此时尚未接入 CLI 会话，不能宣称恢复已可用。

Run: `uv run ruff check src/coding_agent/sessions.py src/coding_agent/session_records.py tests/unit/test_sessions.py tests/conftest.py`

Expected: 通过。

仅当用户已明确授权 Git 提交时执行相应的 `git add` 和 `git commit -m "Add append-only JSONL session store"`；否则只运行 `git diff --check`。

---

## Task 3: 把 SessionSink 接入 Agent 且保持事件／消息边界

**Files:**
- Modify: `src/coding_agent/agent.py`
- Modify: `tests/unit/test_agent.py`
- Create: `tests/scenarios/test_session_resume.py`

**Interfaces:**
- Consumes: `SessionSink.messages`、`append_message()`、`append_event()`，现有 Agent 事件与消息追加点。
- Produces: 可恢复完整消息历史、新 Run／Turn、持久化失败原样传播；`AgentResult` 不变。

- [x] **Step 1: 写跨两次 Run 的消息恢复失败测试**

在 `test_agent.py` 导入 `JsonlSessionStore` 和 `Message`，新增：

```python
def test_session_restores_all_messages_and_starts_a_new_run(tmp_path: Path) -> None:
    ids = iter(
        [
            "session-1",
            "header-event",
            *[f"stored-{index}" for index in range(30)],
        ]
    )
    store = JsonlSessionStore(tmp_path / "data", id_factory=lambda: next(ids))
    with store.create(tmp_path) as session:
        first_agent = Agent(
            model=FakeModel([response("第一次回答")]),
            tools=registry_for(StubExecutor()),
            environment="test",
            config=config(),
            id_factory=iter(["run-1", "turn-1"]).__next__,
            session=session,
        )
        first = asyncio.run(first_agent.run("第一次任务"))

    second_model = FakeModel([response("第二次回答")])
    with store.resume_latest(tmp_path) as restored:
        second_agent = Agent(
            model=second_model,
            tools=registry_for(StubExecutor()),
            environment="test",
            config=config(),
            id_factory=iter(["run-2", "turn-2"]).__next__,
            session=restored,
        )
        second = asyncio.run(second_agent.run("第二次任务"))

    assert first.answer == "第一次回答"
    assert second.answer == "第二次回答"
    request = second_model.requests[0]
    assert [message.role for message in request.messages] == [
        "system", "user", "assistant", "user"
    ]
    assert [message.content for message in request.messages[1:]] == [
        "第一次任务", "第一次回答", "第二次任务"
    ]
    with store.resume_latest(tmp_path) as check:
        assert len(check.messages) == 4
```

每次直接回答的 Run 写入 6 条记录（run_started、user、step_started、assistant、model_response_received、run_completed），两个 Run 加版本头共 13 条；上述固定 ID 列表足够且仍有界。

- [x] **Step 2: 写空响应反馈和运行事件同时落盘的测试**

新增完整测试：

```python
def test_session_persists_empty_response_feedback_and_events(tmp_path: Path) -> None:
    ids = iter(
        [
            "session-1",
            "header-event",
            *[f"stored-{index}" for index in range(20)],
        ]
    )
    store = JsonlSessionStore(tmp_path / "data", id_factory=lambda: next(ids))
    with store.create(tmp_path) as session:
        agent = Agent(
            model=FakeModel([response(""), response("完成")]),
            tools=registry_for(StubExecutor()),
            environment="test",
            config=config(),
            id_factory=iter(["run-1", "turn-1"]).__next__,
            session=session,
        )
        result = asyncio.run(agent.run("测试空响应恢复"))

    assert result.answer == "完成"
    with store.resume_latest(tmp_path) as restored:
        assert [message.role for message in restored.messages] == [
            "user", "assistant", "user", "assistant"
        ]
        assert "没有工具调用" in restored.messages[2].content
        kinds = [record.kind for record in restored.records]
        assert kinds.count("message") == 4
        assert kinds.count("step_started") == 2
        assert "run_started" in kinds
        assert kinds[-1] == "run_completed"
```

`SessionWriter` 增加只读 `records` 属性，返回 `tuple(self._records)`，用于测试和本章诊断；它不提供修改或删除方法。另保留一个不传 `session` 的既有直接回答测试，证明内存模式不变。

- [x] **Step 3: 运行目标测试并确认 RED**

Run: `uv run pytest tests/unit/test_agent.py -k "session_restores or session_persists_empty" -q`

Expected: FAIL；`Agent` 尚不接受 `session`，Writer 尚无 records 属性。

- [x] **Step 4: 注入 SessionSink 并恢复非 system 历史**

在 `agent.py` 导入 `SessionSink`，构造器尾部加入 `session: SessionSink | None = None` 并保存 `self._session = session`。在空任务校验、生成 run_id／turn_id 后，把消息初始化改为：

```python
            history = [] if self._session is None else list(self._session.messages)
            messages = [
                Message(
                    role="system",
                    content=_SYSTEM_PROMPT.format(environment=self._environment),
                ),
                *history,
            ]
```

删除原初始化列表中的 `Message(role="user", content=task)`，改由下一步的统一追加助手处理。system 消息每次根据当前环境重新生成，不写入历史；恢复记录中的 system 消息由 Writer 拒绝。

- [x] **Step 5: 统一消息和事件持久化，保留原事件顺序**

在 `run()` 内把 `observer_failed` 重命名为 `publication_failed`，并定义：

```python
        def append_message(message: Message) -> None:
            nonlocal publication_failed
            messages.append(message)
            if self._session is None:
                return
            try:
                self._session.append_message(
                    message, run_id=run_id, turn_id=turn_id
                )
            except BaseException:
                publication_failed = True
                raise
```

如果持久化失败，内存列表可以先包含该消息，因为运行立即中止且不会再次发起模型请求；不得因此继续执行工具或重试。`publish()` 先 `self._session.append_event(event)`，再调用 Dispatcher，任一步异常都设置 `publication_failed = True` 并原样抛出：

```python
        def publish(event: AgentEvent) -> None:
            nonlocal publication_failed
            try:
                if self._session is not None:
                    self._session.append_event(event)
                if self._events is not None:
                    self._events.emit(event)
            except BaseException:
                publication_failed = True
                raise
```

在 `publish(RunStarted(...))` 后立即 `append_message(Message(role="user", content=task))`。把 assistant、tool 和 `_EMPTY_RESPONSE_FEEDBACK` 三处 `messages.append(...)` 全部替换为 `append_message(...)`。不得调整现有 `StepStarted → ModelResponseReceived → Tool... → RunCompleted` 的 Dispatcher 顺序。

两个运行级 `except` 继续检查同一 `publication_failed`：普通 Core 异常发 `RunFailed`，取消发 `RunCancelled`；同步 Session 或监听器异常不二次分类。Session 的 `run_failed`／`run_cancelled` 记录会让下一进程明确拒绝自动恢复。

- [x] **Step 6: 运行 Agent 与事件回归**

Run: `uv run pytest tests/unit/test_agent.py tests/unit/test_events.py tests/unit/test_sessions.py -q`

Expected: 全部通过；现有事件数量、顺序、finish、取消、多消费者和监听器异常测试不回归。

Run: `uv run pytest -m "not live"`

Expected: 全部既有离线测试通过；真实模型测试被取消选择，Windows 符号链接跳过按实际输出记录。

- [x] **Step 7: 添加两个独立操作系统进程的恢复场景**

创建 `tests/scenarios/test_session_resume.py`。测试用 `subprocess.run([sys.executable, "-c", PROGRAM, ...])` 启动第一个进程创建会话，再启动第二个进程 `--resume`；两次都使用 `JsonlSessionStore`、空 `ToolRegistry`、自定义单响应 Fake Model 和真实 `Agent`。子程序核心为：

```python
PROGRAM = r'''
import asyncio
import json
import sys
from pathlib import Path

from coding_agent.agent import Agent, AgentConfig
from coding_agent.messages import ModelResponse
from coding_agent.sessions import JsonlSessionStore
from coding_agent.tools import ToolRegistry


class OneResponseModel:
    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(content=self.answer, model=request.model)


async def main():
    data_dir = Path(sys.argv[1])
    workspace = Path(sys.argv[2])
    resume = sys.argv[3] == "resume"
    task = sys.argv[4]
    answer = sys.argv[5]
    store = JsonlSessionStore(data_dir)
    session = store.resume_latest(workspace) if resume else store.create(workspace)
    model = OneResponseModel(answer)
    with session:
        agent = Agent(
            model=model,
            tools=ToolRegistry(),
            environment="test",
            config=AgentConfig(model="fake-model"),
            session=session,
        )
        await agent.run(task)
    print(json.dumps({
        "messages": [
            {"role": message.role, "content": message.content}
            for message in model.requests[0].messages
        ]
    }, ensure_ascii=False))


asyncio.run(main())
'''
```

父测试为两个进程设置相同 `CODING_AGENT_DATA_DIR`，`cwd=workspace`，捕获 UTF-8 文本并设置 30 秒超时；失败时断言中包含 stdout／stderr。断言第二个进程输出中的角色为 `system/user/assistant/user`，内容依次包含第一任务、第一回答和第二任务；sessions 目录只有一个 `.jsonl`，两个进程退出后没有 `.lock`。这是真正进程边界，不以同进程关闭／重开替代。

Run: `uv run pytest tests/scenarios/test_session_resume.py -q`

Expected: 1 项通过，第二个进程确实收到第一进程保存的历史。

- [x] **Step 8: 静态检查与检查点**

Run: `uv run ruff check src/coding_agent/agent.py src/coding_agent/sessions.py tests/unit/test_agent.py tests/scenarios/test_session_resume.py`

Expected: 通过。

仅当用户已明确授权 Git 提交时提交本任务文件，建议信息为 `Persist agent messages and resume across processes`；否则只运行 `git diff --check`。

---

## Task 4: 增加 CLI 最近会话恢复与资源生命周期

**Files:**
- Modify: `src/coding_agent/cli.py`
- Modify: `tests/unit/test_cli.py`

**Interfaces:**
- Consumes: `user_data_dir()`、`JsonlSessionStore`、Agent 的可选 SessionSink。
- Produces: `--resume`、每次调用一个 Writer、所有退出路径释放锁，stdout 契约不变。

- [x] **Step 1: 写 CLI 创建并恢复最近会话的失败测试**

在 `test_cli.py` 添加一个 RecordingModel 工厂，每次 `cli.main()` 替换 `OpenAICompatibleModel` 并记录请求。执行：

```python
def test_cli_resume_restores_recent_workspace_history(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    requests: list[ModelRequest] = []

    class RecordingModel:
        def __init__(self, answer: str) -> None:
            self.answer = answer

        async def complete(self, request: ModelRequest) -> ModelResponse:
            requests.append(request)
            return ModelResponse(content=self.answer, model=request.model)

    answers = iter(["第一次完成", "第二次完成"])
    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: RecordingModel(next(answers)),
    )

    assert cli.main(["--prompt", "第一次任务"]) == 0
    first_output = capsys.readouterr()
    assert first_output.out == "第一次完成\n"
    assert first_output.err == ""
    assert cli.main(["--prompt", "第二次任务", "--resume"]) == 0
    second_output = capsys.readouterr()
    assert second_output.out == "第二次完成\n"
    assert second_output.err == ""
    assert [message.content for message in requests[1].messages[1:]] == [
        "第一次任务", "第一次完成", "第二次任务"
    ]
```

数据目录由全局自动 fixture 隔离。再从 `user_data_dir()` 定位 sessions 目录，断言只有一个 JSONL 且没有锁文件。增加 `test_cli_resume_without_session_returns_one`，断言退出码 1、stdout 为空、stderr 含“当前工作区”，且不包含测试 API Key。

- [x] **Step 2: 更新 CLI 测试替身并固定锁释放边界**

`RecordingAgent` 和 `BlockingAgent` 构造器增加必需的 `session` 关键字参数并保存；在预算覆盖测试断言 `created[0].session.messages == ()`。现有 `fail_run(self, task)` 不需要改变，因为 `Agent.run(task)` 签名不变。

在运行时失败测试结束后断言 sessions 目录不存在 `.jsonl.lock`；Ctrl+C 测试除既有 Agent 清理和 client.closed 外，也断言锁释放。新增加载到 `run_failed` 会话后的 `--resume` 测试，第二次 CLI 返回 1 且 stderr 明确“不支持”或“正常完成”，不得调用第二次模型。

- [x] **Step 3: 运行 CLI 测试并确认 RED**

Run: `uv run pytest tests/unit/test_cli.py -k "resume or prints_only_final or runtime_error or ctrl_c or budget_overrides" -q`

Expected: 新 `--resume` 测试失败；既有测试替身若尚未加入 session 参数也会失败，按上一步同步修正而不是删除断言。

- [x] **Step 4: 添加参数并组装 Writer 生命周期**

在 `build_parser()` 中加入：

```python
    parser.add_argument(
        "--resume",
        action="store_true",
        help="恢复当前工作区最近修改且正常完成的会话，再运行新提示",
    )
```

`_run()` 先校验 prompt 和模型环境，避免缺配置时留下空会话。然后：

```python
    root = Path.cwd().resolve()
    store = JsonlSessionStore(user_data_dir())
    session = store.resume_latest(root) if args.resume else store.create(root)
    with session:
        executor = ShellExecutor(workspace=root)
        workspace = Workspace(root)
        tools = build_tools(
            executor=executor,
            workspace=workspace,
            allow_shell=args.allow_shell,
            allow_write=args.allow_write,
        )
        async with httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=args.model_timeout,
        ) as client:
            model = OpenAICompatibleModel(client=client)
            agent = Agent(
                model=model,
                tools=tools,
                environment=executor.description,
                config=config,
                session=session,
            )
            result = await agent.run(args.prompt)
```

`with session` 必须位于 `async with client` 之外，保证模型客户端、Agent 正常返回、AgentError 和 CancelledError 路径都释放锁。`print(result.answer)` 保持在资源块之后；stdout 不打印 session_id。`main()` 现有 `except AgentError` 自动覆盖 SessionError，退出码为 1；不增加自动删锁或自动重试。

- [x] **Step 5: 运行 CLI、场景和完整离线回归**

Run: `uv run pytest tests/unit/test_cli.py tests/scenarios/test_session_resume.py -q`

Expected: 全部通过；两次 CLI 的第二次请求含历史，运行失败与取消均释放锁。

Run: `uv run pytest -m "not live"`

Expected: 全部离线测试通过。记录真实数量，不套用第 11 章的 212 项基线。

Run: `uv run ruff check src/coding_agent/cli.py tests/unit/test_cli.py`

Expected: 通过。

仅当用户已明确授权 Git 提交时执行 `git commit -m "Resume recent workspace sessions from CLI"`；否则只运行 `git diff --check`。

---

## Task 5: 写作第 12 章、原创配图与同步项目文档

**Files:**
- Create: `book/core/12-jsonl-session-resume.md`
- Create: `book/assets/images/chapter-12/jsonl-append-resume.svg`
- Create: `book/assets/images/chapter-12/session-lock-boundary.svg`
- Modify: `book/index.md`
- Modify: `book/roadmap.md`
- Modify: `zensical.toml`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/plans/2026-12-04-chapter-12-jsonl-session-resume.md`

- [x] **Step 1: 按最终实现撰写章节**

正文标题为“第 12 章：JSONL 会话与断点恢复”，依次包含：

1. **学习目标**：解释版本化 JSONL、只追加、事件 ID、线性 parent 链、写锁、用户目录和最近会话恢复。
2. **前置知识**：完整 `ModelResponse`、八类内存事件、异步取消和 CLI 资源管理。
3. **故障或需求演示**：第一次进程回答后退出，第二次进程只知道新提示；如果仅保存终端文本或把 Python 对象 pickle 到磁盘，无法形成可审查、可版本化的模型上下文。
4. **原理一：事实来源与模型视图**：版本头、message 和 runtime event 是同一文件中的不同记录；只有 message 进入恢复上下文，事件负责运行关联与稳定边界。
5. **原理二：断点不是时间倒流**：本章在已完成 Run 的边界开启新 Run／Turn；失败、取消和中断 Run 不自动续跑，副作用不重放留待第 16 章。
6. **实现一：显式序列化**：展示信封、完整响应、Usage、ToolCall 和 ToolResult 编解码；说明 tuple／数组和 None／null 的映射。
7. **实现二：只追加 Writer**：展示 UTF-8 单行 JSON、flush、fsync、写成功后推进 parent；解释只追加不等于所有崩溃都已解决。
8. **实现三：锁与数据目录**：展示 O_EXCL 锁和 `CODING_AGENT_DATA_DIR`；遗留锁不自动删除，测试不接触真实目录。
9. **实现四：恢复**：展示当前工作区筛选、mtime 最近选择、稳定终态检查和新提示的消息序列。
10. **测试**：列出实际单元、CLI 和两个独立进程场景，结果在运行后填写。
11. **对照实验**：在一个 Writer 存活时尝试第二个 Writer，观察拒绝；把最后 `run_completed` 改成 `run_started` 后观察恢复拒绝，但实验必须操作临时副本，不改真实会话。
12. **常见错误**：把事件当消息、恢复时重复 system、忽略空响应反馈、覆盖 JSONL、静默跳损坏、自动清锁、把恢复当工具重放、把会话当脱敏日志。
13. **练习**：写一个小脚本只读统计 message／event 数量；为便携数据目录设计测试；思考为何 mtime 只是发现元数据而不是会话事实。
14. **开源源码阅读**：使用下方固定提交，区分参考项目事实与本章决策。
15. **本章小结与检查点**：只勾选实际实现和实际验证的项目；真实模型、CI、Pages 未执行时明确写“未验证”。

正文至少使用 `!!! tip`、`!!! warning`、`!!! note` 各一次，分别解释 JSONL 的可审查性、会话敏感信息和 `parent_id` 当前只构成链。代码示例必须与最终模块一致，不展示分叉、自动迁移或损坏修复 API。

- [x] **Step 2: 绘制两张原创 SVG**

`jsonl-append-resume.svg` 展示版本头、交替追加的 message／event、进程退出、重新加载 message，再以新 run_id／turn_id 追加新 Run；用醒目标记表示不重写旧行、不自动续跑旧工具。

`session-lock-boundary.svg` 展示同一 JSONL 的一个 Writer 持有相邻锁、第二个 Writer 被拒绝；旁边画出平台用户目录与环境变量覆盖，以及“最后正常完成才能自动恢复”的边界。

两张图使用浅色背景、深色文字、统一圆角与箭头、UTF-8、XML 合法文本、足够对比度和字体回退，不使用外部图片、脚本、远程引用或项目 Logo。正文相对链接为：

```markdown
![JSONL 只追加与进程重启后的新 Run](../assets/images/chapter-12/jsonl-append-resume.svg)

![会话写锁与自动恢复边界](../assets/images/chapter-12/session-lock-boundary.svg)
```

- [x] **Step 3: 写入固定源码阅读地图**

正文使用以下已核对的固定提交，不把参考项目能力描述成本仓库已有能力：

- Pi：`earendil-works/pi@71474f5dd97855eb6a53e397514f72259a97754c` 的 `packages/coding-agent/src/core/session-manager.ts` 与 `docs/session-format.md`。该版本 `CURRENT_SESSION_VERSION = 3`，header 含版本、ID、timestamp、cwd；消息 entry 含 id／parentId／timestamp，SessionManager 以 append-only tree 构建活动分支，并支持压缩与 ContextEdit。本书本章只借鉴定版、只追加和消息记录，不复制树、迁移、压缩或扩展类型。
- Kimi Code：`MoonshotAI/kimi-code@8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d` 的 `docs/en/guides/sessions.md`。该版本文档将会话放在 `$KIMI_CODE_HOME/sessions/`，以工作目录分组，并区分 `state.json` 元数据与 `agents/*/wire.jsonl` 事件流；`--continue` 恢复当前目录最近会话。本书只采用工作区筛选和显式继续的交互思想，不复制其目录结构、请求 trace、fork 或导入导出。
- 本书决策：单个 JSONL 同时保存消息与运行事件，锁是本章新增的最小并发保护；不宣称与 Pi 或 Kimi Code 格式兼容。

固定链接：

```text
https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/session-manager.ts
https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/docs/session-format.md
https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/docs/en/guides/sessions.md
```

- [x] **Step 4: 同步导航、路线、README 与 AGENTS**

`zensical.toml` 在第三部分追加：

```toml
    { "第 12 章：JSONL 会话与断点恢复" = "core/12-jsonl-session-resume.md" },
```

`book/index.md` 把第 12 章移入第三部分可点击列表，后续章节只显示第 13 章“会话树、分叉与分支切换（尚未开始）”。

`book/roadmap.md` 把第 12 章改为正文链接。只有实现、测试和构建实际通过后才写“第 1–12 章已完成”；只有推送和 Pages 核对后才写“已发布”。明确第 13–16 章尚未完成。

`README.md` 当前能力增加版本化 JSONL、完整消息恢复、写锁、用户数据目录、`--resume` 和敏感信息提醒；运行示例增加：

```bash
uv run coding-agent --prompt "继续上一个任务" --resume
```

同时说明只恢复当前工作区最近正常完成的会话，不自动重放失败／取消／中断工具。验证数字和发布状态必须来自本任务真实输出。

`AGENTS.md` 当前阶段增加 SessionSink、记录格式、锁和恢复边界，本计划路径写入下一阶段说明；下一阶段只进入第 13 章，不提前创建分叉实现。`docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` 更新第三部分实际进度，保留 M3 尚未验收的事实。

在本计划末尾追加“Implementation Record”，记录实际新增文件、行为偏差、测试命令与输出、未验证项。复选框只能在对应步骤真实完成后勾选。

- [x] **Step 5: 运行完整默认测试与静态检查**

Run: `uv run pytest`

Expected: 默认全量通过；live 测试按现有保护默认跳过。记录实际通过、跳过数量。

Run: `uv run pytest -m "not live"`

Expected: 离线全量通过，真实模型测试被取消选择。

Run: `uv run ruff check .`

Expected: 通过。

Run: `uv run ruff format --check .`

Expected: 通过。若只有本章 Python 文件需要格式化，先针对这些文件运行 `uv run ruff format <files>`，再重跑全仓检查，不格式化无关文件。

- [x] **Step 6: 验证两个 CLI 入口与帮助契约**

Run: `uv run coding-agent --help`

Expected: 通过；帮助包含 `--resume`，不包含会话树、指定 session ID、stream-json 或权限参数。

Run: `uv run python -m coding_agent --help`

Expected: 通过，stdout／stderr 和退出码符合既有 CLI 契约。

若本机 console 入口仍被 `.pth` GBK 问题阻断，记录原始错误和“本机 console 未验证”，使用模块入口完成本机检查；不得把历史 CI 成功写成本次本机结果。

- [x] **Step 7: 构建并检查书籍产物**

优先运行：

```bash
uv run zensical build --clean
```

若本机入口仍受既有 `.pth` GBK 问题阻断，使用既定替代命令：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m zensical build --clean
```

Expected: 构建成功且无 Broken link。随后运行：

```bash
.venv/Scripts/python.exe -S -c "from pathlib import Path; import xml.etree.ElementTree as ET; root=Path('site'); page=root/'core'/'12-jsonl-session-resume'/'index.html'; images=[root/'assets'/'images'/'chapter-12'/'jsonl-append-resume.svg', root/'assets'/'images'/'chapter-12'/'session-lock-boundary.svg']; assert page.is_file(), page; [ET.parse(image) for image in images]; assert all(image.is_file() for image in images); print('chapter HTML and 2 SVG files verified')"
```

Expected: 输出 `chapter HTML and 2 SVG files verified`。

- [x] **Step 8: 最终范围、敏感信息与差异审查**

Run: `git diff --check`

Expected: 无空白错误。

Run: `git status --short`

Expected: 只出现本计划 File Map 中第 12 章相关文件；`site/`、`.venv/`、缓存、临时会话、锁文件、API Key 和其他秘密不进入版本控制。

人工逐项核对：

- 首行版本头、每行 event_id、线性 parent_id、完整响应／工具结果和空响应反馈均可 round-trip。
- 原始文件没有正常路径重写；写失败不自动重试，第二个 Writer 被拒绝。
- 恢复只读取 message 记录并生成新 Run／Turn，旧 system 不重复注入。
- 最近会话限定当前工作区；最后失败、取消或未完成 Run 不会自动续跑。
- 测试使用临时用户目录，两个独立进程场景真实运行。
- 无 Session 的 Agent 与 CLI stdout、事件、取消、finish、Shell 清理不回归。
- 第 13–16 章能力没有提前落地；书籍检查点、测试数字、CI、Pages 和真实模型状态均与实际执行一致。

仅当用户已明确授权 Git 提交时执行相应 `git add` 和 `git commit -m "Add chapter 12 JSONL session resume"`；未获授权时停在已验证的工作树，不提交、不推送、不宣称发布。

---

## Execution Acceptance

实施完成必须同时具备以下可观察结果：

1. 每个会话有 `format_version = 1` 的版本头；所有记录 event_id 唯一，parent_id 构成可校验的线性链，文件只追加。
2. 用户、assistant、tool、空响应内部反馈和八类运行事件都能显式序列化；恢复模型历史不依赖把事件当消息。
3. 同一会话第二个 Writer 被拒绝，正常、异常和取消退出释放自己持有的锁；遗留锁不会被自动删除。
4. 测试中的平台目录解析和 `CODING_AGENT_DATA_DIR` 覆盖可重复验证，全部测试不读写真实用户目录。
5. 两个独立 Python 进程能够完成“第一进程正常完成 → 第二进程恢复当前工作区历史 → 新 Run 回答”；会话文件只有一个且旧字节未重写。
6. 最后失败、取消或缺少终态的会话明确拒绝自动恢复；没有工具或副作用自动重放。
7. CLI `--resume` 可用，成功 stdout 仍只有最终回答；无 Session 的 Core、第 11 章事件与第 9–10 章行为无回归。
8. 默认测试、离线筛选和 Ruff 实际通过；第 12 章正文、导航和两张 SVG 构建成功，检查点只包含真实验证。
9. 第 13–16 章及后续能力没有提前落地；CI、Pages 和真实模型若未运行，明确保留为未验证。

---

## Implementation Record

实施日期：2026-12-04。实现提交 `1f6d008` 已推送到 `main`，第 12 章已发布；M3 尚未验收。

### 交付内容

- 新增 `src/coding_agent/session_records.py`：显式编码和解码版本化信封、模型消息、完整 `ModelResponse`、`Usage`、`ToolCall`、`ToolResult` 与八类运行事件；恢复不可变消息和值对象，并拒绝未知版本、未知事件及非法信封。
- 新增 `src/coding_agent/sessions.py`：实现 `SessionSink`、`SessionWriter`、`JsonlSessionStore` 和平台用户数据目录解析。JSONL 首行为 `format_version = 1` 版本头，记录使用唯一 `event_id` 和线性 `parent_id`；只追加 UTF-8 单行 JSON，`flush()`／`fsync()` 成功后才推进内存记录和父链。相邻 `.jsonl.lock` 独占创建，第二 Writer 被拒绝，遗留锁不自动清理。
- 修改 `src/coding_agent/errors.py`，加入会话格式、锁、查找和恢复异常；修改 `src/coding_agent/agent.py`，以可选 `SessionSink` 持久化真实消息与运行事件。当前 system 消息每次重新生成且不写入历史，恢复只加载 message 记录；持久化先于 Dispatcher 广播，异常不伪造二次终态。
- 修改 `src/coding_agent/cli.py`，加入 `--resume`。默认每次创建新会话；恢复只选择当前 resolved workspace 内最近修改且最后正常完成的会话，失败、取消或缺少终态的 Run 不自动恢复，不重放工具。Writer 在配置校验后创建，并由上下文管理器覆盖 AsyncClient、Agent、异常和取消退出。
- 新增 `tests/unit/test_session_records.py`、`tests/unit/test_sessions.py`、`tests/scenarios/test_session_resume.py`，扩充 Agent 与 CLI 测试；`tests/conftest.py` 将每个测试的用户数据目录隔离到临时路径。跨进程场景使用两个真实操作系统进程验证正常完成后恢复，不模拟第二次进程启动。
- 新增 `book/core/12-jsonl-session-resume.md` 和 `book/assets/images/chapter-12/` 下两张原创 SVG，并同步书籍主页、路线、导航、README、AGENTS 与全书路线设计。

### 本机环境说明

本机既有 `.pth` 解码问题使 `uv run coding-agent --help` 和 `uv run zensical build --clean` 入口报 `UnicodeDecodeError: 'gbk' codec can't decode byte 0x8e in position 49`。本次不修改无关本机环境，测试、Ruff、模块入口和书籍构建统一使用以下既定替代方式：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m <module> ...
```

因此本机 console 入口仍未验证；模块入口已独立验证。

### 最终验证证据

- `.venv/Scripts/python.exe -S -m pytest -q`：`250 passed, 7 skipped in 13.53s`。其中 2 项真实模型测试按默认规则跳过，5 项因当前 Windows 用户无符号链接权限跳过。
- `.venv/Scripts/python.exe -S -m pytest -m "not live" -q`：`250 passed, 5 skipped, 2 deselected in 13.48s`。
- `.venv/Scripts/python.exe -S -m ruff check .`：`All checks passed!`。
- `.venv/Scripts/python.exe -S -m ruff format --check .`：`54 files already formatted`。
- `.venv/Scripts/python.exe -S -m coding_agent --help`：退出成功，帮助包含 `--resume`，未加入分叉、指定 session ID 或其他后续章节参数。
- `.venv/Scripts/python.exe -S -m zensical build --clean`：`No issues found`，`Build finished in 0.79s`。
- 构建产物检查：`chapter HTML and 2 SVG files verified`，第 12 章 HTML 存在，两张 SVG 均通过 XML 解析。
- `git diff --check` 无空白错误，仅报告 Git 的 LF／CRLF 工作副本提示；`git status --short` 只列出本章代码、测试、书籍、图片、计划及同步文档，没有 `site/`、虚拟环境、缓存、真实 JSONL 会话或锁文件。
- 对仓库执行 API Key 常见形态与私钥头模式检查，无匹配；没有将真实密钥写入本章文件。

### 发布验证与保留范围

- 实现提交 `1f6d008` 已推送到 `main`。CI 运行 `47345357447` 已成功，Ubuntu 与 Windows 的 console／module 入口、Ruff、离线测试和书籍构建步骤均通过。
- Publish book 运行 `47345357467` 已成功，build 和 deploy 两个作业均通过；线上第 12 章正文和两张 SVG 已实际读取核对。
- 真实模型和本机 console 入口仍未验证。后续章节的分叉、权限矩阵、Executor 多后端与崩溃恢复等能力未提前实现，M3 尚未验收。
