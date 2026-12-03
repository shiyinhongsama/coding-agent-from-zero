# 第 11 章：事件协议——分离运行事实与模型消息

> **本章主线**：第 10 章让 Agent 可以被取消，但调用者仍然只能在 `Agent.run()` 结束后拿到一个 `AgentResult`。界面若想知道“模型正在等待”“哪个工具已经开始”“运行究竟失败还是被取消”，就只能解析终端文字或猜测模型消息。本章为 Core 增加一套类型化、可订阅的内存事件，让运行事实有了独立出口。

本章不会改变 CLI 的外观，也不会让模型看到更多历史。我们只做一件事：**让 Core 在执行过程中发布有序事实，让不同消费者观察同一份事实，同时让模型消息继续只服务模型调用。**

!!! note "本章地图"
    **结果黑盒 → 事件与消息分离 → Run／Turn／Step → 类型化事件 → 同步 Dispatcher → 工具与 finish 事件 → 失败／取消终态 → 多消费者验证**

**本章关键词**：运行事件、模型消息、`EventDispatcher`、`run_id`、`turn_id`、`sequence`、完整响应、判别联合、取消终态。

## 学习目标

完成本章后，你将能够：

1. 解释为什么运行事件不能直接等同于 `Message`。
2. 区分 Run、Turn 和 Step，并说明模型内部重试为什么不新增 Step。
3. 使用不可变数据类和类型联合定义事件，而不是传递一组含义模糊的字典。
4. 实现同步订阅、幂等退订和基于快照的事件广播。
5. 关联工具调用与结果，并正确表达成功、普通失败和主动取消。
6. 让多个消费者观察同一 Core，而不让 Core 依赖终端或其他具体界面。
7. 用 Fake Model 和可控取消测试事件顺序，而不是人工盯着终端猜状态。

## 前置知识

你需要已经完成第 1–10 章，并能读懂：

- `Agent.run()`、`Model.complete()` 和 `ToolRegistry.dispatch()` 的异步契约。
- `Message`、`ModelResponse`、`ToolCall` 和 `ToolResult` 的职责。
- 顺序多工具调用、`ToolResult.final_answer` 与 `invalid_finish`。
- `asyncio.CancelledError` 的传播，以及 Shell 取消后的资源清理。

本章不新增依赖，也不引入 `pytest-asyncio`。测试仍由普通同步函数包裹 `asyncio.run()`。

## 故障或需求演示：只有最终结果，外部看不见运行过程

第 10 章的调用方式仍然只有：

```python
result = await agent.run("阅读代码并修复失败测试")
print(result.answer)
```

假设运行持续了一分钟。调用者无法从 `AgentResult` 中知道：

- 当前是在等模型，还是已经在执行工具。
- 模型适配器重试了两次，还是 Agent 真的进入了第二步。
- 两个工具调用中，哪一个已经产生结果。
- 最后的停止是模型故障、步数超限，还是用户主动取消。

一种看似省事的办法是让 Core 直接打印日志，再让其他界面解析这些文字：

```text
正在调用模型……
正在调用工具……
```

这会把人读的文字变成机器协议。改一个标点、增加一处本地化或调整输出顺序，都可能让解析者失效。更重要的是，Core 从此依赖终端，违背了我们一直维护的依赖方向。

另一种办法是复用 `Message`。但 assistant 消息回答的是“模型说了什么”，不是“工具何时开始”；tool 消息回答的是“给模型反馈什么结果”，也不能表达“用户已经取消”。两者有交集，却不是同一种事实。

## 原理一：运行事件与模型消息是两条数据流

![运行事件与模型消息是两条不同的数据流](../assets/images/chapter-11/events-message-separation.svg)

*图 11-1　同一 Core 向事件消费者和模型提供不同的数据。关联事件使用 ID 与序号，不把事件对象追加进模型消息。*

| 维度 | 运行事件 | 模型消息 |
| --- | --- | --- |
| 主要消费者 | CLI、未来界面、本地诊断和自动化调用者 | 模型 |
| 回答的问题 | 执行中发生了什么 | 下一次模型调用看见什么 |
| 典型内容 | Step 开始、完整响应到达、工具开始、取消 | system、user、assistant、tool |
| 生命周期 | 一次运行中的有序事实 | 送入模型的线性上下文 |
| 是否进入 `ModelRequest.messages` | 否 | 是 |

`RunCompleted` 也不是 assistant 消息的别名。普通最终回答通常同时形成一条 assistant 消息和一个完成事件；但单个终止工具会先形成 tool 消息，再由 `RunCompleted` 携带 `final_answer`。事件描述运行终态，消息保留模型协议，两者相关但不重合。

!!! warning "内存事件不是脱敏日志"
    `RunStarted.task`、`ToolCall.call.arguments` 和 `ToolResult.result.content` 可能包含代码、路径、命令输出或用户秘密。本章没有序列化、脱敏或持久化。不要把事件列表直接当成可以安全上传的日志，更不要把它未经设计就写入会话文件。

## 原理二：Run、Turn 和 Step 不能混为一谈

本书沿用总体设计中的三个层级：

- **Run**：Core 的一次连续执行，有明确的成功、失败或取消终态。
- **Turn**：用户可感知的一次交互回合。未来的 steer、follow-up 和恢复会让它与 Run 呈现更丰富的关系。
- **Step**：一次完整模型响应，以及该响应触发的顺序工具执行。模型适配器内部网络重试仍属于同一次 `Model.complete()`，不新增 Step。

当前还没有自动恢复、steer 或 follow-up，所以一次 `Agent.run()` 暂时对应一个 Run 和一个 Turn。尽管如此，事件仍分别携带 `run_id` 和 `turn_id`，避免把当前的简单对应关系固化成永远相同的概念。

![Run、Turn、Step 与事件顺序](../assets/images/chapter-11/run-turn-step-events.svg)

*图 11-2　Run 与 Turn 暂时一一对应但 ID 独立；Step 只随真实模型响应增长，取消不伪造工具结果。*

所有事件还有 `sequence`。它从 1 开始，在一次运行内严格递增，回答“这些事实按什么顺序发生”。`step` 只回答“属于哪个逻辑步骤”，不会取代事件序号。

## 实现一：用不可变类型定义事件

新建 `src/coding_agent/events.py`。共同字段先放在一个基类中：

```python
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
```

Step 级事件增加正整数 `step`：

```python
@dataclass(frozen=True, slots=True)
class StepEvent(Event):
    step: int

    def __post_init__(self) -> None:
        # slots 数据类继承中显式调用父类，避免零参数 super() 的类替换问题。
        Event.__post_init__(self)
        if self.step < 1:
            raise ValueError("事件 step 必须大于 0")
```

!!! tip "为什么显式调用父类校验"
    本章在本机 Python 3.12 的测试中实际复现了 `slots=True` 数据类继承时零参数 `super()` 的 `TypeError`。数据类会为 slots 重新创建类，而零参数 `super()` 依赖原始类单元。这里显式调用 `Event.__post_init__(self)` 或 `StepEvent.__post_init__(self)`，修复的是父类校验入口，不改变公共事件结构。

八个具体事件分别表达不同事实：

```python
@dataclass(frozen=True, slots=True)
class RunStarted(Event):
    task: str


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


@dataclass(frozen=True, slots=True)
class RunCompleted(Event):
    answer: str
    steps: int


@dataclass(frozen=True, slots=True)
class RunFailed(Event):
    error_type: str
    message: str


@dataclass(frozen=True, slots=True)
class RunCancelled(Event):
    step: int | None = None
```

实际模块还为任务、答案、调用 ID 和运行步数提供必要校验。`RunFailed.message` 可以是空字符串，因为 Python 异常本身可能没有消息。

最后组成判别联合：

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
```

消费者可以用 `isinstance(event, ToolResultReceived)` 收窄类型。我们不使用 `{"type": "tool", "payload": ...}` 承载所有事件：字典适合将来的序列化边界，却不应取代当前的 Python 类型约束。

## 实现二：同步 Dispatcher 保持简单而明确

本章的事件总线只有订阅、退订和同步广播：

```python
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

这里有两个重要语义：

1. **按订阅顺序调用**。消费者之间没有后台调度或隐藏并行。
2. **使用快照**。本次广播中新增或删除监听器，不改变正在遍历的 `tuple(self._listeners)`；变化从下一次广播开始生效。

退订回调可以重复调用。监听器已经不存在时，`list.remove()` 产生的 `ValueError` 被局部抑制，这就是幂等退订。

!!! note "同步不等于异步主循环失效"
    `EventDispatcher.emit()` 只做普通函数调用，不创建 Task，也不等待慢消费者。模型和 Shell 的异步等待仍由第 10 章的实现负责。本章刻意不实现事件队列、背压、慢消费者隔离和后台发送；这些需要真实的吞吐量需求与独立设计。

监听器异常不在 Dispatcher 内吞掉。它是观察者代码的编程错误，应当原样暴露给调用者，而不是转换成模型反馈让 Agent 继续运行。

## 实现三：把事件放在既有事实发生点

`Agent` 新增两个可选注入点：

```python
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
) -> None:
    # 其余赋值保持原样。
    self._events = events
    self._id_factory = id_factory
```

生产环境的 `_new_id()` 返回 `uuid.uuid4().hex`。测试注入固定 ID 迭代器，避免断言依赖随机值。没有传入 `events` 时，原有 CLI 与调用者不需要任何修改。

每次运行建立局部序号与发布函数：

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
```

`RunStarted` 在任务校验后发布。`StepStarted` 必须位于步数和时间检查之后、模型调用之前：

```python
if steps >= self._config.max_steps:
    raise StepLimitExceeded(...)
if self._remaining(started) <= 0:
    raise TimeLimitExceeded(...)

publish(StepStarted(..., step=steps + 1))
response = await self._model.complete(...)
```

收到完整响应、追加 assistant 消息后，再发布：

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

这里没有 `message_update`、assistant delta 或 `Model.stream()`。事件携带的是完整 `ModelResponse`，与现有模型协议一致。

### 工具结果按调用 ID 关联

每次工具执行的时间检查通过后，先发布 `ToolCallStarted`，再 `await dispatch()`。拿到结果后，仍按原规则处理混合响应中的终止调用：

- 单个终止工具保留真实结果和 `final_answer`。
- 多工具响应中的终止结果被转换为 `invalid_finish`。
- 未知工具和非法参数同样具有结构化 `ToolResult`，因此也会发布结果事件。

随后追加 tool 消息，并发布携带最终结果的 `ToolResultReceived`。单个终止工具的事件顺序固定为：

```text
ToolCallStarted
→ ToolResultReceived
→ RunCompleted
→ 返回 AgentResult
```

事件没有引入额外模型调用，也没有改变 `AgentResult.messages`。

## 实现四：成功、失败和取消是互斥终态

正常结束发布 `RunCompleted`。普通 Core 异常发布 `RunFailed(error_type=type(exc).__name__, message=str(exc))`，然后裸 `raise` 保留原异常。

取消单独处理：

```python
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
```

`active_step` 在准备模型调用时设为当前 Step，在该 Step 的工具全部处理完或准备返回时清为 `None`。因此：

- 等待模型时被取消，得到 `RunCancelled(step=当前步骤)`。
- 等待工具时被取消，已经存在 `ToolCallStarted`，但没有 `ToolResultReceived`。
- 两个 Step 之间的边界被取消，可以使用 `step=None`。
- 取消不增加连续错误，也不触发额外模型请求。

### 订阅者异常为什么不写成 RunFailed

如果 `RunStarted` 的监听器抛出 `RuntimeError`，这不是模型失败，也不该再向同一个出错的广播系统发布 `RunFailed`。实现中的 `publish()` 在监听器抛出 `BaseException` 时设置 `observer_failed=True` 并原样抛出；外层终态处理据此跳过二次分类。

这不是异常隔离机制。它只做一件事：**避免把观察者的编程错误伪装成被观察系统的运行事实。**

## 测试：验证事实顺序，而不是只验证“能打印”

### Dispatcher 的四个基础行为

`tests/unit/test_events.py` 覆盖：

1. 空运行／轮次 ID、非正序号和非正 Step 被拒绝。
2. 监听器按订阅顺序收到事件。
3. 退订回调重复调用仍然安全。
4. 快照语义和原始监听器异常传播。

### Agent 的完整事件轨迹

一次直接回答必须得到：

```python
assert [type(event) for event in observed] == [
    RunStarted,
    StepStarted,
    ModelResponseReceived,
    RunCompleted,
]
assert [event.sequence for event in observed] == [1, 2, 3, 4]
```

两个顺序工具调用后回答，则必须在同一 Step 内得到：

```text
ToolCallStarted(a)
→ ToolResultReceived(a)
→ ToolCallStarted(b)
→ ToolResultReceived(b)
```

此外，测试还固定了以下边界：

- 空响应恢复后有两个真实 Step，不把反馈消息算作模型响应。
- 模型错误与步数限制产生 `RunFailed`，原异常对象继续抛出。
- 模型调用前已超时则没有 `StepStarted`。
- 模型与工具阶段取消分别产生正确的 `RunCancelled`。
- 两个监听器收到相等且逐对象相同的事件序列。
- 监听器错误不被重新标记为 `RunFailed`，模型不会被误调用。

本章首次运行事件模块测试时，4 项测试均暴露了 slots 继承中的零参数 `super()` 问题；显式父类调用修复后，4 项通过。随后直接回答与 Step 测试 2 项通过，工具与 finish 目标测试 4 项通过，失败／取消／多消费者目标测试 7 项通过。Agent 与事件测试合计 39 项通过。

全部离线筛选命令为：

```bash
uv run pytest -m "not live"
```

本机通过既定 `-S` 与 `PYTHONPATH` 方式绕过既有 `.pth` GBK 解码问题，实际结果为 **212 项通过、5 项跳过、2 项取消选择**。5 项跳过仍全部因为当前 Windows 用户缺少创建符号链接的权限；真实模型测试没有运行。

## 对照实验：让两个消费者真正分开

在直接回答测试中再订阅两个列表：

```python
first: list[AgentEvent] = []
second: list[AgentEvent] = []
unsubscribe_second = dispatcher.subscribe(second.append)
dispatcher.subscribe(first.append)
```

运行一次后，两个列表都应有 4 个事件。调用 `unsubscribe_second()`，使用同一个 Dispatcher 再运行一次；第二个列表不再增长，第一个列表继续接收新运行的事实。

然后添加一个固定抛出 `RuntimeError("broken observer")` 的监听器。观察三个结果：

1. 调用者拿到的是同一个 `RuntimeError` 对象。
2. 没有新增 `RunFailed` 或 `RunCancelled` 冒充运行终态。
3. 如果异常发生在 `RunStarted`，模型请求次数仍为 0。

这个实验说明：事件订阅不是装饰性日志，而是一条有明确错误边界的 Core 公共契约。

## 常见错误

### 把事件对象追加进模型消息

事件服务外部消费者，消息服务模型。把两者混在一起会让界面状态污染提示词，也会让未来持久化和压缩无法区分事实来源。

### 把每次 HTTP 重试都记成新 Step

重试发生在 `Model.complete()` 内部。只有 Agent 准备发起一次新的逻辑模型调用时才发布 `StepStarted`。

### 工具取消后补一个失败结果

主动取消没有完整工具终态。伪造结果可能污染模型上下文，甚至在未来被误当成命令验证证据。应保留 `ToolCallStarted → RunCancelled` 的缺口。

### 把同步 Dispatcher 当成持久会话

Dispatcher 只保存当前监听器，不保存事件历史，不提供重启恢复、写入锁或版本迁移。那些属于下一章及后续工作。

### 让 Core 根据消费者数量改变决策

消费者只观察事实。无论有没有监听器，工具顺序、运行限制、finish 和取消行为都必须相同。

## 练习

1. **本地统计器**：实现一个监听器，按 `ToolCallStarted.call.name` 统计工具调用次数，再用 `RunCompleted.steps` 输出摘要。不要修改 `AgentResult`。
2. **只读摘要视图**：把事件转换为不含任务原文和工具参数的本地状态摘要。思考为什么这个视图不能替代原始事实。
3. **取消轨迹**：分别取消模型等待和工具等待，画出事件序列，并解释两种轨迹中 `step` 的含义。
4. **持久化前置分析**：列出把 Python 事件写入 JSONL 前还缺少的协议版本、时间、序列化、原子写入和恢复决策。此练习只写分析，不提前实现下一章。

## 开源源码阅读

本章只阅读固定提交，区分源码事实、术语差异和本项目的设计选择。

### Pi：事件流与消息生命周期

阅读 `earendil-works/pi` 提交 `71474f5dd97855eb6a53e397514f72259a97754c` 的 `packages/agent/src/agent-loop.ts` 和 `types.ts`：[固定源码目录](https://github.com/earendil-works/pi/tree/71474f5dd97855eb6a53e397514f72259a97754c/packages/agent/src)。

可以观察到：

- `AgentEventSink = (event: AgentEvent) => Promise | void`。
- `agentLoop()` 返回 `EventStream`，内部通过 `emit` 发布事件。
- 事件包括 `agent_start/end`、`turn_start/end`、`message_start/update/end` 和 `tool_execution_start/update/end`。
- `message_update` 用于 assistant 流式更新，完整消息另有 `message_end`。

**术语差异**：该版本 Pi 把“一次 assistant 响应及其工具结果”称为 turn，与本书“用户可感知交互回合”的 Turn 不同。阅读其他 Agent 时，必须先核对术语，不能只比较事件名称。

### Kimi Code：完整生命周期与流式增量分型

阅读 `MoonshotAI/kimi-code` 提交 `8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d` 的 [events.ts](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/events.ts) 和 [turnEvents.ts](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/loop/turnEvents.ts)。

可以观察到：

- `AgentEvent` 是大型联合类型，对外 `Event` 叠加 `agentId` 和 `sessionId`。
- `TurnStepStartedPayload` 含 `turnId`、`step` 和可选 `stepId`。
- `TurnStepCompletedPayload` 可携带用量、结束原因和多种延迟指标。
- `TurnStepRetryingPayload` 明确记录失败尝试、下次尝试与退避。
- `AssistantDelta` 与 Turn／Step 生命周期是不同事件类型。

**本项目的设计选择**：首版只实现同步内存广播与完整响应事实，不复制 Pi 的异步 EventStream，也不复制 Kimi Code 的 delta、重试事件、计时指标或 schema 注册体系。不是这些能力没有价值，而是当前主线尚无对应调用者；后续章节应在真实需求出现时增量引入。

## 本章小结

现在 Core 不再只是一个最终答案黑盒。它通过八类不可变事件发布运行事实，使用 `run_id`、`turn_id` 和 `sequence` 建立关联，并以 `step` 表示逻辑模型步骤。同步 Dispatcher 支持多个消费者、顺序广播、幂等退订和快照语义。

事件与模型消息仍然分离；成功、失败和取消仍然遵守第 10 章的控制流。我们没有引入流式模型协议、持久化、权限或新的 CLI 参数。下一章才会处理 JSONL 会话与断点恢复。

## 本章检查点

- [x] 新增 `events.py`，提供八类不可变事件和共同字段校验。
- [x] Dispatcher 支持顺序订阅、幂等退订、快照广播和原始监听器异常传播。
- [x] Agent 发布 Run、Step、完整模型响应、工具调用与结果事件。
- [x] 单个终止工具先发布结果，再发布完成事件，不额外调用模型。
- [x] 普通失败和主动取消分别发布 `RunFailed` 与 `RunCancelled`，取消不伪造工具结果。
- [x] 两个消费者可以观察同一 Core，未传 Dispatcher 的旧调用方式保持可用。
- [x] Agent 与事件测试合计 39 项通过，全部离线筛选为 212 项通过、5 项跳过、2 项取消选择。
- [x] 默认全量测试为 212 项通过、7 项跳过；全仓 Ruff 静态与格式检查通过。
- [x] `python -m coding_agent --help` 通过，未新增事件或 stream-json 参数。
- [x] 书籍构建报告无问题，本章 HTML 和两张原创 SVG 均存在，SVG 均通过 XML 解析。
- [ ] 本机 console 入口仍受既有 `.pth` GBK 解码问题阻断，未验证。
- [ ] 真实模型：本章尚未验证。
- [x] 实现提交 `f403229` 的 CI 运行 `47155149207`：Ubuntu 第 1 次尝试通过；Windows 第 1 次在既有 Shell 超时用例的进程清理中失败，定位后仅重跑该作业，第 2 次尝试通过。
- [x] Publish book 运行 `47155149058` 成功，线上本章正文、固定源码链接和两张 SVG 均已核对，线上 SVG 均通过 XML 解析。
