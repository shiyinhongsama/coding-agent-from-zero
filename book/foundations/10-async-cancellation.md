# 第 10 章：异步化、取消与进程清理

> **本章主线**：前九章的 Agent 已能完成一次可信的 Bug 修复，但同步等待让“停止”这件事很不可靠：模型请求可能仍在等待，重试可能仍在睡眠，Shell 的孙进程甚至可能在命令超时后继续运行。本章把主链路迁移到 `asyncio`，让取消穿过模型、工具和 Agent，并在 Shell 超时或主动取消时清理受管进程树。

本章的目标不是让 Agent 同时做更多事情。工具调用仍按顺序执行，运行限制、消息历史、`finish` 证据和 Git diff 契约都保持不变。我们只做一件更基础的事：**让等待可以被打断，让资源有机会收尾，让调用者得到明确的取消结果。**

!!! warning "取消不是回滚"
    如果写文件或 Shell 命令已经产生副作用，取消不会自动恢复原文件、删除新文件或撤销外部系统变化。本章没有检查点、事务或副作用日志；恢复问题留给后续章节。

!!! note "本章地图"
    **同步阻塞故障 → 异步模型与退避 → 同步／异步工具统一调度 → 可取消 Agent Loop → 原生异步 Shell → 进程树清理 → CLI Ctrl+C 与退出码 130**

**本章关键词**：`asyncio.Task`、协作式取消、`await`、`CancelledError`、`httpx.AsyncClient`、`asyncio.shield()`、进程组、`taskkill /T /F`、退出码 130。

## 学习目标

完成本章后，你将能够：

1. 解释为什么把同步调用包进线程，不等于取消它启动的子进程。
2. 将模型请求、重试退避、工具调度和 Agent 主循环迁移为异步契约。
3. 让轻量同步 handler 与真正需要等待的异步 handler 共存在一个 Registry 中。
4. 区分 Shell 超时与主动取消：前者返回结构化结果，后者清理后继续传播取消。
5. 使用 POSIX 进程组或 Windows 任务树清理普通派生进程。
6. 在 CLI 入口管理 `AsyncClient` 生命周期，并把 Ctrl+C 映射为退出码 130。
7. 用离线确定性测试验证取消，而不是依赖“手动按一次 Ctrl+C 看起来停了”。

## 前置知识

你需要已经完成第 1–9 章，并能读懂：

- `Model.complete()`、`ToolRegistry.dispatch()`、`Executor.execute()` 和 `Agent.run()` 的调用关系。
- 原生 Tool Calling、顺序多调用和 `ToolResult.final_answer`。
- `CommandResult`、`CommandJournal` 与 `FinishTool` 的验证证据关系。
- Python 的 `async def`、`await` 和 `asyncio.run()` 基本语法。

本章不引入 `pytest-asyncio`、AnyIO、psutil 或其他新依赖。测试继续使用普通同步 test 函数，在内部调用 `asyncio.run()`。

## 故障或需求演示：同步 Agent 为什么难以停止

第 9 章的主链路是：

```text
cli.main()
  → Agent.run()
    → Model.complete()
    → ToolRegistry.dispatch()
      → ShellExecutor.execute()
```

这条链上有三个不同的阻塞点：

| 阻塞点 | 旧实现 | 用户停止时的问题 |
| --- | --- | --- |
| 模型请求 | 同步 `httpx.Client.post()` | 当前请求占住调用线程，无法在 Python 层自然传播 Task 取消 |
| 重试退避 | `time.sleep()` | 睡眠期间不处理事件循环中的其他任务 |
| Shell 命令 | `subprocess.run(timeout=...)` | 即使外层不再等待，也不能据此推断整棵派生进程树已经退出 |

### 只杀直接子进程还不够

假设 Agent 启动 Shell，Shell 启动 Python 父进程，父进程又启动一个 Python 孙进程：

```text
PowerShell / /bin/sh
  └── Python 父进程
        └── Python 孙进程：time.sleep(60)
```

只结束第一层 Shell，不等于右侧两层都退出。于是会出现一种危险假象：CLI 已经不显示命令在运行，测试进程或开发服务器却仍占用文件、端口和其他资源。

本章的真实测试会搭建上述结构，分别记录父、孙进程 PID，再验证超时与主动取消后二者均退出。

## 原理一：取消是一条协作式控制流

在 `asyncio` 中，调用者可以取消一个 Task：

```python
task = asyncio.create_task(agent.run("修复失败测试"))
task.cancel()
```

`cancel()` 不会从外部强行杀死正在执行的 Python 字节码。它请求在 Task 的挂起点注入 `asyncio.CancelledError`。因此，`await` 不只是等待语法，也是取消能够进入当前调用栈的边界。

在 Python 3.12+ 中，`CancelledError` 继承自 `BaseException`，不是 `Exception`。本章利用这一语义：

- 不把取消包装成可重试的 `ModelError`。
- 不把取消变成 `ToolResult(is_error=True)` 交还给模型。
- 不增加 Agent 的连续错误计数。
- 不让 Agent 在取消后再发起一次模型请求。
- 资源持有者可以捕获它完成清理，但必须重新抛出。

![取消沿调用栈传播并在清理后返回](../assets/images/chapter-10/cancellation-propagation.svg)

*图 10-1　取消传播时序。`task.cancel()` 在当前 `await` 边界生效；Shell 等资源持有者先收尾，再继续传播 `CancelledError`。*

!!! tip "异步化不等于并行执行工具"
    本章仍用 `for call in response.tool_calls` 顺序处理模型给出的工具调用。异步化的收益是等待期间可取消、可管理资源，而不是擅自改变工具副作用的顺序。并行工具需要独立设计结果排序、取消与失败语义。

### 同步 handler 的边界

`read_file`、`write_file` 和 `FinishTool` 仍是轻量同步函数。Registry 调用它们时没有中间 `await`，所以取消只能发生在调用之前或返回之后。

这意味着本章不承诺“在任意机器指令位置立即停止”。如果未来加入耗时很长的同步计算，应主动拆分协作点，或设计有明确进程所有权的执行边界，而不是假装普通线程可被安全强杀。

## 原理二：超时和主动取消必须有不同结果

两种停止共用进程清理能力，但对调用者的语义不同：

| 情况 | 清理后做什么 | 是否产生命令结果 | 是否写入 CommandJournal |
| --- | --- | --- | --- |
| 命令正常结束 | 返回真实退出码 | 是 | 是 |
| 命令超过时间预算 | 返回 `exit_code=None, timed_out=True` | 是 | 是，但 finish 判定验证失败 |
| 用户主动取消 | 重新抛出 `CancelledError` | 否 | 否 |

取消没有完整的命令终态。若伪造一个 `CommandResult`，它可能被误写为验证证据；若把它当成普通工具错误，模型还可能在用户已经停止后继续工作。

!!! warning "进程树清理不是安全沙箱"
    本章只处理仍属于受管 POSIX 进程组或 Windows 任务树的普通派生进程。主动调用 `setsid`、脱离 Job／进程组或由无关服务接管的进程不在保证范围内。`Workspace`、环境变量白名单和 `cwd` 也都不构成操作系统隔离。

## 实现一：让模型请求和重试退避都可取消

`src/coding_agent/model.py` 的 Protocol 和实现统一改为异步：

```python
class Model(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResponse: ...


class OpenAICompatibleModel:
    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        max_retries: int = 2,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        # 保存可注入的异步 sleep，测试不必真实等待退避时间。
        self._client = client
        self._max_retries = max_retries
        self._sleep = sleep
        self._jitter = jitter
```

请求边界只需要真正的异步等待：

```python
response = await self._client.post("chat/completions", json=payload)
```

网络失败且仍有重试预算时：

```python
except httpx.TransportError as exc:
    if attempt == self._max_retries:
        raise ModelError(
            f"模型网络请求在 {attempt + 1} 次尝试后失败"
        ) from exc
    await self._sleep(self._backoff(attempt, response_headers=None))
    continue
```

这里不需要专门 `except CancelledError`。它不是 `httpx.TransportError`，会自然越过错误分类和重试；`await self._sleep(...)` 被取消时也一样。

原有的响应校验、Tool Calling 编解码、Retry-After、指数退避、错误脱敏均保留。把网络对象改为 `AsyncClient`，不应顺手改变模型协议行为。

## 实现二：Registry 统一同步与异步工具

`src/coding_agent/tools.py` 中的 handler 类型变为：

```python
ToolHandler = Callable[
    [dict[str, Any], ToolContext],
    ToolResult | Awaitable[ToolResult],
]
```

调度器先完成原有的工具存在性、JSON 和 JSON Schema 检查，再调用 handler：

```python
async def dispatch(self, call: ToolCall, *, context: ToolContext) -> ToolResult:
    # 未知工具、无效 JSON 和 Schema 错误仍在执行前返回结构化反馈。
    # 中间校验代码与第 6 章相同，此处聚焦异步边界。
    result = self._handlers[call.name](arguments, context)
    if inspect.isawaitable(result):
        result = await result
    if not isinstance(result, ToolResult):
        raise TypeError("工具 handler 必须返回 ToolResult 或 awaitable ToolResult")
    return result
```

这里用 `inspect.isawaitable()` 判断返回值，而不是要求所有工具都改成 `async def`。这样有三个好处：

1. 文件工具和 FinishTool 保持简单，不制造无意义的协程包装。
2. Shell handler 可以真正等待异步执行器。
3. 所有调用者都使用同一个 `await registry.dispatch(...)` 契约。

如果 handler 的异步等待被取消，`dispatch()` 不吞掉它；如果返回值既不是 `ToolResult` 也不可等待，则暴露 `TypeError`，而不是把编程错误反馈给模型“再试一次”。

## 实现三：Shell 直接管理异步子进程

### 启动进程并保留输出收集任务

`src/coding_agent/executor.py` 使用 `asyncio.create_subprocess_exec()`，参数仍来自固定的 PowerShell 或 `/bin/sh` argv：

```python
kwargs: dict[str, object] = {
    "cwd": self._workspace,
    "env": self._child_environment(),
    "stdin": asyncio.subprocess.DEVNULL,
    "stdout": asyncio.subprocess.PIPE,
    "stderr": asyncio.subprocess.PIPE,
}
if os.name == "nt":
    kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
else:
    kwargs["start_new_session"] = True

process = await asyncio.create_subprocess_exec(*self._argv(command), **kwargs)
communication = asyncio.create_task(process.communicate())
```

`process.communicate()` 持续读取 stdout 和 stderr，避免管道缓冲区写满后子进程阻塞。它被单独保存为 Task，因为外层等待结束并不代表我们不再需要收集输出。

### 用 shield 保护输出收集

```python
try:
    stdout_bytes, stderr_bytes = await asyncio.wait_for(
        asyncio.shield(communication),
        timeout=timeout,
    )
except TimeoutError:
    await self._terminate_process_tree(process)
    stdout_bytes, stderr_bytes = await communication
    return self._result(
        exit_code=None,
        stdout=self._decode_output(stdout_bytes),
        stderr=self._decode_output(stderr_bytes),
        timed_out=True,
    )
```

`wait_for()` 超时会取消它正在等待的包装对象。`shield()` 防止这个取消继续传入 `communication`，因此进程清理完成后，我们仍能取得它已经产生的部分输出。

主动取消走另一个出口：

```python
except asyncio.CancelledError as cancellation:
    try:
        await self._terminate_process_tree(process)
        await communication
    except Exception as cleanup_error:
        # 保留原始取消，同时附加清理诊断，不静默忽略失败。
        cancellation.add_note(f"Shell 进程清理失败: {cleanup_error}")
    raise
```

这里有两个刻意选择：

- 主动取消不返回 `CommandResult`，而是裸 `raise` 继续原来的取消。
- 清理失败不会被静默忽略；它作为异常 note 附加给取消。超时路径没有原始取消可附加，因此清理失败直接抛出带上下文的 `ExecutorError`。

!!! tip "为什么要保留 communication Task"
    如果超时后直接丢掉输出读取 Task，不仅部分输出无法进入 Observation，还可能在事件循环关闭时留下未完成资源。先终止受管进程，再等待通信结束，最后解码和截断，顺序更明确。

### 保留旧 Observation 契约

异步化不应让测试输出格式悄悄变化。`_decode_output()` 使用 UTF-8 和 `errors="replace"`，并把 CRLF／CR 统一为 LF，以保持旧 `subprocess.run(text=True)` 的 universal-newlines 行为：

```python
@staticmethod
def _decode_output(value: bytes) -> str:
    decoded = value.decode("utf-8", errors="replace")
    return decoded.replace("\r\n", "\n").replace("\r", "\n")
```

`_result()` 仍记录截断前字符数、截断标记和有界输出前缀；`format_observation()` 不需要修改。

## 实现四：跨平台清理进程树

![POSIX 与 Windows 的受管进程树清理](../assets/images/chapter-10/process-tree-cleanup.svg)

*图 10-2　两条清理路径与两种停止结果。测试使用真实 Shell → Python 父进程 → Python 孙进程，不只检查一个 mock 是否被调用。*

### POSIX：进程组加两级信号

启动时的 `start_new_session=True` 让直接子进程成为新会话和新进程组的领导者，其 PID 也是进程组 ID。清理顺序为：

```python
try:
    os.killpg(process.pid, signal.SIGTERM)
except ProcessLookupError:
    return  # 清理请求到达前，进程组已经消失。

await asyncio.sleep(0.2)
with contextlib.suppress(ProcessLookupError):
    os.killpg(process.pid, signal.SIGKILL)

await asyncio.wait_for(process.wait(), timeout=5)
```

先 SIGTERM 给进程短暂退出机会，再 SIGKILL 兜底。`ProcessLookupError` 表示目标已经消失，是正常竞态；SIGKILL 后仍无法等到直接子进程退出则抛出 `ExecutorError`。

### Windows：固定 argv 调用 taskkill

Windows 分支使用 `CREATE_NEW_PROCESS_GROUP`，清理时直接启动：

```python
killer = await asyncio.create_subprocess_exec(
    "taskkill",
    "/PID",
    str(process.pid),
    "/T",
    "/F",
    stdin=asyncio.subprocess.DEVNULL,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
)
```

`/T` 表示终止进程树，`/F` 表示强制结束。这里不经过 Shell 字符串拼接。返回码 0 表示成功，128 可表示目标在失败与清理之间已经消失；其他非零返回码转为包含诊断的 `ExecutorError`。进程完成统一由启动后一直存在的 `communicate()` 任务等待，不再创建第二个 `process.wait()`：后者等待的不只是操作系统进程退出，还包括管道关闭，可能在进程已有返回码时把收尾竞态误报为“子进程未退出”。

## 实现五：Agent 只在等待点 await，不改变决策规则

`src/coding_agent/agent.py` 的主循环变为：

```python
async def run(self, task: str) -> AgentResult:
    # 初始化消息、步数、总时间和连续错误计数，规则与第 9 章相同。
    while True:
        # 限额检查保持不变。
        response = await self._model.complete(
            ModelRequest(
                messages=tuple(messages),
                model=self._config.model,
                max_tokens=self._config.max_tokens,
                tools=self._tools.definitions,
            )
        )
        # 追加 assistant 消息，处理普通回答或顺序工具调用。
        for call in response.tool_calls:
            result = await self._tools.dispatch(
                call,
                context=ToolContext(
                    timeout=min(self._config.command_timeout, remaining)
                ),
            )
            # final_answer、invalid_finish 与 tool 消息追加逻辑保持不变。
```

片段中的注释表示保留既有代码，不是让读者删除限额或消息处理。真正的完整实现仍在 `src/coding_agent/agent.py`。

这里刻意没有 `try / except CancelledError`。Agent 不负责把用户停止变成一次可恢复步骤；模型和工具各自的资源层完成必要收尾后，取消直接离开 `run()`。

第 9 章的完成语义也不变：终止工具仍先追加 tool 消息再返回，不多调用模型；混合工具响应中的终止结果仍是 `invalid_finish`。

## 实现六：CLI 管理完整异步生命周期

`src/coding_agent/cli.py` 保留同步 `main()`，因为 console script 和 `python -m coding_agent` 都从这里进入。内部新增 `_run()`：

```python
async def _run(args: argparse.Namespace) -> int:
    # 读取配置、创建 Workspace、Executor 和工具注册表。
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
        )
        result = await agent.run(args.prompt)

    print(result.answer)
    return 0
```

客户端由 `async with` 管理，无论成功、已知运行错误还是取消，都会执行异步关闭。最终回答在客户端正常关闭后写入 stdout。

同步入口只负责一次事件循环和进程级错误映射：

```python
try:
    return asyncio.run(_run(args))
except KeyboardInterrupt:
    print("已取消；受管进程清理流程已结束。", file=sys.stderr)
    return 130
except ConfigurationError as exc:
    print(f"配置错误: {exc}", file=sys.stderr)
    return 2
except AgentError as exc:
    print(f"运行失败: {exc}", file=sys.stderr)
    return 1
```

`asyncio.run()` 在收到 KeyboardInterrupt 时负责取消主 Task 并等待异步收尾，然后同步入口才打印诊断并返回 130。正常回答仍只写 stdout；配置错误、运行错误和取消诊断仍写 stderr。

Shell handler 的记录顺序也很重要：

```python
result = await executor.execute(command, timeout=context.timeout)
journal.record(command, result)
```

若 `await` 被取消，第二行不会执行，因此不会产生一条虚假的完成证据。超时则会正常返回 `timed_out=True`，该事实会入日志，并被 `FinishTool` 拒绝为成功验证。

## 测试：取消必须验证可观察后果

本章不是把旧测试机械加上 `asyncio.run()` 就结束，而是为每个等待阶段补充控制流断言。

### 模型与工具

- `test_cancelling_in_flight_request_propagates_without_retry`：请求已经开始后取消，传播 `CancelledError`，请求总数仍为 1。
- `test_cancelling_retry_sleep_does_not_issue_second_request`：退避中取消，不发出第二次请求。
- `test_registry_awaits_async_handler_and_propagates_cancellation`：异步 handler 的取消穿过 Registry。
- `test_registry_dispatch_is_awaitable_for_sync_handler`：同步 handler 仍返回原结果，但调用方统一 await。

这些测试使用 `asyncio.Event` 明确等待“请求已开始”或“退避已开始”，避免靠随意睡眠猜测执行位置。

### Agent 与 CLI

- 模型调用阶段取消：没有额外模型请求，也不进入连续错误恢复。
- 工具执行阶段取消：handler 的 `finally` 已运行，Agent 不再请求模型。
- Shell 取消后调用 finish：没有新增命令记录，仍返回 `verification_required`。
- CLI 成功：只打印最终回答，并断言 `AsyncClient` 已关闭。
- CLI Ctrl+C 场景：模拟事件循环收到中断，先确认 Agent 与客户端清理，再断言 stderr 含“已取消”、退出码为 130、stdout 为空。

CLI 测试验证的是入口的取消与清理契约，不等同于真实终端信号测试；后者本章未运行。

### 真实进程树测试

`tests/unit/test_executor.py` 启动真实的 Shell、Python 父进程和 Python 孙进程。两个测试分别验证：

1. 超时返回 `timed_out=True`、`exit_code=None` 和已产生的 `tree-ready` 输出，父、孙进程随后均退出。
2. 主动取消重新抛出 `CancelledError`，父、孙进程同样退出。

测试的 `finally` 仍有按 PID 强制清理的兜底，避免断言失败时把实验进程留在开发机上。正常输出、超时、截断、环境变量不继承和空输出等旧测试也继续通过。

## 对照实验与常见错误

### 实验：取消 to_thread，子进程并不会跟着消失

在临时目录写一个独立实验，不要改动主实现：

1. 用 `asyncio.to_thread()` 运行一个同步函数。
2. 同步函数通过 `subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])` 启动子进程，保存对象并用 `threading.Event` 通知主协程。
3. 等进程启动后取消外层 Task，并确认收到 `CancelledError`。
4. 检查 `process.poll()`：线程中的 `Popen.wait()` 不会因外层 Task 取消而自动终止子进程。
5. 在 `finally` 中调用 `process.kill()` 并等待它退出。

这个实验说明“取消等待线程的协程”和“停止线程管理的外部进程”是两件事。本书选择直接拥有异步子进程句柄，并实现明确清理，而不是用线程包装掩盖所有权问题。

!!! experiment "把 shield 去掉，再观察超时输出"
    在本地实验副本中把 `asyncio.shield(communication)` 改为直接传入 `communication`。超时后 `wait_for()` 会取消通信 Task，随后 `await communication` 也会以取消结束，原本可保留的部分输出无法按当前路径返回。恢复 `shield()` 后，真实进程树测试重新通过。

### 常见错误清单

1. **把 CancelledError 当作模型网络错误重试**：用户已经停止，却又发起付费请求。
2. **把取消转成普通工具错误**：模型会继续下一轮，取消失去控制流意义。
3. **取消后增加连续错误计数**：把主动停止误算成模型或工具质量失败。
4. **只 process.kill() 直接 Shell**：普通孙进程可能继续存活。
5. **用 to_thread(subprocess.run) 宣称支持进程取消**：取消协程不等于停止线程中的子进程。
6. **超时后立刻截断旧输出**：应先清理并等待通信结束，才能保留部分观察。
7. **吞掉清理异常**：资源清理失败必须可诊断；主动取消仍保持原取消语义。
8. **给所有同步文件工具套线程**：增加复杂度，却不解决当前真正的长等待边界。
9. **把取消写成回滚**：已经发生的文件或外部副作用不会因异常自动撤销。
10. **把进程组当成沙箱**：脱离受管树的进程和资源访问仍需后续隔离与权限机制。

## 练习

### 练习 1：保留旧证据，但不伪造新证据

构造一个 Shell 命令先成功、第二次调用被取消的测试。确认第二次取消没有新增记录，再思考：此时 `CommandJournal.latest(command)` 仍返回第一次成功是否足以支持 finish？结合第 9 章“同命令最近记录”规则，讨论为什么还需要文件版本或检查点机制，不能简单回答“永远允许”或“永远拒绝”。

### 练习 2：连续两次取消

在 Shell 的清理阶段再调用一次 `task.cancel()`。观察第二次取消是否会打断清理等待，以及 `asyncio.run()` 最终如何收尾。设计一个明确的清理预算或取消计数策略，但不要通过无限屏蔽取消让进程永远停不下。

### 练习 3：清理失败的可诊断性

为 POSIX `killpg` 或 Windows `taskkill` 注入受控失败替身，分别验证：

- 超时路径抛出带 PID 或退出码的 `ExecutorError`。
- 主动取消路径仍抛出 `CancelledError`，异常 note 含清理诊断。

不要在测试中真的留下无法结束的进程；资源清理本身仍需要测试替身和临时进程兜底。

## 开源源码阅读

以下观察固定到具体提交。阅读目标是比较取消边界，不是把其他项目的协议或事件系统提前搬进本章。

### Pi：AbortSignal 穿过模型与工具调用

在 `earendil-works/pi` 的固定提交 `71474f5dd97855eb6a53e397514f72259a97754c` 中，阅读 [`packages/agent/src/agent-loop.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/agent/src/agent-loop.ts)：

- `agentLoop()` 接收可选 `AbortSignal`，并把它传入主循环。
- `streamAssistantResponse()` 把同一个 signal 传给模型流式函数。
- 工具准备、执行和 hooks 也接收 signal；已中止时可直接形成 aborted 工具结果。
- assistant 消息的 `stopReason` 为 `aborted` 时，主循环结束该次运行。

本书采用 Python Task 的异常传播，而不是显式传递 AbortSignal。两者共同点是：**取消必须到达真正等待网络或工具的层，不能只停在最外层 UI。** 不同点是 Pi 的工具错误和事件协议更完整，本章不把那些机制混入当前范围。

### Kimi Code：退避等待也接收取消信号

在 `MoonshotAI/kimi-code` 的固定提交 `8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d` 中，阅读 [`packages/agent-core-v2/src/_base/utils/retry.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/_base/utils/retry.ts)：

- `retryBackoffDelay()` 使用指数增长、上限和随机抖动。
- `sleepForRetry()` 在等待前调用 `signal?.throwIfAborted()`。
- 有 signal 时通过 `abortable(sleepPromise, signal)` 等待退避，而不是只等待普通 timer。

本书保留 Retry-After 和有界指数退避，用可注入的异步 sleep 获得同类可取消边界。值得记下的设计问题是：请求之间的“什么都没做”也是运行状态，同样必须能停止。

## 本章小结

本章没有增加新工具，而是重写了等待与停止的边界：

1. 模型请求和退避迁移到 `httpx.AsyncClient` 与异步 sleep。
2. Registry 用统一异步入口兼容同步和异步 handler。
3. Agent 主循环 await 模型与工具，取消不进入错误恢复。
4. Shell 直接管理异步子进程，超时与取消共享清理但返回语义不同。
5. POSIX 进程组与 Windows 任务树负责普通派生进程清理。
6. CLI 用一个 `asyncio.run()` 管理生命周期，Ctrl+C 契约映射为 130。

Agent 因而第一次具备了完整的“停止当前工作”路径。但它仍没有事件协议、持久会话、统一权限、隔离执行或崩溃恢复；M3 远未结束。

## 本章检查点

截至本章本地实现：

- [x] `Model.complete()`、`ToolRegistry.dispatch()`、`Executor.execute()` 和 `Agent.run()` 已统一为异步契约。
- [x] 模型请求中与重试退避中的取消都会传播，且不会额外重试。
- [x] 同步 handler 与异步 handler 可共存，Schema 执行前校验保持不变。
- [x] Shell 正常、超时、取消、输出截断、环境白名单与换行行为有回归测试。
- [x] Windows 本机真实 Shell → Python 父进程 → Python 孙进程测试确认：超时和主动取消后父子进程均退出。
- [x] 超时返回 `exit_code=None, timed_out=True` 并保留部分输出；主动取消在清理后继续传播。
- [x] 模型阶段和工具阶段取消均不会发起额外模型请求，也不计入连续错误。
- [x] 取消中的 Shell 不写入 CommandJournal；第 9 章 Bug 修复、finish 和 Git diff 综合场景继续通过。
- [x] CLI 成功时关闭 AsyncClient；模拟 Ctrl+C 时先确认 Agent 与客户端清理，再返回 130。
- [x] 本地离线回归为 **195 项通过、5 项跳过、2 项取消选择**；默认全量为 **195 项通过、7 项跳过**。5 项 Workspace 跳过均为既有 Windows 符号链接权限限制，默认全量另外跳过 2 项真实模型测试。
- [x] `ruff check .` 与 `ruff format --check .` 均通过。
- [x] `python -m coding_agent --help` 已验证；两个授权开关和超时参数均正常展示。
- [x] `zensical build --clean` 构建成功且报告无问题；第 10 章 HTML 与两张 SVG 已进入 `site/`，两张 SVG 均通过 XML 解析。
- [x] 实现提交 `6cbe5cf` 的 CI 运行 `47144026851` 已完成并成功：Ubuntu 与 Windows 的依赖安装、console／module 入口、lint、格式、离线测试和书籍构建步骤均通过。
- [x] 实现提交 `6cbe5cf` 的 Publish book 运行 `47144026774` 已完成并成功：构建与 Pages 部署均通过；线上第 10 章正文和两张 SVG 已实际读取核对。
- [ ] POSIX 分支本机验证：当前开发机为 Windows，本机未验证；Ubuntu CI 已通过 POSIX 分支所在离线测试，但不能写成 Linux／macOS 本机验证。
- [ ] 本机已安装 console 入口：仍受既有 `.pth` GBK 解码问题阻断，未验证；CI 的 console 入口通过不能替代本机验证。
- [ ] 第 10 章真实模型与真实终端 Ctrl+C：未验证；离线测试、模拟中断和 CI 结果不代替这两项验证。

## 下一章

第 11 章将引入事件协议，把“运行中发生了什么”与“发给模型的消息”分开。取消将有一个可观察的运行事实，但仍不会被伪装成普通工具结果。
