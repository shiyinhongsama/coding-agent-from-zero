# 第 15 章：Executor 抽象与 Docker 隔离

> **本章主线**：第 14 章已经能决定一个工具调用“能否执行”，但获准执行的 Shell 仍默认拥有当前宿主机用户的权限。本章把已有的 `Executor` 协议真正接入工具与 CLI 组装层，让同一个 Agent 可以选择本地 Shell 或 Docker 后端，并统一输出、超时、取消和清理契约。

本章不会把 Docker 描述成绝对安全边界，也不会实现崩溃后的副作用恢复。我们只解决一个问题：**在不复制工具、权限和会话逻辑的前提下，让命令在哪里执行成为明确、可替换、可验证的后端选择。**

!!! note "本章地图"
    **本地 Shell 的信任边界 → 已有 Executor Protocol → 共享 CommandResult → Docker argv 与隔离参数 → 一次命令一个临时容器 → 超时／取消按名清理 → CLI 后端组装 → 离线替身与真实 Docker 分层验证**

**本章关键词**：`Executor`、`ShellExecutor`、`DockerExecutor`、`CommandResult`、`--network none`、`--read-only`、bind mount、`docker rm --force`、失败关闭。

## 学习目标

完成本章后，你将能够：

1. 解释 `Executor` 协议为什么早已存在，以及本章实际补上的是哪一段组装逻辑。
2. 用同一个 `CommandResult` 表示本地与容器命令的退出、输出、超时和截断事实。
3. 用 argv 启动 Docker CLI，避免把容器配置拼进一层额外的宿主机 Shell。
4. 解释无网络、只读根文件系统、能力收缩、资源限制和环境白名单分别解决什么问题。
5. 说明为什么可写 Workspace 挂载仍然允许修改宿主机文件，删除容器也不会回滚修改。
6. 在超时和主动取消时按唯一容器名清理，而不是只终止 Docker 客户端。
7. 保持权限、事件、会话、CommandJournal 和 finish 验证证据在更换后端后不漂移。
8. 区分离线控制流测试、真实 Docker 集成测试、CI 和 Pages 发布验证。

## 前置知识

你需要已经完成第 2、6、9、10 和 14 章，并能读懂：

- `ToolRegistry.dispatch()` 的 JSON Schema、统一权限和 handler 顺序。
- `Executor.execute()`、`CommandResult`、`format_observation()` 与 `CommandJournal`。
- `asyncio.wait_for()`、`shield()`、持久 `communicate()` Task 和 `CancelledError`。
- 第 14 章的 `read-only`、`supervised`、`autonomous` 与本次工作区信任。
- Linux 进程、容器、镜像、bind mount 和 Docker daemon 的基本概念。

本章不引入 Python Docker SDK。我们通过 Docker CLI 的固定 argv 观察每一个安全相关参数，也避免让 SDK 的便利接口遮住真正的系统边界。

## 故障演示：获准执行以后，命令仍然直接落在宿主机上

到第 14 章为止，Shell 工具最终会调用：

```python
result = await executor.execute(command, timeout=context.timeout)
```

这句话看起来已经依赖抽象，但 CLI 实际始终创建：

```python
executor = ShellExecutor(workspace=root)
```

因此“模型通过权限检查”仍意味着：

- 命令以当前操作系统用户身份运行；
- `cwd=workspace` 只改变初始工作目录，不阻止命令访问其他可读路径；
- 当前用户可以读取的环境和文件，仍可能被命令读取；
- 本机进程树清理只能处理普通派生进程，不能撤销网络、文件或其他副作用。

仅仅把类名改成 `SandboxExecutor` 不会改变这些事实。我们需要一个真实的执行后端，以及能观察其参数与生命周期的测试。

还有另一类故障更容易被忽略：如果通过 Docker CLI 启动容器，超时后只杀掉 `docker run` 客户端，容器仍可能由 daemon 管理并继续运行。**客户端进程的生命周期不等于容器生命周期。**

## 原理一：复用已有协议，不为抽象而抽象

`executor.py` 从第 2 章起就有以下契约：

```python
class Executor(Protocol):
    @property
    def description(self) -> str: ...

    async def execute(self, command: str, *, timeout: float) -> CommandResult: ...
```

`description` 进入 Agent 的环境说明，告诉模型当前操作系统、Shell 和工作区边界；`execute()` 接收原始命令和超时，返回结构化结果。Protocol 使用结构化类型：一个对象不需要继承特定基类，只要实现这两个成员，就能被 `build_tools()` 使用。

本章不新增第二套协议，也不把 `ShellExecutor` 无意义地改名。真正的变化是：

1. `build_tools()` 的参数从具体 `ShellExecutor` 改为 `Executor`。
2. CLI 根据 `--executor local|docker` 组装对应实现。
3. 两种后端共享输出解码、截断和结果构造。
4. 综合场景证明替换后端不会改变权限、事件、命令证据与 finish。

![Executor 统一契约与两个执行后端](../assets/images/chapter-15/executor-contract.svg)

*图 15-1　权限决定“能否执行”，Executor 决定“在哪里执行”。两个后端返回同一种 CommandResult，后续 Observation、命令日志和 finish 不需要分支。*

| 关注点 | 负责层 | 本章是否改变 |
| --- | --- | --- |
| 工具 Schema、JSON 参数校验 | ToolRegistry | 否 |
| 允许、拒绝、逐次审批 | Approval Service | 否 |
| 权限审计 | PermissionChecked | 否 |
| 命令在哪里执行 | Executor | **是** |
| 输出与超时结构 | CommandResult | 提取共享实现，字段不变 |
| 原始命令与最近一次结果 | CommandJournal | 否 |
| finish 的验证命令匹配 | FinishTool | 否 |
| 事件、会话与分支 | Agent／Session | 否 |

## 原理二：Docker 缩小边界，但不消除信任

本章的 Docker 后端采用“一次命令，一个临时容器”。每次调用使用唯一名称：

```python
container_name = f"coding-agent-{uuid.uuid4().hex}"
```

固定隔离参数如下：

| 参数 | 当前行为 | 不应误解为 |
| --- | --- | --- |
| `--rm` | 正常退出后删除容器 | 回滚文件或其他副作用 |
| `--pull never` | 只使用本地已有镜像 | 自动准备或更新镜像 |
| `--network none` | 容器没有普通网络访问 | 宿主机和 daemon 绝对安全 |
| `--read-only` | 容器根文件系统只读 | 所有挂载都只读 |
| `--cap-drop ALL` | 删除默认 Linux capabilities | 已防御全部内核攻击面 |
| `no-new-privileges:true` | 不允许进程再提升权限 | 替代用户、挂载与权限控制 |
| `--pids-limit 128` | 限制容器进程数 | 完整资源治理 |
| `--memory 512m --cpus 1` | 限制内存与 CPU 配额 | 对所有 daemon 配置都已验证 |
| `--init` | 使用 init 转发信号并回收进程 | 替代异常路径容器删除 |
| `/tmp` tmpfs | 提供 64 MiB、`noexec,nosuid` 临时目录 | 任意可执行临时工作区 |

只有当前 resolved Workspace 被挂载到容器 `/workspace`，工作目录也固定为 `/workspace`。这个 bind mount **默认可写**：容器中写入 `/workspace/result.txt`，宿主机对应文件也会改变。

这意味着 Docker 后端可以限制命令随意访问工作区之外的普通宿主机文件，却仍会赋予命令修改当前仓库的能力，包括 `.git`。它适合把明确的执行风险收缩到选定工作区，不适合运行你完全不信任、又授予重要仓库写权限的任意代码。

!!! warning "仍然存在的信任边界"
    Docker daemon、宿主机内核、镜像供应链和挂载目录都仍在信任边界内。本项目没有挂载 Docker socket；如果把 `docker.sock` 挂进容器，容器可能进一步控制 daemon，当前隔离设计就失效了。不要把本章的参数清单当成通用容器安全认证。

POSIX 主机使用当前 `os.getuid():os.getgid()`，减少 bind mount 产生 root 拥有文件的情况。Windows 需要 Docker Desktop 的 Linux 容器模式，不添加 POSIX 的 `--user`。rootless daemon、user namespace 和其他自定义 UID 映射可能需要额外配置；本章不宣称这种简单映射适用于所有 Docker 安装。

## 实现一：让两个后端共享结果与环境契约

`CommandResult` 保持原字段：

```python
@dataclass(frozen=True, slots=True)
class CommandResult:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    stdout_length: int = 0
    stderr_length: int = 0
```

共享 `make_command_result()` 统一完成 UTF-8 容错解码、CRLF／CR 归一化、按字符截断和完整长度记录：

```python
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
    # 省略重复的截断分支；stdout 与 stderr 分别保留完整长度。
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

普通命令非零退出不是 Python 异常：它仍是 `CommandResult(exit_code != 0)`，由 Shell 工具转成错误 Observation，让模型看到真实失败。只有执行器自身无法启动、无法完成必要清理等边界故障才抛出 `ExecutorError`。

宿主机子进程环境继续使用白名单，而不是复制 `os.environ`。`PATH`、`HOME`、`SYSTEMROOT` 等少量变量用于找到并运行程序，任何 `OPENAI_API_KEY` 都不会因为“方便”而隐式传入 Docker CLI。

## 实现二：用 argv 固定 Docker 配置

`DockerExecutor` 接收 resolved Workspace、镜像名、Docker CLI 名称和输出预算。空命令、非正超时、空镜像名与不存在的 Workspace 都在启动外部进程前拒绝。

核心 argv 直接来自最终实现：

```python
argv = [
    self._docker_binary,
    "run",
    "--rm",
    "--name",
    container_name,
    "--pull",
    "never",
    "--network",
    "none",
    "--read-only",
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges:true",
    "--pids-limit",
    "128",
    "--memory",
    "512m",
    "--cpus",
    "1",
    "--init",
    "--tmpfs",
    "/tmp:rw,noexec,nosuid,size=64m",
    "--workdir",
    "/workspace",
    "--volume",
    f"{self._workspace}:/workspace",
    "--env",
    "PYTHONIOENCODING=utf-8",
    "--env",
    "LANG=C.UTF-8",
    "--env",
    "HOME=/tmp",
    "--label",
    "coding-agent.managed=true",
]
if os.name == "posix":
    argv.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
argv.extend([self._image, "/bin/sh", "-c", command])
```

随后使用：

```python
process = await asyncio.create_subprocess_exec(
    *self._run_argv(command, container_name),
    cwd=self._workspace,
    env=host_environment(),
    stdin=asyncio.subprocess.DEVNULL,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
)
```

这里没有 `shell=True`，也没有先把 `docker run ...` 拼成字符串交给 PowerShell 或宿主机 `/bin/sh`。只有容器内最后明确的 `/bin/sh -c command` 负责解释模型命令；其余 Docker 参数保持独立 argv 元素。

镜像默认是 `python:3.12-alpine`。使用前由读者显式准备：

```bash
docker pull python:3.12-alpine
```

`--pull never` 保证命令执行不会暗中联网更新镜像；本地没有镜像时，它会失败，而不是临时改变供应链假设。镜像本身仍是可信输入，不应把“已经拉取”误当成“已经审计”。

## 实现三：超时与取消必须清理容器，不只是客户端

主进程输出通过持久 Task 收集，`shield()` 防止 `wait_for()` 超时直接取消 `communicate()`：

```python
communication = asyncio.create_task(process.communicate())
try:
    stdout, stderr = await asyncio.wait_for(
        asyncio.shield(communication),
        timeout=timeout,
    )
except TimeoutError:
    await self._remove_container(container_name)
    stdout, stderr = await communication
    return make_command_result(
        exit_code=None,
        stdout=stdout,
        stderr=stderr,
        timed_out=True,
        max_output_chars=self._max_output_chars,
    )
except asyncio.CancelledError as cancellation:
    try:
        await self._remove_container(container_name)
        await communication
    except Exception as cleanup_error:
        cancellation.add_note(f"Docker 容器清理失败: {cleanup_error}")
    raise
```

`_remove_container()` 使用固定 argv：

```text
docker rm --force coding-agent-<uuid>
```

并设置 10 秒清理上限。清理命令非零退出、启动失败或自身超时都会产生 `ExecutorError`；超时路径不能把清理失败包装成正常的 `timed_out=True`。取消路径把清理异常加入 cancellation note，然后重新抛出原取消，不伪造工具结果。

正常退出依赖 `--rm`；超时与取消额外按名称删除。这个差异是本章最重要的生命周期边界：

| 路径 | 清理方式 | 返回或传播 |
| --- | --- | --- |
| 正常退出，包括命令非零 | `--rm` | 返回真实 `CommandResult` |
| 超时 | 按唯一名称 `docker rm --force` | 清理成功后返回 `exit_code=None, timed_out=True` |
| 主动取消 | 按唯一名称 `docker rm --force` | 清理后重新抛出 `CancelledError` |
| 清理失败 | 记录真实错误 | 不宣称容器已经清理干净 |

![Docker 每次调用的隔离与清理生命周期](../assets/images/chapter-15/docker-lifecycle.svg)

*图 15-2　容器由 daemon 管理。正常退出与异常路径采用不同清理机制；可写挂载中的修改不会因删除容器而消失。*

## 实现四：CLI 只负责选择后端

后端工厂保持很小：

```python
def create_executor(
    *,
    backend: str,
    workspace: Path,
    docker_image: str,
) -> Executor:
    if backend == "local":
        return ShellExecutor(workspace=workspace)
    if backend == "docker":
        return DockerExecutor(workspace=workspace, image=docker_image)
    raise ConfigurationError(f"未知 Executor 后端: {backend}")
```

新增参数：

```text
--executor {local,docker}
--docker-image IMAGE
```

默认仍为 `local` 与 `python:3.12-alpine`，因此已有交互教程不会因为安装本章代码就要求 Docker。`build_tools()` 只依赖 Executor Protocol；Agent 的 `environment` 使用对应 `description`，Docker 后端会明确告诉模型容器内是 `/bin/sh`、工作目录是 `/workspace` 且网络关闭。

本地 Shell 示例：

```bash
uv run coding-agent --prompt "运行相关测试" --allow-shell
```

Docker 后端示例：

```bash
uv run coding-agent --prompt "运行相关测试" --allow-shell --executor docker
```

非交互 `autonomous + local` 现在直接返回配置错误 2：

```text
非交互 autonomous 必须使用 --executor docker 或等价外部沙箱
```

检查发生在创建会话和模型客户端之前。交互中的 local autonomous 保留第 14 章行为，因为用户仍在终端旁；非交互 autonomous 即便选择 Docker，也仍须满足本次信任与精确 Shell allow，容器不会替代权限规则。

!!! note "失败关闭不是安全证明"
    “要求 Docker”只是避免把无人值守自动执行默认落在宿主机上。它不证明镜像、daemon、挂载目录或命令本身绝对安全，也不提供第 16 章的崩溃恢复与副作用不重放。

## 测试：先让控制流失败，再区分替身与真实容器

### 1. DockerExecutor 离线单元测试

`tests/unit/test_docker_executor.py` 当前 **7 项通过**。新增模块前先运行测试，收集因 `ModuleNotFoundError: coding_agent.docker_executor` 失败；实现后再验证：

- argv 包含固定隔离参数、唯一容器名、Workspace 挂载和 `/bin/sh -c`；
- POSIX UID/GID 与 Windows 参数差异；
- API Key 不出现在 argv 或子进程环境中；
- 空命令、非法超时、非法输出预算和不存在的 Workspace 失败关闭；
- 共享结果构造保留截断、换行与完整长度；
- Docker CLI 启动 `OSError` 转为 `ExecutorError`；
- 超时与取消都按名称清理，部分输出保留，清理失败不伪装成功。

替身实现 `communicate()`、`wait()`、`kill()` 和退出码，能够确定地驱动异步分支。它验证的是本书的控制流，不证明 daemon 真的删除了容器。

与既有 `tests/unit/test_executor.py` 一起回归：**15 项通过**。原有 8 项 ShellExecutor 测试保持原断言，包括 Windows 真实父子进程的超时和取消清理。

### 2. CLI 与权限回归

新增测试先出现 **4 项失败、40 项通过**，失败原因正是缺少后端参数与工厂。实现后，CLI 与权限综合回归为 **51 项通过**，覆盖：

- 默认 local 和默认镜像；
- Docker 工厂与 description；
- 非交互 autonomous＋local 在创建会话前退出 2；
- 交互 local autonomous 的兼容行为；
- 旧权限优先级和非交互审批失败关闭。

测试期间还出现一次断言大小写错误：实现错误消息使用 `docker`，测试却期待 `Docker`。这里只修正测试的大小写，没有为实现改变公共行为。

### 3. 跨后端综合场景

`tests/scenarios/test_executor_backends.py` 使用 Fake Model、真实临时 Git 仓库、真实文件编辑和自定义 `RecordingExecutor`，完成：

```text
read_file → edit_file → shell → finish
```

当前 **1 项通过**。场景证明：

- 自定义后端 description 进入系统环境说明；
- Executor 能看到宿主机 Workspace 中已经完成的编辑；
- 原始命令进入 CommandJournal，finish 的验证命令没有漂移；
- Git diff 包含真实修改；
- 四次调用的 PermissionChecked 都是 allowed；
- 有副作用调用仍依次为 `ToolCallStarted → PermissionChecked → ToolResultReceived`。

这个测试没有运行 pytest，而是由 RecordingExecutor 根据真实文件内容返回结果；它验证跨层契约，不冒充真实测试命令或真实 Docker 验证。

### 4. 默认隔离的真实 Docker 测试

`tests/e2e/test_docker_integration.py` 同时受三个条件保护：

1. `docker` marker；
2. `CODING_AGENT_RUN_DOCKER_TESTS=1`；
3. Docker CLI 可用。

两个真实测试分别检查：

- 容器 cwd 是 `/workspace`，写入反映到宿主机，API Key 不可见，正常退出后没有新增 managed 容器；
- 超时保留部分输出，并按 `coding-agent.managed=true` label 检查没有新增遗留容器。

显式运行方式：

```bash
docker pull python:3.12-alpine
CODING_AGENT_RUN_DOCKER_TESTS=1 uv run pytest -m docker -q
```

Windows PowerShell 的环境开关写法：

```powershell
$env:CODING_AGENT_RUN_DOCKER_TESTS = "1"
uv run pytest -m docker -q
Remove-Item Env:CODING_AGENT_RUN_DOCKER_TESTS
```

本机执行 `docker version` 得到 `docker: command not found`，退出码 127。因此本机真实测试文件当前为 **2 项跳过**，本机真实 Docker 行为 **未验证**；没有在本机安装 Docker、拉取镜像或用替身结果替代它。

CI 与书籍工作流的普通测试排除 `live` 和 `docker`，CI 仅 Ubuntu 显式拉取镜像并运行 Docker 测试。实现提交 `8538c42` 的 CI 运行 `47498222561` 已在 Ubuntu 和 Windows 全部通过；Ubuntu 的 `Pull chapter Docker image` 与 `Run real Docker integration tests` 步骤均成功。Publish book 运行 `47498222560` 的构建与 Pages 部署也已成功。

当前离线全量结果：**370 项通过、5 项跳过、4 项取消选择**。5 项跳过仍为 Windows 符号链接权限，4 项取消选择分别是 2 项真实模型与 2 项真实 Docker 测试。

## 对照实验：观察执行位置与生命周期的差别

### 实验一：同一命令，两个后端

分别在 local 和 docker 下运行一个只打印当前目录、Shell 与操作系统的命令。比较 `Executor.description`、stdout 和可访问路径。

预期 local 显示宿主机环境；docker 显示 `/workspace` 和容器 Linux 环境。不要把两者的命令语法混用：Windows local 默认是 PowerShell，Docker 后端固定为 Linux `/bin/sh`。

### 实验二：验证挂载不是只读

在临时 Workspace 中用 Docker 执行：

```sh
printf fixed > result.txt
```

退出后读取宿主机临时目录中的 `result.txt`。文件应存在；随后确认容器已经删除，文件仍存在。这个实验直接否定“删除容器就回滚文件”的直觉。

### 实验三：比较杀客户端与按名清理

保留本章超时实现，确认 `docker rm --force <唯一名称>` 被调用。再在独立教学分支中临时移除该调用，只终止客户端；使用真实 Docker 观察是否可能遗留容器。实验结束后恢复实现，不要在重要仓库或生产 daemon 上做这个故障实验。

### 实验四：让权限与执行器分别失败

先用 read-only 请求 Shell，确认 Docker CLI 没有启动，因为权限已经在 handler 前拒绝。再切换到 supervised 并允许 Shell，但故意使用本地不存在的镜像，观察执行器错误。

前一个是“不能执行”，后一个是“获准但无法运行”。把二者都写成“沙箱拒绝”会丢失可诊断性。

## 常见错误

1. **声称本章才第一次定义 Executor**：协议早已存在，本章补的是共享实现、Docker 后端和实际组装。
2. **把权限当隔离**：PermissionChecked 能证明决策发生，不能限制进程的系统调用、网络或文件访问。
3. **把 Docker 当权限替代品**：即使容器隔离，autonomous 仍需要本次信任与精确 Shell allow。
4. **把 Workspace 当沙箱**：local 的 cwd 不限制访问；docker 的可写挂载也允许修改整个挂载仓库。
5. **把 `--read-only` 当成所有目录只读**：它限制根文件系统，不会把 bind mount 自动变成只读。
6. **隐式继承全部环境**：这会把 API Key 等秘密暴露给客户端甚至容器；本章使用白名单。
7. **让 Docker 隐式拉取镜像**：`--pull never` 把网络与供应链准备变成显式动作。
8. **只杀 Docker 客户端**：daemon 管理的容器可能继续运行，异常路径必须按唯一名称清理。
9. **清理失败仍返回正常超时**：这会把不确定的副作用状态伪装成完整结果。
10. **取消时伪造工具结果**：取消清理后重新抛出 CancelledError，不写虚假命令证据。
11. **删除容器后声称副作用已回滚**：已写文件、Git 元数据和其他外部效果都需要独立恢复机制。
12. **用 Stub 结果宣称真实 Docker 通过**：控制流测试、真实容器、CI 和 Pages 是不同证据。
13. **挂载 Docker socket**：这会把 daemon 控制能力暴露给容器，破坏本章的隔离目标。
14. **宣称覆盖所有 Docker 配置**：rootless、user namespace、远程 daemon 和桌面平台都有额外差异。

## 练习

1. **增加只读挂载模式**：为 DockerExecutor 增加显式 `read_only_workspace` 配置，给挂载追加 `:ro`，并测试写文件失败。讨论它为什么仍不能替代统一权限。
2. **比较输出截断**：让两个后端产生超出预算的 stdout，断言截断标记与完整长度遵循同一 CommandResult 契约。
3. **注入清理失败**：让 fake `docker rm` 返回非零，分别验证超时与取消路径不会宣称清理成功。
4. **写一个最小自定义后端**：实现 Executor Protocol，在 description 中声明边界，并复用综合场景验证权限与 finish 不需要修改。
5. **审查镜像供应链**：记录镜像 digest，讨论固定 tag 与固定 digest 在可复现性、更新和教学复杂度上的取舍；不要在未实现时声称已经锁定 digest。
6. **绘制威胁模型**：分别列出不可信模型输出、不可信仓库、恶意镜像和被入侵 daemon 能触及的资源，标出本章能与不能缓解的项目。

## 开源源码阅读

以下链接用于源码与官方文档对照。这里区分参考实现事实和本书决策，不宣称协议兼容。

### Pi：Bash 工具与可替换操作后端

- [Pi 固定版本 bash.ts](https://github.com/earendil-works/pi/blob/f27aaf66c0a27a26b8bab02b81ab3b7768484725/packages/coding-agent/src/core/tools/bash.ts)

该版本把 `BashOperations.exec()` 作为可替换执行边界，并由 `createLocalBashOperations()` 提供本地实现。接口包含 cwd、env、AbortSignal、timeout 和输出回调；本地实现使用 `spawn()`，并通过 `killProcessTree()` 清理。

值得观察的是：**工具 Schema 与执行操作可以分离**。本书采用同样的职责方向，但使用自己的异步 Executor Protocol、CommandResult 和 Docker 生命周期，不复制 Pi 的接口，也不声称两者兼容。

### Docker 官方文档：逐个核对参数语义

- [Docker CLI `docker container run` 参考](https://docs.docker.com/reference/cli/docker/container/run/)
- [Docker 容器运行语义](https://docs.docker.com/engine/containers/run/)

重点核对 `--pull never`、`--rm`、bind mount、`--init`、`--read-only` 和退出码。尤其注意：Docker CLI 自身的 125、126、127 有特殊含义，其他退出码来自容器命令；本书仍把普通非零退出保存为工具结果，而不是一律包装成 ExecutorError。

阅读时可以追问：哪些约束由客户端 argv 表达，哪些由 daemon 执行，哪些还依赖宿主机内核？这个分层比背诵参数清单更重要。

## 本章小结

现在，Agent 已具备以下能力：

- [x] 复用已有 Executor Protocol，让 build_tools 真正依赖抽象而不是具体 ShellExecutor。
- [x] local 与 docker 后端共享 CommandResult、输出解码、换行、截断和环境白名单。
- [x] Docker 每次命令使用唯一命名的临时容器，并显式配置无网络、只读根、能力和资源限制。
- [x] Docker 配置通过 argv 传递，只有容器内 `/bin/sh -c` 解释模型命令。
- [x] POSIX 使用当前 UID/GID；Windows 不伪造 POSIX 用户映射。
- [x] 只有当前 resolved Workspace 挂载到 `/workspace`，并明确保持可写。
- [x] 正常退出由 `--rm` 清理；超时和取消按名称强制删除容器。
- [x] 超时清理失败不伪装正常结果，取消清理后重新抛出 CancelledError。
- [x] 权限、事件、会话、CommandJournal、Git diff 和 finish 路径保持统一。
- [x] 默认 local 保持兼容；非交互 autonomous＋local 在创建会话前失败关闭。
- [x] 普通测试不需要 Docker；真实 Docker 测试由 marker、环境开关和 CLI 可用性共同隔离。

## 本章检查点

本章代码、测试、正文和两张原创 SVG 已提交、推送并发布。实现提交为 `8538c42`。

- DockerExecutor 单元测试：7 项通过；与 ShellExecutor 回归合计 15 项通过。
- CLI 与权限综合回归：51 项通过；跨后端综合场景：1 项通过。
- 默认全量：收集 379 项，370 项通过、9 项跳过；其中 5 项是 Windows 符号链接权限，2 项真实模型与 2 项真实 Docker 默认跳过。
- 离线全量：370 项通过、5 项跳过、4 项取消选择。
- `ruff format .`：1 个文件被格式化；随后 `ruff check .` 与 `ruff format --check .` 全部通过，68 个文件格式一致。
- 模块入口 `python -m coding_agent --help`：通过，包含 `--executor {local,docker}` 与 `--docker-image`。
- 非交互 autonomous＋local 最小配置：退出 2，错误写入 stderr，未创建会话目录；使用占位配置，没有调用模型或 Docker。
- 本机 console 入口：仍因既有 `.pth` GBK 解码错误退出，未验证。
- 书籍构建：报告 `No issues found`；第 15 章 HTML 已生成，源目录与 `site/` 中两张 SVG 共四份文件均通过 XML 解析。
- 本机真实 Docker：未验证，`docker version` 返回 command not found；真实测试文件 2 项跳过。该事实不代表 CI 未运行真实容器。
- CI 运行 `47498222561`：Ubuntu 与 Windows 均成功，包括两个 CLI 入口、Ruff、离线测试和书籍构建；Ubuntu 的显式镜像拉取与真实 Docker 集成测试步骤成功。
- Publish book 运行 `47498222560`：构建与 Pages 部署成功；线上第 15 章正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。
- 第 16 章崩溃恢复与副作用不重放：尚未实现；M3 未验收。

下一章将处理更棘手的事实：进程可能在工具已经产生副作用、结果却尚未持久化时崩溃。隔离可以缩小影响范围，但不能替代恢复协议，更不能让未知副作用被静默重放。
