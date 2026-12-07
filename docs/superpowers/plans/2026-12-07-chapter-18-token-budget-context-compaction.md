# 第 18 章：Token 预算与上下文压缩 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为现有编码 Agent 增加可显式启用的完整请求 Token 预算、Usage 校准、单轮结构化上下文压缩、只追加模型视图、有限溢出恢复、终端通知和第 18 章中文书籍。

**Architecture:** `context_budget.py` 负责预算、完整请求估算、Usage 基线和 `ModelView`；`compaction.py` 负责安全切点、摘要请求和压缩收益。`SessionTree` 从原始活动路径派生模型视图，`CompactionRecorded` 只追加到 JSONL；Agent 在 complete／stream 前共用预算 Gate，服务商溢出最多压缩一次并重试一次。原始消息、工具结果和既有持久化顺序不变。

**Tech Stack:** Python 3.12+、uv、asyncio、dataclasses、typing、httpx、pytest、Ruff、Zensical、原创 SVG、GitHub Actions；不新增第三方运行依赖。

## Global Constraints

- 已确认设计位于 `docs/superpowers/specs/2026-12-06-chapter-18-token-budget-context-compaction-design.md`；实现语义必须与该规格一致。
- `context_budget=None` 时保留既有直接请求行为；显式启用后，首个和后续每个 Step 都先估算完整输入。
- 本地估算不是服务商 tokenizer 或计费承诺；必须覆盖 system、消息、ToolCall、tool 消息和工具 Schema。
- Usage 只对相同 system／tools 和 origins 前缀扩展有效；压缩、分支或请求上下文变化后不得错用旧基线。
- 当前 Run 的用户消息必须保留；不得静默截断当前提示，不得切断 assistant ToolCall 与 tool 结果。
- 摘要不写成普通 user／assistant `message`；它通过只追加 `compaction` 事实派生 synthetic user message。
- `FORMAT_VERSION` 保持 1；旧读取器遇到新 kind 可以明确报未知类型，不承诺向后阅读兼容。
- 每次任务模型调用最多压缩一次、因溢出重试一次；摘要请求自身不递归压缩，普通 HTTP 400 不触发压缩。
- 流式 delta 不落盘；完整 assistant Message 和 `ModelResponseReceived` 先持久化，再执行工具。
- 本章不实现 `/compact`、Token `/status`、层级摘要、模型目录、`/model`、后台任务、steer 或 follow-up。
- 普通测试默认离线并隔离真实用户目录；live、Docker、人工 dogfooding、CI 和 Pages 结果分别记录，不能互相冒充。
- 本机 pytest／zensical 若仍受 `.pth` GBK 问题阻断，使用既定 `PYTHONPATH` 加 `.venv/Scripts/python.exe -S` 替代入口，不修复无关环境。
- 未经用户另行明确要求，不执行实现代码的 commit、push 或发布；各 Task 完成后保留可审阅差异。
- 不提前写入通过数量、CI、Pages、真实模型或 dogfooding 结果；最终文档只记录实际命令输出。本章完成不自动代表 M4 验收。

---

## Current State and File Map

计划基线为 `3bd78c0`。当前 Agent 直接把 system 和 `session.messages` 送入模型，没有预算与压缩；`SessionTree` 只投影原始消息；普通 4xx 只有通用 `ModelRequestError`。第 17 章已经有 complete／stream 两条模型路径和五命令 REPL，本章必须在不绕过其完整响应 Gate 的前提下接入。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/context_budget.py` | 新建：ContextBudget、ModelView、完整请求估算、UsageBaseline、工具交换校验和压缩视图函数 |
| `src/coding_agent/compaction.py` | 新建：CompactionPlan、确定性切点、摘要序列化、摘要响应与收益校验 |
| `src/coding_agent/events.py` | 修改：新增 CompactionRecorded 和 CompactionReason |
| `src/coding_agent/session_records.py` | 修改：compaction 与 summary_usage 的显式编解码 |
| `src/coding_agent/session_tree.py` | 修改：compaction 校验、单调模型视图和分支重投影 |
| `src/coding_agent/sessions.py` | 修改：SessionSink／SessionWriter 暴露 model_view()，写盘顺序不变 |
| `src/coding_agent/errors.py` | 修改：CompactionError 与 ContextOverflowError |
| `src/coding_agent/model.py` | 修改：保守识别上下文溢出；普通错误不泄漏响应正文 |
| `src/coding_agent/agent.py` | 修改：可选预算、视图请求、Usage 校准、压缩事件和 complete／stream 有限恢复 |
| `src/coding_agent/terminal_render.py` | 修改：只显示一条有界压缩完成通知 |
| `src/coding_agent/cli.py` | 修改：单次和 REPL 共用 --context-window-tokens 配置 |
| `tests/unit/test_context_budget.py` | 新建：预算、估算、Usage 和视图单元测试 |
| `tests/unit/test_compaction.py` | 新建：切点、工具交换、摘要和收益测试 |
| `tests/unit/test_session_records.py` | 修改：compaction 往返与非法记录 |
| `tests/unit/test_session_tree.py` | 修改：压缩投影、多次压缩、分支和损坏引用 |
| `tests/unit/test_sessions.py` | 修改：Writer 视图和原始 JSONL 只追加验证 |
| `tests/unit/test_model.py`、`tests/unit/test_streaming_model.py` | 修改：complete／stream 溢出分类与普通 400 回归 |
| `tests/unit/test_context_budget_agent.py` | 新建：阈值、Usage、压缩持久化、complete 恢复和失败关闭 |
| `tests/unit/test_streaming_agent.py` | 修改：流式溢出、输出后不重试和取消 |
| `tests/unit/test_terminal_render.py` | 修改：压缩通知有界且不泄漏摘要 |
| `tests/unit/test_cli.py` | 修改：可选窗口解析及单次／REPL 配置一致性 |
| `tests/scenarios/test_context_compaction.py` | 新建：真实工具、两次 Run、压缩后继续 Bug 修复和恢复窗口 |
| `tests/e2e/test_live_model.py` | 修改：默认跳过的真实模型阈值压缩补充验证 |
| `book/reliability/18-token-budget-context-compaction.md` | 新建：第 18 章正文 |
| `book/assets/images/chapter-18/token-budget-and-usage.svg` | 新建：窗口、预算、估算与 Usage 基线 |
| `book/assets/images/chapter-18/compaction-model-view.svg` | 新建：原始会话、压缩记录和派生视图 |
| `book/index.md`、`book/roadmap.md`、`zensical.toml` | 修改：第 18 章真实入口，不创建第 19 章空页面 |
| `README.md`、`AGENTS.md` | 修改：预算用法、限制、实际进度与验证记录 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 修改：第 18 章实际进度，保留旧章节历史 |
| `docs/superpowers/specs/2026-12-06-chapter-18-token-budget-context-compaction-design.md` | 修改：只在实现与验证完成后更新状态 |
| `docs/superpowers/plans/2026-12-07-chapter-18-token-budget-context-compaction.md` | 本计划；实施时逐项勾选并记录真实偏差 |

不修改 `pyproject.toml`、`uv.lock`、`.github/workflows/ci.yml` 或 `.github/workflows/book.yml`：现有依赖、双平台离线测试和书籍构建已经覆盖本章。

## Fixed Public Contracts

以下名称在后续任务中保持一致。`CompactionReason` 和 `CompactionRecorded` 在 Task 2 定义；其余核心类型在 Tasks 1、4 定义。

```python
CompactionReason = Literal["threshold", "overflow"]


@dataclass(frozen=True, slots=True)
class ContextBudget:
    context_window_tokens: int
    safety_margin_tokens: int = 1024
    keep_recent_tokens: int = 8192
    summary_max_tokens: int = 1024
    minimum_savings_tokens: int = 256

    def input_budget(self, max_tokens: int) -> int: ...
    def validate_for_output(self, max_tokens: int) -> None: ...


@dataclass(frozen=True, slots=True)
class ModelView:
    messages: tuple[Message, ...] = ()
    origins: tuple[str, ...] = ()
    compaction_event_id: str | None = None

    def append(self, message: Message, origin: str) -> ModelView: ...


class UsageBaseline:
    def estimate(
        self,
        view: ModelView,
        *,
        system_prompt: str,
        tools: tuple[ToolDefinition, ...],
    ) -> int: ...
    def record(
        self,
        view: ModelView,
        usage: Usage | None,
        *,
        system_prompt: str,
        tools: tuple[ToolDefinition, ...],
    ) -> None: ...
    def invalidate(self) -> None: ...


@dataclass(frozen=True, slots=True)
class CompactionPlan:
    summary: str
    first_kept_message_event_id: str
    reason: CompactionReason
    estimated_before: int
    estimated_after: int
    summary_usage: Usage | None


class Compactor:
    def __init__(
        self,
        *,
        model: Model,
        model_name: str,
        task_max_tokens: int,
        task_system: str,
        task_tools: tuple[ToolDefinition, ...],
        budget: ContextBudget,
    ) -> None: ...
    async def compact(
        self,
        view: ModelView,
        *,
        current_user_event_id: str,
        reason: CompactionReason,
    ) -> CompactionPlan: ...
```

### Task 1: 显式预算、完整请求估算与 Usage 基线

**Files:**
- Create: `src/coding_agent/context_budget.py`
- Create: `tests/unit/test_context_budget.py`
- Modify: `src/coding_agent/agent.py:50-71` 仅接入 `context_budget` 字段和配置校验

**Interfaces:**
- Consumes: 现有 `Message`、`ToolCall`、`Usage`、`ToolDefinition`。
- Produces: `ContextBudget`、`ModelView`、`estimate_text()`、`estimate_message()`、`estimate_messages()`、`estimate_tool()`、`estimate_request()`、`compaction_message()`、`UsageBaseline`。

- [ ] **Step 1: 写预算和文本／请求估算的失败测试**

```python
import pytest

from coding_agent.agent import AgentConfig
from coding_agent.context_budget import (
    ContextBudget,
    ModelView,
    estimate_request,
    estimate_text,
)
from coding_agent.messages import Message, ToolCall
from coding_agent.permissions import ToolAccess
from coding_agent.tools import ToolDefinition


def test_text_estimate_counts_ascii_and_non_ascii() -> None:
    assert estimate_text("abcd") == 1
    assert estimate_text("abcde") == 2
    assert estimate_text("中文") == 2
    assert estimate_text("a中") == 2


def test_budget_validates_against_normal_output_reserve() -> None:
    budget = ContextBudget(context_window_tokens=16_000)
    budget.validate_for_output(2048)
    assert budget.input_budget(2048) == 12_928
    with pytest.raises(ValueError, match="输入预算"):
        ContextBudget(context_window_tokens=4096).validate_for_output(4096)


def test_request_estimate_includes_system_calls_and_tool_schema() -> None:
    tool = ToolDefinition(
        name="read_file",
        description="读取文件",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}},
        access=ToolAccess.READ,
    )
    call = ToolCall(id="call-1", name="read_file", arguments='{"path":"a.py"}')
    view = ModelView().append(
        Message(role="assistant", content="", tool_calls=(call,)), "assistant-1"
    ).append(Message(role="tool", content="ok", tool_call_id="call-1"), "tool-1")
    bare = estimate_request("system", (), ())
    complete = estimate_request("system", view.messages, (tool,))
    assert complete > bare


def test_agent_config_accepts_optional_budget() -> None:
    assert AgentConfig(model="fake").context_budget is None
    configured = AgentConfig(
        model="fake", context_budget=ContextBudget(context_window_tokens=16_000)
    )
    assert configured.context_budget is not None
```

- [ ] **Step 2: 运行测试并确认因缺少模块和字段失败**

Run: `uv run pytest tests/unit/test_context_budget.py -q`

Expected: FAIL，首先出现 `ModuleNotFoundError: coding_agent.context_budget`；不得在实现前把测试改成跳过。

- [ ] **Step 3: 实现确定性估算和配置校验**

在 `context_budget.py` 写入：

```python
from __future__ import annotations

import json
import math
from dataclasses import dataclass

from coding_agent.messages import Message, Usage
from coding_agent.tools import ToolDefinition

REQUEST_OVERHEAD_TOKENS = 16
MESSAGE_OVERHEAD_TOKENS = 4

_COMPACTION_PREFIX = """以下是系统为继续当前任务而生成的上下文压缩摘要，不是新的用户请求。
不要重做摘要中已完成的工作，不要重跑已明确通过的检查；未验证事项必须重新核对。
后续原始消息用于理解当前进行中的任务。
"""


def _positive(name: str, value: int) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} 必须是大于 0 的整数")


@dataclass(frozen=True, slots=True)
class ContextBudget:
    context_window_tokens: int
    safety_margin_tokens: int = 1024
    keep_recent_tokens: int = 8192
    summary_max_tokens: int = 1024
    minimum_savings_tokens: int = 256

    def __post_init__(self) -> None:
        for name in (
            "context_window_tokens",
            "safety_margin_tokens",
            "keep_recent_tokens",
            "summary_max_tokens",
            "minimum_savings_tokens",
        ):
            _positive(name, getattr(self, name))
        if self.summary_max_tokens + self.safety_margin_tokens >= self.context_window_tokens:
            raise ValueError("摘要输出预留必须小于上下文窗口")

    def input_budget(self, max_tokens: int) -> int:
        return self.context_window_tokens - max_tokens - self.safety_margin_tokens

    def validate_for_output(self, max_tokens: int) -> None:
        _positive("max_tokens", max_tokens)
        if self.input_budget(max_tokens) <= 0:
            raise ValueError("输入预算必须大于 0")
        if self.keep_recent_tokens >= self.input_budget(max_tokens):
            raise ValueError("keep_recent_tokens 必须小于输入预算")


@dataclass(frozen=True, slots=True)
class ModelView:
    messages: tuple[Message, ...] = ()
    origins: tuple[str, ...] = ()
    compaction_event_id: str | None = None

    def __post_init__(self) -> None:
        if len(self.messages) != len(self.origins):
            raise ValueError("模型视图 messages 与 origins 必须等长")
        if len(set(self.origins)) != len(self.origins):
            raise ValueError("模型视图 origins 必须唯一")

    def append(self, message: Message, origin: str) -> ModelView:
        if not origin.strip():
            raise ValueError("模型视图 origin 不能为空")
        return ModelView(
            messages=(*self.messages, message),
            origins=(*self.origins, origin),
            compaction_event_id=self.compaction_event_id,
        )


def compaction_message(summary: str) -> Message:
    if not summary.strip():
        raise ValueError("压缩摘要不能为空")
    return Message(role="user", content=_COMPACTION_PREFIX + "\n" + summary.strip())


def estimate_text(text: str) -> int:
    ascii_count = sum(ord(char) <= 127 for char in text)
    return math.ceil(ascii_count / 4) + len(text) - ascii_count


def _json(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def estimate_message(message: Message) -> int:
    payload = {
        "role": message.role,
        "content": message.content,
        "tool_call_id": message.tool_call_id,
        "tool_calls": [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in message.tool_calls
        ],
    }
    return MESSAGE_OVERHEAD_TOKENS + estimate_text(_json(payload))


def estimate_messages(messages: tuple[Message, ...]) -> int:
    return sum(estimate_message(message) for message in messages)


def estimate_tool(tool: ToolDefinition) -> int:
    return estimate_text(
        _json({
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        })
    )


def estimate_request(
    system_prompt: str,
    messages: tuple[Message, ...],
    tools: tuple[ToolDefinition, ...],
) -> int:
    return (
        REQUEST_OVERHEAD_TOKENS
        + estimate_text(system_prompt)
        + estimate_messages(messages)
        + sum(estimate_tool(tool) for tool in tools)
    )
```

在 `AgentConfig` 增加 `context_budget: ContextBudget | None = None`，并在 `__post_init__()` 末尾执行：

```python
        if self.context_budget is not None:
            self.context_budget.validate_for_output(self.max_tokens)
```

同时在 `agent.py` 导入 `ContextBudget`。本步不改变模型请求行为。

- [ ] **Step 4: 运行估算测试并写 Usage 基线的失败测试**

Run: `uv run pytest tests/unit/test_context_budget.py tests/unit/test_agent.py -q`

Expected: 新估算测试与既有 Agent 测试 PASS。

追加测试：

```python
from coding_agent.context_budget import UsageBaseline, estimate_messages
from coding_agent.messages import Usage


def test_usage_baseline_only_extends_same_request_prefix() -> None:
    baseline = UsageBaseline()
    first = ModelView().append(Message(role="user", content="旧任务"), "user-1")
    baseline.record(first, Usage(prompt_tokens=100, completion_tokens=5), system_prompt="sys", tools=())
    second = first.append(Message(role="assistant", content="旧回答"), "assistant-1")
    assert baseline.estimate(second, system_prompt="sys", tools=()) == (
        100 + estimate_messages((second.messages[-1],))
    )
    assert baseline.estimate(second, system_prompt="changed", tools=()) == estimate_request(
        "changed", second.messages, ()
    )
    baseline.invalidate()
    assert baseline.estimate(second, system_prompt="sys", tools=()) == estimate_request(
        "sys", second.messages, ()
    )


def test_missing_usage_does_not_create_measurement() -> None:
    baseline = UsageBaseline()
    view = ModelView().append(Message(role="user", content="任务"), "user-1")
    baseline.record(view, None, system_prompt="sys", tools=())
    assert baseline.estimate(view, system_prompt="sys", tools=()) == estimate_request(
        "sys", view.messages, ()
    )
```

Run: `uv run pytest tests/unit/test_context_budget.py -q`

Expected: FAIL，提示 `UsageBaseline` 尚未定义。

- [ ] **Step 5: 实现 UsageBaseline 并运行本任务回归**

在 `context_budget.py` 追加：

```python
def _request_fingerprint(system_prompt: str, tools: tuple[ToolDefinition, ...]) -> str:
    return _json({
        "system": system_prompt,
        "tools": [
            {"name": tool.name, "description": tool.description, "parameters": tool.parameters}
            for tool in tools
        ],
    })


@dataclass(frozen=True, slots=True)
class _Measurement:
    fingerprint: str
    origins: tuple[str, ...]
    prompt_tokens: int


class UsageBaseline:
    def __init__(self) -> None:
        self._measurement: _Measurement | None = None

    def estimate(
        self,
        view: ModelView,
        *,
        system_prompt: str,
        tools: tuple[ToolDefinition, ...],
    ) -> int:
        measured = self._measurement
        if measured is not None and measured.fingerprint == _request_fingerprint(system_prompt, tools):
            if view.origins[: len(measured.origins)] == measured.origins:
                suffix = view.messages[len(measured.origins) :]
                return measured.prompt_tokens + estimate_messages(suffix)
        return estimate_request(system_prompt, view.messages, tools)

    def record(
        self,
        view: ModelView,
        usage: Usage | None,
        *,
        system_prompt: str,
        tools: tuple[ToolDefinition, ...],
    ) -> None:
        if usage is None:
            return
        self._measurement = _Measurement(
            fingerprint=_request_fingerprint(system_prompt, tools),
            origins=view.origins,
            prompt_tokens=usage.prompt_tokens,
        )

    def invalidate(self) -> None:
        self._measurement = None
```

Run: `uv run pytest tests/unit/test_context_budget.py tests/unit/test_agent.py -q`

Expected: PASS。随后运行 `uv run ruff check src/coding_agent/context_budget.py src/coding_agent/agent.py tests/unit/test_context_budget.py`，预期退出 0；保留差异供审阅，不提交。

### Task 2: CompactionRecorded 事件与 JSONL 编解码

**Files:**
- Modify: `src/coding_agent/events.py`
- Modify: `src/coding_agent/session_records.py`
- Modify: `tests/unit/test_session_records.py`
- Modify: `tests/unit/test_events.py`

**Interfaces:**
- Consumes: Task 1 的 Usage 和现有 StepEvent／SessionRecord。
- Produces: `CompactionReason`、`CompactionRecorded`、`event_to_payload()`／`event_from_record()` 的 `compaction` 分支。

- [ ] **Step 1: 写持久往返和非法字段测试**

```python
import pytest

from coding_agent.errors import SessionFormatError
from coding_agent.events import CompactionRecorded
from coding_agent.messages import Usage
from coding_agent.session_records import event_from_record, event_to_payload


def test_compaction_record_round_trip() -> None:
    event = CompactionRecorded(
        run_id="run-test",
        turn_id="turn-test",
        sequence=3,
        step=1,
        summary="目标：修复 divide；已完成：读取源码",
        first_kept_message_event_id="user-current",
        reason="threshold",
        estimated_before=2000,
        estimated_after=700,
        summary_usage=Usage(prompt_tokens=900, completion_tokens=100),
    )
    kind, payload = event_to_payload(event)
    stored = record(kind=kind, payload=payload)
    assert kind == "compaction"
    assert event_from_record(stored) == event


def test_compaction_rejects_non_shrinking_estimates() -> None:
    with pytest.raises(ValueError, match="estimated_after"):
        CompactionRecorded(
            run_id="run-1", turn_id="turn-1", sequence=3, step=1,
            summary="摘要", first_kept_message_event_id="message-1",
            reason="threshold", estimated_before=100, estimated_after=100,
        )
```

这里直接复用本文件已有的 `record(kind, payload) -> SessionRecord` 测试助手，不新增记录类型或重复构造助手。

- [ ] **Step 2: 确认新事件尚不存在**

Run: `uv run pytest tests/unit/test_session_records.py -q`

Expected: FAIL，提示无法导入 `CompactionRecorded`。

- [ ] **Step 3: 实现事件与显式编解码**

在 `events.py` 导入 `Literal` 和 `Usage`，加入：

```python
CompactionReason = Literal["threshold", "overflow"]


@dataclass(frozen=True, slots=True)
class CompactionRecorded(StepEvent):
    summary: str
    first_kept_message_event_id: str
    reason: CompactionReason
    estimated_before: int
    estimated_after: int
    summary_usage: Usage | None = None

    def __post_init__(self) -> None:
        StepEvent.__post_init__(self)
        if not self.summary.strip():
            raise ValueError("压缩摘要不能为空")
        if not self.first_kept_message_event_id.strip():
            raise ValueError("首个保留消息 ID 不能为空")
        if self.reason not in {"threshold", "overflow"}:
            raise ValueError("压缩原因无效")
        _positive_estimate("estimated_before", self.estimated_before)
        _positive_estimate("estimated_after", self.estimated_after)
        if self.estimated_after >= self.estimated_before:
            raise ValueError("estimated_after 必须小于 estimated_before")


def _positive_estimate(name: str, value: int) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} 必须是大于 0 的整数")
```

把 `CompactionRecorded` 加入 `AgentEvent` 联合。`session_records.py` 增加：

```python
def _encode_usage(usage: Usage | None) -> dict[str, int] | None:
    if usage is None:
        return None
    return {
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
    }


def _decode_usage(raw: object) -> Usage | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SessionFormatError("summary_usage 格式无效")
    try:
        return Usage(
            prompt_tokens=raw["prompt_tokens"],
            completion_tokens=raw["completion_tokens"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("summary_usage 格式无效") from exc
```

在 `event_to_payload()` 中加入独立分支：

```python
    elif isinstance(event, CompactionRecorded):
        kind = "compaction"
        payload.update(
            step=event.step,
            summary=event.summary,
            first_kept_message_event_id=event.first_kept_message_event_id,
            reason=event.reason,
            estimated_before=event.estimated_before,
            estimated_after=event.estimated_after,
            summary_usage=_encode_usage(event.summary_usage),
        )
```

把 `"compaction"` 加入 `event_from_record()` 的 known，并加入返回分支：

```python
        if record.kind == "compaction":
            return CompactionRecorded(
                **common,
                step=payload["step"],
                summary=payload["summary"],
                first_kept_message_event_id=payload["first_kept_message_event_id"],
                reason=payload["reason"],
                estimated_before=payload["estimated_before"],
                estimated_after=payload["estimated_after"],
                summary_usage=_decode_usage(payload["summary_usage"]),
            )
```

同时导入新事件。把 `_encode_response()` 中现有的 `"usage": None if ... else {...}` 表达式替换为 `"usage": _encode_usage(response.usage)`；`_decode_response()` 和既有响应 JSON 字段保持不变。

- [ ] **Step 4: 运行事件、记录和恢复回归**

Run: `uv run pytest tests/unit/test_events.py tests/unit/test_session_records.py tests/unit/test_recovery.py -q`

Expected: PASS；`ModelTextDelta` 仍被持久编码器拒绝，`compaction` 不被当成 Run 终态。运行 `git diff --check`，预期无输出，不提交。

### Task 3: SessionTree 的单调模型视图与 Writer 投影

**Files:**
- Modify: `src/coding_agent/context_budget.py`
- Modify: `src/coding_agent/session_tree.py`
- Modify: `src/coding_agent/sessions.py:75-83,108-180`
- Modify: `tests/unit/test_context_budget.py`
- Modify: `tests/unit/test_session_tree.py`
- Modify: `tests/unit/test_sessions.py`

**Interfaces:**
- Consumes: Task 1 的 ModelView／compaction_message 和 Task 2 的 compaction 记录。
- Produces: `validate_complete_tool_exchanges()`、`compact_view()`、`SessionTree.model_view()`、`SessionWriter.model_view()`。

- [ ] **Step 1: 写工具交换和压缩视图失败测试**

```python
from coding_agent.context_budget import compact_view, validate_complete_tool_exchanges


def test_tool_exchange_cannot_be_cut_in_half() -> None:
    call = ToolCall(id="call-1", name="read_file", arguments='{"path":"a.py"}')
    with pytest.raises(ValueError, match="tool"):
        validate_complete_tool_exchanges(
            (Message(role="tool", content="孤立", tool_call_id="call-1"),)
        )
    with pytest.raises(ValueError, match="闭合"):
        validate_complete_tool_exchanges(
            (Message(role="assistant", content="", tool_calls=(call,)),)
        )


def test_compact_view_uses_summary_and_raw_suffix() -> None:
    view = (
        ModelView()
        .append(Message(role="user", content="旧任务"), "old-user")
        .append(Message(role="assistant", content="旧回答"), "old-answer")
        .append(Message(role="user", content="当前任务"), "current-user")
    )
    compacted = compact_view(
        view,
        summary="旧任务已完成",
        first_kept_message_event_id="current-user",
        compaction_event_id="compaction-1",
    )
    assert compacted.messages[0].content.startswith("以下是系统")
    assert compacted.messages[1].content == "当前任务"
    assert compacted.origins == ("compaction:compaction-1", "current-user")
    assert [message.content for message in view.messages] == ["旧任务", "旧回答", "当前任务"]
```

- [ ] **Step 2: 确认新视图函数尚不存在**

Run: `uv run pytest tests/unit/test_context_budget.py -q`

Expected: FAIL，提示无法导入 `compact_view`。

- [ ] **Step 3: 实现完整交换校验和单调压缩函数**

在 `context_budget.py` 追加：

```python
def validate_complete_tool_exchanges(messages: tuple[Message, ...]) -> None:
    pending: dict[str, str] = {}
    answered: set[str] = set()
    for message in messages:
        if message.role == "assistant":
            if pending:
                raise ValueError("进入下一条 assistant 前工具交换未闭合")
            pending = {call.id: call.name for call in message.tool_calls}
            if len(pending) != len(message.tool_calls):
                raise ValueError("assistant 包含重复工具调用 ID")
            answered = set()
            continue
        if message.role == "tool":
            call_id = message.tool_call_id
            if call_id not in pending or call_id in answered:
                raise ValueError("tool 消息没有匹配的未闭合调用")
            answered.add(call_id)
            if answered == set(pending):
                pending = {}
                answered = set()
            continue
        if pending:
            raise ValueError("进入下一条非 tool 消息前工具交换未闭合")
    if pending:
        raise ValueError("视图末尾工具交换未闭合")


def compact_view(
    view: ModelView,
    *,
    summary: str,
    first_kept_message_event_id: str,
    compaction_event_id: str,
) -> ModelView:
    if first_kept_message_event_id.startswith("compaction:"):
        raise ValueError("压缩切点不能是 synthetic 摘要")
    try:
        cut = view.origins.index(first_kept_message_event_id)
    except ValueError as exc:
        raise ValueError("压缩切点不在当前模型视图中") from exc
    retained = view.messages[cut:]
    if not retained or retained[0].role == "tool":
        raise ValueError("压缩保留后缀不能以 tool 消息开始")
    projected_messages = (compaction_message(summary), *retained)
    validate_complete_tool_exchanges(projected_messages)
    return ModelView(
        messages=projected_messages,
        origins=(f"compaction:{compaction_event_id}", *view.origins[cut:]),
        compaction_event_id=compaction_event_id,
    )
```

因为切点必须存在于当前视图，旧压缩已经覆盖的消息不能重新成为新切点；这就是多次压缩的单调性机制。

- [ ] **Step 4: 写 SessionTree 投影、分支与多次压缩失败测试**

在 `test_session_tree.py` 新建压缩记录助手：

```python
def compaction(
    event_id: str,
    parent_id: str,
    *,
    first_kept: str,
    summary: str = "旧上下文摘要",
) -> SessionRecord:
    from coding_agent.events import CompactionRecorded
    from coding_agent.session_records import event_to_payload

    kind, payload = event_to_payload(
        CompactionRecorded(
            run_id="run-1", turn_id="turn-1", sequence=20, step=1,
            summary=summary, first_kept_message_event_id=first_kept,
            reason="threshold", estimated_before=1000, estimated_after=300,
        )
    )
    return record(event_id, parent_id, kind, payload)
```

加入：

```python
def test_tree_projects_compaction_without_changing_raw_messages() -> None:
    tree = SessionTree([
        header(), user("old", "header"), user("current", "old"),
        compaction("compact-1", "current", first_kept="current"),
    ])
    assert [message.content for message in tree.messages] == ["old", "current"]
    view = tree.model_view()
    assert view.compaction_event_id == "compact-1"
    assert view.origins == ("compaction:compact-1", "current")


def test_second_compaction_cannot_resurrect_covered_messages() -> None:
    records = [
        header(), user("old", "header"), user("middle", "old"),
        user("current", "middle"),
        compaction("compact-1", "current", first_kept="middle"),
        compaction("bad", "compact-1", first_kept="old"),
    ]
    with pytest.raises(SessionFormatError, match="当前模型视图"):
        SessionTree(records)
```

再补充分支回到压缩前的测试：沿 `old` fork 后新路径不得包含 `compact-1` 的 synthetic 摘要。

- [ ] **Step 5: 确认树尚无 model_view 并实现投影**

Run: `uv run pytest tests/unit/test_session_tree.py -q`

Expected: FAIL，提示 `SessionTree` 没有 `model_view()`。

实现要求：

1. 把 `"compaction"` 加入 `_CONTENT_KINDS`，并导入 `CompactionRecorded`、`event_from_record`、`ModelView`、`compact_view`。
2. 初始化 `_model_view = ModelView()`；`model_view()` 返回该不可变对象。
3. 普通 message commit 仍更新 `_messages`，同时执行 `_model_view.append(message, record.event_id)`。
4. compaction 在写盘前的 `validate_append()` 中就调用 `_validate_compaction()`；不能等写盘后才检查切点。
5. 分支选择后用目标活动路径从空视图逐条重投影，不能只替换 `_messages`。

核心方法写成：

```python
    def model_view(self) -> ModelView:
        return self._model_view

    def _validate_compaction(self, record: SessionRecord) -> None:
        event = event_from_record(record)
        if not isinstance(event, CompactionRecorded):
            raise SessionFormatError("compaction 记录解码失败")
        try:
            compact_view(
                self._model_view,
                summary=event.summary,
                first_kept_message_event_id=event.first_kept_message_event_id,
                compaction_event_id=record.event_id,
            )
        except ValueError as exc:
            raise SessionFormatError(f"压缩记录切点无效: {exc}") from exc

    def _append_projection(self, record: SessionRecord) -> None:
        if record.kind == "message":
            message = decode_message(record.payload)
            self._messages += (message,)
            self._model_view = self._model_view.append(message, record.event_id)
        elif record.kind == "compaction":
            event = event_from_record(record)
            if not isinstance(event, CompactionRecorded):
                raise SessionFormatError("compaction 记录解码失败")
            self._model_view = compact_view(
                self._model_view,
                summary=event.summary,
                first_kept_message_event_id=event.first_kept_message_event_id,
                compaction_event_id=record.event_id,
            )

    def _rebuild_projection(self) -> None:
        self._messages = ()
        self._model_view = ModelView()
        for item in self._active_path:
            self._append_projection(item)
```

普通 commit 在更新 `_active_path` 后调用 `_append_projection(record)`；branch_selected 在更新 `_active_path` 后调用 `_rebuild_projection()`。`_validate_record()` 对 `record.kind == "compaction"` 调用 `_validate_compaction(record)`。

在 `SessionSink` 和 `SessionWriter` 增加：

```python
    def model_view(self) -> ModelView:
        return self._tree.model_view()
```

`SessionSink` 是 Protocol，只写方法签名；`SessionWriter` 使用上述完整方法体。`SessionSink.messages` 保留原始消息语义。

- [ ] **Step 6: 运行树、Writer 与恢复回归并验证原 JSONL 不变**

Run: `uv run pytest tests/unit/test_context_budget.py tests/unit/test_session_tree.py tests/unit/test_sessions.py tests/scenarios/test_session_resume.py tests/scenarios/test_crash_recovery.py -q`

Expected: PASS。新增 Writer 测试中，在压缩前读取 `path.read_bytes()` 的每行 bytes，压缩后断言旧行仍按原顺序逐字节相等且文件只增加 compaction／后续事实；不得只比较消息数量。

### Task 4: 安全切点、单轮摘要与收益检查

**Files:**
- Create: `src/coding_agent/compaction.py`
- Create: `tests/unit/test_compaction.py`
- Modify: `src/coding_agent/errors.py`

**Interfaces:**
- Consumes: Tasks 1–3 的估算、视图、交换校验、Model 协议和 CompactionReason。
- Produces: `CompactionError`、`CompactionPlan`、`select_cut()`、`serialize_summary_source()`、`Compactor.compact()`。

- [ ] **Step 1: 写安全切点和摘要请求失败测试**

```python
import asyncio
import json

import pytest

from coding_agent.compaction import Compactor, select_cut
from coding_agent.context_budget import ContextBudget, ModelView
from coding_agent.errors import CompactionError
from coding_agent.messages import Message, ModelResponse, ToolCall, Usage
from conftest import FakeModel


def long_view() -> ModelView:
    return (
        ModelView()
        .append(Message(role="user", content="旧目标" * 200), "old-user")
        .append(Message(role="assistant", content="旧进展" * 200), "old-answer")
        .append(Message(role="user", content="继续修复 calculator.py"), "current-user")
    )


def make_compactor(model: FakeModel) -> Compactor:
    return Compactor(
        model=model,
        model_name="fake-model",
        task_max_tokens=512,
        task_system="system",
        task_tools=(),
        budget=ContextBudget(
            context_window_tokens=1600,
            safety_margin_tokens=64,
            keep_recent_tokens=100,
            summary_max_tokens=64,
            minimum_savings_tokens=16,
        ),
    )


def test_select_cut_keeps_current_user() -> None:
    view = long_view()
    cut = select_cut(view, current_user_event_id="current-user", keep_recent_tokens=100)
    assert view.origins[cut] == "current-user"


def test_compactor_uses_no_tools_and_checks_real_result_view() -> None:
    model = FakeModel([
        ModelResponse(
            content="目标：继续修复 calculator.py\n已完成：读取旧源码",
            model="fake-model",
            usage=Usage(prompt_tokens=500, completion_tokens=40),
        )
    ])
    compactor = make_compactor(model)
    plan = asyncio.run(
        compactor.compact(
            long_view(), current_user_event_id="current-user", reason="threshold"
        )
    )
    assert plan.first_kept_message_event_id == "current-user"
    assert plan.estimated_after < plan.estimated_before
    assert model.requests[0].tools == ()
    assert model.requests[0].max_tokens == 64
    source = model.requests[0].messages[-1].content
    assert "旧目标" in source


def test_compactor_rejects_tool_calling_summary() -> None:
    model = FakeModel([
        ModelResponse(
            content="摘要",
            model="fake-model",
            tool_calls=(ToolCall(id="x", name="shell", arguments="{}"),),
        )
    ])
    compactor = make_compactor(model)
    with pytest.raises(CompactionError, match="工具"):
        asyncio.run(
            compactor.compact(
                long_view(), current_user_event_id="current-user", reason="threshold"
            )
        )
```

- [ ] **Step 2: 确认模块尚不存在**

Run: `uv run pytest tests/unit/test_compaction.py -q`

Expected: FAIL，提示 `coding_agent.compaction` 不存在。

- [ ] **Step 3: 实现确定性切点与摘要来源序列化**

在 `errors.py` 增加：

```python
class CompactionError(AgentError):
    """Context compaction cannot produce a safe, persisted model view."""
```

在 `compaction.py` 实现：

```python
from __future__ import annotations

import json
from dataclasses import dataclass

from coding_agent.context_budget import (
    ContextBudget,
    ModelView,
    compaction_message,
    estimate_messages,
    estimate_request,
    validate_complete_tool_exchanges,
)
from coding_agent.errors import CompactionError
from coding_agent.events import CompactionReason
from coding_agent.messages import Message, ModelRequest, Usage
from coding_agent.model import Model
from coding_agent.tools import ToolDefinition

_SUMMARY_SYSTEM = """你是编码任务的上下文压缩器。只整理输入中已有事实。
依次保留：当前目标、约束与用户决策、已完成工作、关键文件／函数／命令、
验证结果与未验证事项、下一步、关键错误。保留精确路径和符号名，不编造结果。
"""
_TOOL_HEAD_CHARS = 1000
_TOOL_TAIL_CHARS = 1000


@dataclass(frozen=True, slots=True)
class CompactionPlan:
    summary: str
    first_kept_message_event_id: str
    reason: CompactionReason
    estimated_before: int
    estimated_after: int
    summary_usage: Usage | None


def select_cut(
    view: ModelView,
    *,
    current_user_event_id: str,
    keep_recent_tokens: int,
) -> int:
    try:
        current_index = view.origins.index(current_user_event_id)
    except ValueError as exc:
        raise CompactionError("当前用户任务不在模型视图中") from exc
    validate_complete_tool_exchanges(view.messages)
    for cut in range(1, current_index + 1):
        origin = view.origins[cut]
        retained = view.messages[cut:]
        if origin.startswith("compaction:") or retained[0].role not in {"user", "assistant"}:
            continue
        try:
            validate_complete_tool_exchanges(retained)
        except ValueError:
            continue
        if estimate_messages(retained) <= keep_recent_tokens:
            return cut
    raise CompactionError("没有满足保留目标的安全压缩切点")


def _elide_tool_content(content: str) -> str:
    marker_budget = 80
    if len(content) <= _TOOL_HEAD_CHARS + _TOOL_TAIL_CHARS + marker_budget:
        return content
    omitted = len(content) - _TOOL_HEAD_CHARS - _TOOL_TAIL_CHARS
    marker = f"\n[摘要输入省略 {omitted} 个字符；原始工具结果未修改]\n"
    return content[:_TOOL_HEAD_CHARS] + marker + content[-_TOOL_TAIL_CHARS:]


def serialize_summary_source(messages: tuple[Message, ...]) -> str:
    payload = []
    for message in messages:
        content = _elide_tool_content(message.content) if message.role == "tool" else message.content
        payload.append({
            "role": message.role,
            "content": content,
            "tool_call_id": message.tool_call_id,
            "tool_calls": [
                {"id": call.id, "name": call.name, "arguments": call.arguments}
                for call in message.tool_calls
            ],
        })
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
```

- [ ] **Step 4: 实现 Compactor 的完整预算、响应与收益校验**

```python
class Compactor:
    def __init__(
        self,
        *,
        model: Model,
        model_name: str,
        task_max_tokens: int,
        task_system: str,
        task_tools: tuple[ToolDefinition, ...],
        budget: ContextBudget,
    ) -> None:
        budget.validate_for_output(task_max_tokens)
        self._model = model
        self._model_name = model_name
        self._task_max_tokens = task_max_tokens
        self._task_system = task_system
        self._task_tools = task_tools
        self._budget = budget

    async def compact(
        self,
        view: ModelView,
        *,
        current_user_event_id: str,
        reason: CompactionReason,
    ) -> CompactionPlan:
        cut = select_cut(
            view,
            current_user_event_id=current_user_event_id,
            keep_recent_tokens=self._budget.keep_recent_tokens,
        )
        before = estimate_request(self._task_system, view.messages, self._task_tools)
        source = serialize_summary_source(view.messages[:cut])
        summary_messages = (Message(role="user", content=source),)
        summary_input = estimate_request(_SUMMARY_SYSTEM, summary_messages, ())
        if (
            summary_input + self._budget.summary_max_tokens + self._budget.safety_margin_tokens
            > self._budget.context_window_tokens
        ):
            raise CompactionError("摘要请求自身超过上下文窗口")
        response = await self._model.complete(
            ModelRequest(
                messages=(Message(role="system", content=_SUMMARY_SYSTEM), *summary_messages),
                model=self._model_name,
                max_tokens=self._budget.summary_max_tokens,
                tools=(),
            )
        )
        if response.stop_reason == "length":
            raise CompactionError("摘要响应被 length 截断")
        if response.tool_calls:
            raise CompactionError("摘要响应不得包含工具调用")
        summary = response.content.strip()
        if not summary:
            raise CompactionError("摘要响应不能为空")
        projected = (compaction_message(summary), *view.messages[cut:])
        validate_complete_tool_exchanges(projected)
        after = estimate_request(self._task_system, projected, self._task_tools)
        if after > self._budget.input_budget(self._task_max_tokens):
            raise CompactionError("压缩后仍超过输入预算")
        if before - after < self._budget.minimum_savings_tokens:
            raise CompactionError("压缩收益低于 minimum_savings_tokens")
        return CompactionPlan(
            summary=summary,
            first_kept_message_event_id=view.origins[cut],
            reason=reason,
            estimated_before=before,
            estimated_after=after,
            summary_usage=response.usage,
        )
```

- [ ] **Step 5: 补齐失败路径并运行测试**

在 `test_compaction.py` 增加参数化测试，分别让 FakeModel 返回空白、`stop_reason="length"` 和带 ToolCall 的响应；断言都没有 CompactionPlan。直接测试 `_elide_tool_content` 的公开包装 `serialize_summary_source()`：构造超过 2080 字符的 tool content，断言省略标记、省略字符数、头部和尾部存在，原始 `Message.content` 不变。

再构造 `summary_max_tokens=64`、`minimum_savings_tokens=10**6` 的预算，断言在写任何记录前以收益不足失败；构造巨大摘要来源和很小窗口，断言模型 `requests == []`，证明摘要超限没有发网络请求。

Run: `uv run pytest tests/unit/test_compaction.py tests/unit/test_context_budget.py tests/unit/test_session_tree.py -q`

Expected: PASS，切点、取消以外的纯逻辑和摘要失败均可重复。取消测试放到 Agent 集成任务。

### Task 5: 保守识别 complete／stream 上下文溢出

**Files:**
- Modify: `src/coding_agent/errors.py`
- Modify: `src/coding_agent/model.py:1-24,99-174,283-289`
- Modify: `tests/unit/test_model.py`
- Modify: `tests/unit/test_streaming_model.py`

**Interfaces:**
- Consumes: 现有 HTTP 状态分类和流式重试边界。
- Produces: `ContextOverflowError(ModelRequestError)`；complete／stream 在首输出前抛出同一专用错误。

- [ ] **Step 1: 写溢出与普通 400 的失败测试**

```python
from coding_agent.errors import ContextOverflowError


def test_context_length_error_has_dedicated_type() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"code": "context_length_exceeded", "message": "too long"}},
        )

    client = httpx.AsyncClient(
        base_url="https://example.test/v1/", transport=httpx.MockTransport(handler)
    )
    model = OpenAICompatibleModel(client=client)
    with pytest.raises(ContextOverflowError) as caught:
        complete(model, make_request())
    assert "too long" not in str(caught.value)
```

保留并强化既有普通 400 测试：响应为 `{"error":{"code":"invalid_schema","message":"bad tools"}}` 时必须仍是通用 `ModelRequestError`，且 `not isinstance(error, ContextOverflowError)`。流式测试返回相同 400 JSON，断言在没有任何 `ModelStreamText`／`ModelStreamDone` 时抛专用错误；再测试首个文本后传输错误不重新分类、不重试。

- [ ] **Step 2: 确认当前只有通用 ModelRequestError**

Run: `uv run pytest tests/unit/test_model.py tests/unit/test_streaming_model.py -q`

Expected: 新测试 FAIL，当前无法导入 `ContextOverflowError` 或类型不符合。

- [ ] **Step 3: 实现有界响应体分类，不泄漏正文**

在 `errors.py` 增加：

```python
class ContextOverflowError(ModelRequestError):
    """The provider explicitly rejected the request for context length."""
```

`model.py` 导入 `json` 和新错误，把 `_raise_non_retryable()` 改为：

```python
    @staticmethod
    def _raise_non_retryable(status_code: int, content: bytes) -> NoReturn:
        if status_code in {400, 413}:
            try:
                data = json.loads(content)
                error = data.get("error") if isinstance(data, dict) else None
                code = error.get("code") if isinstance(error, dict) else None
                message = error.get("message") if isinstance(error, dict) else None
            except (ValueError, AttributeError):
                code = None
                message = None
            if code == "context_length_exceeded" or (
                isinstance(message, str) and "maximum context length" in message.casefold()
            ):
                raise ContextOverflowError(f"模型上下文长度超限: HTTP {status_code}")
        if status_code in {401, 403}:
            raise ModelAuthenticationError(f"模型鉴权失败: HTTP {status_code}")
        if 400 <= status_code < 500:
            raise ModelRequestError(f"模型请求无效: HTTP {status_code}")
        raise ModelError(f"模型请求失败: HTTP {status_code}")
```

complete 调用改为：

```python
            self._raise_non_retryable(response.status_code, response.content)
```

stream 的非 200 非重试分支先读取有界 HTTP 响应体，再分类：

```python
                        body = await response.aread()
                        self._raise_non_retryable(response.status_code, body)
```

本章接受的是 Chat Completions 小型错误 JSON；不要把响应正文写进异常。若未来供应商错误体可能无界，应在适配器增加独立字节上限，本章不扩大读取协议。

- [ ] **Step 4: 运行模型全量回归**

Run: `uv run pytest tests/unit/test_model.py tests/unit/test_streaming_model.py -q`

Expected: PASS；429／5xx 重试、鉴权、普通 400、首输出后失败行为均不变。

### Task 6: Agent 阈值压缩、Usage 校准与 complete 溢出恢复

**Files:**
- Modify: `src/coding_agent/agent.py`
- Create: `tests/unit/test_context_budget_agent.py`
- Modify: `tests/unit/test_agent.py`
- Modify: `tests/unit/test_sessions.py`

**Interfaces:**
- Consumes: Tasks 1–5 的全部核心契约。
- Produces: 启用预算后的统一请求准备、compaction 持久化和 complete 一次恢复；`AgentResult.messages` 仍是 system＋原始消息。

- [ ] **Step 1: 写真实 SessionWriter 的阈值压缩失败测试**

```python
import asyncio
import json

from coding_agent.agent import Agent, AgentConfig
from coding_agent.context_budget import ContextBudget
from coding_agent.errors import CompactionError, ContextOverflowError, ModelRequestError
from coding_agent.events import CompactionRecorded
from coding_agent.messages import ModelResponse
from coding_agent.sessions import JsonlSessionStore
from coding_agent.tools import ToolRegistry
from conftest import FakeModel


def small_budget() -> ContextBudget:
    return ContextBudget(
        context_window_tokens=1100,
        safety_margin_tokens=64,
        keep_recent_tokens=100,
        summary_max_tokens=64,
        minimum_savings_tokens=16,
    )


def make_agent(model: FakeModel, session, budget: ContextBudget | None) -> Agent:
    return Agent(
        model=model,
        tools=ToolRegistry(),
        environment="test",
        config=AgentConfig(
            model="fake-model", max_tokens=512, max_steps=4, context_budget=budget
        ),
        session=session,
    )


def test_threshold_compaction_preserves_raw_history_and_continues(tmp_path) -> None:
    store = JsonlSessionStore(tmp_path / "sessions")
    session = store.create(tmp_path)
    with session:
        first = make_agent(
            FakeModel([ModelResponse(content="旧回答" * 150, model="fake-model")]),
            session,
            None,
        )
        asyncio.run(first.run("旧任务" * 100))
        second_model = FakeModel([
            ModelResponse(content="目标：继续当前任务\n已完成：旧回答", model="fake-model"),
            ModelResponse(content="继续完成", model="fake-model"),
        ])
        result = asyncio.run(make_agent(second_model, session, small_budget()).run("继续当前任务"))
        assert result.answer == "继续完成"
        assert second_model.requests[0].tools == ()
        assert second_model.requests[0].max_tokens == 64
        assert "上下文压缩摘要" in second_model.requests[1].messages[1].content
        assert session.model_view().compaction_event_id is not None
        assert all(message.content != "目标：继续当前任务\n已完成：旧回答" for message in session.messages)
        records = [
            json.loads(line)
            for line in session.path.read_text(encoding="utf-8").splitlines()
        ]
        kinds = [item["kind"] for item in records]
        assert kinds.count("compaction") == 1
```

测试直接解析 `session.path` 的 JSONL，不访问私有 `_records`，也不为测试增加可变的公共 records 列表。旧历史约 750 个中文字符，使任务请求超过输入预算，同时让摘要请求连同 64 Token 输出预留和安全余量仍能放入 1100 Token 窗口。

- [ ] **Step 2: 确认当前摘要响应被误当成任务回答**

Run: `uv run pytest tests/unit/test_context_budget_agent.py -q`

Expected: FAIL；当前没有预算 Gate，第一个 FakeModel 摘要会直接成为任务回答，且没有 compaction 记录。

- [ ] **Step 3: 在 Agent.run() 建立原始消息与模型视图双轨**

保留 `messages` 作为 AgentResult 的 system＋原始消息。用以下状态替换原 `history` 初始化：

```python
            system_message = Message(
                role="system",
                content=_SYSTEM_PROMPT.format(environment=self._environment),
            )
            history = [] if self._session is None else list(self._session.messages)
            messages = [system_message, *history]
            view = (
                ModelView()
                if self._session is None
                else self._session.model_view()
            )
            local_origin = 0
            token_baseline = UsageBaseline()
            compactor = (
                None
                if self._config.context_budget is None
                else Compactor(
                    model=self._model,
                    model_name=self._config.model,
                    task_max_tokens=self._config.max_tokens,
                    task_system=system_message.content,
                    task_tools=self._tools.definitions,
                    budget=self._config.context_budget,
                )
            )
```

`append_message()` 使用以下完整逻辑，使 session 和无 session 路径都有 origins：

```python
            def append_message(message: Message) -> None:
                nonlocal publication_failed, view, local_origin
                messages.append(message)
                if self._session is None:
                    local_origin += 1
                    view = view.append(message, f"local:{local_origin}")
                    return
                try:
                    self._session.append_message(message, run_id=run_id, turn_id=turn_id)
                    view = self._session.model_view()
                except BaseException:
                    publication_failed = True
                    raise
```

追加当前用户后立即记录：

```python
            append_message(Message(role="user", content=task))
            current_user_event_id = view.origins[-1]
```

`AgentResult.messages` 不改写为压缩视图；调用者仍能审计本轮原始消息。

- [ ] **Step 4: 实现 compact_once、请求准备和 complete 一次恢复**

在 `Agent.run()` 的 while 前定义：

```python
            def current_request() -> ModelRequest:
                return ModelRequest(
                    messages=(system_message, *view.messages),
                    model=self._config.model,
                    max_tokens=self._config.max_tokens,
                    tools=self._tools.definitions,
                )

            async def compact_once(reason: CompactionReason, step: int) -> None:
                nonlocal view
                if compactor is None:
                    raise CompactionError("未配置上下文预算，不能压缩")
                plan = await compactor.compact(
                    view,
                    current_user_event_id=current_user_event_id,
                    reason=reason,
                )
                event = CompactionRecorded(
                    run_id=run_id,
                    turn_id=turn_id,
                    sequence=next_sequence(),
                    step=step,
                    summary=plan.summary,
                    first_kept_message_event_id=plan.first_kept_message_event_id,
                    reason=plan.reason,
                    estimated_before=plan.estimated_before,
                    estimated_after=plan.estimated_after,
                    summary_usage=plan.summary_usage,
                )
                if self._session is None:
                    publish(event)
                    view = compact_view(
                        view,
                        summary=plan.summary,
                        first_kept_message_event_id=plan.first_kept_message_event_id,
                        compaction_event_id=self._id_factory(),
                    )
                else:
                    publish(event)
                    view = self._session.model_view()
                token_baseline.invalidate()
                actual_after = token_baseline.estimate(
                    view,
                    system_prompt=system_message.content,
                    tools=self._tools.definitions,
                )
                if actual_after != plan.estimated_after:
                    raise CompactionError("持久化后的模型视图与压缩估算不一致")

            async def prepare_request(step: int) -> tuple[ModelRequest, ModelView, bool]:
                compacted = False
                if compactor is not None:
                    budget = self._config.context_budget
                    assert budget is not None
                    estimated = token_baseline.estimate(
                        view,
                        system_prompt=system_message.content,
                        tools=self._tools.definitions,
                    )
                    if estimated > budget.input_budget(self._config.max_tokens):
                        await compact_once("threshold", step)
                        compacted = True
                return current_request(), view, compacted

            async def complete_with_budget(
                request: ModelRequest,
                request_view: ModelView,
                compacted: bool,
                step: int,
            ) -> tuple[ModelResponse, ModelView]:
                try:
                    return await self._model.complete(request), request_view
                except ContextOverflowError:
                    if compactor is None or compacted:
                        raise
                await compact_once("overflow", step)
                return await self._model.complete(current_request()), view
```

`prepare_request()` 内的 `assert budget is not None` 只收窄已由 `compactor is not None` 保证的配置类型，不改变运行时配置语义。

把每轮原 `model_request = ModelRequest(...)` 替换为：

```python
                model_request, request_view, compaction_attempted = await prepare_request(active_step)
```

complete 分支替换为：

```python
                    response, request_view = await complete_with_budget(
                        model_request, request_view, compaction_attempted, active_step
                    )
```

stream 分支本任务继续使用已准备的 `model_request`；Task 7 增加溢出重试。两条分支汇合后、追加 assistant 前记录 Usage：

```python
                token_baseline.record(
                    request_view,
                    response.usage,
                    system_prompt=system_message.content,
                    tools=self._tools.definitions,
                )
```

新增导入：`CompactionError`、`ContextOverflowError`、`CompactionReason`、`CompactionRecorded`、`Compactor`、`ContextBudget`、`ModelView`、`UsageBaseline`、`compact_view`。`AgentConfig.context_budget` 已在 Task 1 接入。

- [ ] **Step 5: 补溢出、普通错误、Usage 和写盘失败测试**

新增测试并逐项运行：

1. 先制造旧历史，再把 FakeModel 响应设为 `ContextOverflowError("overflow")`、摘要、最终回答；断言 reason 为 overflow，任务请求共两次且第二次使用新视图。
2. 事前 threshold 已压缩后，任务模型再次抛 ContextOverflowError；断言不再生成第二个摘要或 compaction。
3. 普通 `ModelRequestError("HTTP 400")` 不触发摘要，JSONL 没有 compaction。
4. 第一次任务响应带 `Usage(prompt_tokens=N)`，第二步新增 tool 消息后估算等于 N＋后缀估算；压缩后旧基线被 invalidate。
5. monkeypatch `session.append_event`，在 CompactionRecorded 时抛 `SessionError("disk failed")`；断言任务模型没有收到压缩后的请求、没有半截 synthetic 视图被当成成功。
6. 摘要 complete 被取消时传播 `asyncio.CancelledError`，没有 compaction，既有 RunCancelled 路径不变。

Run: `uv run pytest tests/unit/test_context_budget_agent.py tests/unit/test_agent.py tests/unit/test_sessions.py -q`

Expected: PASS；默认 `context_budget=None` 的既有测试不改变请求次数、ID 顺序或结果消息。

### Task 7: 流式溢出恢复、首输出后禁止重试与完整响应 Gate

**Files:**
- Modify: `src/coding_agent/agent.py` 的 stream 分支
- Modify: `tests/unit/test_streaming_agent.py`
- Modify: `tests/unit/test_streaming_model.py`

**Interfaces:**
- Consumes: Task 6 的 prepare_request／compact_once／current_request 和 UsageBaseline。
- Produces: stream 在首输出前的一次溢出恢复；文本或工具片段后不重试。

- [ ] **Step 1: 写流式溢出恢复失败测试**

定义同时支持 complete 和 stream 的测试模型：

```python
class OverflowThenSuccessStreamModel:
    def __init__(self) -> None:
        self.complete_requests = []
        self.stream_requests = []

    async def complete(self, request):
        self.complete_requests.append(request)
        return ModelResponse(content="目标：继续\n下一步：回答", model="fake-model")

    async def stream(self, request):
        self.stream_requests.append(request)
        if len(self.stream_requests) == 1:
            raise ContextOverflowError("overflow")
        yield ModelStreamText("继续")
        yield ModelStreamText("完成")
        yield ModelStreamDone(response=ModelResponse(content="继续完成", model="fake-model"))
```

使用与 Task 6 相同的约 750 个中文字符旧会话历史，`AgentConfig.max_tokens=512`，并显式使用以下预算，保证第一次请求不会触发事前 threshold，同时压缩仍有足够收益：

```python
budget = ContextBudget(
    context_window_tokens=8000,
    safety_margin_tokens=64,
    keep_recent_tokens=100,
    summary_max_tokens=64,
    minimum_savings_tokens=16,
)
```

运行 `agent.run("继续", stream=True)`。断言：

- stream 请求恰好两次；
- complete 只用于一次摘要；
- 两次 stream 请求的视图不同；
- 最终 answer 为“继续完成”；
- 只有一个 compaction，reason 为 overflow。

- [ ] **Step 2: 确认当前第一次溢出直接失败**

Run: `uv run pytest tests/unit/test_streaming_agent.py -q`

Expected: 新测试 FAIL，当前 stream 分支不重试。

- [ ] **Step 3: 实现带输出 Gate 的 stream_with_budget**

用以下完整辅助函数替换原 stream 消费逻辑，保留 `publish_temporary`、文本一致性检查和 length 工具检查：

```python
            async def stream_once(
                request: ModelRequest,
                step: int,
                on_text: Callable[[str], None],
            ) -> ModelResponse:
                fragments: list[str] = []
                response: ModelResponse | None = None
                done = False
                async for item in self._model.stream(request):
                    if done:
                        raise ModelResponseError("最终流事件后仍有模型输出")
                    if isinstance(item, ModelStreamText):
                        fragments.append(item.text)
                        on_text(item.text)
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
                return response

            async def stream_with_budget(
                request: ModelRequest,
                request_view: ModelView,
                compacted: bool,
                step: int,
            ) -> tuple[ModelResponse, ModelView]:
                emitted = False

                def publish_delta(text: str) -> None:
                    nonlocal emitted
                    emitted = True
                    publish_temporary(
                        ModelTextDelta(
                            run_id=run_id,
                            turn_id=turn_id,
                            sequence=next_sequence(),
                            step=step,
                            text=text,
                        )
                    )

                try:
                    return await stream_once(request, step, publish_delta), request_view
                except ContextOverflowError:
                    if emitted or compactor is None or compacted:
                        raise
                await compact_once("overflow", step)
                return await stream_once(current_request(), step, publish_delta), view
```

`stream_once()` 只通过 `on_text` 回调发布文本，不重新绑定 `publish_temporary`。每次调用都在函数内部新建 fragments／done／response；第二次 attempt 因而不复用第一次的状态。`Callable` 沿用 `agent.py` 已有导入。

最终分支为：

```python
                if stream and isinstance(self._model, StreamingModel):
                    response, request_view = await stream_with_budget(
                        model_request, request_view, compaction_attempted, active_step
                    )
                else:
                    response, request_view = await complete_with_budget(
                        model_request, request_view, compaction_attempted, active_step
                    )
```

`self._model` 在 stream_with_budget 中通过 `isinstance(..., StreamingModel)` 收窄；不得对只有 complete 的模型调用 stream。

- [ ] **Step 4: 验证首输出后不重试和完整响应 Gate**

增加一个第一次 stream 先 yield `ModelStreamText("半截")` 再抛 ContextOverflowError 的模型。断言：

- 没有第二次 stream；
- 没有摘要 complete；
- 没有半截 assistant Message；
- 没有工具执行；
- 按既有规则写 RunFailed。

再运行“流式 delta 与最终 content 不一致”和“length＋ToolCall”既有测试，确认 assistant／ModelResponseReceived 仍先于工具。

Run: `uv run pytest tests/unit/test_streaming_agent.py tests/unit/test_streaming_model.py tests/unit/test_context_budget_agent.py -q`

Expected: PASS。

### Task 8: REPL 压缩通知与 CLI 可选窗口

**Files:**
- Modify: `src/coding_agent/terminal_render.py`
- Modify: `src/coding_agent/cli.py:159-228,253-258,360-365`
- Modify: `tests/unit/test_terminal_render.py`
- Modify: `tests/unit/test_cli.py`

**Interfaces:**
- Consumes: CompactionRecorded 和 ContextBudget。
- Produces: 一行有界通知；`--context-window-tokens N` 在单次和 REPL 一致生效。

- [ ] **Step 1: 写渲染和参数失败测试**

```python
from coding_agent.events import CompactionRecorded


def test_compaction_notification_is_bounded_and_hides_summary() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)
    renderer.handle(
        CompactionRecorded(
            run_id="run-1", turn_id="turn-1", sequence=3, step=1,
            summary="SECRET-SUMMARY", first_kept_message_event_id="current-user",
            reason="threshold", estimated_before=2000, estimated_after=700,
        )
    )
    assert output.getvalue() == "上下文已压缩（估算 2000 → 700 tokens）\n"
    assert "SECRET-SUMMARY" not in output.getvalue()


def test_context_window_argument_is_optional() -> None:
    from coding_agent.cli import context_budget_from_args

    disabled = cli.build_parser().parse_args(["--prompt", "任务"])
    enabled = cli.build_parser().parse_args(
        ["--prompt", "任务", "--context-window-tokens", "16000"]
    )
    assert context_budget_from_args(disabled) is None
    assert context_budget_from_args(enabled).context_window_tokens == 16000
```

- [ ] **Step 2: 确认新事件尚未渲染且参数不存在**

Run: `uv run pytest tests/unit/test_terminal_render.py tests/unit/test_cli.py -q`

Expected: 新测试 FAIL；当前没有输出通知、`--context-window-tokens` 或配置助手。

- [ ] **Step 3: 实现通知与组合根配置**

Renderer 导入 CompactionRecorded，并在 StepStarted 后增加独立分支：

```python
        elif isinstance(event, CompactionRecorded):
            self.before_input()
            self._write_line(
                "上下文已压缩（估算 "
                f"{event.estimated_before} → {event.estimated_after} tokens）"
            )
```

不显示 summary、first_kept ID 或供应商错误正文。

CLI 导入 ContextBudget，在 parser 增加：

```python
    parser.add_argument(
        "--context-window-tokens",
        type=positive_int,
        default=None,
        help="显式设置模型上下文窗口并启用自动压缩；默认不猜测模型窗口",
    )
```

新增：

```python
def context_budget_from_args(args: argparse.Namespace) -> ContextBudget | None:
    if args.context_window_tokens is None:
        return None
    return ContextBudget(context_window_tokens=args.context_window_tokens)
```

在 `_run_single()` 和 `_run_repl()` 的两处 AgentConfig 都加入：

```python
        context_budget=context_budget_from_args(args),
```

不增加 `/compact` 或 Token `/status`，帮助中的五命令保持不变。

- [ ] **Step 4: 验证单次和 REPL 使用相同预算**

扩展现有 CLI Agent 替身测试，分别捕获 `_run_single()` 与 `agent_factory()` 创建的 `Agent.config.context_budget`；未传参数时为 None，传 16000 时均为同一预算值。普通默认请求不得因本章额外调用摘要模型。

Run: `uv run pytest tests/unit/test_terminal_render.py tests/unit/test_cli.py -q`

Expected: PASS。运行两个入口帮助并检查新参数：

Run: `uv run coding-agent --help`

Run: `uv run python -m coding_agent --help`

Expected: 都包含 `--context-window-tokens`；本机 console 若仍受 `.pth` 阻断，记录实际错误，不把 module 成功写成 console 成功。

### Task 9: 压缩后真实 Bug 修复、恢复窗口与 live 补充验证

**Files:**
- Create: `tests/scenarios/test_context_compaction.py`
- Modify: `tests/scenarios/test_crash_recovery.py`
- Modify: `tests/e2e/test_live_model.py`

**Interfaces:**
- Consumes: Tasks 1–8 的完整实现、真实 build_tools、ShellExecutor、Workspace、FinishTool 和 JsonlSessionStore。
- Produces: 压缩后继续“读取→编辑→测试→finish”的离线综合证据，以及可选真实模型证据。

- [ ] **Step 1: 写压缩后继续真实 Bug 修复的综合测试**

新场景使用临时 Git 仓库，初始 `calculator.py` 为 `return a // b`，测试期望 2.5。第二个 Agent 的 `AgentConfig.max_tokens=512`，预算固定为：

```python
budget = ContextBudget(
    context_window_tokens=6000,
    safety_margin_tokens=64,
    keep_recent_tokens=512,
    summary_max_tokens=64,
    minimum_savings_tokens=16,
)
```

完整流程：

1. 用同一 Workspace、ShellExecutor、ApprovalService 和 `build_tools()` 创建工具，允许 write_file／edit_file／shell。
2. 第一个 Agent 不启用预算，只产生一条 `content="旧回答" * 1500` 的长旧回答，形成约 4500 个中文字符的原始历史；不执行工具。
3. 第二个 Agent 使用同一 Writer、工具和上述预算。FakeModel 依次返回：一条结构化摘要、read_file、read_file、shell 失败测试、edit_file、shell 成功测试、finish。完整工具 Schema 计入任务请求预算；摘要请求不带工具，并连同 64 Token 输出预留和安全余量放入 6000 Token 窗口。
4. 验证命令沿用本仓库 `shell_command()` 规则；Windows 用 PowerShell 单引号及 `&`，POSIX 用 `shlex.join()`，Python `-S` 时显式传 PYTHONPATH。
5. finish 参数为 `{"summary":"压缩后继续修复除法","verification_command":command}`。

核心断言：

```python
    assert result.steps == 6
    assert len(second_model.requests) == 7
    assert second_model.requests[0].tools == ()
    assert second_model.requests[1].messages[1].role == "user"
    assert "上下文压缩摘要" in second_model.requests[1].messages[1].content
    assert json.loads(result.answer)["verification"]["exit_code"] == 0
    assert (tmp_path / "calculator.py").read_text(encoding="utf-8") == FIXED_SOURCE
    assert raw_records.count('"kind":"compaction"') == 1
    assert "旧回答" not in second_model.requests[1].messages[1].content
```

同时断言原始 `session.messages` 仍包含旧用户和旧回答，压缩摘要没有成为普通 message；当前用户任务和最近 finish 证据链没有被摘要替代。

- [ ] **Step 2: 运行综合测试并修正真实接口偏差**

Run: `uv run pytest tests/scenarios/test_context_compaction.py -q`

Expected: 初版若失败，只能根据真实堆栈修正计划接口或实现；不得通过提高预算绕过压缩、删除 finish 证据断言或把真实 Shell 换成假结果。最终 PASS，且确实发生一次压缩、两次真实 pytest（先失败后成功）。

- [ ] **Step 3: 增加压缩落盘后崩溃的恢复测试**

在现有跨进程恢复场景中新增一个子进程脚本，顺序写入：

```python
session.append_event(RunStarted(run_id=run_id, turn_id=turn_id, sequence=1, task="继续"))
session.append_event(StepStarted(run_id=run_id, turn_id=turn_id, sequence=2, step=1))
session.append_message(Message(role="user", content="当前任务"), run_id=run_id, turn_id=turn_id)
current_user_event_id = json.loads(
    session.path.read_text(encoding="utf-8").splitlines()[-1]
)["event_id"]
session.append_event(
    CompactionRecorded(
        run_id=run_id, turn_id=turn_id, sequence=3, step=1,
        summary="旧事实摘要", first_kept_message_event_id=current_user_event_id,
        reason="threshold", estimated_before=1000, estimated_after=300,
    )
)
os._exit(91)
```

子进程先写入可构成安全视图的历史消息，再执行上述片段。`append_message()` 保持现有 `None` 返回值；直接从刚写入的 JSONL 最后一行解析当前用户消息的 `event_id`，不改变生产接口。

父进程断言退出码 91，调用 `recover_latest()` 后：

- compaction 仍恰好一条，没有重新摘要；
- 新模型视图使用该记录；
- 恢复只追加第 16 章诊断，不执行工具；
- 第二次 recover 不重复写压缩或中断事实。

Run: `uv run pytest tests/scenarios/test_crash_recovery.py tests/scenarios/test_context_compaction.py -q`

Expected: PASS。

- [ ] **Step 4: 添加默认跳过的真实模型阈值压缩测试**

在 `test_live_model.py` 新增测试，使用真实 OpenAICompatibleModel、空 ToolRegistry、临时 SessionWriter 和小型本地预算。先用真实模型生成一段旧回答，再以新 Agent 和小预算提交“用一句话说明下一步，不要调用工具”。

测试必须断言：

- 第一次请求是内部摘要，`tools == ()`；
- 后续任务请求的 synthetic 摘要包含当前目标；
- 当前用户消息仍原文存在；
- 最终回答非空；
- JSONL 有 compaction，原始旧消息仍在；
- 这是本地小预算触发，不断言服务商真实窗口，也不把普通 400 当溢出。

若真实模型第一次回答不足以触发压缩，测试应明确失败并报告实际估算，不能反复调用付费 API 直到碰巧成功。凭据或模型能力不满足时只记录未验证；live 标记和 `CODING_AGENT_RUN_LIVE_TESTS=1` 隔离保持不变。

Run: `uv run pytest tests/e2e/test_live_model.py -q`

Expected: 未显式开启时全部 SKIP，不得访问网络。真实运行命令、模型和结果留到 Task 11 按环境实际执行。

### Task 10: 第 18 章正文、原创 SVG、导航与项目说明

**Files:**
- Create: `book/reliability/18-token-budget-context-compaction.md`
- Create: `book/assets/images/chapter-18/token-budget-and-usage.svg`
- Create: `book/assets/images/chapter-18/compaction-model-view.svg`
- Modify: `book/index.md`
- Modify: `book/roadmap.md`
- Modify: `zensical.toml:31-33`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/specs/2026-12-06-chapter-18-token-budget-context-compaction-design.md`

**Interfaces:**
- Consumes: Tasks 1–9 最终实现和实际执行结果。
- Produces: 可构建的第 18 章、项目使用说明和与代码一致的当前状态。

- [ ] **Step 1: 按最终代码撰写正文和两张 SVG**

正文九个部分使用真实类名、命令和测试，不把设计代码块直接冒充最终实现。必须解释：

1. 为什么长任务需要事前预算，字符数为什么不等于 Token。
2. `input_budget = context_window_tokens - max_tokens - safety_margin_tokens`。
3. 完整请求估算与 Usage 基线的前缀失效条件。
4. 原始 JSONL、原始 messages、ModelView 和 synthetic 摘要的区别。
5. 当前用户锚点、完整工具交换和多次压缩单调性。
6. 摘要响应拒绝条件、收益门槛和摘要请求自身预算。
7. 普通 400 与 ContextOverflowError 的区别，以及每次调用的一次恢复上限。
8. 写盘、取消、崩溃恢复和完整响应 Gate。
9. 为什么本章不做 `/compact`、Token `/status`、层级摘要和模型目录。

源码阅读固定到设计 §14 的 Pi 与 Kimi Code 提交。明确本书拒绝不完整切点，不复制 Kimi Code 为继承快照补写未知工具结果的策略。

`token-budget-and-usage.svg` 至少标出 context window、max_tokens、safety margin、input budget、system／tools／messages、measured baseline 和 estimated suffix。`compaction-model-view.svg` 至少标出原始只追加消息、compaction record、first_kept、安全工具交换、synthetic summary、retained suffix 和 fork 前后不同视图。两张图使用可读中文、原始 XML，不嵌外部图片或脚本。

- [ ] **Step 2: 更新 M4 导航和项目使用说明**

在 `zensical.toml` 的 M4 中加入：

```toml
    { "第 18 章：Token 预算与上下文压缩" = "reliability/18-token-budget-context-compaction.md" },
```

`book/index.md` 和 `book/roadmap.md` 只把第 18 章改为真实链接；第 19 章保持纯文本计划。README 增加：

```bash
uv run coding-agent --prompt "继续当前任务" --context-window-tokens 128000
```

同时说明：窗口必须由用户按当前模型显式设置；默认不启用自动压缩；本地估算不是精确 tokenizer；压缩不删除原始会话；普通 400 不会触发压缩；本章没有 `/compact`。

AGENTS 记录两个新模块、compaction 持久事实、计划路径和实际测试命令；路线规格增加第 18 章记录但保留所有旧章节历史。只有 Task 11 实际完成后才把设计状态改为已实现；真实模型、CI、Pages 或 dogfooding 未执行的项目明确写未验证。

- [ ] **Step 3: 构建并检查 HTML 与四份 SVG**

Run: `uv run zensical build --clean`

Expected: 构建成功，无 Broken link，`site/reliability/18-token-budget-context-compaction/index.html` 存在，M4 导航可见且没有第 19 章空链接。

Run:

```bash
python -c "from pathlib import Path; import xml.etree.ElementTree as ET; paths=[Path('book/assets/images/chapter-18/token-budget-and-usage.svg'),Path('book/assets/images/chapter-18/compaction-model-view.svg'),Path('site/assets/images/chapter-18/token-budget-and-usage.svg'),Path('site/assets/images/chapter-18/compaction-model-view.svg')]; [ET.parse(p) for p in paths]; print('4 SVG files parsed')"
```

Expected: 输出 `4 SVG files parsed`，四份文件均存在且可解析。

### Task 11: 全量回归、真实模型 dogfooding 与最终核对

**Files:**
- Modify: `book/reliability/18-token-budget-context-compaction.md` 的实际检查点
- Modify: `README.md`、`AGENTS.md`、`book/roadmap.md` 的实际验证结果
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/specs/2026-12-06-chapter-18-token-budget-context-compaction-design.md` 的状态
- Modify: `docs/superpowers/plans/2026-12-07-chapter-18-token-budget-context-compaction.md` 的实施记录

**Interfaces:**
- Consumes: 所有先前任务、实际模型环境和用户发布授权。
- Produces: 可审计的第 18 章完成记录，明确区分离线、真实模型、人工操作、CI 和 Pages。

- [ ] **Step 1: 格式化并运行静态检查**

Run: `uv run ruff format .`

Run: `uv run ruff check .`

Run: `uv run ruff format --check .`

Expected: 三次退出 0。若格式化改变代码，之后重新运行全部测试。

- [ ] **Step 2: 运行默认和离线全量**

Run: `uv run pytest`

Run: `uv run pytest -m "not live and not docker"`

Expected: 默认全量 PASS，live／docker 按既有标记跳过；离线全量 PASS，live／docker 取消选择。记录本次实际收集、通过、跳过和取消选择数，不沿用第 17 章的 494 项。

本机若 console `.pth` 问题仍存在，使用：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest
```

同一入口分别执行默认和离线筛选；zensical 阻断时使用同一 Python `-S -m zensical build --clean`，不删除用户环境文件。

- [ ] **Step 3: 验证入口、秘密边界和变更范围**

Run: `uv run coding-agent --help`

Run: `uv run python -m coding_agent --help`

Expected: 两个入口均成功；help 包含 `--context-window-tokens`，不包含 `/compact` 或 Token `/status` 承诺。本机 console 若仍被既有 `.pth` 问题阻断，记录实际错误。

运行：

```bash
git diff --check
git status --short
```

Expected: 无空白错误；变更仅限本计划文件及第 18 章设计文档。扫描差异中的 API Key、Authorization 和常见密钥样式，确认只有环境变量名或占位符；没有临时会话 JSONL、marker、site、真实响应日志或密钥进入变更。

- [ ] **Step 4: 执行真实模型与低风险 supervised dogfooding**

只在受控环境已提供密钥时运行 live：

```bash
CODING_AGENT_RUN_LIVE_TESTS=1 uv run pytest tests/e2e/test_live_model.py -q
```

Windows PowerShell 使用 `$env:CODING_AGENT_RUN_LIVE_TESTS = '1'` 后执行同一 pytest。记录实际模型、请求次数、是否发生阈值压缩、Usage 是否存在以及原始历史检查。真实服务商溢出若无法安全复现，明确写未验证，不用普通 400 冒充。

随后在临时 Workspace 做一次 supervised 长上下文 dogfooding：显式设置与真实模型匹配的窗口，完成一次低风险只读或小型文件任务，确认压缩通知、目标／路径／下一步保留、审批和最终验证。不得启用无人值守 autonomous。缺少凭据或无法观察真实行为时，明确写未验证。

- [ ] **Step 5: 回填实际结果并做最终构建**

把真实通过数、live、dogfooding 和未验证限制写入正文、README、AGENTS、路线页、设计状态和实施记录。重新执行书籍构建、HTML 检查和四份 SVG 解析；确认第 19 章没有空页面，模型目录、层级摘要、后台任务和 steer 没有混入实现。

最终检查：

```bash
git diff --check
git status --short
```

Expected: 无空白错误，所有改动均可解释。实现代码是否提交、推送和发布继续等待用户明确授权；CI 与 Pages 只有实际运行并核对后才记录成功。

## 完成定义核对

- Task 1 覆盖显式预算、完整请求估算、Usage 校准和默认关闭兼容。
- Tasks 2–3 覆盖只追加 compaction、原始消息保留、单调 ModelView、分支和 Writer 写盘顺序。
- Task 4 覆盖当前用户锚点、工具交换、安全切点、摘要预算、响应拒绝和收益停止。
- Task 5 覆盖专用溢出分类、普通 400 回归和错误正文不泄漏。
- Tasks 6–7 覆盖首个／后续 Step、complete／stream、一次压缩一次重试、Usage 失效、取消、写盘失败和完整响应 Gate。
- Task 8 覆盖有界通知、单次／REPL 配置一致性和不新增 Slash Command。
- Task 9 覆盖压缩后真实 Bug 修复、原始历史、恢复窗口和默认隔离的 live 验证。
- Tasks 10–11 覆盖正文、SVG、导航、全量回归、真实结果与未验证范围。

## 实施记录（2026-12-07）

Tasks 1–10 已按 Inline Execution 在当前工作区完成，没有使用 subagent。最终实现包括显式预算、完整请求估算、Usage 基线、只追加 compaction、单调 ModelView、安全切点、单轮摘要、complete／stream 有限恢复、CLI 参数、REPL 通知、综合场景、正文与两张原创 SVG。

Task 11 实际结果：

- `ruff format .` 格式化 1 个文件，91 个文件不变；随后 `ruff check .` 通过，`ruff format --check .` 确认 92 个文件均已格式化。格式化后重新运行全量测试。
- 默认全量收集 544 项，**532 项通过、12 项跳过**；默认跳过为 5 项 Windows 符号链接权限、5 项 live 和 2 项 Docker。
- 离线全量收集 544 项、取消选择 7 项、选择 537 项，最终 **532 项通过、5 项跳过、7 项取消选择**；5 项跳过均为 Windows 符号链接权限。
- `uv run coding-agent --help` 和 `uv run python -m coding_agent --help` 都在初始化 site 时被既有 `.pth` GBK 解码错误阻断。使用计划中的隔离 Python 入口后，模块帮助成功并包含 `--context-window-tokens`；console 入口未验证。
- 普通 `uv run zensical build --clean` 同样被 `.pth` 问题阻断；隔离入口 `-S -m zensical build --clean` 成功并报告 `No issues found`。
- 第 18 章 HTML、M4 导航和第 19 章无空链接通过检查；源目录与 `site/` 中两张 SVG 共四份均通过 XML 解析。首次 HTML 核对脚本误把不同页面的相对 URL 当成同一字面量而失败；确认实际 href 后只修正核对脚本，未修改书籍或实现。
- `git diff --check` 无空白错误；变更限于本章实现、测试、书籍、导航和计划／设计文档。最终按 tracked 修改与 untracked 实际文件清单扫描 36 个变更文件的常见密钥样式，未发现密钥；没有临时会话 JSONL、marker、`site/` 或真实响应日志进入变更。
- 当前进程与 Windows 用户级环境均没有 `DEEPSEEK_API_KEY`、`OPENAI_API_KEY` 或模型配置。为避免把历史对话中的密钥写入命令日志，本轮未运行真实模型测试和 supervised dogfooding；真实阈值压缩、Usage 真实行为和服务商上下文溢出均标记未验证。
- 用户明确授权后，实现提交 `36a364a` 已推送到 `main`。CI 运行 `47869761042` 的 Ubuntu 与 Windows 作业全部通过，包括两个 CLI 入口、Ruff、离线测试和书籍构建；Ubuntu 的镜像拉取与真实 Docker 集成测试成功。
- Publish book 运行 `47869761239` 的构建与 Pages 部署成功。线上第 18 章正文、路线页章节链接和两张 SVG 已核对，第 19 章没有空链接，线上 SVG 均通过 XML 解析。

本章本地实现、离线验收与发布已完成，但不自动验收 M4，也不宣称真实模型、supervised dogfooding 或真实服务商上下文溢出已验证。
