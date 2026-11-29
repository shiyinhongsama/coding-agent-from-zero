# 第 3 章：最小 Agent 闭环与运行限制

> **本章主线**：把模型、动作协议和执行器连接为一个真正的 Agent 循环；用线性消息历史保存反馈，并为步数、总时间和连续错误设置明确预算。

前两章分别解决了“怎样得到模型响应”和“怎样执行一个动作”。本章要完成最关键的连接：**模型提出动作，环境返回观察，模型再基于完整历史决定下一步。**

一个循环并不等于一个可靠的 Agent。模型可能不断返回格式错误的文本，可能反复执行同一条失败命令，也可能永远认为“还需要再检查一次”。因此，本章除了连接组件，还要回答另一个同样重要的问题：**什么时候必须停止？**

!!! warning "先用 Fake Model 验证，不要直接运行不可信命令"
    本章的 `Agent` 会把 `command` 动作交给执行器，但它本身不提供权限审批，也不会把工作目录变成安全沙箱。当前只运行离线测试；下一章才会在 CLI 中加入显式 `--allow-shell` 授权。不要在真实项目中让模型无监督执行命令。

!!! note "本章地图"
    **初始历史 → 检查预算 → Model → Action → final 或 Executor → Observation → 更新历史与计数 → 下一轮**

    正常最终回答、协议错误恢复、命令失败、步数耗尽、时间耗尽和连续错误耗尽，都是循环的可测试出口。

!!! tip "阅读建议"
    第一遍先沿着图 3-3 追踪一条命令从模型到 Observation 再回模型的路径。第二遍重点检查三个计数器：`steps` 何时增加，`remaining` 何时计算，`consecutive_errors` 何时增加或清零。

**本章关键词**：Agent Loop、Step、线性消息历史、Fake Model、Stub Executor、单调时钟、步数限制、时间预算、连续错误恢复。

## 学习目标

完成本章后，你将能够：

1. 解释一次 Step 与一次 Shell 命令之间的区别。
2. 将 `Model`、`parse_action()` 和 `Executor` 组合成最小 Agent 闭环。
3. 用只追加的线性消息列表保存 Assistant 动作和 User Observation。
4. 将协议错误反馈给模型，并允许它在明确预算内恢复。
5. 区分可反馈的命令失败与应直接传播的模型、执行器异常。
6. 使用 `max_steps`、`max_seconds` 和 `max_consecutive_errors` 限制运行。
7. 用 `time.monotonic()` 和可注入时钟实现确定性的时间预算测试。
8. 解释为什么运行限制不等于权限控制、取消机制或安全沙箱。

## 前置知识

你需要已经完成前两章，并能读懂：

- `Model.complete(ModelRequest) -> ModelResponse`。
- `Message` 的 `system`、`user` 和 `assistant` 三种角色。
- `Action(kind="final" | "command")` 与 `ActionParseError`。
- `Executor.execute()`、`CommandResult` 和 `format_observation()`。
- Python 数据类、异常、列表与元组的基本语义。

本章仍使用同步代码。所有验收都可以离线完成，不需要真实模型、网络或 API Key。

## 故障或需求演示

把前两章的组件直接放进一个 `while True`，看起来就能得到 Agent：

```python
messages = [Message(role="user", content=task)]

while True:
    response = model.complete(
        ModelRequest(messages=tuple(messages), model="demo", max_tokens=2048)
    )
    messages.append(Message(role="assistant", content=response.content))
    action = parse_action(response.content)

    if action.kind == "final":
        return action.content

    result = executor.execute(action.content, timeout=20)
    messages.append(Message(role="user", content=format_observation(result)))
```

这段代码在理想路径上确实可能工作，但它没有定义以下行为：

- 模型连续返回未闭合 Bash 块时，是修复协议还是直接崩溃？
- 模型不断提出新命令时，最多允许多少次模型调用？
- 命令每次只运行 20 秒，但整个任务是否可能持续几个小时？
- 非零退出码已经通过 Observation 反馈，模型可以连续失败多少次？
- 模型服务已经通过适配器完成有限重试，外层是否应该再捕获并重试一次？
- 一次 Step 到底表示一次模型响应、一次命令，还是两者合起来？
- 最终回答之外，调用者能否拿到本次运行的消息历史用于测试和诊断？

如果这些问题没有明确答案，`while True` 就不是 Agent 内核，而是一段无法预测何时结束的循环。

!!! abstract "工程视角｜循环的核心是状态转移"
    Agent Loop 的价值不在于“重复调用模型”，而在于每次迭代之后，历史、步数、剩余时间和错误计数如何变化，以及这些变化会把运行带向哪个出口。

## 原理

### 一次 Step 以模型响应为计数单位

本章把一次 Step 理解为“一次模型请求，以及对这次响应的后续处理”。代码在成功收到模型响应后执行 `steps += 1`，因此：

- 最终回答消耗一个 Step。
- 命令响应消耗一个 Step；命令执行属于这个 Step 的后续处理。
- 协议错误也消耗一个 Step，即使没有启动子进程。
- 模型调用抛出异常时没有收到响应，不执行这次递增。

`steps` 不是命令数。一个 Step 最多执行一条命令，也可以只返回文本或产生协议反馈。

一次运行维护四项核心状态：

| 状态 | 初始值 | 作用 |
| --- | --- | --- |
| `messages` | system 与原始 user 任务 | 保存本轮线性对话及环境反馈 |
| `steps` | `0` | 记录已经完成的模型响应次数 |
| `started` | 运行开始时的单调时钟读数 | 计算整次运行的剩余时间 |
| `consecutive_errors` | `0` | 记录连续协议或命令恢复失败 |

最终回答返回 `AgentResult`；预算耗尽则抛出对应的 `AgentLimitError` 子类。两条路径都必须是调用者可以明确处理的结果。

### 历史只追加，下一轮才能理解上一轮

本章使用一个普通 Python 列表保存消息。每次模型响应都追加一条 `assistant` 消息；命令结果或协议错误则追加一条 `user` 消息。下一次 `ModelRequest` 使用 `tuple(messages)` 创建完整历史的快照。

![线性历史从 system 和 user 开始，依次追加 assistant 命令、user Observation 和 assistant 最终回答；第二次模型请求携带此前全部消息](../assets/images/chapter-03/message-history.svg)

*图 3-1　线性消息历史的增长。Observation 不是覆盖 Assistant 动作，而是作为新的事实追加到后面。*

这个顺序让模型同时看到：

1. 原始任务与系统协议。
2. 它此前提出了什么命令。
3. 环境实际返回了什么。
4. 如果发生协议错误，系统要求它怎样纠正。

!!! note "不可变消息不等于不可变列表"
    `Message` 是 frozen dataclass，防止已经创建的消息被修改；`messages` 列表本身仍然可以 `append()`。本章需要的就是这种组合：**历史记录不可改，历史序列可以追加。**

这只是单次 `run()` 内的线性历史，不是持久会话系统。进程退出后的恢复、会话树、压缩视图和上下文编辑都留到后续里程碑。

### 有些失败值得反馈，有些异常必须传播

Agent 不应该把所有异常都包装成“命令失败”，也不应该遇到任何错误都立即放弃。当前边界如下：

| 情况 | 是否进入下一轮历史 | 连续错误计数 | 原因 |
| --- | --- | --- | --- |
| `ActionParseError` | 是，追加协议反馈 | `+1` | 模型可能根据明确反馈修正输出 |
| 命令非零退出 | 是，追加 Observation | `+1` | 测试失败等结果是编码任务的重要信息 |
| 命令超时 | 是，追加 Observation | `+1` | 模型可以缩小命令或改变策略 |
| 成功命令 | 是，追加 Observation | 清零 | 环境已经给出一次有效进展 |
| 非空最终回答 | 不需要下一轮 | 不再使用 | 正常返回 `AgentResult` |
| `ModelError` | 否 | 不处理 | 模型适配器已经负责分类与有限重试 |
| `ExecutorError` | 否 | 不处理 | 执行器无法启动或管理进程，不是模型可读的正常观察 |

!!! danger "不要用 except Exception 吞掉基础设施故障"
    网络鉴权失败、Shell 无法启动和模型文本格式错误需要不同处理。宽泛捕获后继续循环，会把配置或执行环境故障伪装成“模型还没有恢复”，并浪费运行预算。

### 三类预算解决三个不同问题

![三列分别展示步数限制、总时间预算和连续错误限制的计数规则、停止位置与示例](../assets/images/chapter-03/run-limits.svg)

*图 3-2　三类运行限制。它们共同控制循环出口，但不能替代权限系统或安全隔离。*

- **步数限制**防止模型始终认为“还需要一步”。
- **总时间限制**防止许多有单独超时的调用累积成无限运行。
- **连续错误限制**防止模型在相同协议或失败命令中反复打转。

本章用 `time.monotonic()` 计算实际经过的时间。它适合测量间隔，不会受到系统墙上时钟回拨的影响。时钟通过 `clock` 参数注入，测试可以用预设数值推进时间，而不必真的等待两分钟。

总时间会在模型调用前和命令执行前检查。命令超时使用：

```python
timeout = min(command_timeout, remaining)
```

这样，一条命令不会获得超过整次运行剩余预算的时间。

!!! note "当前总时间预算不是硬取消"
    同步 `Model.complete()` 正在阻塞时，本章代码无法中途检查 `_remaining()`。模型网络调用自身的 HTTP 超时仍由 `httpx.Client` 负责；异步取消、流式事件和完整进程树清理由后续里程碑处理。

## 实现

### 1. 增加运行限制异常

在 `src/coding_agent/errors.py` 中加入：

```python
class AgentLimitError(AgentError):
    """An Agent safety limit stopped the run."""


class StepLimitExceeded(AgentLimitError):
    """The maximum number of model steps was reached."""


class TimeLimitExceeded(AgentLimitError):
    """The wall-clock budget was exhausted."""


class ConsecutiveErrorLimitExceeded(AgentLimitError):
    """The model did not recover within the consecutive-error budget."""
```

三种异常共享 `AgentLimitError`，调用者可以统一处理“预算耗尽”，也可以针对具体原因展示不同诊断。

这些异常不表示命令一定没有产生副作用。它们只说明 Agent 停止继续运行；已经执行的命令不会被自动撤销。

### 2. 声明依赖与最小协议提示词

新建 `src/coding_agent/agent.py`。导入模型、执行器和协议边界，不直接导入 `httpx` 或 `subprocess`：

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
```

系统提示词把动作协议与执行环境告诉模型：

````python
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
````

`environment` 来自 `Executor.description`，因此测试替身和真实 `ShellExecutor` 都可以描述自己的 OS、Shell 和工作区。

!!! warning "提示词不是权限边界"
    “只执行相关命令”只是给模型的行为指导，不能阻止危险命令。真正的授权、路径约束和沙箱必须由代码及外部执行环境提供。

### 3. 定义配置与返回结果

`AgentConfig` 集中声明本次运行的预算：

```python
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
```

所有预算必须为正数。把“不允许零或负数”放在配置对象中，比在循环里偶然遇到一个永不成立的比较更容易诊断。

返回结果同时包含最终答案、消耗的 Step 数和消息历史：

```python
@dataclass(frozen=True, slots=True)
class AgentResult:
    answer: str
    steps: int
    messages: tuple[Message, ...]
```

`messages` 使用元组，调用者得到的是本次运行的最终快照，不能意外向 Agent 内部列表继续追加内容。

### 4. 注入模型、执行器与时钟

```python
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
```

Agent 只依赖 `Model` 和 `Executor` 两个 Protocol。生产环境可以接入真实适配器与 `ShellExecutor`，测试则分别注入 Fake Model 和 Stub Executor。

`clock` 的默认值是函数本身，而不是 `time.monotonic()` 的一次调用结果。每次 `_remaining()` 都会重新读取当前时间。

### 5. 建立初始历史与运行状态

`run()` 首先拒绝空白任务，再建立初始状态：

```python
def run(self, task: str) -> AgentResult:
    if not task.strip():
        raise ValueError("task 不能为空")
    started = self._clock()
    messages = [
        Message(
            role="system",
            content=_SYSTEM_PROMPT.format(environment=self._executor.description),
        ),
        Message(role="user", content=task),
    ]
    steps = 0
    consecutive_errors = 0
```

此时还没有访问网络，也没有执行命令。`started` 只读取一次，后续所有剩余时间都以它为基准。

### 6. 在每次模型调用前检查预算

主循环先检查 Step，再计算剩余时间：

```python
while True:
    if steps >= self._config.max_steps:
        raise StepLimitExceeded(f"已达到最大步数限制: {self._config.max_steps} 步")
    remaining = self._remaining(started)
    if remaining <= 0:
        raise TimeLimitExceeded("Agent 已达到总时间限制")
```

然后发送完整历史，保存 Assistant 响应：

```python
    response = self._model.complete(
        ModelRequest(
            messages=tuple(messages),
            model=self._config.model,
            max_tokens=self._config.max_tokens,
        )
    )
    steps += 1
    messages.append(Message(role="assistant", content=response.content))
```

这里没有捕获 `ModelError`。第 1 章的适配器已经执行过有限重试；如果错误仍然到达 Agent，说明本次模型调用没有可用响应，继续循环也不会凭空修复它。

### 7. 将协议错误反馈给模型

只有 `ActionParseError` 进入恢复分支：

下面的代码仍位于上一步的 `while True` 内；代码块重复显示循环入口，帮助你确认缩进：

```python
while True:
    # ...前面已经保存 response，并增加 steps...
    try:
        action = parse_action(response.content)
    except ActionParseError as exc:
        consecutive_errors += 1
        if consecutive_errors >= self._config.max_consecutive_errors:
            raise ConsecutiveErrorLimitExceeded("模型响应达到连续错误限制") from exc
        messages.append(
            Message(
                role="user",
                content=_PROTOCOL_FEEDBACK.format(error=exc),
            )
        )
        continue
```

错误的 Assistant 响应仍保留在历史中，随后追加一条 User 协议反馈。模型下一轮既能看到自己哪里不合规，也能看到纠正要求。

`raise ... from exc` 保留原始解析异常作为异常链。达到上限时不再发送反馈，因为这次运行已经决定停止。

### 8. 最终回答是正常出口

```python
    if action.kind == "final":
        return AgentResult(
            answer=action.content,
            steps=steps,
            messages=tuple(messages),
        )
```

最终回答不会调用执行器。即使历史中存在失败命令，只要模型随后给出最终回答，本次运行就正常结束；连续错误计数不需要在返回前清零。

### 9. 执行命令并写回 Observation

命令执行前再次检查时间，因为模型调用可能已经消耗了大部分预算：

```python
    remaining = self._remaining(started)
    if remaining <= 0:
        raise TimeLimitExceeded("Agent 在命令执行前达到时间限制")
    result = self._executor.execute(
        action.content,
        timeout=min(self._config.command_timeout, remaining),
    )
    messages.append(Message(role="user", content=format_observation(result)))
```

无论命令成功、非零退出还是超时，只要执行器返回了 `CommandResult`，Observation 就先进入历史。随后才更新连续错误计数：

```python
    if result.timed_out or result.exit_code != 0:
        consecutive_errors += 1
        if consecutive_errors >= self._config.max_consecutive_errors:
            raise ConsecutiveErrorLimitExceeded("命令或协议达到连续错误限制")
    else:
        consecutive_errors = 0
```

成功命令清零的是“连续”失败，而不是删除历史中的失败 Observation。下一轮模型仍然可以看到完整过程。

### 10. 计算剩余时间

最后，在 `Agent` 类中加入：

```python
    def _remaining(self, started: float) -> float:
        elapsed = self._clock() - started
        return self._config.max_seconds - elapsed
```

这个方法故意保持很小。时间源、开始时间和总预算分离之后，测试可以精确控制“模型调用前还剩多少”“命令执行前还剩多少”。

![完整 Agent 循环：预算检查、模型调用、动作解析、最终返回、命令 Observation 和协议错误恢复形成带出口的闭环](../assets/images/chapter-03/agent-loop.svg)

*图 3-3　本章实现的完整闭环。每一次继续都回到预算检查；正常回答和限制异常都是明确出口。*

## 测试

### Fake Model 与 Stub Executor 各管一层

本章不访问 HTTP，也不启动 Shell。两个测试替身分别替代外部边界：

- **Fake Model** 按脚本返回 `ModelResponse` 或抛出异常，并记录每次 `ModelRequest`。
- **Stub Executor** 按脚本返回 `CommandResult`，记录实际收到的命令与 timeout。

这样，测试失败时可以区分：是消息编排错误、动作解析错误、预算计算错误，还是外部适配器本身的问题。

### 1. 准备 Stub Executor 与测试工厂

`tests/unit/test_agent.py` 先写入导入和执行器替身：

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
from coding_agent.messages import ModelResponse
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
```

与第 1 章的 Fake Model 一样，脚本耗尽时立即失败。静默返回一个默认 `CommandResult`，可能掩盖 Agent 多执行了一条命令的问题。

再准备三个小工厂：

```python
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
```

配置工厂只覆盖当前测试关心的预算，其余值保持稳定：

```python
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
```

### 2. 验证完整闭环与消息顺序

第一个场景让模型先请求 `pwd`，再根据 Observation 给出最终回答：

```python
def test_command_observation_then_final_answer() -> None:
    model = FakeModel([response("```bash\npwd\n```"), response("目录已查看。")])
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
```

断言不仅检查答案，还固定了以下行为：

- 两次模型响应计为两个 Step。
- 只执行一次命令。
- Assistant 动作和 User Observation 都保留在历史中。
- 第二次模型请求确实收到了退出码与 stdout。

### 3. 最终回答不能触发 Shell

```python
def test_final_answer_does_not_execute_shell() -> None:
    model = FakeModel([response("直接回答")])
    executor = StubExecutor()
    agent = Agent(model=model, executor=executor, config=config())

    result = agent.run("回答问题")

    assert result.answer == "直接回答"
    assert result.steps == 1
    assert executor.commands == []
```

`StubExecutor` 没有预置任何结果。如果实现错误地尝试执行命令，测试还会因“没有剩余结果”而失败。

### 4. 协议错误可以恢复，但连续失败必须停止

先让模型返回一个未闭合 Bash 块，再返回正常文本：

```python
def test_protocol_error_is_fed_back_and_can_recover() -> None:
    model = FakeModel([response("```bash\npwd"), response("恢复完成")])
    executor = StubExecutor()
    agent = Agent(model=model, executor=executor, config=config())

    result = agent.run("测试恢复")

    assert result.answer == "恢复完成"
    assert result.steps == 2
    assert "协议错误" in model.requests[1].messages[-1].content
```

这个场景证明：第一次错误没有执行命令，第二次请求收到了协议反馈，并且恢复过程消耗两个 Step。

再让模型连续返回两个空响应：

```python
def test_repeated_protocol_errors_hit_limit() -> None:
    model = FakeModel([response(""), response("")])
    agent = Agent(
        model=model,
        executor=StubExecutor(),
        config=config(max_consecutive_errors=2),
    )

    with pytest.raises(ConsecutiveErrorLimitExceeded, match="连续错误"):
        agent.run("无法恢复")
```

第二次错误达到上限，因此不会向 Fake Model 请求第三个响应。

### 5. 非零命令计入错误，成功命令将其清零

连续两条失败命令必须停止：

```python
def test_repeated_nonzero_commands_hit_limit() -> None:
    model = FakeModel(
        [response("```bash\nfalse\n```"), response("```bash\nfalse\n```")]
    )
    executor = StubExecutor([failure(), failure()])
    agent = Agent(model=model, executor=executor, config=config())

    with pytest.raises(ConsecutiveErrorLimitExceeded, match="连续错误"):
        agent.run("失败命令")
```

下面的序列是“失败 → 成功 → 失败 → 最终回答”：

```python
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
```

如果成功命令没有清零，第二次失败会与第一次失败累计并提前终止，测试就无法走到第四步。

### 6. 步数限制在下一次模型调用前生效

```python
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
```

唯一一次模型响应提出了命令。命令成功执行后，Agent 需要第二次模型响应才能得到最终回答，但 `max_steps=1` 已在下一轮入口阻止这次请求。

!!! tip "为什么不在命令执行前停止"
    第一个 Step 包含模型响应及其命令处理。收到第一个合法命令时，当前 Step 尚未处理完；只有进入下一次循环时，才能确定是否还有预算请求新的模型响应。

### 7. 时间测试不依赖真实等待

在模型调用前耗尽预算时，Fake Model 不应收到任何请求：

```python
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
```

第一次时钟读数 `0.0` 是 `started`，第二次读数 `121.0` 用于计算剩余时间。默认总预算为 120 秒，因此直接停止。

下一个测试验证命令只获得剩余预算：

```python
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
```

四次读数依次表示：

1. `started = 0`。
2. 模型调用前，当前时刻为 `10`，剩余 `110`。
3. 命令执行前，当前时刻为 `110`，剩余 `10`。
4. 下一轮模型调用前，当前时刻为 `120`，预算耗尽。

虽然 `command_timeout=30`，执行器实际只能得到 `10` 秒。整个测试在瞬间完成，没有真实休眠。

### 8. 模型异常不能被循环吞掉

```python
def test_model_failure_is_not_silently_swallowed() -> None:
    model = FakeModel([ModelError("offline")])
    agent = Agent(model=model, executor=StubExecutor(), config=config())

    with pytest.raises(ModelError, match="offline"):
        agent.run("网络失败")
```

这个测试防止未来有人为了增加“自动恢复”而捕获所有异常并继续。模型适配器已完成自己的重试预算，外层 Agent 应保留失败语义。

### 9. 运行本章测试

常规环境运行：

```bash
uv run pytest tests/unit/test_agent.py -q
```

当前开发机使用：

```bash
PYTHONPATH=src uv run --no-sync pytest tests/unit/test_agent.py -q
```

本章测试基线为 **10 项通过**。测试覆盖完整闭环、无命令最终回答、协议恢复、协议错误上限、命令错误上限、成功清零、步数限制、模型调用前时间限制、剩余命令时间和模型异常传播。

再运行全量离线测试，确认前两章行为没有回归：

```bash
PYTHONPATH=src uv run --no-sync pytest -q
```

真实模型 API 仍未验证；本章验收不依赖真实模型。

## 对照实验

### 实验 1：立即回答与先执行命令的 Step 上限

把 `max_steps` 设为 1：

1. Fake Model 直接返回“完成”。预期正常得到 `AgentResult(steps=1)`。
2. Fake Model 先返回一条命令。预期命令执行后，在下一次模型请求前得到 `StepLimitExceeded`。

比较两个结果，可以更准确地理解“上限限制的是下一次模型调用，不是撤销当前 Step”。

### 实验 2：成功命令是否真的清零

编排“失败 → 成功 → 失败 → 成功 → 最终回答”，并把 `max_consecutive_errors` 设为 2。预期运行可以完成。去掉 `else: consecutive_errors = 0` 后再运行同一测试，观察第二次失败为什么会被错误地视为连续失败。

### 实验 3：协议错误与命令错误共享计数

让第一次响应为未闭合 Bash 块，第二次响应为返回非零退出码的命令，上限设为 2。预期第二次处理后停止。这个实验说明当前预算是“连续恢复失败”的总预算，不是每种错误各自拥有两次机会。

### 实验 4：模型故障是否被误算为协议错误

让 Fake Model 先抛出 `ModelError`，再准备多个正常响应。预期第一次异常直接传播，后续响应不会被消费。若把模型异常也写回历史，Agent 可能在没有有效 Assistant 响应的情况下伪造一条恢复路径。

### 实验 5：剩余时间如何约束命令

固定 `max_seconds=10`、`command_timeout=30`，让命令执行前的时钟读数表明只剩 3 秒。断言 `StubExecutor.timeouts == [3.0]`。再让剩余时间变成 0，断言执行器完全不会被调用。

## 常见错误

1. **把 Step 当成命令数**：最终回答和协议错误也消耗模型响应预算。
2. **只把 Observation 保存在局部变量中**：下一次模型请求看不到环境反馈。
3. **用新消息替换 Assistant 动作**：模型无法可靠关联自己提出的命令与结果。
4. **遇到协议错误立即终止**：模型失去一次根据明确反馈修复输出的机会。
5. **对所有异常无限恢复**：模型、执行器故障会被误当成正常观察。
6. **只给命令设置 timeout**：多次模型调用和命令仍可累积成无限运行。
7. **使用 `time.time()` 测量间隔**：系统时间调整会破坏剩余预算计算。
8. **在测试中真实 sleep**：测试缓慢且容易受调度影响，应注入确定性时钟。
9. **成功命令后不清零连续错误**：彼此独立的失败会被错误累计。
10. **达到限制后自动重放整个任务**：此前命令可能已有副作用，重跑不等于恢复。
11. **把运行预算描述为安全机制**：它不能阻止危险命令，也不能撤销副作用。

## 练习

### 练习 1：验证空任务与无效预算

为 `run("")` 添加测试，断言得到包含“task 不能为空”的 `ValueError`，且 Fake Model 没有收到请求。再参数化验证 `max_steps=0`、`max_seconds=0` 和 `max_consecutive_errors=0` 都在配置阶段失败。

### 练习 2：命令超时计入连续错误

构造两个 `CommandResult(exit_code=None, timed_out=True, ...)`，让模型连续提出命令。断言第二次超时后得到 `ConsecutiveErrorLimitExceeded`，并检查两次 Observation 都已追加到历史。

### 练习 3：保留错误响应与协议反馈

在一次可恢复的协议错误场景中，检查第二次 `ModelRequest` 的最后两条消息：倒数第二条应是包含未闭合块的 Assistant 响应，最后一条应是 User 协议反馈。解释为什么只保留反馈、不保留错误响应会损失诊断上下文。

### 练习 4：最终回答不依赖命令成功

让第一条命令返回非零退出码，下一条模型响应直接给出最终回答。断言运行正常返回，而不是因为 `consecutive_errors=1` 就拒绝结束。思考这与“连续失败达到上限才停止”的关系。

### 练习 5：为限制异常设计调用者输出

假设下一章 CLI 分别捕获 `StepLimitExceeded`、`TimeLimitExceeded` 和 `ConsecutiveErrorLimitExceeded`。为三种情况设计不同的用户提示和退出码，不要在 Agent Core 中调用 `print()`。

## 开源源码阅读

### Pi

阅读 [Pi](https://github.com/badlogic/pi-mono) 时，先找一个最小执行循环需要哪些状态，再观察扩展能力如何围绕内核组织。对照本章思考：哪些状态必须属于一次运行，哪些能力不应该现在进入 `Agent.run()`。

### Kimi Code

阅读 [Kimi Code](https://github.com/MoonshotAI/kimi-code) 时，关注 Core／SDK 与不同界面之间的边界，以及模型替身如何让控制流测试保持确定性。本章的 `Agent` 不处理终端输入输出，正是在为这种分层保留空间。

### mini-SWE-agent

阅读 [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) 时，跟踪一次模型响应怎样变成动作、环境反馈怎样回到下一步，以及限制条件在哪里被检查。比较它与本章的 Step 定义、异常处理和消息表示，不必照搬具体配置。

### OpenHands

阅读 [OpenHands](https://github.com/OpenHands/OpenHands) 时，继续观察 Action、Observation 与执行环境的关系。重点思考更完整系统为什么需要显式事件和状态，而不是把所有信息都塞进一个不断增长的字符串列表。

阅读源码时，把“参考项目具有的能力”和“本章已经实现的能力”分开记录。当前项目仍然是同步、线性、单动作的 M1 内核。

## 本章小结

本章终于把模型和环境连接成闭环：

- **Agent Loop** 让模型基于动作和 Observation 持续推进任务。
- **线性历史** 保留 Assistant 动作、User 反馈和协议纠正过程。
- **可恢复错误** 进入下一轮历史，基础设施异常保持原有语义并向外传播。
- **Step 预算** 限制模型响应次数。
- **总时间预算** 使用单调时钟，并把剩余时间传给命令执行器。
- **连续错误预算** 给恢复机会，也在恢复没有进展时停止。
- **确定性替身** 让所有路径都能离线测试，不需要模型碰巧合作。

下一章会为这个内核接入命令行入口：读取模型配置、组装真实依赖、输出结果，并要求用户显式传入 `--allow-shell` 后才允许执行模型生成的命令。

## 本章检查点

完成本章后，确认：

- [ ] 空白任务在模型调用前被拒绝。
- [ ] 每次收到模型响应后，`steps` 增加 1，包括协议错误与最终回答。
- [ ] Assistant 动作和 User Observation 按发生顺序追加到历史。
- [ ] 第二次模型请求包含第一次动作及其 Observation。
- [ ] 最终回答不会调用 Shell，并返回包含答案、Step 数和历史的 `AgentResult`。
- [ ] 协议错误可以反馈恢复，达到连续错误上限后停止。
- [ ] 非零退出和命令超时计入连续错误，成功命令清零。
- [ ] `ModelError` 和 `ExecutorError` 不被宽泛异常处理吞掉。
- [ ] 步数和时间在下一次模型调用前检查，命令执行前再次检查时间。
- [ ] 命令 timeout 不超过 `command_timeout` 与剩余总时间中的较小值。
- [ ] 时间测试通过注入时钟完成，不依赖真实等待。
- [ ] 文档明确说明预算不是权限控制、硬取消或安全沙箱。
- [ ] 本章 10 项测试通过，全量离线测试保持通过。
- [ ] 如果没有运行真实 API，验证记录明确写“真实模型未验证”。

[下一章：命令行入口与本机执行边界](04-cli-and-execution-boundary.md)，我们会把内核组装成可启动的 CLI，并明确显式授权、终端输出和退出码契约。
