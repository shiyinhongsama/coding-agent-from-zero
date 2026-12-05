# 第 15 章：Executor 抽象与 Docker 隔离 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans in the current session to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking. Do not use subagents for this repository task.

**Goal:** 让同一组工具通过现有 `Executor` 协议绑定本地 Shell 或每次调用独立容器的 Docker 后端，统一工作区、环境白名单、输出、超时、取消和清理契约，并提供默认离线的确定性测试、显式真实 Docker 集成测试、第 15 章中文正文和两张原创 SVG。

**Architecture:** 保留 `executor.py` 中已有的 `Executor`、`CommandResult` 和 `ShellExecutor`，只提取共享的输出与环境辅助函数。新建 `docker_executor.py`，用 argv 调用 Docker CLI，每次执行创建一个唯一命名、`--rm`、无网络、只读根文件系统且仅挂载当前 Workspace 的 Linux 容器；超时和取消通过容器名执行 `docker rm --force`，而不是只终止 Docker 客户端。CLI 仅负责后端组装，并在非交互 autonomous＋local 时失败关闭；权限、事件、会话树和 finish 证据路径不变。

**Tech Stack:** Python 3.12+、uv、asyncio、typing.Protocol、pathlib、subprocess argv、Docker CLI、固定教学镜像 `python:3.12-alpine`、pytest、Ruff、Zensical、GitHub Actions、原创 SVG；不新增 Python Docker SDK 或 Agent 框架。

## Global Constraints

- 只完成第 15 章“Executor 抽象与 Docker 隔离”。不提前实现第 16 章崩溃恢复与副作用不重放，也不实现扩展、MCP、子 Agent、ACP、SSH、流式终端或后台任务。
- 现有 `Executor` Protocol 已经存在，禁止在正文中声称本章从零新增该抽象，也禁止无意义地把 `ShellExecutor` 重命名为 `LocalExecutor`。书中将“local”作为后端选项，将 `ShellExecutor` 作为其当前实现名。
- 统一签名为 `execute(command: str, *, timeout: float) -> CommandResult`；`description` 用于 Agent 环境说明。工具定义、顺序多调用、权限审计、会话格式和 `AgentResult` 不变。
- Docker 后端使用 `python:3.12-alpine`、`--pull never`、`--network none`、`--read-only`、`--cap-drop ALL`、`--security-opt no-new-privileges:true`、`--pids-limit 128`、`--memory 512m`、`--cpus 1`、独立可写 `/workspace` 和 64 MiB `noexec,nosuid` tmpfs `/tmp`。
- Workspace 挂载仍然可写，容器中的 Shell 可修改挂载目录及 `.git`；文件工具仍在宿主机操作同一 resolved Workspace。Docker daemon、宿主机内核、镜像供应链和已挂载目录属于明确信任边界，不宣称容器是绝对安全边界。
- 容器环境只显式设置 `PYTHONIOENCODING=utf-8`、`LANG=C.UTF-8`、`HOME=/tmp`；Docker 客户端环境只继承本地进程已有的白名单变量，任何 `OPENAI_API_KEY` 都不得隐式进入客户端或容器。
- POSIX 主机使用当前 `uid:gid` 运行容器，减少 bind mount 产生 root 拥有文件；Windows 要求 Docker Desktop 的 Linux 容器模式，不伪造 Windows 容器支持。
- 普通测试不需要 Docker、网络、真实模型或真实用户目录。真实 Docker 测试同时使用 `docker` marker、`CODING_AGENT_RUN_DOCKER_TESTS=1` 和 Docker CLI 可用性检查；离线筛选为 `-m "not live and not docker"`。
- CI 保持 Ubuntu／Windows 默认离线路径；仅 Ubuntu 显式拉取教学镜像并运行 Docker 集成测试。真实 Docker 只有实际运行并核对后才可记录为通过。
- 本机已实际执行 `docker version`，结果为 `docker: command not found`、退出码 127。本机真实 Docker 因此未验证；不得安装 Docker、拉取镜像或用 Stub 结果冒充真实结果。
- 本机既有 `.pth` GBK 问题只使用既定 `python -S -m ...` 与显式 `PYTHONPATH` 替代命令绕过，不在本章修复无关环境。
- 第 15 章新建 `book/core/15-executor-docker-isolation.md`，不迁移第 6–11 章，不创建第 16 章或后续空页面。
- 书籍按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织。代码来自最终实现，检查点只记录实际执行结果。
- 未经用户另行明确要求，不执行项目仓库的 commit、push 或其他 Git 写操作。本计划不包含提交或发布授权。

---

## Current State and File Map

计划写入前基线为 `286ff9e`，工作区干净，第 1–14 章已发布。`Executor`、`CommandResult` 和 `ShellExecutor` 已存在；`build_tools()` 目前把参数写死为 `ShellExecutor`，CLI 固定创建本地后端。本机 Docker 不可用，因此本章只能完成离线实现与测试，真实容器结果留待显式可用环境。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/executor.py` | 保留现有公共协议与本地实现；提取共享输出解码、截断、CommandResult 构造和宿主机环境白名单 |
| `src/coding_agent/docker_executor.py` | 新建：Docker argv、唯一容器名、固定隔离参数、每次调用生命周期、超时与取消清理 |
| `src/coding_agent/cli.py` | 修改：build_tools 消费 Executor Protocol；新增 `--executor` 和 `--docker-image`；非交互 autonomous＋local 失败关闭 |
| `tests/unit/test_docker_executor.py` | 新建：无 Docker 的 argv、输出、启动失败、超时、取消和清理测试 |
| `tests/unit/test_executor.py` | 保持并运行现有本地真实子进程回归，不弱化断言 |
| `tests/unit/test_cli.py` | 修改：Protocol 类型、后端默认值、Docker 组装、无人值守边界和旧交互契约 |
| `tests/scenarios/test_executor_backends.py` | 新建：Fake Model＋自定义 Executor＋真实 Workspace／Git 验证工具、权限、命令证据与 finish 不漂移 |
| `tests/e2e/test_docker_integration.py` | 新建：默认跳过的真实容器读写、环境隔离、超时与容器清理验证 |
| `pyproject.toml` | 新增 docker marker；不新增依赖 |
| `.github/workflows/ci.yml` | 离线筛选排除 docker；Ubuntu 显式拉取镜像并运行真实 Docker 测试 |
| `.github/workflows/book.yml` | 书籍构建前测试明确排除 live 与 docker |
| `book/core/15-executor-docker-isolation.md` | 新建第 15 章正文 |
| `book/assets/images/chapter-15/executor-contract.svg` | 新建：工具、统一协议与两个后端的边界 |
| `book/assets/images/chapter-15/docker-lifecycle.svg` | 新建：挂载、隔离参数、超时／取消和按名清理 |
| `book/index.md`、`book/roadmap.md`、`zensical.toml` | 更新第 15 章入口、M3 实际进度和导航 |
| `README.md`、`AGENTS.md` | 同步后端用法、安全边界、测试开关和真实验证状态 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 更新第 15 章实际进度，保留第 16 章与 M3 验收边界 |
| `docs/superpowers/plans/2026-12-05-chapter-15-executor-docker-isolation.md` | 本计划；实施时逐项勾选并记录真实偏差与验证结果 |

## Fixed Public Contracts

```python
class Executor(Protocol):
    @property
    def description(self) -> str: ...

    async def execute(self, command: str, *, timeout: float) -> CommandResult: ...


class DockerExecutor:
    def __init__(
        self,
        *,
        workspace: Path,
        image: str = "python:3.12-alpine",
        docker_binary: str = "docker",
        max_output_chars: int = 12000,
    ) -> None: ...

    @property
    def description(self) -> str: ...

    async def execute(self, command: str, *, timeout: float) -> CommandResult: ...


def build_tools(
    *,
    executor: Executor,
    workspace: Workspace,
    approvals: ApprovalService,
) -> ToolRegistry: ...


def create_executor(
    *,
    backend: str,
    workspace: Path,
    docker_image: str,
) -> Executor: ...
```

Docker 成功与非零命令退出都返回 `CommandResult`。无法启动 Docker CLI、超时清理失败或取消清理失败属于 `ExecutorError`／取消备注；超时成功清理后返回 `exit_code=None, timed_out=True`，取消成功清理后重新抛出 `CancelledError`。正常退出由 `--rm` 删除容器，异常路径额外按唯一名称强制删除。

### Task 1: 共享结果契约与 DockerExecutor

**Files:**
- Modify: `src/coding_agent/executor.py`
- Create: `src/coding_agent/docker_executor.py`
- Test: `tests/unit/test_docker_executor.py`
- Regression: `tests/unit/test_executor.py`

**Interfaces:**
- Consumes: 现有 `CommandResult`、`ExecutorError` 和 `asyncio.create_subprocess_exec()`。
- Produces: `DockerExecutor`、`decode_output(bytes) -> str`、`make_command_result(...)` 和 `host_environment() -> dict[str, str]`。

- [x] **Step 1: 写 Docker 配置与输出失败测试**

```python
import asyncio
import os
from pathlib import Path

import pytest

from coding_agent.docker_executor import DockerExecutor
from coding_agent.errors import ExecutorError


def test_docker_argv_has_fixed_isolation_and_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    executor = DockerExecutor(workspace=tmp_path)

    argv = executor._run_argv("printf ok", "coding-agent-test")

    assert argv[:3] == ["docker", "run", "--rm"]
    assert "--pull" in argv and argv[argv.index("--pull") + 1] == "never"
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--workdir") + 1] == "/workspace"
    assert argv[argv.index("--volume") + 1] == f"{tmp_path.resolve()}:/workspace"
    assert argv[-4:] == ["python:3.12-alpine", "/bin/sh", "-c", "printf ok"]
    assert "must-not-leak" not in argv
    assert not any("OPENAI_API_KEY" in item for item in argv)


def test_missing_workspace_and_invalid_limits_fail_before_docker(
    tmp_path: Path,
) -> None:
    with pytest.raises(ExecutorError, match="工作区不存在"):
        DockerExecutor(workspace=tmp_path / "missing")
    with pytest.raises(ValueError, match="max_output_chars"):
        DockerExecutor(workspace=tmp_path, max_output_chars=0)
    executor = DockerExecutor(workspace=tmp_path)
    with pytest.raises(ValueError, match="command"):
        asyncio.run(executor.execute(" ", timeout=1))
    with pytest.raises(ValueError, match="timeout"):
        asyncio.run(executor.execute("true", timeout=0))
```

- [x] **Step 2: 运行测试并确认 RED**

Run:

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest tests/unit/test_docker_executor.py -q
```

Expected: collection FAIL，错误为 `ModuleNotFoundError: coding_agent.docker_executor`。

- [x] **Step 3: 提取共享输出和宿主环境辅助函数**

在 `executor.py` 增加以下模块函数，并让 `ShellExecutor` 的三处结果构造与 `_child_environment()` 复用它们；保持现有公开字段和清理逻辑不变：

```python
def decode_output(value: bytes) -> str:
    decoded = value.decode("utf-8", errors="replace")
    return decoded.replace("\r\n", "\n").replace("\r", "\n")


def host_environment() -> dict[str, str]:
    names = (
        "PATH", "PATHEXT", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR",
        "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL",
    )
    environment = {name: os.environ[name] for name in names if name in os.environ}
    environment["PYTHONIOENCODING"] = "utf-8"
    return environment


def make_command_result(
    *,
    exit_code: int | None,
    stdout: bytes,
    stderr: bytes,
    timed_out: bool,
    max_output_chars: int,
) -> CommandResult:
    decoded_stdout = decode_output(stdout)
    decoded_stderr = decode_output(stderr)

    def truncate(value: str) -> tuple[str, bool]:
        if len(value) <= max_output_chars:
            return value, False
        return value[:max_output_chars], True

    short_stdout, stdout_truncated = truncate(decoded_stdout)
    short_stderr, stderr_truncated = truncate(decoded_stderr)
    return CommandResult(
        exit_code=exit_code,
        stdout=short_stdout,
        stderr=short_stderr,
        timed_out=timed_out,
        stdout_truncated=stdout_truncated,
        stderr_truncated=stderr_truncated,
        stdout_length=len(decoded_stdout),
        stderr_length=len(decoded_stderr),
    )
```

`ShellExecutor.execute()` 的三个返回点统一调用：

```python
return make_command_result(
    exit_code=exit_code,
    stdout=stdout_bytes,
    stderr=stderr_bytes,
    timed_out=timed_out,
    max_output_chars=self._max_output_chars,
)
```

- [x] **Step 4: 实现完整 DockerExecutor**

```python
import asyncio
import os
import uuid
from pathlib import Path

from coding_agent.errors import ExecutorError
from coding_agent.executor import CommandResult, host_environment, make_command_result


class DockerExecutor:
    def __init__(
        self,
        *,
        workspace: Path,
        image: str = "python:3.12-alpine",
        docker_binary: str = "docker",
        max_output_chars: int = 12000,
    ) -> None:
        resolved = workspace.expanduser().resolve()
        if not resolved.is_dir():
            raise ExecutorError(f"工作区不存在或不是目录: {resolved}")
        if not image.strip():
            raise ValueError("image 不能为空")
        if not docker_binary.strip():
            raise ValueError("docker_binary 不能为空")
        if max_output_chars <= 0:
            raise ValueError("max_output_chars 必须大于 0")
        self._workspace = resolved
        self._image = image
        self._docker_binary = docker_binary
        self._max_output_chars = max_output_chars

    @property
    def description(self) -> str:
        return (
            f"backend=docker; image={self._image}; shell=/bin/sh; "
            f"workspace={self._workspace}; container_workspace=/workspace; network=none"
        )

    def _run_argv(self, command: str, container_name: str) -> list[str]:
        argv = [
            self._docker_binary, "run", "--rm", "--name", container_name,
            "--pull", "never", "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--pids-limit", "128", "--memory", "512m", "--cpus", "1",
            "--init", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
            "--workdir", "/workspace", "--volume",
            f"{self._workspace}:/workspace", "--env", "PYTHONIOENCODING=utf-8",
            "--env", "LANG=C.UTF-8", "--env", "HOME=/tmp",
            "--label", "coding-agent.managed=true",
        ]
        if os.name == "posix":
            argv.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
        argv.extend([self._image, "/bin/sh", "-c", command])
        return argv

    async def execute(self, command: str, *, timeout: float) -> CommandResult:
        if not command.strip():
            raise ValueError("command 不能为空")
        if timeout <= 0:
            raise ValueError("timeout 必须大于 0")
        container_name = f"coding-agent-{uuid.uuid4().hex}"
        try:
            process = await asyncio.create_subprocess_exec(
                *self._run_argv(command, container_name),
                cwd=self._workspace,
                env=host_environment(),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise ExecutorError(f"无法启动 Docker CLI: {exc}") from exc

        communication = asyncio.create_task(process.communicate())
        try:
            stdout, stderr = await asyncio.wait_for(
                asyncio.shield(communication), timeout=timeout
            )
        except TimeoutError:
            await self._remove_container(container_name)
            stdout, stderr = await communication
            return make_command_result(
                exit_code=None, stdout=stdout, stderr=stderr, timed_out=True,
                max_output_chars=self._max_output_chars,
            )
        except asyncio.CancelledError as cancellation:
            try:
                await self._remove_container(container_name)
                await communication
            except Exception as cleanup_error:
                cancellation.add_note(f"Docker 容器清理失败: {cleanup_error}")
            raise
        return make_command_result(
            exit_code=process.returncode, stdout=stdout, stderr=stderr,
            timed_out=False, max_output_chars=self._max_output_chars,
        )

    async def _remove_container(self, container_name: str) -> None:
        try:
            cleanup = await asyncio.create_subprocess_exec(
                self._docker_binary, "rm", "--force", container_name,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=host_environment(),
            )
        except OSError as exc:
            raise ExecutorError(f"无法启动 docker rm: {exc}") from exc
        try:
            stdout, stderr = await asyncio.wait_for(cleanup.communicate(), timeout=10)
        except TimeoutError as exc:
            cleanup.kill()
            await cleanup.communicate()
            raise ExecutorError("docker rm 执行超时") from exc
        except asyncio.CancelledError:
            cleanup.kill()
            await cleanup.communicate()
            raise
        if cleanup.returncode != 0:
            diagnostic = (stderr or stdout).decode("utf-8", errors="replace").strip()
            raise ExecutorError(
                f"Docker 容器清理失败: exit_code={cleanup.returncode}; {diagnostic}"
            )
```

- [x] **Step 5: 用持久通信替身验证超时与取消**

测试替身实现 `communicate()`、`wait()`、`kill()`、`pid` 和 `returncode`。主进程在收到 fake `docker rm --force <name>` 前保持等待；清理进程返回 `(b"", b"")` 和 0。断言主进程收到清理、部分输出保留、超时返回 `exit_code=None`，取消重新抛出 `CancelledError`；另断言输出按字符截断且 CRLF 归一化，启动 `OSError` 转为 `ExecutorError`。替身只验证控制流，不断言真实容器已经删除。

```python
async def exercise_timeout(executor: DockerExecutor) -> CommandResult:
    return await executor.execute("printf ready; sleep 30", timeout=0.01)


async def exercise_cancellation(executor: DockerExecutor) -> None:
    task = asyncio.create_task(executor.execute("sleep 30", timeout=30))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
```

- [x] **Step 6: 运行新测试与本地执行器回归**

Run:

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest tests/unit/test_docker_executor.py tests/unit/test_executor.py -q
```

Expected: 全部 PASS；既有 8 项 ShellExecutor 测试保持原断言，包括 Windows 父子进程超时和取消清理。

### Task 2: CLI 后端选择与无人值守边界

**Files:**
- Modify: `src/coding_agent/cli.py`
- Test: `tests/unit/test_cli.py`

**Interfaces:**
- Consumes: Task 1 的 `Executor`、`ShellExecutor`、`DockerExecutor`。
- Produces: `create_executor(...) -> Executor` 与 CLI 参数 `--executor {local,docker}`、`--docker-image IMAGE`。

- [x] **Step 1: 写失败测试**

```python
def test_executor_defaults_to_local() -> None:
    args = cli.build_parser().parse_args(["--prompt", "任务"])
    assert args.executor == "local"
    assert args.docker_image == "python:3.12-alpine"


def test_create_executor_selects_docker(tmp_path: Path) -> None:
    executor = cli.create_executor(
        backend="docker", workspace=tmp_path, docker_image="python:3.12-alpine"
    )
    assert isinstance(executor, cli.DockerExecutor)
    assert "backend=docker" in executor.description


def test_non_interactive_autonomous_rejects_local_before_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: False)
    exit_code = cli.main([
        "--prompt", "任务", "--permission-mode", "autonomous",
        "--trust-workspace", "--executor", "local",
    ])
    assert exit_code == 2
    assert "Docker" in capsys.readouterr().err
    assert not (user_data_dir() / "sessions").exists()
```

另加交互 local autonomous 测试：stdin／stderr 均为 TTY，FinalModel 直接回答，结果仍为 0，证明第 14 章受监督边界未被误删。

- [x] **Step 2: 运行测试并确认 RED**

Run:

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest tests/unit/test_cli.py -q
```

Expected: 新测试因缺少 `args.executor`、`create_executor` 或 Docker 导入而 FAIL，旧测试不得通过删改断言来适应。

- [x] **Step 3: 实现最小组装层**

```python
from coding_agent.docker_executor import DockerExecutor
from coding_agent.executor import Executor, ShellExecutor, format_observation


def create_executor(
    *, backend: str, workspace: Path, docker_image: str
) -> Executor:
    if backend == "local":
        return ShellExecutor(workspace=workspace)
    if backend == "docker":
        return DockerExecutor(workspace=workspace, image=docker_image)
    raise ConfigurationError(f"未知 Executor 后端: {backend}")
```

把 `build_tools()` 的 `executor` 标注改为 `Executor`，把 Shell 描述改为“在当前工作区执行一条 Shell 命令；具体 Shell 与隔离边界由 Executor 环境说明给出”。解析器新增：

```python
parser.add_argument("--executor", choices=("local", "docker"), default="local")
parser.add_argument("--docker-image", default="python:3.12-alpine")
```

在策略构造前计算：

```python
interactive = sys.stdin.isatty() and sys.stderr.isatty()
if mode is PermissionMode.AUTONOMOUS and not interactive and args.executor != "docker":
    raise ConfigurationError("非交互 autonomous 必须使用 --executor docker 或等价外部沙箱")
```

用 `create_executor(backend=args.executor, workspace=root, docker_image=args.docker_image)` 替换固定实例化；`TerminalApprovalHandler()` 仍只在 `interactive` 时安装。Docker 可用性不在参数解析阶段猜测，实际启动失败由 ExecutorError 报告。

- [x] **Step 4: 运行 CLI 与权限综合回归**

Run:

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest tests/unit/test_cli.py tests/scenarios/test_permission_scenarios.py -q
```

Expected: 全部 PASS；非交互 supervised 仍失败关闭，交互 local autonomous 保持兼容，非交互 autonomous＋local 在创建会话前退出 2。

### Task 3: 跨后端综合场景与真实 Docker 隔离

**Files:**
- Create: `tests/scenarios/test_executor_backends.py`
- Create: `tests/e2e/test_docker_integration.py`
- Modify: `pyproject.toml`
- Modify: `.github/workflows/ci.yml`
- Modify: `.github/workflows/book.yml`

**Interfaces:**
- Consumes: `build_tools(executor: Executor, ...)`、Agent 事件订阅、CommandJournal、FinishTool。
- Produces: 可重复的跨后端离线场景与显式 `docker` 集成测试。

- [x] **Step 1: 写离线综合场景**

在临时 Git 仓库创建并提交错误 `calculator.py`，Fake Model 依次发出 `edit_file`、`shell`、`finish`。自定义 `RecordingExecutor` 实现 Executor Protocol，在 `execute()` 中读取宿主机 Workspace 文件并返回成功 `CommandResult`；它只替代命令运行，不替代文件、权限、Git diff 或 finish。收集 `PermissionChecked`，断言后端 description 进入 Agent 环境、编辑后的源码对执行器可见、finish 的 verification 使用同一原始命令、diff 含真实修改且权限审计顺序不变。

```python
class RecordingExecutor:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.commands: list[str] = []

    @property
    def description(self) -> str:
        return "backend=recording; workspace=" + str(self.workspace)

    async def execute(self, command: str, *, timeout: float) -> CommandResult:
        self.commands.append(command)
        source = (self.workspace / "calculator.py").read_text(encoding="utf-8")
        return CommandResult(
            exit_code=0 if "return a / b" in source else 1,
            stdout=source, stderr="", timed_out=False,
        )
```

- [x] **Step 2: 运行综合场景**

Run:

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest tests/scenarios/test_executor_backends.py -q
```

Expected: PASS；无需 Docker 或网络。

- [x] **Step 3: 添加默认跳过的真实 Docker 测试**

```python
import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from coding_agent.docker_executor import DockerExecutor

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(
        os.environ.get("CODING_AGENT_RUN_DOCKER_TESTS") != "1"
        or shutil.which("docker") is None,
        reason="需要 CODING_AGENT_RUN_DOCKER_TESTS=1、Docker CLI 和 Linux daemon",
    ),
]


def managed_containers() -> set[str]:
    completed = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=coding-agent.managed=true"],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    return set(completed.stdout.splitlines())


def test_real_container_shares_only_workspace_and_hides_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    executor = DockerExecutor(workspace=tmp_path)
    before = managed_containers()
    result = asyncio.run(executor.execute(
        "test \"$PWD\" = /workspace && "
        "test -z \"$OPENAI_API_KEY\" && printf fixed > result.txt && printf ok",
        timeout=30,
    ))
    assert result.exit_code == 0, result.stderr
    assert result.stdout == "ok"
    assert (tmp_path / "result.txt").read_text(encoding="utf-8") == "fixed"
    assert managed_containers() == before


def test_real_timeout_returns_partial_output_and_removes_container(
    tmp_path: Path,
) -> None:
    executor = DockerExecutor(workspace=tmp_path)
    before = managed_containers()
    result = asyncio.run(executor.execute("printf ready; sleep 30", timeout=1))
    assert result.timed_out is True
    assert result.exit_code is None
    assert "ready" in result.stdout
    assert managed_containers() == before
```

- [x] **Step 4: 注册 marker 并配置 CI**

`pyproject.toml` 的 markers 增加：

```toml
"docker: requires Docker CLI, a Linux daemon, and an explicitly pulled image",
```

CI 与书籍工作流的普通测试统一使用：

```bash
uv run pytest -m "not live and not docker" -q
```

仅 Ubuntu 追加两个独立步骤：

```yaml
      - name: Pull chapter Docker image
        if: runner.os == 'Linux'
        run: docker pull python:3.12-alpine

      - name: Run real Docker integration tests
        if: runner.os == 'Linux'
        env:
          CODING_AGENT_RUN_DOCKER_TESTS: "1"
        run: uv run pytest -m docker -q
```

- [x] **Step 5: 验证默认隔离并记录本机限制**

Run:

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest tests/e2e/test_docker_integration.py -q
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest -m "not live and not docker" -q
```

Expected: Docker 文件 2 项 SKIP；离线全量 PASS，Docker 2 项 deselected。真实 Docker 本机未验证，CI 也只有实际运行后才能记录。

### Task 4: 第 15 章正文、配图与文档同步

**Files:**
- Create: `book/core/15-executor-docker-isolation.md`
- Create: `book/assets/images/chapter-15/executor-contract.svg`
- Create: `book/assets/images/chapter-15/docker-lifecycle.svg`
- Modify: `book/index.md`
- Modify: `book/roadmap.md`
- Modify: `zensical.toml`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`

**Interfaces:**
- Consumes: 最终代码、测试输出和本机 Docker 不可用事实。
- Produces: 与实现一致的可构建中文章节和导航，不提前产生发布记录。

- [x] **Step 1: 写正文与两张原创 SVG**

正文必须完整覆盖：现有 Executor 契约、本地 Shell 风险、一次命令一个容器、argv 而非宿主机 Shell 拼接、固定隔离参数、环境白名单、UID/GID、Workspace 可写、Docker daemon 与内核信任边界、超时与取消按容器名清理、本地未验证与 CI 验证的区别。章节示例直接使用最终代码和实际命令，不声称已经实现第 16 章恢复。

SVG 1 表示 `ToolRegistry → Executor Protocol → ShellExecutor／DockerExecutor → CommandResult`；SVG 2 表示 `Host Workspace ↔ /workspace`、无网络、只读根、tmpfs、唯一容器名和 `docker rm --force`。文字使用中文，源文件为可解析 XML，不引用外部图片。

- [x] **Step 2: 同步入口与安全说明**

在第 15 章加入导航和链接；README 给出：

```bash
uv run coding-agent --prompt "运行测试" --allow-shell --executor docker
uv run coding-agent --prompt "按项目规则处理任务" --permission-mode autonomous --trust-workspace --executor docker
```

明确 `docker pull python:3.12-alpine` 是使用前的显式准备，`--pull never` 不会暗中下载。普通读者不需要 Docker；真实测试需 `CODING_AGENT_RUN_DOCKER_TESTS=1`。AGENTS 删除“第 15 章尚未开始”的旧状态，但不把第 16 章标为完成。

- [x] **Step 3: 构建书籍并解析 HTML／SVG**

Run:

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m zensical build --clean
```

Expected: 构建成功且无 Broken link；`site/core/15-executor-docker-isolation/index.html` 存在，两张源 SVG 与构建产物均通过 `xml.etree.ElementTree.parse()`。

### Task 5: 最终回归与交付核对

**Files:**
- Modify: 本计划中已完成复选框和实际结果记录
- Modify: `book/core/15-executor-docker-isolation.md`、`README.md`、`AGENTS.md` 和路线规格中的验证数字

**Interfaces:**
- Consumes: 所有先前任务的最终实现。
- Produces: 可审计的本机验证结果；不包含未授权提交或未发生的真实 Docker／CI／Pages 结果。

- [x] **Step 1: 格式化和静态检查**

Run:

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m ruff format .
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m ruff check .
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m ruff format --check .
```

Expected: 三次均退出 0；若格式化改变代码，之后重跑全部测试。

- [x] **Step 2: 默认全量与离线全量**

分别运行：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest -m "not live and not docker"
```

Expected: 默认全量 PASS，2 项 live 与 2 项 docker SKIP，既有 Windows 符号链接权限跳过保留；离线全量 PASS，live 与 docker 各 2 项 deselected。以实际输出更新数字，不预写通过数。

- [x] **Step 3: 验证两个入口与配置错误**

运行模块和 console 的 `--help`，以及非交互 autonomous＋local 的最小配置场景。模块入口预期包含 `--executor {local,docker}` 和 `--docker-image`；console 若仍受 `.pth` GBK 问题阻断则如实记录，不冒充通过。配置错误预期退出 2、写 stderr、无会话残留、不启动模型或 Docker。

- [x] **Step 4: 最终安全与差异检查**

检查 `git diff --check`、工作区状态和变更清单；搜索本次差异中的 API Key 样式和秘密值，确保只有占位符。确认没有第 16 章实现、没有真实 Docker 成功声明、没有提交或推送。最终正文、README 和计划只保留实际观察到的数字与限制。


---

## Implementation Record（2026-12-05）

### 实际偏差

- 真实 Docker 测试最初命名为 `tests/e2e/test_docker_executor.py`，与 `tests/unit/test_docker_executor.py` 同名。完整收集触发 pytest `import file mismatch`，因此将真实测试重命名为计划最终采用的 `tests/e2e/test_docker_integration.py`；重命名后收集与测试恢复。
- CLI 新测试最初把实际错误消息中的 `docker` 写成了 `Docker`。确认公共行为无需改变后，只修正测试断言的大小写。
- 最终 `ruff format .` 格式化了 1 个文件，其余 67 个不变；随后重新执行默认与离线全量测试，均通过。

### 最终实际结果

- DockerExecutor 单元测试：7 项通过；与既有 ShellExecutor 合计 15 项通过。
- CLI 与权限综合回归：51 项通过；跨后端综合场景：1 项通过。
- 默认全量：收集 379 项，370 项通过、9 项跳过。跳过包括 5 项 Windows 符号链接权限、2 项 live 和 2 项 docker。
- 离线全量：370 项通过、5 项跳过、4 项取消选择。
- `ruff check .`：通过；`ruff format --check .`：68 个文件均符合格式。
- 模块入口 `python -m coding_agent --help`：通过，包含 `--executor {local,docker}` 和 `--docker-image`。
- 非交互 autonomous＋local 最小配置：退出 2，stderr 包含预期配置错误，未创建会话目录；使用占位配置，没有调用模型或 Docker。
- console `coding-agent --help`：仍因既有 `.pth` GBK 解码错误退出 1，未验证。
- 最终 `zensical build --clean`：报告 `No issues found`；本章 HTML 包含最终验证数字，源目录和 `site/` 中两张 SVG 共四份文件均通过 XML 解析。
- `git diff --check`：通过，仅有 Git 的 LF／CRLF 提示。状态与变更范围已核对，没有临时验证目录或生成站点进入变更清单。
- API Key 样式扫描：未发现匹配。测试只保留 `must-not-leak` 等明确占位符。
- 本机 `docker version`：`docker: command not found`，退出码 127；真实 Docker 未验证。CI 与 Pages 未运行，本章未提交、未推送、未发布。
- 第 16 章崩溃恢复与副作用不重放未实现，M3 未验收。


---

## 首次发布记录（2026-12-05）

- 实现提交：`8538c42a6e246405a4a00b47e814fc4310c5908f`（`Add chapter 15 Docker executor isolation`），已通过代理推送到 `origin/main`。
- CI 运行 `47498222561`：Success；Ubuntu 与 Windows 作业均成功。
- Ubuntu 作业 `145606078249`：所有步骤成功，包括 `Pull chapter Docker image` 和 `Run real Docker integration tests`。
- Publish book 运行 `47498222560`：Success；build 用时 25 秒，deploy 用时 11 秒。
- 已核对线上第 15 章正文与路线页；线上两张 SVG 已下载并通过 XML 解析。
- 上述结果不表示本机已经安装或运行 Docker；本机真实 Docker 与 console 入口仍未验证。
