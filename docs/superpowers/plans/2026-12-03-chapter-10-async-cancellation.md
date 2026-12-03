# 第 10 章：异步化、取消与进程清理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans in the current session to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Do not use subagents for this repository task.

**Goal:** 将现有同步 Agent 主链路迁移为可取消的异步实现，使用户能够取消模型请求、重试等待和工具执行，并保证 Shell 超时或主动取消时清理直接子进程及其普通派生进程，同时交付确定性测试、第 10 章中文正文和两张原创 SVG。

**Architecture:** `Model.complete()`、`ToolRegistry.dispatch()`、`Executor.execute()` 和 `Agent.run()` 统一改为异步契约；文件工具与 `FinishTool` 仍可作为同步 handler 注册，Registry 只对 awaitable 结果执行 `await`。`ShellExecutor` 直接管理 `asyncio` 子进程和输出读取，不用线程包装同步 `subprocess.run()`；超时返回 `CommandResult(timed_out=True)`，主动取消在完成清理后继续抛出 `CancelledError`。CLI 保留同步 `main()` 入口，通过一次 `asyncio.run()` 管理完整生命周期。

**Tech Stack:** Python 3.12+、uv、asyncio、httpx.AsyncClient、asyncio subprocess、signal、Windows taskkill、dataclasses、pytest、Ruff、Zensical、原创 SVG；不新增运行依赖或 pytest 异步插件。

## Global Constraints

- 只完成第 10 章“异步化、取消与进程清理”，不提前实现事件协议、持久会话、会话树、统一权限、Executor 多后端抽象、Docker、崩溃恢复、扩展、MCP 或子 Agent。
- 不引入现成 Agent 框架；核心循环、工具调度与进程生命周期继续由本仓库实现。
- 继续使用 Python 3.12+ 和 uv；优先标准库，不新增 `pytest-asyncio`、AnyIO、psutil 等依赖。测试用同步 test 函数包住 `asyncio.run()`。
- `asyncio.CancelledError` 是控制流，不是可恢复的模型错误、工具错误或连续错误；不得把它包装为 `ModelError`、`ToolResult(is_error=True)` 或普通最终回答。
- 模型请求的传输等待和重试退避都可取消。取消后不得发起额外重试，也不得增加 Agent 的连续错误计数。
- Shell 超时与主动取消共用进程树清理路径，但结果不同：超时返回 `exit_code=None, timed_out=True` 的 `CommandResult`；主动取消不伪造 `CommandResult`，清理后重新抛出 `CancelledError`。
- 取消中的 Shell 调用没有完整执行结果，不写入 `CommandJournal`；超时结果仍写入日志，并继续被 `FinishTool` 判定为 `verification_failed`。
- 不能用 `asyncio.to_thread(subprocess.run, ...)` 冒充可取消 Shell：Task 取消不会自动停止线程里的同步子进程。
- POSIX 子进程使用 `start_new_session=True`，以直接子进程 PID 作为进程组 ID，先 `SIGTERM`，短暂宽限后 `SIGKILL`；`ProcessLookupError` 是“进程已经退出”的正常竞态。
- Windows 子进程使用 `subprocess.CREATE_NEW_PROCESS_GROUP`，通过固定 argv 的 `taskkill /PID <pid> /T /F` 清理进程树，不经过 Shell 字符串拼接；随后确认受管直接子进程已经退出。
- 清理能力限定于仍属于本执行器进程组／任务树的普通派生进程。主动调用 `setsid`、脱离 Job／进程组或由无关服务接管的本章不作安全隔离承诺，也不宣称 Workspace 是沙箱。
- 不得静默忽略清理中的未知异常。超时路径的清理失败抛出带上下文的 `ExecutorError`；主动取消路径若清理失败，将诊断通过 `CancelledError.add_note()` 附加后继续传播取消，不把它改成普通工具失败。
- 保留现有命令 argv、工作目录、环境变量白名单、UTF-8 `errors="replace"`、输出截断、原始字符数和 `format_observation()` 契约。
- 保留 Agent 的步数、总时间、连续错误和命令时间预算；取消不是第 11 章事件，不新增事件对象或运行历史副作用。
- 保留第 9 章 `ToolResult.final_answer`、`invalid_finish`、单工具终止、不多调模型、真实 Git diff 和命令证据行为。
- `--allow-write` 与 `--allow-shell` 继续独立，默认仍只读；工具名称、注册顺序和 JSON Schema 不因异步化改变。
- CLI Ctrl+C 映射为退出码 130；`asyncio.run()` 必须先等待主 Task 的取消与异步资源清理，再由同步入口打印取消信息。正常回答仍只写 stdout，诊断仍写 stderr。
- 普通单元、综合场景与 CI 测试默认离线，不依赖真实模型。真实模型、CI、Pages 和真实终端信号只有实际运行并核对后才能写为通过，否则明确写“未验证”。
- 本机既有 `.pth` GBK 解码问题只使用既定替代命令绕过，不在本章修复无关环境问题。
- 第 10 章正文继续沿用当前第 6–9 章的位置，写入 `book/foundations/10-async-cancellation.md`；本章不迁移既有文件或重组目录。
- 书籍按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织；代码、命令、测试数量和验证状态必须来自最终实现与真实输出。
- 未经用户另行明确要求，不执行项目仓库的 commit、push 或其他 Git 写操作；本计划不设置提交或推送步骤。

---

## Current State and File Map

计划写入前已确认工作区干净，最新提交为 `eefd696 Record chapter 9 CI and publication`。第 9 章离线测试、跨平台 CI 和 Pages 已验证，但这些历史结果不属于第 10 章。第 10 章当前没有实现、正文或测试结果。

当前同步链路为：`cli.main()` → `Agent.run()` → `Model.complete()`／`ToolRegistry.dispatch()` → `ShellExecutor.execute()`。其中文件工具和 `FinishTool` 是轻量同步 handler，Shell 是唯一需要长期等待外部子进程的工具。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/model.py` | 修改：异步 Protocol、`httpx.AsyncClient`、异步退避和取消透传 |
| `src/coding_agent/tools.py` | 修改：异步 dispatch，兼容同步 handler 与 awaitable handler |
| `src/coding_agent/executor.py` | 修改：原生异步子进程、超时／取消共享清理、POSIX／Windows 进程树终止 |
| `src/coding_agent/agent.py` | 修改：异步主循环，await 模型与工具，取消自然传播 |
| `src/coding_agent/cli.py` | 修改：异步 Shell handler、异步内部运行函数、`asyncio.run()`、退出码 130 与资源关闭 |
| `src/coding_agent/file_tools.py` | 不改；现有同步 handler 继续由 Registry 兼容 |
| `src/coding_agent/completion.py` | 不改；命令日志和同步 `FinishTool` 保持原契约 |
| `src/coding_agent/__main__.py` | 不改；仍调用同步 `main()` |
| `tests/conftest.py` | 修改：`FakeModel.complete()` 改为 async，请求记录与异常队列不变 |
| `tests/unit/test_model.py` | 修改：AsyncClient、异步 MockTransport、请求中和退避中取消测试 |
| `tests/unit/test_tools.py` | 修改：同步／异步 handler 兼容、Schema 拒绝与取消传播 |
| `tests/unit/test_executor.py` | 修改：成功、超时、截断回归及真实父子进程清理测试 |
| `tests/unit/test_agent.py` | 修改：全量异步迁移，新增模型阶段和工具阶段取消测试 |
| `tests/unit/test_cli.py` | 修改：异步入口替身、授权组合回归、Ctrl+C 退出码与清理 |
| `tests/unit/test_file_tools.py` | 修改：仅把 dispatch 调用包进 `asyncio.run()`，不断言新的文件行为 |
| `tests/unit/test_completion.py` | 修改：Schema dispatch 改为异步；其余 FinishTool 测试保持同步 |
| `tests/scenarios/test_bug_fix.py` | 修改：三条真实 Bug 修复场景通过 `asyncio.run()` 运行 |
| `tests/e2e/test_live_model.py` | 修改：真实模型调用使用 AsyncClient；live marker 和显式环境开关不变 |
| `book/foundations/10-async-cancellation.md` | 新建第 10 章正文 |
| `book/assets/images/chapter-10/cancellation-propagation.svg` | 新建：取消从调用者向模型／工具传播及清理后返回的时序图 |
| `book/assets/images/chapter-10/process-tree-cleanup.svg` | 新建：Shell、子进程、孙进程及 POSIX／Windows 清理路径图 |
| `book/index.md`、`book/roadmap.md`、`zensical.toml` | 更新第 10 章正文链接、M3 当前进度和第三部分导航 |
| `README.md`、`AGENTS.md` | 更新真实能力、异步调用约定和仅实际完成的验证记录 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 更新第 10 章实际进度；不得仅因本章完成就宣称整个 M3 已验收 |
| `docs/superpowers/plans/2026-12-03-chapter-10-async-cancellation.md` | 本计划；实施时逐项勾选并记录真实偏差 |
| `pyproject.toml`、`uv.lock`、`.github/workflows/*.yml` | 不改；沿用现有依赖与 Ubuntu／Windows CI 矩阵 |

## Fixed Public Contracts

### 模型、工具与 Agent

```python
class Model(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResponse: ...


ToolHandler = Callable[
    [dict[str, Any], ToolContext],
    ToolResult | Awaitable[ToolResult],
]


class ToolRegistry:
    async def dispatch(
        self,
        call: ToolCall,
        *,
        context: ToolContext,
    ) -> ToolResult:
        ...


class Agent:
    async def run(self, task: str) -> AgentResult:
        ...
```

`AgentResult`、`AgentConfig`、`ToolContext`、`ToolResult` 和 `ToolDefinition` 字段均不新增、不改名。同步 handler 在同一线程直接返回；async handler 被 await。文件工具不在本章改写为 async。

### Shell 执行与取消

```python
class Executor(Protocol):
    @property
    def description(self) -> str: ...

    async def execute(self, command: str, *, timeout: float) -> CommandResult: ...


class ShellExecutor:
    def __init__(self, *, workspace: Path, max_output_chars: int = 12000) -> None: ...

    async def execute(self, command: str, *, timeout: float) -> CommandResult: ...
```

`CommandResult` 字段完全不变。正常结束返回真实 `returncode`；超时在清理和输出收集结束后返回 `exit_code=None, timed_out=True`；主动取消没有正常返回。不得在超时后自动重放命令。

### CLI 生命周期

```python
async def _run(args: argparse.Namespace) -> int:
    ...


def main(argv: Sequence[str] | None = None) -> int:
    ...
```

`main()` 仍是 `project.scripts` 和 `python -m coding_agent` 共用的同步入口；`_run()` 只在内部持有 AsyncClient 并 await Agent。配置错误返回 2，已知运行错误返回 1，KeyboardInterrupt 返回 130，成功返回 0。

---

## Task 1: 迁移异步模型请求与可取消重试

**Files:**
- Modify: `src/coding_agent/model.py`
- Modify: `tests/unit/test_model.py`

**Interfaces:**
- Consumes: 现有 `ModelRequest`、`ModelResponse`、模型错误分类和脱敏逻辑。
- Produces: `async Model.complete()`、`async OpenAICompatibleModel.complete()`，构造器接受 `client: httpx.AsyncClient` 与 `sleep: Callable[[float], Awaitable[None]]`。

- [x] **Step 1: 写模型请求中取消的失败测试**

在 `tests/unit/test_model.py` 引入 `asyncio`，并从 `coding_agent.messages` 增加导入 `ModelResponse`；把测试客户端统一迁移为 `httpx.AsyncClient`。新增：

```python
def test_cancelling_in_flight_request_propagates_without_retry() -> None:
    async def scenario() -> None:
        request_started = asyncio.Event()
        release_request = asyncio.Event()
        calls = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            request_started.set()
            await release_request.wait()
            return success_response(request)

        async with httpx.AsyncClient(
            base_url="https://example.test/v1/",
            transport=httpx.MockTransport(handler),
        ) as client:
            model = OpenAICompatibleModel(client=client, max_retries=3)
            task = asyncio.create_task(model.complete(make_request()))
            await asyncio.wait_for(request_started.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert calls == 1

    asyncio.run(scenario())
```

同步 MockTransport handler 全部改为 `async def handler(...)`，已有断言保持不变。定义一个测试助手，避免在每个旧测试里手写重复场景：

```python
def complete(
    model: OpenAICompatibleModel,
    request: ModelRequest,
) -> ModelResponse:
    return asyncio.run(model.complete(request))
```

- [x] **Step 2: 运行取消测试，确认旧实现无法支持异步调用**

Run: `uv run pytest tests/unit/test_model.py::test_cancelling_in_flight_request_propagates_without_retry -q`

Expected: FAIL；旧构造器类型是同步 Client，`complete()` 仍返回普通 `ModelResponse`，异步 handler／Task 取消契约不成立。不得通过删掉取消断言绕过迁移。

- [x] **Step 3: 写重试退避中取消的失败测试**

```python
def test_cancelling_retry_sleep_does_not_issue_second_request() -> None:
    async def scenario() -> None:
        sleep_started = asyncio.Event()
        release_sleep = asyncio.Event()
        calls = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(429, headers={"Retry-After": "10"})

        async def sleep(seconds: float) -> None:
            assert seconds == 10.0
            sleep_started.set()
            await release_sleep.wait()

        async with httpx.AsyncClient(
            base_url="https://example.test/v1/",
            transport=httpx.MockTransport(handler),
        ) as client:
            model = OpenAICompatibleModel(
                client=client,
                max_retries=3,
                sleep=sleep,
                jitter=lambda: 0.0,
            )
            task = asyncio.create_task(model.complete(make_request()))
            await asyncio.wait_for(sleep_started.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert calls == 1

    asyncio.run(scenario())
```

Run: `uv run pytest tests/unit/test_model.py::test_cancelling_retry_sleep_does_not_issue_second_request -q`

Expected: FAIL；同步 `sleep` 和 `time.sleep` 不能提供上述可取消退避。

- [x] **Step 4: 实现最小异步模型迁移**

在 `model.py` 使用以下边界，保留 `_encode_message()`、`_decode()`、`_decode_tool_calls()`、`_raise_non_retryable()` 和 `_backoff()` 的现有逻辑：

```python
import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import Any, NoReturn, Protocol

import httpx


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
        if max_retries < 0:
            raise ValueError("max_retries 不能为负数")
        self._client = client
        self._max_retries = max_retries
        self._sleep = sleep
        self._jitter = jitter

    async def complete(self, request: ModelRequest) -> ModelResponse:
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

        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.post("chat/completions", json=payload)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise ModelError(
                        f"模型网络请求在 {attempt + 1} 次尝试后失败"
                    ) from exc
                await self._sleep(self._backoff(attempt, response_headers=None))
                continue

            if response.status_code == 200:
                try:
                    return self._decode(response, request)
                except _EmptyResponseError as exc:
                    if attempt == self._max_retries:
                        raise ModelResponseError("模型持续返回空响应") from exc
                    await self._sleep(self._backoff(attempt, response.headers))
                    continue

            if response.status_code in _RETRYABLE_STATUS:
                if attempt == self._max_retries:
                    raise ModelError(f"模型服务持续不可用: HTTP {response.status_code}")
                await self._sleep(self._backoff(attempt, response.headers))
                continue

            self._raise_non_retryable(response.status_code)

        raise AssertionError("unreachable")
```

不要增加 `except asyncio.CancelledError`。它不属于 `httpx.TransportError`，应自然向外传播。

- [x] **Step 5: 运行完整模型测试**

Run: `uv run pytest tests/unit/test_model.py -q`

Expected: PASS。除两个新取消测试外，401／403 和其他 4xx 不重试、429／5xx 有界重试、Retry-After、空响应重试、Tool Calling 编解码和错误脱敏全部保持。

---

## Task 2: 让工具调度兼容同步与异步 handler

**Files:**
- Modify: `src/coding_agent/tools.py`
- Modify: `tests/unit/test_tools.py`
- Modify: `tests/unit/test_file_tools.py`
- Modify: `tests/unit/test_completion.py`
- Modify: `tests/unit/test_cli.py` 的 `dispatch_tool()` 助手

**Interfaces:**
- Consumes: 当前同步 `ToolHandler`、`ToolRegistry.register()` 与 JSON Schema 执行前校验。
- Produces: `async ToolRegistry.dispatch()`；同步文件工具、FinishTool 和异步 Shell 共用同一注册接口。

- [x] **Step 1: 写异步 handler 与取消传播测试**

在 `test_tools.py` 新增 `import asyncio`，并加入：

```python
def test_registry_awaits_async_handler_and_propagates_cancellation() -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        cleaned = asyncio.Event()
        registry = ToolRegistry()

        async def handler(
            arguments: dict[str, object],
            context: ToolContext,
        ) -> ToolResult:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()
            return ToolResult(content="unreachable")

        registry.register(definition(), handler)
        task = asyncio.create_task(
            registry.dispatch(
                ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
                context=context(),
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned.is_set()

    asyncio.run(scenario())
```

保留一个现有同步 handler 测试，确认它仍返回相同 `ToolResult`。

- [x] **Step 2: 运行测试，确认同步 dispatch 失败**

Run: `uv run pytest tests/unit/test_tools.py::test_registry_awaits_async_handler_and_propagates_cancellation -q`

Expected: FAIL；当前 `dispatch()` 直接返回 coroutine，不会 await handler。

- [x] **Step 3: 实现 awaitable 兼容调度**

```python
import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Any


ToolHandler = Callable[
    [dict[str, Any], ToolContext],
    ToolResult | Awaitable[ToolResult],
]


class ToolRegistry:
    async def dispatch(
        self,
        call: ToolCall,
        *,
        context: ToolContext,
    ) -> ToolResult:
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
        result = self._handlers[call.name](arguments, context)
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, ToolResult):
            raise TypeError("工具 handler 必须返回 ToolResult 或 awaitable ToolResult")
        return result
```

`register()` 的 Schema 校验和未知工具／非法参数反馈不变，不添加异常兜底。

- [x] **Step 4: 迁移所有直接 dispatch 调用**

`test_tools.py` 与 `test_file_tools.py` 的测试助手统一返回 `asyncio.run(registry.dispatch(...))`。`test_completion.py` 只有最后的 Registry Schema 测试需要这样迁移；`invoke_finish()` 仍直接调用同步 FinishTool。`test_cli.py` 的助手改为：

```python
def dispatch_tool(
    registry: ToolRegistry,
    name: str,
    arguments: dict[str, object],
) -> ToolResult:
    return asyncio.run(
        registry.dispatch(
            ToolCall(id=f"{name}-call", name=name, arguments=json.dumps(arguments)),
            context=ToolContext(timeout=5.0),
        )
    )
```

Run: `uv run pytest tests/unit/test_tools.py tests/unit/test_file_tools.py tests/unit/test_completion.py -q`

Expected: PASS。此步骤只迁移直接调用者；Agent 与 CLI 主入口在后续任务完成迁移，不把中间状态描述为全量回归通过。

---

## Task 3: 实现可取消 Shell 与跨平台进程树清理

**Files:**
- Modify: `src/coding_agent/executor.py`
- Modify: `tests/unit/test_executor.py`
- Modify: `src/coding_agent/cli.py` 的 Shell handler
- Modify: `tests/unit/test_cli.py` 的 Shell executor 替身

**Interfaces:**
- Consumes: Task 2 的 async dispatch、现有 `CommandResult` 与环境白名单。
- Produces: `async Executor.execute()`、共享 `_terminate_process_tree()`；超时产生可记录结果，取消清理后传播。

- [x] **Step 1: 先迁移普通成功、超时、截断和环境白名单测试**

在 `test_executor.py` 引入 `asyncio`，所有现有 `executor.execute(...)` 改成 `asyncio.run(executor.execute(...))`。保留原断言，特别检查：

```python
assert result.stdout == "1234"
assert result.stdout_truncated
assert result.stdout_length == 7
assert "omitted 3 of 7 characters" in format_observation(result)
```

Run: `uv run pytest tests/unit/test_executor.py -q`

Expected: FAIL；当前同步结果不能直接作为 awaitable 使用。

- [x] **Step 2: 写真实进程树超时清理测试**

测试只使用 pytest 临时目录和当前 Python，不访问项目仓库。新增以下辅助代码：

```python
import csv
import io
import signal
import subprocess


def pid_exists(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    completed = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        check=False,
    )
    return any(
        len(row) > 1 and row[1] == str(pid)
        for row in csv.reader(io.StringIO(completed.stdout))
    )


def spawn_tree_command(parent_pid_file: Path, child_pid_file: Path) -> str:
    source = (
        "import os, subprocess, sys, time; "
        "from pathlib import Path; "
        f"parent_file = Path({str(parent_pid_file)!r}); "
        f"child_file = Path({str(child_pid_file)!r}); "
        "child = subprocess.Popen("
        "[sys.executable, '-c', 'import time; time.sleep(60)']); "
        "parent_file.write_text(str(os.getpid()), encoding='utf-8'); "
        "child_file.write_text(str(child.pid), encoding='utf-8'); "
        "print('tree-ready', flush=True); "
        "time.sleep(60)"
    )
    return python_command(source)


async def wait_for_tree(parent_pid_file: Path, child_pid_file: Path) -> tuple[int, int]:
    for _ in range(250):
        if parent_pid_file.exists() and child_pid_file.exists():
            parent_pid = int(parent_pid_file.read_text(encoding="utf-8"))
            child_pid = int(child_pid_file.read_text(encoding="utf-8"))
            if pid_exists(parent_pid) and pid_exists(child_pid):
                return parent_pid, child_pid
        await asyncio.sleep(0.02)
    raise TimeoutError("测试进程树未及时启动")


async def wait_for_exit(*pids: int) -> None:
    for _ in range(250):
        if not any(pid_exists(pid) for pid in pids):
            return
        await asyncio.sleep(0.02)
    alive = [pid for pid in pids if pid_exists(pid)]
    raise AssertionError(f"受管进程仍然存活: {alive}")


def force_kill_test_process(pid: int) -> None:
    if not pid_exists(pid):
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
```

测试在失败时也清理自己创建的 PID，避免失败测试留下 60 秒进程：

```python
def test_timeout_kills_parent_and_child_and_returns_partial_output(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        parent_file = tmp_path / "parent.pid"
        child_file = tmp_path / "child.pid"
        executor = ShellExecutor(workspace=tmp_path)
        task = asyncio.create_task(
            executor.execute(
                spawn_tree_command(parent_file, child_file),
                timeout=0.2,
            )
        )
        parent_pid, child_pid = await wait_for_tree(parent_file, child_file)
        try:
            result = await asyncio.wait_for(task, timeout=8)
            assert result.timed_out is True
            assert result.exit_code is None
            assert "tree-ready" in result.stdout
            await wait_for_exit(parent_pid, child_pid)
        finally:
            force_kill_test_process(child_pid)
            force_kill_test_process(parent_pid)

    asyncio.run(scenario())
```

Run: `uv run pytest tests/unit/test_executor.py::test_timeout_kills_parent_and_child_and_returns_partial_output -q`

Expected: FAIL 或留下需由测试 finally 清理的孙进程；旧 `subprocess.run()` 超时只处理直接子进程，且同步接口不满足 Task 场景。

- [x] **Step 3: 写主动取消清理并重新抛出的失败测试**

```python
def test_cancellation_kills_parent_and_child_and_reraises(tmp_path: Path) -> None:
    async def scenario() -> None:
        parent_file = tmp_path / "parent.pid"
        child_file = tmp_path / "child.pid"
        executor = ShellExecutor(workspace=tmp_path)
        task = asyncio.create_task(
            executor.execute(
                spawn_tree_command(parent_file, child_file),
                timeout=30,
            )
        )
        parent_pid, child_pid = await wait_for_tree(parent_file, child_file)
        try:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=8)
            await wait_for_exit(parent_pid, child_pid)
        finally:
            force_kill_test_process(child_pid)
            force_kill_test_process(parent_pid)

    asyncio.run(scenario())
```

Run: `uv run pytest tests/unit/test_executor.py::test_cancellation_kills_parent_and_child_and_reraises -q`

Expected: FAIL；旧实现无法取消等待并清理进程树。

- [x] **Step 4: 实现原生异步子进程与共享清理路径**

`executor.py` 引入 `asyncio` 和 `signal`，Protocol 与执行器均改为 async。核心实现使用真正的异步进程和持久 `communicate()` Task：

```python
class ShellExecutor:
    async def execute(self, command: str, *, timeout: float) -> CommandResult:
        if not command.strip():
            raise ValueError("command 不能为空")
        if timeout <= 0:
            raise ValueError("timeout 必须大于 0")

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

        try:
            process = await asyncio.create_subprocess_exec(*self._argv(command), **kwargs)
        except OSError as exc:
            raise ExecutorError(f"无法启动 Shell 子进程: {exc}") from exc

        communication = asyncio.create_task(process.communicate())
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
                stdout=stdout_bytes.decode("utf-8", errors="replace"),
                stderr=stderr_bytes.decode("utf-8", errors="replace"),
                timed_out=True,
            )
        except asyncio.CancelledError as cancellation:
            try:
                await self._terminate_process_tree(process)
                await communication
            except Exception as cleanup_error:
                cancellation.add_note(f"Shell 进程清理失败: {cleanup_error}")
            raise

        return self._result(
            exit_code=process.returncode,
            stdout=stdout_bytes.decode("utf-8", errors="replace"),
            stderr=stderr_bytes.decode("utf-8", errors="replace"),
            timed_out=False,
        )
```

`asyncio.shield(communication)` 防止 `wait_for()` 超时把输出收集 Task 一并取消，确保终止后仍能读取管道中已产生的部分输出。不要恢复 `capture_output=True` 或同步 `text=True`，它们不是这里的异步 API 参数。

- [x] **Step 5: 实现 POSIX 与 Windows 各自的进程树终止**

```python
async def _terminate_process_tree(
    self,
    process: asyncio.subprocess.Process,
) -> None:
    if os.name == "nt":
        await self._terminate_windows_tree(process)
        return

    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return

    await asyncio.sleep(0.2)
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass

    try:
        await asyncio.wait_for(process.wait(), timeout=5)
    except TimeoutError as exc:
        raise ExecutorError(f"Shell 子进程在 SIGKILL 后仍未退出: PID {process.pid}") from exc


async def _terminate_windows_tree(
    self,
    process: asyncio.subprocess.Process,
) -> None:
    try:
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
    except OSError as exc:
        raise ExecutorError(f"无法启动 taskkill: {exc}") from exc

    try:
        stdout, stderr = await asyncio.wait_for(killer.communicate(), timeout=5)
    except TimeoutError as exc:
        killer.kill()
        await killer.communicate()
        raise ExecutorError("taskkill 执行超时") from exc

    if killer.returncode not in {0, 128}:
        diagnostic = (stderr or stdout).decode("utf-8", errors="replace").strip()
        raise ExecutorError(
            f"taskkill 清理失败: exit_code={killer.returncode}; {diagnostic}"
        )

    try:
        await asyncio.wait_for(process.wait(), timeout=5)
    except TimeoutError as exc:
        raise ExecutorError(f"Shell 子进程在 taskkill 后仍未退出: PID {process.pid}") from exc
```

taskkill 返回 128 仅表示目标已不存在的正常竞态；其他非零退出不得忽略。诊断不得包含原始 Shell 命令或环境变量。POSIX 先给整个进程组退出机会，再补 SIGKILL，避免只杀 PowerShell／`/bin/sh` 而留下 Python 孙进程。

- [x] **Step 6: 让 CLI Shell handler await 执行结果并保持日志语义**

```python
async def shell(
    arguments: dict[str, object],
    context: ToolContext,
) -> ToolResult:
    command = str(arguments["command"])
    result = await executor.execute(command, timeout=context.timeout)
    journal.record(command, result)
    return ToolResult(
        content=format_observation(result),
        is_error=result.timed_out or result.exit_code != 0,
    )
```

`test_cli.py` 两处 `lambda` executor 替身改成显式 async 函数，例如：

```python
async def failed_execute(command: str, *, timeout: float) -> CommandResult:
    return CommandResult(exit_code=1, stdout="", stderr="failed", timed_out=False)


monkeypatch.setattr(executor, "execute", failed_execute)
```

成功替身同样使用 async。`CommandJournal.record()` 和 `FinishTool` 不改。

- [x] **Step 7: 写取消命令不产生验证证据的测试**

```python
def test_cancelled_shell_is_not_recorded_as_finish_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        executor = ShellExecutor(workspace=tmp_path)

        async def blocking_execute(command: str, *, timeout: float) -> CommandResult:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        monkeypatch.setattr(executor, "execute", blocking_execute)
        registry = cli.build_tools(
            executor=executor,
            workspace=Workspace(tmp_path),
            allow_shell=True,
            allow_write=False,
        )
        task = asyncio.create_task(
            registry.dispatch(
                ToolCall(
                    id="shell-cancel",
                    name="shell",
                    arguments='{"command":"pytest -q"}',
                ),
                context=ToolContext(timeout=5.0),
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        finish_result = await registry.dispatch(
            ToolCall(
                id="finish-after-cancel",
                name="finish",
                arguments=json.dumps(
                    {"summary": "不应完成", "verification_command": "pytest -q"}
                ),
            ),
            context=ToolContext(timeout=5.0),
        )
        assert json.loads(finish_result.content)["error"]["type"] == "verification_required"

    asyncio.run(scenario())
```

该测试证明取消没有伪造失败或成功的 `CommandResult`，也没有让后续 finish 把取消当作验证证据。

- [x] **Step 8: 运行执行器与 CLI 工具组合测试**

Run: `uv run pytest tests/unit/test_executor.py tests/unit/test_cli.py::test_cli_records_failed_shell_result_for_finish tests/unit/test_cli.py::test_cli_records_successful_shell_result_and_finishes_with_real_diff tests/unit/test_cli.py::test_cancelled_shell_is_not_recorded_as_finish_evidence -q`

Expected: PASS；普通成功、非零退出、超时、部分输出、截断、环境白名单、父子进程超时清理、父子进程主动取消清理、取消无日志和既有日志接线全部通过。测试输出不得把“canceled”写成 `timed_out`。

---

## Task 4: 迁移 Agent 主循环并验证两个取消阶段

**Files:**
- Modify: `src/coding_agent/agent.py`
- Modify: `tests/conftest.py`
- Modify: `tests/unit/test_agent.py`
- Modify: `tests/scenarios/test_bug_fix.py`

**Interfaces:**
- Consumes: 异步 Model、异步 Registry 和兼容同步 handler。
- Produces: `async Agent.run()`；模型和工具阶段取消均不生成额外模型请求或错误反馈。

- [x] **Step 1: 写模型请求阶段取消测试**

```python
def test_agent_cancellation_during_model_call_does_not_retry() -> None:
    async def scenario() -> None:
        started = asyncio.Event()

        class BlockingModel:
            def __init__(self) -> None:
                self.requests: list[ModelRequest] = []

            async def complete(self, request: ModelRequest) -> ModelResponse:
                self.requests.append(request)
                started.set()
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

        model = BlockingModel()
        agent = Agent(
            model=model,
            tools=ToolRegistry(),
            environment="test",
            config=config(),
        )
        task = asyncio.create_task(agent.run("等待模型"))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(model.requests) == 1

    asyncio.run(scenario())
```

需要为 `test_agent.py` 增加 `import asyncio` 和 `ModelRequest` 导入。

- [x] **Step 2: 写工具执行阶段取消测试**

```python
def test_agent_cancellation_during_tool_finishes_handler_and_stops() -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        cleaned = asyncio.Event()
        registry = ToolRegistry()

        async def blocking_tool(
            arguments: dict[str, object],
            context: ToolContext,
        ) -> ToolResult:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()
            return ToolResult(content="unreachable")

        registry.register(
            ToolDefinition(
                name="blocking",
                description="Block until cancelled",
                parameters={"type": "object", "additionalProperties": False},
            ),
            blocking_tool,
        )
        model = FakeModel(
            [tool_response(ToolCall(id="block-1", name="blocking", arguments="{}"))]
        )
        agent = Agent(
            model=model,
            tools=registry,
            environment="test",
            config=config(),
        )
        task = asyncio.create_task(agent.run("执行可取消工具"))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned.is_set()
        assert len(model.requests) == 1

    asyncio.run(scenario())
```

- [x] **Step 3: 运行两个测试，确认旧同步入口失败**

Run: `uv run pytest tests/unit/test_agent.py::test_agent_cancellation_during_model_call_does_not_retry tests/unit/test_agent.py::test_agent_cancellation_during_tool_finishes_handler_and_stops -q`

Expected: FAIL；旧 Agent 把 coroutine 当普通响应／结果使用，且同步 FakeModel 与 StubExecutor 不符合新边界。

- [x] **Step 4: 最小化迁移 Agent，不捕获取消**

```python
class Agent:
    async def run(self, task: str) -> AgentResult:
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
                raise StepLimitExceeded(
                    f"已达到最大步数限制: {self._config.max_steps} 步"
                )
            if self._remaining(started) <= 0:
                raise TimeLimitExceeded("Agent 已达到总时间限制")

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
                result = await self._tools.dispatch(
                    call,
                    context=ToolContext(
                        timeout=min(self._config.command_timeout, remaining)
                    ),
                )
                if result.final_answer is not None:
                    if len(response.tool_calls) == 1:
                        messages.append(
                            Message(
                                role="tool",
                                content=result.content,
                                tool_call_id=call.id,
                            )
                        )
                        return AgentResult(
                            answer=result.final_answer,
                            steps=steps,
                            messages=tuple(messages),
                        )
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
                step_failed = step_failed or result.is_error

            if step_failed:
                consecutive_errors += 1
                if consecutive_errors >= self._config.max_consecutive_errors:
                    raise ConsecutiveErrorLimitExceeded("工具或响应达到连续错误限制")
            else:
                consecutive_errors = 0
```

这里唯一的结构变化是两个 `await` 和 `async def run()`。不要新增 `try/except CancelledError`、事件回调或任务队列。

- [x] **Step 5: 迁移 FakeModel、StubExecutor 和全部 Agent 测试**

```python
class FakeModel:
    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("FakeModel 没有剩余响应")
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response
```

`StubExecutor.execute()` 与 `registry_for()` 中的 shell handler 改为 async，并 await executor。所有 `test_agent.py` 的 `agent.run(...)` 均通过 `asyncio.run(agent.run(...))` 执行；pytest.raises 内的旧调用也做同样迁移。不要改变现有消息顺序、步数、限额、编辑授权、`invalid_finish` 和终止工具断言。

`test_bug_fix.py` 三个入口分别改为：

```python
result = asyncio.run(agent.run("复现失败测试并修复除法"))
```

另外两条场景使用各自原有 task 文本，不改 FakeModel 响应序列和真实工具。Run:

`uv run pytest tests/unit/test_agent.py tests/scenarios/test_bug_fix.py -q`

Expected: PASS。新增两项取消测试证明无额外模型请求，原有综合场景证明异步化没有破坏读取、编辑、测试、finish 和真实 diff。

---

## Task 5: 接入 CLI 生命周期并迁移剩余调用者

**Files:**
- Modify: `src/coding_agent/cli.py`
- Modify: `tests/unit/test_cli.py`
- Modify: `tests/e2e/test_live_model.py`

**Interfaces:**
- Consumes: `async Agent.run()`、AsyncClient、异步 Shell handler。
- Produces: 同步稳定入口 `main()`、内部 `_run()`、退出码 130 和 AsyncClient 关闭保证。

- [x] **Step 1: 写 Ctrl+C 取消清理与退出码测试**

在 `test_cli.py` 引入 `asyncio`、`collections.abc.Coroutine`，以及 `typing.Any` 和 `typing.Self`。测试驱动模拟 `asyncio.run()` 的 Ctrl+C 契约：先取消主 Task，等待 Agent 和 AsyncClient 清理，再向同步入口抛 KeyboardInterrupt。

```python
def test_ctrl_c_returns_130_after_agent_and_client_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    started = asyncio.Event()
    cleaned = False

    class ClosableClient:
        def __init__(self) -> None:
            self.closed = False

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *exception: object) -> None:
            self.closed = True

    client = ClosableClient()

    class BlockingAgent:
        def __init__(self, **kwargs: object) -> None:
            pass

        async def run(self, task: str) -> AgentResult:
            nonlocal cleaned
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned = True
            raise AssertionError("unreachable")

    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(cli, "Agent", BlockingAgent)
    real_asyncio_run = asyncio.run

    def interrupting_run(coroutine: Coroutine[Any, Any, int]) -> int:
        async def interrupt() -> int:
            task = asyncio.create_task(coroutine)
            await asyncio.wait_for(started.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            raise KeyboardInterrupt

        return real_asyncio_run(interrupt())

    monkeypatch.setattr(cli.asyncio, "run", interrupting_run)

    exit_code = cli.main(["--prompt", "等待取消"])
    captured = capsys.readouterr()

    assert exit_code == 130
    assert cleaned is True
    assert client.closed is True
    assert captured.out == ""
    assert "已取消" in captured.err
```

这里的 `Any` 只描述 Runner 接收的协程中间值，不替代 Agent 的公共返回类型。

- [x] **Step 2: 运行测试，确认当前 CLI 不支持该生命周期**

Run: `uv run pytest tests/unit/test_cli.py::test_ctrl_c_returns_130_after_agent_and_client_cleanup -q`

Expected: FAIL；当前使用同步 Client，且没有 `_run()`、Task 取消等待和 130 映射。

- [x] **Step 3: 实现一次 asyncio.run 的同步入口**

```python
async def _run(args: argparse.Namespace) -> int:
    if not args.prompt.strip():
        raise ConfigurationError("--prompt 不能为空")
    api_key = os.environ.get("OPENAI_API_KEY")
    model_name = os.environ.get("OPENAI_MODEL")
    if not api_key:
        raise ConfigurationError("缺少环境变量 OPENAI_API_KEY")
    if not model_name:
        raise ConfigurationError("缺少环境变量 OPENAI_MODEL")
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1/")

    config = AgentConfig(
        model=model_name,
        max_steps=args.max_steps,
        max_seconds=args.max_seconds,
        command_timeout=args.command_timeout,
    )
    root = Path.cwd()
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
        )
        result = await agent.run(args.prompt)

    print(result.answer)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)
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

`KeyboardInterrupt` 必须在 `asyncio.run()` 外层捕获。不要在 `_run()` 内吞掉 CancelledError 或直接返回 130，否则会绕开 Runner 的取消收尾。

- [x] **Step 4: 迁移 CLI 测试替身并运行完整 CLI 测试**

`FinalModel.complete()` 与 `RecordingAgent.run()` 改为 async。运行错误替身使用：

```python
async def fail_run(self: Agent, task: str) -> AgentResult:
    raise StepLimitExceeded("已达到最大步数限制: 8 步")


monkeypatch.setattr(cli.Agent, "run", fail_run)
```

增加正常完成后的 `ClosableClient.closed is True` 断言；保留 stdout 只含最终回答、stderr 不含 API Key、预算参数传递、两个授权开关及工具顺序的原断言。

Run: `uv run pytest tests/unit/test_cli.py -q`

Expected: PASS。该测试验证的是确定性的 Task 取消与 KeyboardInterrupt 映射；真实 Windows／POSIX 终端信号若未另行操作，记录为“真实终端 Ctrl+C 未验证”。

- [x] **Step 5: 迁移默认隔离的真实模型适配测试**

`test_live_model.py` 内部使用：

```python
async def _complete_async(
    request_messages: tuple[Message, ...],
    **overrides: object,
) -> ModelResponse:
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
        return await model.complete(request)


def _complete(
    request_messages: tuple[Message, ...],
    **overrides: object,
) -> ModelResponse:
    return asyncio.run(_complete_async(request_messages, **overrides))
```

导入 `ModelResponse`，保留 `live` marker、`CODING_AGENT_RUN_LIVE_TESTS=1` 和两个默认跳过测试的断言。本步骤不自动访问真实模型。

Run: `uv run pytest tests/e2e/test_live_model.py -q`

Expected: 2 SKIPPED，且没有网络访问。

---

## Task 6: 撰写第 10 章并完成全量验收记录

**Files:**
- Create: `book/foundations/10-async-cancellation.md`
- Create: `book/assets/images/chapter-10/cancellation-propagation.svg`
- Create: `book/assets/images/chapter-10/process-tree-cleanup.svg`
- Modify: `book/index.md`
- Modify: `book/roadmap.md`
- Modify: `zensical.toml`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/plans/2026-12-03-chapter-10-async-cancellation.md`

**Interfaces:**
- Consumes: 已通过的异步实现和真实测试输出。
- Produces: 可构建的第 10 章、M3 第三部分导航和可核对的验证记录。

- [x] **Step 1: 先运行全量代码回归并保存真实输出**

正常 uv 环境依次运行：

```bash
uv run pytest -m "not live" -q
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run coding-agent --help
uv run python -m coding_agent --help
```

若本机仍被既有 `.pth` GBK 解码问题阻断，当前 Windows 工作区使用：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest -m "not live" -q
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest -q
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m ruff check .
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m ruff format --check .
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m coding_agent --help
```

Expected: 离线、默认全量、lint、格式和模块入口成功；真实数字以本次输出为准，不沿用第 9 章的 185 项。console 入口若仍受本机环境问题阻断，如实记录，不能宣称通过。

- [x] **Step 2: 写第 10 章正文与两张原创 SVG**

正文至少包含：

1. **学习目标**：解释异步不等于并发执行更多工具，本章仍保持顺序多调用；目标是让等待可取消、资源可收尾。
2. **故障演示**：同步模型请求、同步 `time.sleep()` 和 `subprocess.run()` 下 Ctrl+C 的阻塞点；只杀 Shell 留下孙进程的实际进程树示意。
3. **原理**：Task cancellation、await 边界、CancelledError 与 Exception 的关系、shield 输出收集、超时与主动取消的不同结果。
4. **实现**：展示最终 `complete()`、`dispatch()`、`execute()`、`run()` 和 CLI `_run()` 的关键真实代码，配解释性注释，不粘贴与当前实现不同的伪代码。
5. **跨平台清理**：POSIX 进程组和 SIGTERM／SIGKILL；Windows 新进程组与 taskkill `/T /F`；普通派生进程范围和非沙箱声明。
6. **测试**：列出模型请求取消、退避取消、Registry 取消、Shell 成功／超时／截断、父子进程清理、Agent 两阶段取消、CLI 130 和 Bug 修复回归，并引用本次真实汇总。
7. **对照实验**：把 async subprocess 换成 `to_thread(subprocess.run)`，观察 Task 取消后子进程仍存活；实验只在临时目录启动可控测试进程，并用 finally 清理。
8. **提示与警告框**：解释“取消不是回滚”“已产生文件副作用不会自动撤销”“超时不等于进程组外所有进程都已隔离”。
9. **练习**：为取消后的 CommandJournal 写测试；给连续两次取消设计额外实验；说明为何取消不能计入连续错误。
10. **源码阅读与检查点**：只陈述本仓库已核对实现；Pi／Kimi Code 若未重新定位固定提交源码，不写未经核实的行为。

`cancellation-propagation.svg` 使用调用者 → Agent → Model／Tool → cleanup → CancelledError 的时序；`process-tree-cleanup.svg` 并排展示 POSIX 与 Windows，以及超时返回结果、主动取消继续传播两条出口。两张图均使用真实 XML SVG、清晰中文标签和无外部图片依赖。

- [x] **Step 3: 同步导航与项目文档**

在 `zensical.toml` 新增“第三部分：可恢复的持久内核（M3）”，只放已经存在的第 10 章，不为第 11–16 章创建空链接。`book/index.md` 和 `book/roadmap.md` 将第 10 章链接放入 M3，后续章节仍只显示标题。

`README.md`、`AGENTS.md` 和路线设计记录以下真实边界：异步模型与 Agent、同步／异步工具兼容、超时／取消差异、进程组／任务树清理、退出码 130；不得写“M3 已完成”，因为事件、会话、权限、隔离和恢复尚未实现。验证段落只写本步骤实际执行结果，历史章节记录保持原样。

- [x] **Step 4: 构建书籍并检查图片与链接**

```bash
uv run zensical build --clean
```

本机替代命令：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m zensical build --clean
```

随后解析两张 SVG 并确认第 10 章 HTML 已生成：

```bash
python -c "from pathlib import Path; import xml.etree.ElementTree as ET; paths=[Path('book/assets/images/chapter-10/cancellation-propagation.svg'), Path('book/assets/images/chapter-10/process-tree-cleanup.svg')]; [ET.parse(path) for path in paths]; assert Path('site/foundations/10-async-cancellation/index.html').is_file(); print('chapter 10 HTML and SVG checks passed')"
```

Expected: 构建成功，无 Broken link；HTML 存在，两张 SVG 均可解析。若站点实际输出路径不同，以构建工具真实输出为准修正命令，不猜测线上地址。

- [x] **Step 5: 明确未执行的外部验证**

真实模型只有在调用者已配置受控环境密钥并明确选择运行时才执行：

```bash
export CODING_AGENT_RUN_LIVE_TESTS=1
uv run pytest -m live -q
```

PowerShell 对应命令：

```powershell
$env:CODING_AGENT_RUN_LIVE_TESTS = "1"
uv run pytest -m live -q
```

密钥只从环境读取，不写入正文、计划、日志或测试。没有实际运行时，写“第 10 章真实模型未验证”。CI、Publish book 和线上 Pages 只有在用户另行授权推送且对应运行结束后才能核对；否则均写“未验证”。本计划不包含 commit 或 push 操作。

- [x] **Step 6: 最终自审**

逐项核对：模型请求和退避可取消、Shell 超时与取消共用清理但结果不同、父子进程无遗留、取消不产生额外模型请求、取消不进入连续错误、日志与 finish 行为保留、两个授权开关独立、CLI 资源关闭且映射 130、两条历史消息契约不变。最后运行 `git diff --check` 和 `git status --short`，只报告实际变更，不执行 Git 写操作。

---

## Implementation Record（2026-12-03）

- 六个任务均已按实际代码完成；没有新增依赖、事件协议、会话、统一权限、Docker、MCP 或其他后续章节骨架。
- 本机继续使用计划给定的 `PYTHONPATH=... python -S -m ...` 替代命令，绕过既有 `.pth` GBK 解码问题；本章未修复该无关环境问题。
- 离线回归：`195 passed, 5 skipped, 2 deselected`。5 项跳过均为既有 Windows 符号链接权限限制。
- 默认全量：`195 passed, 7 skipped`。除上述 5 项外，2 项真实模型测试按既有开关跳过，没有访问真实模型。
- `ruff check .` 通过；`ruff format --check .` 报告 45 个文件均已格式化。
- `python -m coding_agent --help` 已通过；本机已安装 console 入口未验证。
- `zensical build --clean` 最终构建成功并报告 `No issues found`；`site/foundations/10-async-cancellation/index.html` 存在，两张 SVG 均通过 XML 解析且已复制到站点。
- 实施前 `git diff --check` 通过；实现提交 `6cbe5cfb36689d65bc03dee45ac69a9a4291da56` 已推送到 `main`，提交后工作区干净。未使用分支或 worktree。
- 实施中修复了一个迁移回归：异步子进程返回 bytes 后，新增 `_decode_output()` 统一 CRLF／CR 为 LF，保持旧 `subprocess.run(text=True)` 的 universal-newlines 行为。
- Registry 取消测试曾可能因旧同步 dispatch 直接返回 coroutine 而形成假阳性，因此补充同步 handler 的统一 await 契约测试，获得有效红灯后再实现。
- Windows 本机真实 Shell → Python 父进程 → Python 孙进程的超时与主动取消清理测试均通过；POSIX 分支本机未验证，Ubuntu CI 已运行并通过对应离线测试。
- CLI Ctrl+C 测试模拟事件循环中断并验证 Agent 与客户端清理、stderr 和退出码 130；真实终端信号未验证。
- 实现提交 `6cbe5cf` 的 CI 运行 `47144026851` 已完成并成功，Ubuntu 与 Windows 的依赖安装、console／module 入口、lint、格式、离线测试和书籍构建步骤均通过；本机 console 入口仍未验证。
- 实现提交 `6cbe5cf` 的 Publish book 运行 `47144026774` 已完成并成功，构建与 Pages 部署均通过；线上第 10 章正文和两张 SVG 已实际读取核对。
- 第 10 章真实模型与真实终端 Ctrl+C 仍未验证；历史章节记录不构成本章外部验收。
