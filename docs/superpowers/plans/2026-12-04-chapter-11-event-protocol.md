# 第 11 章：事件协议——分离运行事实与模型消息 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans in the current session to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Do not use subagents for this repository task.

**Goal:** 为现有异步 Agent 增加类型化、可订阅的内存运行事件，使多个 Core 调用者能够观察同一组有序事实，同时保持模型消息、`AgentResult`、CLI 输出和取消语义不变；交付确定性测试、第 11 章中文正文和两张原创 SVG。

**Architecture:** 新增 `events.py`，以 frozen/slots dataclass 和判别联合表示 Run、Step、完整模型响应、工具调用及运行终态。`EventDispatcher` 是同步、进程内、无队列的广播器；`Agent.run()` 在既有控制流的事实发生点发布事件。每次运行生成独立的 `run_id` 与 `turn_id`，并以单调递增的 `sequence` 排序。当前一次 `Agent.run()` 暂时对应一个 Turn 和一个 Run，但二者仍使用不同 ID。`Model.complete()` 继续返回完整 `ModelResponse`，本章不引入流式增量接口。

**Tech Stack:** Python 3.12+、uv、asyncio、dataclasses、typing 类型联合、uuid、pytest、Ruff、Zensical、原创 SVG；不新增运行依赖、异步事件库或 pytest 异步插件。

## Global Constraints

- 只完成第 11 章“事件协议：分离运行事实与模型消息”。不提前实现 JSONL 会话、会话树、权限、Executor 多后端、Docker、扩展、MCP、子 Agent、ACP、SSH 或完整目标架构。
- 不引入现成 Agent 框架。核心循环、事件类型和分发语义由本仓库实现，优先标准库与清晰的小接口。
- Core 不调用 `print()`、读取终端或依赖 CLI。CLI 本章不增加事件参数、`stream-json`、交互 UI 或额外输出。
- 运行事件用于界面与观测，模型消息用于模型上下文。不得让 `Message` 继承事件类型，也不得把事件列表追加进 `ModelRequest.messages`。
- `ModelResponseReceived` 携带完整 `ModelResponse`。不新增 `Model.stream()`、assistant delta、thinking delta、tool delta 或流式部分消息。
- `AgentResult` 字段不变。调用者通过事件的 `run_id`、`turn_id` 和 `sequence` 关联事实，不为了无当前调用者的需求扩张返回值。
- 当前尚无自动恢复、steer 和 follow-up，因此一次 `Agent.run()` 暂时对应一个 Turn 和一个 Run；不得把 Turn 定义成“一次 assistant 响应及其工具结果”。
- 模型适配器内部重试不是一个新 Step。只有限额检查通过、真正准备调用模型时才发布对应 `StepStarted`。
- 工具调用仍按顺序执行。`ToolCallStarted` 在 dispatch 前发布，`ToolResultReceived` 在得到最终结构化结果后发布；未知工具和非法参数也有结果事件，取消中的工具没有伪造结果。
- 单个终止工具先产生 `ToolResultReceived`，再产生 `RunCompleted`，不得为了事件额外调用模型。混合响应中的终止结果先转换为 `invalid_finish`，再发布这个结果。
- 普通 Core 异常发布 `RunFailed` 后原样抛出；`asyncio.CancelledError` 单独发布 `RunCancelled` 后原样抛出。取消不是失败，不增加连续错误，不触发额外模型请求。
- 订阅者异常是编程错误，原样向调用者传播，不转成模型错误、工具结果、`RunFailed` 或 `RunCancelled`。不增加异常隔离、慢消费者队列、后台任务或自动重试。
- `EventDispatcher.emit()` 按订阅顺序同步调用监听器，并使用监听器快照；本次广播期间的订阅或退订不改变正在使用的快照。退订回调幂等。
- 事件可能包含任务、代码、参数和工具输出。本章只提供内存事实，不宣称脱敏、安全持久化或跨进程序列化。
- 保留第 10 章异步模型、工具、Shell 清理和 Ctrl+C 契约；保留第 9 章 `final_answer`、`invalid_finish`、命令证据和真实 Git diff 行为。
- 默认测试继续使用 Fake Model、Stub Executor 和本地替身，不需要真实模型、网络或 API Key。真实模型、CI 和 Pages 只有实际执行后才能记录结果。
- 本机既有 `.pth` GBK 解码问题只使用既定替代命令绕过，不在本章修复无关环境问题。
- 第 11 章正文继续放在 `book/foundations/`，本章不迁移既有章节或重组目录。
- 书籍按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织。示例来自最终实现，检查点只记录实际执行结果。
- 未经用户另行明确要求，不执行项目仓库的 commit、push 或其他 Git 写操作。下文提交检查点均为可选步骤，不构成本计划自带的提交授权。

---

## Current State and File Map

计划写入前已确认工作区干净，最新提交为 `1cfa1bd Record chapter 10 CI and publication`。第 10 章实现、CI 和 Pages 已发布，但这些历史结果不属于第 11 章。第 11 章当前没有实现、正文或测试结果。

当前 Core 链路为：`Agent.run()` → 完整 `ModelResponse` → 顺序 `ToolRegistry.dispatch()` → `AgentResult`。CLI 只在运行结束后打印最终回答。现有 `AgentResult` 包含 `answer`、`steps`、`messages`；`messages` 是模型上下文所需的线性消息，不包含运行 ID、事件序号或独立运行终态。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/events.py` | 新建：事件基类、八个具体事件、`AgentEvent` 联合、同步 `EventDispatcher` |
| `src/coding_agent/agent.py` | 修改：注入 Dispatcher 与 ID 工厂，在既有主循环中发布运行事实 |
| `src/coding_agent/messages.py` | 不改；继续表示模型消息、完整响应和工具调用 |
| `src/coding_agent/model.py` | 不改；`Model.complete()` 保持完整响应式异步契约 |
| `src/coding_agent/cli.py` | 不改；无监听器时输出、退出码与资源管理保持原样 |
| `tests/unit/test_events.py` | 新建：事件校验、广播顺序、退订、快照与订阅者异常 |
| `tests/unit/test_agent.py` | 修改：成功、工具、finish、失败、取消和多消费者事件测试 |
| `tests/conftest.py` | 不改；复用现有 Fake Model |
| `book/foundations/11-event-protocol.md` | 新建第 11 章正文 |
| `book/assets/images/chapter-11/events-message-separation.svg` | 新建：运行事件与模型消息的分层及不同消费者 |
| `book/assets/images/chapter-11/run-turn-step-events.svg` | 新建：Run／Turn／Step 层级与一次运行的事件时序 |
| `book/index.md`、`book/roadmap.md`、`zensical.toml` | 更新第 11 章正文链接、M3 当前进度和第三部分导航 |
| `README.md`、`AGENTS.md` | 更新真实事件能力、调用约定和仅实际完成的验证记录 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 更新第 11 章实际进度，不宣称整个 M3 已验收 |
| `docs/superpowers/plans/2026-12-04-chapter-11-event-protocol.md` | 本计划；实施时逐项勾选并记录真实偏差与验证结果 |
| `pyproject.toml`、`uv.lock`、`.github/workflows/*.yml` | 不改；沿用现有依赖与 Ubuntu／Windows CI 矩阵 |

## Fixed Public Contracts

### 事件共同字段与具体载荷

所有事件都有 `run_id: str`、`turn_id: str`、`sequence: int`。Step 级事件另有 `step: int`，从 1 开始；`sequence` 同样从 1 开始，在一次 `Agent.run()` 内严格递增。

| 事件 | 额外字段 | 发生点 |
| --- | --- | --- |
| `RunStarted` | `task: str` | 任务校验后、主循环与限额检查前 |
| `StepStarted` | `step` | 步数和时间检查通过后、模型调用前 |
| `ModelResponseReceived` | `step`、`response: ModelResponse` | 完整响应已接收并追加 assistant 消息后 |
| `ToolCallStarted` | `step`、`call: ToolCall` | 工具时间检查通过后、dispatch 前 |
| `ToolResultReceived` | `step`、`call_id: str`、`result: ToolResult` | 最终结果已确定并追加 tool 消息后 |
| `RunCompleted` | `answer: str`、`steps: int` | 正常回答或单个终止工具即将返回前 |
| `RunFailed` | `error_type: str`、`message: str` | 普通 Core 异常原样抛出前 |
| `RunCancelled` | `step: int \| None` | 取消原样抛出前；值为当前模型／工具 Step，否则为 `None` |

公共签名固定为：

```python
AgentEvent = (
    RunStarted
    | StepStarted
    | ModelResponseReceived
    | ToolCallStarted
    | ToolResultReceived
    | RunCompleted
    | RunFailed
    | RunCancelled
)
EventListener = Callable[[AgentEvent], None]


class EventDispatcher:
    def subscribe(self, listener: EventListener) -> Callable[[], None]: ...

    def emit(self, event: AgentEvent) -> None: ...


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
    ) -> None: ...

    async def run(self, task: str) -> AgentResult: ...
```

`_new_id()` 返回 `uuid.uuid4().hex`。每次运行调用 ID 工厂两次，顺序为 `run_id`、`turn_id`。空任务在创建 ID 和发布 `RunStarted` 之前继续抛出 `ValueError`。

### 顺序与终态不变量

一次直接回答的最小事件序列：

```text
RunStarted(sequence=1)
StepStarted(sequence=2, step=1)
ModelResponseReceived(sequence=3, step=1)
RunCompleted(sequence=4, steps=1)
```

一次包含两个工具调用、随后直接回答的运行：

```text
RunStarted
StepStarted(step=1)
ModelResponseReceived(step=1)
ToolCallStarted(step=1, call.id=a)
ToolResultReceived(step=1, call_id=a)
ToolCallStarted(step=1, call.id=b)
ToolResultReceived(step=1, call_id=b)
StepStarted(step=2)
ModelResponseReceived(step=2)
RunCompleted(steps=2)
```

成功只能以 `RunCompleted` 结束，普通失败只能以 `RunFailed` 结束，主动取消只能以 `RunCancelled` 结束。订阅者自身异常中断广播和运行，不补写另一种运行终态。取消工具时允许最后一个正常工具事实为 `ToolCallStarted`，其后直接是 `RunCancelled`，不得生成空 `ToolResult`。

---

## Task 1: 建立类型化事件与同步 Dispatcher

**Files:**
- Create: `src/coding_agent/events.py`
- Create: `tests/unit/test_events.py`

**Interfaces:**
- Consumes: 现有 `ModelResponse`、`ToolCall`、`ToolResult`。
- Produces: 不可变事件、共同字段校验、同步订阅／退订与快照广播。

- [x] **Step 1: 写事件校验、订阅顺序、退订和快照失败测试**

创建 `tests/unit/test_events.py`，使用以下完整测试：

```python
import pytest

from coding_agent.events import (
    EventDispatcher,
    RunStarted,
    StepStarted,
)


def started(sequence: int = 1) -> RunStarted:
    return RunStarted(
        run_id="run-test",
        turn_id="turn-test",
        sequence=sequence,
        task="观察事件",
    )


def test_event_requires_ids_and_positive_numbers() -> None:
    with pytest.raises(ValueError, match="run_id"):
        RunStarted(run_id="", turn_id="turn-test", sequence=1, task="任务")
    with pytest.raises(ValueError, match="turn_id"):
        RunStarted(run_id="run-test", turn_id=" ", sequence=1, task="任务")
    with pytest.raises(ValueError, match="sequence"):
        started(sequence=0)
    with pytest.raises(ValueError, match="step"):
        StepStarted(
            run_id="run-test",
            turn_id="turn-test",
            sequence=1,
            step=0,
        )


def test_dispatcher_calls_listeners_in_order_and_unsubscribes() -> None:
    dispatcher = EventDispatcher()
    received: list[str] = []

    dispatcher.subscribe(lambda event: received.append("first"))
    unsubscribe_second = dispatcher.subscribe(
        lambda event: received.append("second")
    )

    dispatcher.emit(started())
    unsubscribe_second()
    unsubscribe_second()
    dispatcher.emit(started(sequence=2))

    assert received == ["first", "second", "first"]


def test_emit_uses_listener_snapshot() -> None:
    dispatcher = EventDispatcher()
    received: list[str] = []

    def third(event: object) -> None:
        received.append("third")

    def second(event: object) -> None:
        received.append("second")

    unsubscribe_second = dispatcher.subscribe(second)

    def first(event: object) -> None:
        received.append("first")
        unsubscribe_second()
        dispatcher.subscribe(third)

    dispatcher.subscribe(first)
    dispatcher.emit(started())
    assert received == ["second", "first"]

    received.clear()
    dispatcher.emit(started(sequence=2))
    assert received == ["first", "third"]


def test_listener_exception_propagates_and_stops_current_broadcast() -> None:
    dispatcher = EventDispatcher()
    received: list[str] = []
    error = RuntimeError("broken observer")

    def broken(event: object) -> None:
        raise error

    dispatcher.subscribe(broken)
    dispatcher.subscribe(lambda event: received.append("not reached"))

    with pytest.raises(RuntimeError) as caught:
        dispatcher.emit(started())

    assert caught.value is error
    assert received == []
```

红灯阶段的重点是模块尚不存在，且顺序、幂等退订、快照和异常边界均有独立断言。

- [x] **Step 2: 运行新测试并确认 RED**

Run: `uv run pytest tests/unit/test_events.py -q`

Expected: 收集失败，提示无法导入 `coding_agent.events`。不得通过跳过测试或移除字段断言绕过。

- [x] **Step 3: 实现完整事件模块**

创建 `src/coding_agent/events.py`：

```python
from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass

from coding_agent.messages import ModelResponse, ToolCall
from coding_agent.tools import ToolResult


@dataclass(frozen=True, slots=True)
class Event:
    run_id: str
    turn_id: str
    sequence: int

    def __post_init__(self) -> None:
        if not self.run_id.strip():
            raise ValueError("事件 run_id 不能为空")
        if not self.turn_id.strip():
            raise ValueError("事件 turn_id 不能为空")
        if self.sequence < 1:
            raise ValueError("事件 sequence 必须大于 0")


@dataclass(frozen=True, slots=True)
class StepEvent(Event):
    step: int

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if self.step < 1:
            raise ValueError("事件 step 必须大于 0")


@dataclass(frozen=True, slots=True)
class RunStarted(Event):
    task: str

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if not self.task.strip():
            raise ValueError("运行事件 task 不能为空")


@dataclass(frozen=True, slots=True)
class StepStarted(StepEvent):
    pass


@dataclass(frozen=True, slots=True)
class ModelResponseReceived(StepEvent):
    response: ModelResponse


@dataclass(frozen=True, slots=True)
class ToolCallStarted(StepEvent):
    call: ToolCall


@dataclass(frozen=True, slots=True)
class ToolResultReceived(StepEvent):
    call_id: str
    result: ToolResult

    def __post_init__(self) -> None:
        StepEvent.__post_init__(self)
        if not self.call_id.strip():
            raise ValueError("工具结果事件 call_id 不能为空")


@dataclass(frozen=True, slots=True)
class RunCompleted(Event):
    answer: str
    steps: int

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if not self.answer.strip():
            raise ValueError("完成事件 answer 不能为空")
        if self.steps < 1:
            raise ValueError("完成事件 steps 必须大于 0")


@dataclass(frozen=True, slots=True)
class RunFailed(Event):
    error_type: str
    message: str

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if not self.error_type.strip():
            raise ValueError("失败事件 error_type 不能为空")
        if not isinstance(self.message, str):
            raise TypeError("失败事件 message 必须是字符串")


@dataclass(frozen=True, slots=True)
class RunCancelled(Event):
    step: int | None = None

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if self.step is not None and self.step < 1:
            raise ValueError("取消事件 step 必须为 None 或大于 0")


AgentEvent = (
    RunStarted
    | StepStarted
    | ModelResponseReceived
    | ToolCallStarted
    | ToolResultReceived
    | RunCompleted
    | RunFailed
    | RunCancelled
)
EventListener = Callable[[AgentEvent], None]


class EventDispatcher:
    def __init__(self) -> None:
        self._listeners: list[EventListener] = []

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def emit(self, event: AgentEvent) -> None:
        for listener in tuple(self._listeners):
            listener(event)
```

`RunFailed.message` 允许空字符串，因为 Python 异常可能没有消息；`error_type` 使用具体异常类名。Dispatcher 不捕获监听器异常，因此原始异常对象保持不变。

- [x] **Step 4: 运行 Dispatcher 测试并确认 GREEN**

Run: `uv run pytest tests/unit/test_events.py -q`

Expected: 4 项通过；顺序、幂等退订、快照和原始异常传播全部满足。

- [x] **Step 5: 静态检查与检查点**

Run: `uv run ruff check src/coding_agent/events.py tests/unit/test_events.py`

Expected: 通过，无新增依赖。

仅当用户已明确授权 Git 提交时执行：

```bash
git add src/coding_agent/events.py tests/unit/test_events.py docs/superpowers/plans/2026-12-04-chapter-11-event-protocol.md
git commit -m "Add typed agent event dispatcher"
```

未获授权时只运行 `git diff --check`，不执行上述写操作。

---

## Task 2: 发布 Run、Step 与完整模型响应事实

**Files:**
- Modify: `src/coding_agent/agent.py`
- Modify: `tests/unit/test_agent.py`

**Interfaces:**
- Consumes: Task、现有完整响应循环和 EventDispatcher。
- Produces: 每次运行的独立 ID、严格递增序号、成功路径事件；`AgentResult` 不变。

- [x] **Step 1: 添加可复用的事件记录助手**

在 `tests/unit/test_agent.py` 增加事件导入，并添加：

```python
from coding_agent.events import (
    AgentEvent,
    EventDispatcher,
    ModelResponseReceived,
    RunCompleted,
    RunStarted,
    StepStarted,
)


def observed_agent(
    model: FakeModel,
    executor: StubExecutor,
    **overrides: object,
) -> tuple[Agent, list[AgentEvent]]:
    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    ids = iter(["run-test", "turn-test"])
    agent = Agent(
        model=model,
        tools=registry_for(executor),
        environment=executor.description,
        config=config(**overrides),
        events=dispatcher,
        id_factory=lambda: next(ids),
    )
    return agent, observed
```

导入应集中放在现有 import 区，不在文件中部重复导入。`observed_agent()` 只用于 Shell Registry 场景；自定义 Registry 的测试直接传入同样的 Dispatcher 和 ID 工厂。

- [x] **Step 2: 写直接回答和两步恢复的事件失败测试**

新增：

```python
def test_direct_answer_emits_ordered_run_and_step_events() -> None:
    agent, observed = observed_agent(FakeModel([response("完成")]), StubExecutor())

    result = asyncio.run(agent.run("回答问题"))

    assert result.answer == "完成"
    assert [type(event) for event in observed] == [
        RunStarted,
        StepStarted,
        ModelResponseReceived,
        RunCompleted,
    ]
    assert [event.sequence for event in observed] == [1, 2, 3, 4]
    assert {event.run_id for event in observed} == {"run-test"}
    assert {event.turn_id for event in observed} == {"turn-test"}
    assert observed[0].task == "回答问题"
    assert observed[1].step == 1
    assert observed[2].response == response("完成")
    assert observed[3].answer == "完成"
    assert observed[3].steps == 1


def test_each_real_model_response_has_one_step() -> None:
    agent, observed = observed_agent(
        FakeModel([response(""), response("恢复完成")]),
        StubExecutor(),
    )

    result = asyncio.run(agent.run("测试恢复"))

    assert result.steps == 2
    steps = [event.step for event in observed if isinstance(event, StepStarted)]
    responses = [
        event.step for event in observed if isinstance(event, ModelResponseReceived)
    ]
    assert steps == [1, 2]
    assert responses == [1, 2]
    assert [event.sequence for event in observed] == list(
        range(1, len(observed) + 1)
    )
    assert isinstance(observed[-1], RunCompleted)
```

`ModelResponseReceived.response` 是完整对象，不增加 content delta 或部分 assistant Message。

- [x] **Step 3: 运行两个测试并确认 RED**

Run: `uv run pytest tests/unit/test_agent.py -k "direct_answer_emits or each_real_model_response" -q`

Expected: FAIL；现有 `Agent` 不接受 `events` 和 `id_factory`，尚不能产生事件。

- [x] **Step 4: 注入 Dispatcher 与确定性 ID**

在 `agent.py` 增加：

```python
import uuid

from coding_agent.events import (
    AgentEvent,
    EventDispatcher,
    ModelResponseReceived,
    RunCompleted,
    RunStarted,
    StepStarted,
)


def _new_id() -> str:
    return uuid.uuid4().hex
```

构造器尾部参数和赋值固定为：

```python
        clock: Callable[[], float] = time.monotonic,
        events: EventDispatcher | None = None,
        id_factory: Callable[[], str] = _new_id,
    ) -> None:
        self._model = model
        self._tools = tools
        self._environment = environment
        self._config = config
        self._clock = clock
        self._events = events
        self._id_factory = id_factory
```

在空任务校验之后、读取 `started` 之前加入：

```python
        run_id = self._id_factory()
        turn_id = self._id_factory()
        sequence = 0

        def next_sequence() -> int:
            nonlocal sequence
            sequence += 1
            return sequence

        def publish(event: AgentEvent) -> None:
            if self._events is not None:
                self._events.emit(event)

        publish(
            RunStarted(
                run_id=run_id,
                turn_id=turn_id,
                sequence=next_sequence(),
                task=task,
            )
        )
```

本任务只实现成功事实，暂不添加异常捕获；失败与取消在 Task 4 先写红灯测试再补齐。

- [x] **Step 5: 在现有限额和模型调用边界发布 Step 与响应**

两个限额检查保持原位置。检查之后、`await self._model.complete()` 之前插入：

```python
            publish(
                StepStarted(
                    run_id=run_id,
                    turn_id=turn_id,
                    sequence=next_sequence(),
                    step=steps + 1,
                )
            )
```

`steps += 1` 和 assistant 消息追加之后插入：

```python
            publish(
                ModelResponseReceived(
                    run_id=run_id,
                    turn_id=turn_id,
                    sequence=next_sequence(),
                    step=steps,
                    response=response,
                )
            )
```

普通非空最终回答的 `return AgentResult(...)` 之前插入：

```python
                    publish(
                        RunCompleted(
                            run_id=run_id,
                            turn_id=turn_id,
                            sequence=next_sequence(),
                            answer=response.content,
                            steps=steps,
                        )
                    )
```

终止工具的 `RunCompleted` 与工具事件在 Task 3 一并实现，本任务先让直接回答和空响应恢复路径变绿。

- [x] **Step 6: 运行目标测试与既有 Agent 回归**

Run: `uv run pytest tests/unit/test_agent.py -k "direct_answer_emits or each_real_model_response" -q`

Expected: 2 项通过，序号和 Step 编号准确。

Run: `uv run pytest tests/unit/test_agent.py -q`

Expected: 除终止工具尚未发布 `RunCompleted` 但尚无对应新断言外，全部既有测试通过；无 Dispatcher 的旧调用方式不变。

- [x] **Step 7: 静态检查与检查点**

Run: `uv run ruff check src/coding_agent/agent.py tests/unit/test_agent.py`

Expected: 通过。

仅当用户已明确授权 Git 提交时执行：

```bash
git add src/coding_agent/agent.py tests/unit/test_agent.py docs/superpowers/plans/2026-12-04-chapter-11-event-protocol.md
git commit -m "Emit run step and model response events"
```

未获授权时只运行 `git diff --check`。

---

## Task 3: 关联工具调用、结果与 finish 终态

**Files:**
- Modify: `src/coding_agent/agent.py`
- Modify: `tests/unit/test_agent.py`

**Interfaces:**
- Consumes: 顺序 ToolCall、ToolResult、`final_answer` 和 `invalid_finish`。
- Produces: 工具开始／结果关联、终止工具完成事件；不改变消息和调用次数。

- [x] **Step 1: 写多工具顺序与结果关联失败测试**

在事件导入中加入 `ToolCallStarted`、`ToolResultReceived`，新增：

```python
def test_tool_events_follow_execution_order_and_keep_call_ids() -> None:
    model = FakeModel(
        [
            tool_response(shell_call("first", "a"), shell_call("second", "b")),
            response("两个命令完成"),
        ]
    )
    executor = StubExecutor([success("one"), success("two")])
    agent, observed = observed_agent(model, executor)

    result = asyncio.run(agent.run("依次执行"))

    assert result.answer == "两个命令完成"
    assert [type(event) for event in observed] == [
        RunStarted,
        StepStarted,
        ModelResponseReceived,
        ToolCallStarted,
        ToolResultReceived,
        ToolCallStarted,
        ToolResultReceived,
        StepStarted,
        ModelResponseReceived,
        RunCompleted,
    ]
    starts = [event for event in observed if isinstance(event, ToolCallStarted)]
    results = [event for event in observed if isinstance(event, ToolResultReceived)]
    assert [event.call.id for event in starts] == ["a", "b"]
    assert [event.call_id for event in results] == ["a", "b"]
    assert [event.step for event in starts + results] == [1, 1, 1, 1]
    assert all(not event.result.is_error for event in results)
    assert [event.sequence for event in observed] == list(range(1, 11))
```

另加未知工具结果测试，证明“没有进入 Executor”不等于“没有结果事件”：

```python
def test_unknown_tool_still_emits_structured_result() -> None:
    model = FakeModel(
        [
            tool_response(ToolCall(id="x", name="missing", arguments="{}")),
            response("已报告未知工具"),
        ]
    )
    agent, observed = observed_agent(model, StubExecutor())

    asyncio.run(agent.run("未知工具"))

    result_events = [
        event for event in observed if isinstance(event, ToolResultReceived)
    ]
    assert len(result_events) == 1
    assert result_events[0].call_id == "x"
    assert result_events[0].result.is_error
    assert "未知工具" in result_events[0].result.content
```

- [x] **Step 2: 给终止工具和 invalid_finish 测试增加事件断言**

保留现有两个 finish 测试的全部旧断言，为 Agent 注入 Dispatcher 和固定 ID。单工具终止额外断言：

```python
    result_index = next(
        index
        for index, event in enumerate(observed)
        if isinstance(event, ToolResultReceived)
    )
    completed_index = next(
        index
        for index, event in enumerate(observed)
        if isinstance(event, RunCompleted)
    )
    assert result_index < completed_index
    assert observed[result_index].call_id == "finish-call"
    assert observed[result_index].result.content == '{"status":"done"}'
    assert observed[completed_index].answer == "修复完成"
    assert len(model.requests) == 1
```

混合工具响应额外找到 `call_id == "finish-call"` 的 `ToolResultReceived`，断言：

```python
    assert finish_event.result.is_error
    error = json.loads(finish_event.result.content)["error"]
    assert error["type"] == "invalid_finish"
    assert isinstance(observed[-1], RunCompleted)
```

- [x] **Step 3: 运行工具事件测试并确认 RED**

Run: `uv run pytest tests/unit/test_agent.py -k "tool_events or unknown_tool_still or terminal_tool" -q`

Expected: 新事件断言失败；现有工具行为和结果消息仍正确。

- [x] **Step 4: 在 dispatch 前发布调用事实**

导入 `ToolCallStarted` 和 `ToolResultReceived`。在每个工具的时间检查之后、`await self._tools.dispatch()` 之前插入：

```python
                publish(
                    ToolCallStarted(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=next_sequence(),
                        step=steps,
                        call=call,
                    )
                )
```

时间预算耗尽的调用不会得到 `ToolCallStarted`，因为 dispatch 从未准备开始。

- [x] **Step 5: 先确定最终结果，再发布结果和完成事件**

把现有 `for call in response.tool_calls` 中从 `result = await ...` 到循环结束的逻辑替换为以下完整块，保留上方时间检查和 `ToolCallStarted`：

```python
                result = await self._tools.dispatch(
                    call,
                    context=ToolContext(
                        timeout=min(self._config.command_timeout, remaining)
                    ),
                )
                terminal = (
                    result.final_answer is not None
                    and len(response.tool_calls) == 1
                )
                if result.final_answer is not None and not terminal:
                    result = ToolResult(
                        content=json.dumps(
                            {
                                "error": {
                                    "type": "invalid_finish",
                                    "message": (
                                        "完成工具必须独占一次模型响应；"
                                        "请先处理其他工具结果，再单独调用完成工具。"
                                    ),
                                }
                            },
                            ensure_ascii=False,
                        ),
                        is_error=True,
                    )
                messages.append(
                    Message(
                        role="tool",
                        content=result.content,
                        tool_call_id=call.id,
                    )
                )
                publish(
                    ToolResultReceived(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=next_sequence(),
                        step=steps,
                        call_id=call.id,
                        result=result,
                    )
                )
                if terminal:
                    publish(
                        RunCompleted(
                            run_id=run_id,
                            turn_id=turn_id,
                            sequence=next_sequence(),
                            answer=result.final_answer,
                            steps=steps,
                        )
                    )
                    return AgentResult(
                        answer=result.final_answer,
                        steps=steps,
                        messages=tuple(messages),
                    )
                step_failed = step_failed or result.is_error
```

类型收窄方面，`terminal == True` 已保证 `final_answer` 不是 `None`；若 Ruff 或后续类型检查需要更显式表达，可把完成分支条件改为 `if result.final_answer is not None and terminal:`，不得用空字符串替代真实答案。

- [x] **Step 6: 运行工具与完整 Agent 回归**

Run: `uv run pytest tests/unit/test_agent.py -k "tool_events or unknown_tool_still or terminal_tool" -q`

Expected: 目标测试通过；finish 没有额外模型调用，混合终止结果为 `invalid_finish`。

Run: `uv run pytest tests/unit/test_agent.py -q`

Expected: 全部通过，既有消息角色、tool_call_id、命令顺序与错误限制不回归。

- [x] **Step 7: 静态检查与检查点**

Run: `uv run ruff check src/coding_agent/agent.py tests/unit/test_agent.py`

Expected: 通过。

仅当用户已明确授权 Git 提交时执行：

```bash
git add src/coding_agent/agent.py tests/unit/test_agent.py docs/superpowers/plans/2026-12-04-chapter-11-event-protocol.md
git commit -m "Correlate tool events and terminal results"
```

未获授权时只运行 `git diff --check`。

---

## Task 4: 补齐失败、取消、多消费者与无监听器边界

**Files:**
- Modify: `src/coding_agent/agent.py`
- Modify: `tests/unit/test_agent.py`

**Interfaces:**
- Consumes: ModelError、运行限制、CancelledError 和同步 Dispatcher。
- Produces: 互斥终态、当前 Step 取消位置、多个消费者的相同事实，以及订阅者异常原样传播。

- [x] **Step 1: 写普通失败终态测试**

导入 `RunFailed`，新增：

```python
def test_model_failure_emits_run_failed_and_reraises_same_error() -> None:
    error = ModelError("offline")
    agent, observed = observed_agent(FakeModel([error]), StubExecutor())

    with pytest.raises(ModelError) as caught:
        asyncio.run(agent.run("网络失败"))

    assert caught.value is error
    assert [type(event) for event in observed] == [
        RunStarted,
        StepStarted,
        RunFailed,
    ]
    assert observed[-1].error_type == "ModelError"
    assert observed[-1].message == "offline"


def test_step_limit_fails_without_starting_extra_step() -> None:
    model = FakeModel([tool_response(shell_call("pwd"))])
    agent, observed = observed_agent(
        model,
        StubExecutor([success()]),
        max_steps=1,
    )

    with pytest.raises(StepLimitExceeded):
        asyncio.run(agent.run("需要另一步"))

    assert [event.step for event in observed if isinstance(event, StepStarted)] == [1]
    assert isinstance(observed[-1], RunFailed)
    assert observed[-1].error_type == "StepLimitExceeded"
    assert not isinstance(observed[-1], RunCompleted)


def test_time_limit_before_model_has_no_step_started() -> None:
    ticks = iter([0.0, 121.0])
    model = FakeModel([response("不应调用")])
    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    ids = iter(["run-test", "turn-test"])
    agent = Agent(
        model=model,
        tools=registry_for(StubExecutor()),
        environment="test",
        config=config(),
        clock=lambda: next(ticks),
        events=dispatcher,
        id_factory=lambda: next(ids),
    )

    with pytest.raises(TimeLimitExceeded):
        asyncio.run(agent.run("超时"))

    assert [type(event) for event in observed] == [RunStarted, RunFailed]
    assert model.requests == []
```

- [x] **Step 2: 扩展模型与工具取消测试**

保留现有两个取消测试的等待、清理和模型调用次数断言，并为 Agent 接入事件记录。模型阶段取消新增：

```python
        assert [type(event) for event in observed] == [
            RunStarted,
            StepStarted,
            RunCancelled,
        ]
        assert observed[-1].step == 1
        assert len(model.requests) == 1
```

工具阶段取消新增：

```python
        assert [type(event) for event in observed] == [
            RunStarted,
            StepStarted,
            ModelResponseReceived,
            ToolCallStarted,
            RunCancelled,
        ]
        assert observed[-1].step == 1
        assert not any(isinstance(event, ToolResultReceived) for event in observed)
        assert cleaned.is_set()
        assert len(model.requests) == 1
```

需要在事件导入中加入 `RunCancelled`。不得为了得到结果事件而在工具 `finally` 中伪造 `ToolResult`。

- [x] **Step 3: 写多消费者和订阅者异常边界测试**

```python
def test_multiple_listeners_observe_the_same_ordered_facts() -> None:
    dispatcher = EventDispatcher()
    first: list[AgentEvent] = []
    second: list[AgentEvent] = []
    dispatcher.subscribe(first.append)
    dispatcher.subscribe(second.append)
    ids = iter(["run-test", "turn-test"])
    agent = Agent(
        model=FakeModel([response("完成")]),
        tools=registry_for(StubExecutor()),
        environment="test",
        config=config(),
        events=dispatcher,
        id_factory=lambda: next(ids),
    )

    asyncio.run(agent.run("回答问题"))

    assert first == second
    assert len(first) == 4
    assert all(left is right for left, right in zip(first, second, strict=True))


def test_listener_error_is_not_relabelled_as_run_failure() -> None:
    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    error = RuntimeError("broken observer")

    def broken(event: AgentEvent) -> None:
        raise error

    dispatcher.subscribe(broken)
    agent = Agent(
        model=FakeModel([response("不应调用")]),
        tools=registry_for(StubExecutor()),
        environment="test",
        config=config(),
        events=dispatcher,
        id_factory=iter(["run-test", "turn-test"]).__next__,
    )

    with pytest.raises(RuntimeError) as caught:
        asyncio.run(agent.run("回答问题"))

    assert caught.value is error
    assert [type(event) for event in observed] == [RunStarted]
    assert not any(isinstance(event, RunFailed) for event in observed)
```

另保留一个完全不传 `events` 的直接回答旧测试，验证默认 CLI 所走路径不需要 Dispatcher。

- [x] **Step 4: 运行失败与取消目标测试并确认 RED**

Run: `uv run pytest tests/unit/test_agent.py -k "run_failed or step_limit_fails or time_limit_before_model or cancellation_during or multiple_listeners or listener_error" -q`

Expected: 失败与取消终态相关断言 RED；多消费者成功路径可通过；订阅者异常测试用于固定 Task 4 不得误发 `RunFailed` 的边界。

- [x] **Step 5: 用运行级边界发布互斥终态**

导入 `RunCancelled`、`RunFailed`。在 `run()` 的 `publish()` 中增加订阅者异常标记，异常必须原样抛出：

```python
        observer_failed = False

        def publish(event: AgentEvent) -> None:
            nonlocal observer_failed
            if self._events is None:
                return
            try:
                self._events.emit(event)
            except BaseException:
                observer_failed = True
                raise
```

在 `publish(RunStarted(...))` 前定义 `active_step: int | None = None`。把从 `RunStarted` 发布到 `while True` 主循环结束的完整区域放进同一个 `try`，其结构如下；内部 Task 2–3 的事件代码和既有业务逻辑全部保留：

```python
        active_step: int | None = None
        try:
            publish(
                RunStarted(
                    run_id=run_id,
                    turn_id=turn_id,
                    sequence=next_sequence(),
                    task=task,
                )
            )
            while True:
                if steps >= self._config.max_steps:
                    raise StepLimitExceeded(
                        f"已达到最大步数限制: {self._config.max_steps} 步"
                    )
                if self._remaining(started) <= 0:
                    raise TimeLimitExceeded("Agent 已达到总时间限制")

                active_step = steps + 1
                publish(
                    StepStarted(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=next_sequence(),
                        step=active_step,
                    )
                )
                response = await self._model.complete(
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
                publish(
                    ModelResponseReceived(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=next_sequence(),
                        step=steps,
                        response=response,
                    )
                )

                if not response.tool_calls:
                    if response.content.strip():
                        active_step = None
                        publish(
                            RunCompleted(
                                run_id=run_id,
                                turn_id=turn_id,
                                sequence=next_sequence(),
                                answer=response.content,
                                steps=steps,
                            )
                        )
                        return AgentResult(
                            answer=response.content,
                            steps=steps,
                            messages=tuple(messages),
                        )
                    consecutive_errors += 1
                    if consecutive_errors >= self._config.max_consecutive_errors:
                        raise ConsecutiveErrorLimitExceeded(
                            "模型响应达到连续错误限制"
                        )
                    messages.append(
                        Message(role="user", content=_EMPTY_RESPONSE_FEEDBACK)
                    )
                    active_step = None
                    continue

                step_failed = False
                for call in response.tool_calls:
                    remaining = self._remaining(started)
                    if remaining <= 0:
                        raise TimeLimitExceeded("Agent 在工具执行前达到时间限制")
                    publish(
                        ToolCallStarted(
                            run_id=run_id,
                            turn_id=turn_id,
                            sequence=next_sequence(),
                            step=steps,
                            call=call,
                        )
                    )
                    result = await self._tools.dispatch(
                        call,
                        context=ToolContext(
                            timeout=min(self._config.command_timeout, remaining)
                        ),
                    )
                    terminal = (
                        result.final_answer is not None
                        and len(response.tool_calls) == 1
                    )
                    if result.final_answer is not None and not terminal:
                        result = ToolResult(
                            content=json.dumps(
                                {
                                    "error": {
                                        "type": "invalid_finish",
                                        "message": (
                                            "完成工具必须独占一次模型响应；"
                                            "请先处理其他工具结果，再单独调用完成工具。"
                                        ),
                                    }
                                },
                                ensure_ascii=False,
                            ),
                            is_error=True,
                        )
                    messages.append(
                        Message(
                            role="tool",
                            content=result.content,
                            tool_call_id=call.id,
                        )
                    )
                    publish(
                        ToolResultReceived(
                            run_id=run_id,
                            turn_id=turn_id,
                            sequence=next_sequence(),
                            step=steps,
                            call_id=call.id,
                            result=result,
                        )
                    )
                    if terminal:
                        active_step = None
                        publish(
                            RunCompleted(
                                run_id=run_id,
                                turn_id=turn_id,
                                sequence=next_sequence(),
                                answer=result.final_answer,
                                steps=steps,
                            )
                        )
                        return AgentResult(
                            answer=result.final_answer,
                            steps=steps,
                            messages=tuple(messages),
                        )
                    step_failed = step_failed or result.is_error

                if step_failed:
                    consecutive_errors += 1
                    if consecutive_errors >= self._config.max_consecutive_errors:
                        raise ConsecutiveErrorLimitExceeded(
                            "工具或响应达到连续错误限制"
                        )
                else:
                    consecutive_errors = 0
                active_step = None
        except asyncio.CancelledError:
            if not observer_failed:
                publish(
                    RunCancelled(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=next_sequence(),
                        step=active_step,
                    )
                )
            raise
        except Exception as exc:
            if not observer_failed:
                publish(
                    RunFailed(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=next_sequence(),
                        error_type=type(exc).__name__,
                        message=str(exc),
                    )
                )
            raise
```

这里 `observer_failed` 只用于识别同步订阅者已经抛出的控制流，避免把观察者编程错误再次标记成 Agent 运行失败或取消。它不重试、不隔离也不吞掉订阅者异常。正常 Core 异常仍由两个 `except` 发布对应终态并裸 `raise`。

- [x] **Step 6: 运行目标测试与完整 Core 回归**

Run: `uv run pytest tests/unit/test_agent.py -k "run_failed or step_limit_fails or time_limit_before_model or cancellation_during or multiple_listeners or listener_error" -q`

Expected: 目标测试全部通过；失败与取消互斥，工具取消没有结果事件，订阅者原始异常对象不变。

Run: `uv run pytest tests/unit/test_agent.py tests/unit/test_events.py -q`

Expected: 全部通过；直接回答、恢复、顺序多工具、未知工具、非法参数、finish、运行限制与取消均无回归。

Run: `uv run pytest -m "not live"`

Expected: 全部离线测试通过；Windows 无符号链接权限导致的既有跳过按实际输出记录，真实模型测试仍被取消选择，不运行网络请求。

- [x] **Step 7: 静态检查与检查点**

Run: `uv run ruff check src/coding_agent tests`

Expected: 通过。

仅当用户已明确授权 Git 提交时执行：

```bash
git add src/coding_agent/agent.py tests/unit/test_agent.py docs/superpowers/plans/2026-12-04-chapter-11-event-protocol.md
git commit -m "Complete agent event failure and cancellation states"
```

未获授权时只运行 `git diff --check`。

---

## Task 5: 写作第 11 章、配图与同步项目文档

**Files:**
- Create: `book/foundations/11-event-protocol.md`
- Create: `book/assets/images/chapter-11/events-message-separation.svg`
- Create: `book/assets/images/chapter-11/run-turn-step-events.svg`
- Modify: `book/index.md`
- Modify: `book/roadmap.md`
- Modify: `zensical.toml`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/plans/2026-12-04-chapter-11-event-protocol.md`

- [x] **Step 1: 按真实实现撰写章节**

正文标题为“第 11 章：事件协议——分离运行事实与模型消息”，开头明确本章只增加同步内存事件，CLI 外观不变。章节依次包含：

1. **学习目标**：区分事件与消息、Run／Turn／Step，定义八类事件，使用 Dispatcher 订阅，解释失败与取消终态。
2. **前置知识**：异步 `Agent.run()`、完整 `ModelResponse`、顺序工具、finish 和取消。
3. **故障或需求演示**：两个调用者都关心一次运行时，如果只能靠终端输出或解析模型消息，就无法可靠区分模型重试、真实 Step、工具开始、工具结果和取消；字符串 scraping 不是 Core 协议。
4. **原理一：事件与消息分离**：用表格比较消费者、内容、生命周期和是否进入 `ModelRequest.messages`。说明 `RunCompleted` 与最终 assistant／tool 消息相关但不是同一对象。
5. **原理二：Run／Turn／Step**：当前一次 `run()` 暂时对应一个 Run 和一个 Turn，但 ID 分开；Step 是一次真实模型响应及其顺序工具执行，模型内部重试不增加 Step。
6. **实现一：类型化事件**：展示 `Event`、`StepEvent`、判别联合和关键载荷，不用任意字典 payload 代替所有事件。
7. **实现二：同步 Dispatcher**：展示订阅、幂等退订、快照和监听器异常传播；明确没有队列、后台任务和慢消费者保证。
8. **实现三：接入 Agent**：展示直接回答与两工具运行的真实事件顺序，解释 ID 注入如何让测试确定。
9. **实现四：终态与取消**：成功、普通失败、取消互斥；工具取消没有结果事件；订阅者异常不重新分类。
10. **测试**：列出实际新增测试和实际运行命令，结果在运行后填写。
11. **对照实验**：读者退订第二个消费者后再次运行，观察只有第一个列表增长；再让监听器抛出固定 RuntimeError，观察原异常传播且模型不被误调用。
12. **常见错误**：把事件塞入模型消息、把模型重试当 Step、取消时伪造工具结果、把内存事件当成已脱敏日志、把 Dispatcher 当成持久化。
13. **练习**：为本地诊断消费者统计工具次数；设计一个只读摘要视图但不修改 Core 消息；思考为何第 12 章仍需独立定义序列化与恢复，而非直接写 Python 对象。
14. **开源源码阅读**：核对下述固定提交和术语差异。
15. **本章小结与检查点**：只勾选已经实现和实际验证的项目；真实模型、CI、Pages 未执行时明确写“未验证”。

正文至少使用 `!!! tip`、`!!! warning` 和 `!!! note` 各一次，分别解释同步广播的简单性、事件内容未脱敏、当前 Turn 与 Run 的临时一一对应关系。代码示例必须与最终 `events.py` 和 `agent.py` 一致，不展示未实现的流式接口。

- [x] **Step 2: 绘制两张原创 SVG**

`events-message-separation.svg` 使用浅色背景、深色文字、统一圆角与箭头，分为左右两条数据流：左侧 Core 产生带 Run／Turn／sequence 的事件，进入两个不同消费者；右侧 `ModelRequest.messages` 只包含 system／user／assistant／tool 消息并进入 Model。中间用明确禁止箭头表示“事件不直接追加进模型消息”。

`run-turn-step-events.svg` 展示一个 Run 和一个 Turn 的独立 ID 容器，内部两个 Step；第二步前不额外画“模型重试 Step”。下方给出直接回答的四事件最小序列，以及工具取消时 `ToolCallStarted → RunCancelled` 的缺口语义。

两张图使用 UTF-8、XML 合法文本、足够对比度和不依赖外部字体的 font-family 回退。不得使用外部图片、脚本、远程引用或未经核实的项目 Logo。正文相对链接为：

```markdown
![运行事件与模型消息是两条不同的数据流](../assets/images/chapter-11/events-message-separation.svg)

![Run、Turn、Step 与事件顺序](../assets/images/chapter-11/run-turn-step-events.svg)
```

- [x] **Step 3: 写入固定源码阅读地图**

正文使用以下固定提交，不把参考项目术语或能力描述成本仓库已有实现：

- Pi：`earendil-works/pi@71474f5dd97855eb6a53e397514f72259a97754c` 的 `packages/agent/src/agent-loop.ts` 与 `types.ts`。源码事实：`AgentEventSink = (event: AgentEvent) => Promise | void`，`agentLoop()` 返回 `EventStream` 并通过 `emit` 发布事件；事件包括 `agent_start/end`、`turn_start/end`、`message_start/update/end`、`tool_execution_start/update/end`，`message_update` 用于 assistant 流式更新，完整消息有 `message_end`。术语差异：该版本 Pi 把“一次 assistant 响应及工具结果”称为 turn，与本书总体设计的用户交互 Turn 不同，不能照搬。
- Kimi Code：`MoonshotAI/kimi-code@8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d` 的 `packages/agent-core-v2/src/events.ts` 与 `agent/loop/turnEvents.ts`。源码事实：`AgentEvent` 是大联合类型，对外 `Event` 叠加 `agentId` 和 `sessionId`；`TurnStepStartedPayload` 含 `turnId`、`step` 和可选 `stepId`，`TurnStepCompletedPayload` 含用量、结束原因和延迟等观测字段，`TurnStepRetryingPayload` 含失败尝试、下次尝试和退避；`AssistantDelta` 与完整 Turn／Step 生命周期是不同事件类型。
- 本书设计决策：首版只采用完整响应事实，不复制 Pi 的异步 EventStream 或 Kimi Code 的 delta、重试、计时、schema 注册体系；这些能力须有后续章节的真实需求再引入。

固定源码链接：

```text
https://github.com/earendil-works/pi/tree/71474f5dd97855eb6a53e397514f72259a97754c/packages/agent/src
https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/events.ts
https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/loop/turnEvents.ts
```

- [x] **Step 4: 同步导航、路线和真实能力说明**

`zensical.toml` 在“第三部分：可恢复的持久内核（M3）”中加入：

```toml
    { "第 11 章：事件协议——分离运行事实与模型消息" = "foundations/11-event-protocol.md" },
```

`book/index.md` 把第 11 章移入第三部分可点击列表；“后续章节”改为第 12 章 JSONL 会话与断点恢复尚未开始。

`book/roadmap.md` 把第 11 章改为正文链接。当前进度只在实现、测试和构建实际通过后写“第 1–11 章已完成”；CI 和 Pages 未执行前不能写“已发布”。

`README.md` 当前能力增加：类型化内存事件、同步多消费者、Run／Turn／Step 关联、失败／取消互斥终态；章节列表加入第 11 章，下一章改为第 12 章。验证数字和发布状态必须来自本任务的真实命令输出。

`AGENTS.md` 当前阶段增加第 11 章事件边界、Dispatcher 语义和本计划路径；下一阶段只进入第 12 章，不提前创建会话实现。

`docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` 更新第三部分实际进度，保留第 12–16 章尚未实现的事实，不把事件协议完成等同于 M3 验收。

在本计划末尾追加“Implementation Record”，逐项记录实际新增文件、行为偏差、测试命令与输出、未验证项。书籍检查点和本计划复选框只能在对应步骤真实完成后勾选。

- [x] **Step 5: 运行完整默认测试与静态检查**

Run: `uv run pytest`

Expected: 默认全量通过；live 测试按现有保护默认跳过。记录实际通过、跳过数量，不套用第 10 章数字。

Run: `uv run ruff check .`

Expected: 通过。

Run: `uv run ruff format --check .`

Expected: 通过。若仅本章文件需要格式化，先运行针对本章 Python 文件的 `uv run ruff format <files>`，再重跑上述两项检查，不顺手格式化无关文件。

- [x] **Step 6: 验证两个 CLI 入口且无新增输出**

Run: `uv run coding-agent --help`

Expected: 通过；帮助中只有既有参数，没有事件或 stream-json 参数。

Run: `uv run python -m coding_agent --help`

Expected: 通过，输出与既有 CLI 契约一致。

若本机 console 入口仍被既有 `.pth` GBK 问题阻断，记录原始错误和“本机 console 未验证”，使用模块入口完成本机检查；不得把历史 CI 的 console 成功写成本次本机结果，也不在本章修改环境。

- [x] **Step 7: 构建并检查书籍产物**

优先运行：

```bash
uv run zensical build --clean
```

若本机入口仍受既有 `.pth` GBK 问题阻断，使用已验证的替代命令：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m zensical build --clean
```

Expected: 构建成功且无 Broken link。随后运行以下标准库检查：

```bash
.venv/Scripts/python.exe -S -c "from pathlib import Path; import xml.etree.ElementTree as ET; root=Path('site'); page=root/'foundations'/'11-event-protocol'/'index.html'; images=[root/'assets'/'images'/'chapter-11'/'events-message-separation.svg', root/'assets'/'images'/'chapter-11'/'run-turn-step-events.svg']; assert page.is_file(), page; [ET.parse(image) for image in images]; assert all(image.is_file() for image in images); print('chapter HTML and 2 SVG files verified')"
```

Expected: 输出 `chapter HTML and 2 SVG files verified`；第 11 章 HTML 存在，两张 SVG 均存在且 XML 可解析。

- [x] **Step 8: 最终范围与差异审查**

Run: `git diff --check`

Expected: 无空白错误。

Run: `git status --short`

Expected: 只出现本计划 File Map 中第 11 章相关文件；`site/`、`.venv/`、缓存、密钥和临时文件不进入版本控制。

人工逐项核对：

- 所有事件共同 ID 和序号一致，Step 编号只随真实模型响应增长。
- 无监听器时 `AgentResult`、CLI 和取消行为保持。
- 工具顺序、finish、invalid_finish、运行限制和 Shell 清理未改变。
- `Model.stream()`、delta、JSONL、session_id、parent_id、持久化、新 CLI 参数均未出现。
- 书籍事实、参考源码观察和本项目设计决策分开陈述。
- 检查点、测试数字、CI、Pages 和真实模型状态均与实际执行一致。

仅当用户已明确授权 Git 提交时执行：

```bash
git add src/coding_agent/events.py src/coding_agent/agent.py tests/unit/test_events.py tests/unit/test_agent.py book/foundations/11-event-protocol.md book/assets/images/chapter-11/events-message-separation.svg book/assets/images/chapter-11/run-turn-step-events.svg book/index.md book/roadmap.md zensical.toml README.md AGENTS.md docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md docs/superpowers/plans/2026-12-04-chapter-11-event-protocol.md
git commit -m "Add chapter 11 event protocol"
```

未获授权时停在已验证的工作树，不提交、不推送、不宣称发布。

---

## Execution Acceptance

实施完成必须同时具备以下可观察结果：

1. 两个不同监听器收到同一批有序事件，事件 ID 和序号可关联一次运行。
2. 直接回答、工具循环、终止工具、普通失败和取消均符合固定事件序列。
3. 事件与模型消息是不同类型；模型请求历史没有新增事件对象。
4. 默认无监听器和现有 CLI 行为不回归，全部默认离线测试与 Ruff 实际通过。
5. 第 11 章正文、导航和两张 SVG 构建成功，检查点只包含真实验证。
6. 第 12 章及以后能力没有提前落地；CI、Pages 和真实模型若未运行，明确保留为未验证。


---

## Implementation Record

实施日期：2026-12-04。所有计划任务已在当前会话内联完成，没有使用子代理。用户确认后，实现提交 `f403229299691b16740ec84558da6e5bee5c2590` 已推送到 `main`，CI、Pages 和线上内容均已核对。

### 实际交付

- 新增 `src/coding_agent/events.py`：共同事件字段、Step 字段、八类具体事件、判别联合与同步 `EventDispatcher`。
- 修改 `src/coding_agent/agent.py`：可选 Dispatcher、确定性 ID 工厂、运行序号、完整模型响应、工具与 finish 事件，以及失败／取消互斥终态。
- 新增 `tests/unit/test_events.py` 并扩展 `tests/unit/test_agent.py`：覆盖字段校验、顺序、退订、快照、多消费者、finish、运行限制、模型／工具取消和订阅者异常。
- 新增第 11 章正文与两张原创 SVG，更新书籍导航、路线、README、AGENTS 和章节路线设计。

### 实施偏差与修复

1. 本机 Python 3.12 的 4 项事件测试一致复现 slots 数据类继承中的零参数 `super()` `TypeError`。实现与计划代码均改为显式父类 `__post_init__()` 调用；`ToolResultReceived` 经过 `StepEvent`，其余直接子类经过 `Event`。
2. Ruff 要求把幂等退订中的 `try／except ValueError／pass` 改为 `contextlib.suppress(ValueError)`；已修改实现和计划示例。
3. 终止工具完成分支使用局部 `final_answer`，在 `result.final_answer is not None and terminal` 条件下收窄后再构造完成事件和结果。
4. 新 finish 与事件取消测试作为独立测试添加，原有第 9–10 章测试保留，形成双重回归；部分联合字段断言增加 `isinstance` 收窄。
5. 本机 `uv run` 入口仍被既有 `.pth` GBK 解码问题阻断。测试、Ruff、模块 CLI 和书籍构建使用既定的 `-S` 与 `PYTHONPATH` 替代方式执行，没有修改无关环境。

### 实际验证

- 事件模块：4 项通过。
- Run／Step／完整响应目标测试：2 项通过。
- 工具与 finish 目标测试：4 项通过。
- 失败、取消、多消费者与订阅者边界目标测试：7 项通过。
- Agent 与事件合计：39 项通过。
- 离线筛选：212 项通过、5 项跳过、2 项取消选择。
- 默认全量：212 项通过、7 项跳过；其中 2 项 live 测试由现有开关默认跳过，5 项 Workspace 测试因 Windows 符号链接权限跳过。
- `ruff check .`：通过。
- `ruff format --check .`：48 个文件均已格式化。
- `python -m coding_agent --help`：通过，未新增事件或 stream-json 参数。
- `coding-agent --help`：本机 console 入口仍受 `.pth` GBK 解码问题阻断，未验证。
- 书籍构建：完成并报告 `No issues found`。
- 第 11 章 HTML：存在；两张 SVG：存在且均通过 XML 解析。
- 真实模型：本章未验证。
- 实现提交：`f403229299691b16740ec84558da6e5bee5c2590`，已通过本机代理推送到 `origin/main`。
- CI 运行 `47155149207`：Ubuntu 第 1 次尝试全部通过；Windows 第 1 次仅 `tests/unit/test_executor.py::test_command_timeout_is_structured` 失败，日志显示 `taskkill` 后等待进程退出超过 5 秒，并有事件循环关闭警告。本机同一用例连续 10 次运行均通过；未修改无关执行器代码，只重跑失败的 Windows 作业，第 2 次尝试全部通过。
- Publish book 运行 `47155149058`：构建与 Pages 部署成功。
- 线上第 11 章 HTML：包含章节标题、两张配图和固定源码阅读内容；两张线上 SVG 均可访问且通过 XML 解析。
- 后续发布记录提交 `55af790` 的 CI 运行 `47157522765` 第 1 次尝试中，Windows 的 `test_timeout_kills_parent_and_child_and_returns_partial_output` 因执行器仅等待 0.2 秒、进程树尚未启动而失败；Ubuntu 和 Publish book 运行 `47157522646` 均成功。该测试的执行超时预算已改为 5 秒，使 `wait_for_tree()` 能先确认父子进程均已运行，再验证真实超时和清理；生产执行器未改动。目标用例本机 1 项通过，完整离线筛选仍为 212 项通过、5 项跳过、2 项取消选择，目标文件的 Ruff 静态与格式检查通过。
