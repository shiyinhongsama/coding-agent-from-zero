# 第 2 章：让模型采取行动

> **本章主线**：把模型返回的一段文本，转换为一个明确的 Action；再把命令执行结果，转换为模型能够继续阅读的 Observation。

第一章解决了“怎样调用模型”。但一个只会输出文字的模型还不是编码 Agent。真正的转折点是：模型可以请求查看目录、运行测试或检查报错，并根据环境反馈决定下一步。

本章为这个转折点建立两个边界。**动作协议**负责把文本解析为 `final` 或 `command`；**执行器**负责启动子进程、收集输出、处理超时与截断。第 3 章才会把它们接入完整 Agent 循环。

!!! note "本章地图"
    **模型文本 → Action → Executor → CommandResult → Observation**

    先规定“模型可以说什么”，再规定“系统怎样执行”，最后规定“执行结果怎样回到消息历史”。每一步都可以脱离真实模型独立测试。

!!! tip "阅读建议"
    阅读 `ShellExecutor` 时，不要只关注命令成功的那条路径。超时、空输出、输出截断、秘密变量不继承，以及 Windows 的 `PATHEXT`，才是这个组件真正需要长期维护的行为。

**本章关键词**：Action、Observation、fenced code block、Executor Protocol、子进程、环境白名单、超时、输出截断。

## 学习目标

完成本章后，你将能够：

1. 用一个小数据类型区分最终回答和 Shell 命令。
2. 解析唯一、完整、非空的 Bash fenced code block。
3. 拒绝空响应、多个动作、未闭合代码块和空命令。
4. 使用 `Executor` Protocol 隔离 Agent 与具体进程实现。
5. 在 Windows 和 POSIX 系统上使用固定参数启动对应 Shell。
6. 将退出码、标准输出、标准错误和超时表示为结构化结果。
7. 限制返回给模型的输出长度，并避免子进程自动继承 API Key。
8. 解释为什么工作目录、超时和确认提示都不等于安全沙箱。

## 前置知识

你需要已经完成第 1 章，并了解：

- Python 数据类、类型标注和 `Protocol`。
- 标准输出 stdout 与标准错误 stderr 的区别。
- 进程退出码的基本含义。
- Windows PowerShell 或 POSIX Shell 的基本使用方式。

本章仍使用同步代码，不需要真实模型，也不需要 Agent 框架。

## 故障或需求演示

假设模型返回：

````text
我先查看项目结构。

```bash
ls
```
````

也可能返回：

```text
项目根目录包含 pyproject.toml、src 和 tests。
```

第一种文本要求系统执行动作，第二种文本则是最终回答。最朴素的实现可能会这样写：

```python
if "```bash" in content:
    command = content.split("```bash", 1)[1].split("```", 1)[0]
    subprocess.run(command, shell=True)
else:
    print(content)
```

它很快，却把关键问题都留给了运气：

- 多个 Bash 块应该全部执行，还是只执行第一个？
- 未闭合的代码块是否也要执行？
- 空命令是否值得启动一个进程？
- Windows 上应该由哪个 Shell 解释命令？
- 命令一直不退出时，Agent 是否永远等待？
- 输出有几百万个字符时，是否全部塞回模型上下文？
- 子进程是否能读取父进程中的 API Key？
- `shell=True` 让参数边界和平台行为更加隐式，是否真的必要？

本章的策略是：**先让协议失败得明确，再让执行结果结构化。**

## 原理

### Action 与 Observation 是两种不同语义

`Action` 是模型希望系统做的事情；`Observation` 是环境实际返回的事实。二者不能混成一段没有结构的日志。

![模型响应经动作解析后进入最终回答或 Shell 执行分支，执行结果再格式化为 Observation 反馈给下一轮模型](../assets/images/chapter-02/action-observation-flow.svg)

*图 2-1　Action 与 Observation 数据流。本章实现各个节点；回箭头所代表的循环及运行限制留到第 3 章。*

这个区分带来三个直接好处：

1. **解析可以独立测试**：不需要启动进程，就能验证模型文本是否合法。
2. **执行器可以替换**：本地 Shell、远程环境或测试 Fake Executor 都能实现同一接口。
3. **历史保持可解释**：Assistant 产生动作，User 消息承载 Observation，二者不会覆盖彼此。

!!! abstract "工程视角｜先固定语义，再扩大能力"
    当前只有两种 Action，并不代表以后也只能有 Shell。它表达的是本书的渐进顺序：先用最小协议跑通反馈循环，等编辑、权限和会话需求真实出现后，再扩展动作类型，而不是第一天就设计通用工具宇宙。

### 为什么先用文本协议

许多模型 API 提供原生 Tool Calling，但本章有意从 Bash fenced code block 开始：

- 它容易打印、阅读和调试。
- 它不绑定某个供应商的工具调用 JSON 字段。
- 它迫使我们亲手处理“模型输出不完全合规”的情况。
- 它足以表达最小 Agent 的一次动作与一次观察。

代价也很明显：文本解析的表达能力有限，不适合并行工具调用和复杂参数 Schema。当前规则因此刻意保持严格——**一次响应最多只有一个 Bash 动作**。

### 解析器应当拒绝歧义

解析器不是“尽可能从混乱文本里抢救一条命令”的工具。它需要在协议不明确时停止，让上层决定是反馈模型还是终止运行。

![普通文本、唯一 Bash 块、空响应、多个块、未闭合块、空命令和 CRLF 的解析结果](../assets/images/chapter-02/action-protocol-rules.svg)

*图 2-2　最小动作协议规则。只有非空普通文本和一个完整非空 Bash 块能够产生 Action。*

### 执行结果必须比返回码更多

只返回“成功／失败”不足以支持编码任务。模型至少还需要：

- 命令是否真的超时。
- stdout 和 stderr 分别是什么。
- 输出是否被截断。
- 截断前有多少字符。
- 没有退出码是因为超时，还是其他执行状态。

因此，本章让 `CommandResult` 成为执行层的稳定数据结构，再单独把它的内容格式化为模型消息。

## 实现

### 1. 增加本章异常

在 `src/coding_agent/errors.py` 中加入：

```python
class ActionParseError(AgentError):
    """The model did not follow the M1 response protocol."""


class ExecutorError(AgentError):
    """A child process could not be started or managed."""
```

`ActionParseError` 表示模型没有遵守协议，上层可以选择把错误反馈给模型。`ExecutorError` 表示子进程无法启动或管理，例如工作区不存在或 Shell 启动失败。

!!! note "命令返回非零不等于 ExecutorError"
    测试失败通常会返回非零退出码，但这是命令正常执行后的结果，应该放入 `CommandResult`，让模型阅读 stderr 并尝试修复。只有“执行器无法履行职责”才抛出 `ExecutorError`。

### 2. 定义 Action 与解析规则

新建 `src/coding_agent/protocol.py`：

```python
import re
from dataclasses import dataclass
from typing import Literal

from coding_agent.errors import ActionParseError

_BASH_OPEN = re.compile(r"(?im)^```bash[^\S\r\n]*\r?\n")
_BASH_BLOCK = re.compile(r"(?ms)^```bash[^\S\r\n]*\r?\n(.*?)^```[^\S\r\n]*$")


@dataclass(frozen=True, slots=True)
class Action:
    kind: Literal["command", "final"]
    content: str


def parse_action(content: str) -> Action:
    openings = list(_BASH_OPEN.finditer(content))
    blocks = list(_BASH_BLOCK.finditer(content))

    if not openings:
        answer = content.strip()
        if not answer:
            raise ActionParseError("空响应不是最终回答")
        return Action(kind="final", content=answer)

    if len(openings) > 1 or len(blocks) > 1:
        raise ActionParseError("一次响应不能包含多个 Bash 动作")
    if len(blocks) != 1:
        raise ActionParseError("Bash 动作未闭合或格式无效")

    command = blocks[0].group(1).strip()
    if not command:
        raise ActionParseError("Bash 动作包含空命令")
    return Action(kind="command", content=command)
```

两个正则表达式承担不同职责：

| 表达式 | 作用 |
| --- | --- |
| `_BASH_OPEN` | 找出所有 Bash 开始标记，用于检测多个动作和未闭合块 |
| `_BASH_BLOCK` | 捕获完整块内的命令文本 |

`re.I` 让 `bash` 大小写不敏感，`re.M` 让 `^` 和 `$` 匹配各行边界，`re.S` 让命令捕获组可以跨行。`\r?\n` 同时支持 LF 和 CRLF。

注意：当前实现允许 Bash 块外出现解释性文字，但只把代码块内容返回为命令。非 Bash 代码块不会触发执行，例如 Python 示例仍然是最终回答的一部分。

!!! warning "不要因为模型经常多给几个块就自动顺序执行"
    隐式执行多个块会引入顺序、失败恢复和部分副作用问题。当前协议选择拒绝并请求模型重新响应；是否支持多动作，应等执行策略能够表达这些语义后再决定。

### 3. 定义 CommandResult 与 Executor 接口

新建 `src/coding_agent/executor.py`，先加入数据结构和小接口：

```python
import os
import platform
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from coding_agent.errors import ExecutorError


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


class Executor(Protocol):
    @property
    def description(self) -> str: ...

    def execute(self, command: str, *, timeout: float) -> CommandResult: ...
```

`description` 将向模型说明当前操作系统、Shell 和工作目录。`execute()` 不直接返回 Observation 字符串，因为调用者可能还需要根据 `timed_out` 或 `exit_code` 做控制决策。

字段语义如下：

| 字段 | 含义 |
| --- | --- |
| `exit_code` | 进程退出码；超时时为 `None` |
| `stdout` / `stderr` | 解码并按预算截断后的文本 |
| `timed_out` | 是否因本次命令超时而结束等待 |
| `*_truncated` | 对应输出是否被截断 |
| `*_length` | 截断前的字符数 |

### 4. 初始化执行器并描述环境

`ShellExecutor` 在启动任何进程之前验证工作区和输出预算：

```python
class ShellExecutor:
    def __init__(self, *, workspace: Path, max_output_chars: int = 12000) -> None:
        resolved = workspace.expanduser().resolve()
        if not resolved.is_dir():
            raise ExecutorError(f"工作区不存在或不是目录: {resolved}")
        if max_output_chars <= 0:
            raise ValueError("max_output_chars 必须大于 0")
        self._workspace = resolved
        self._max_output_chars = max_output_chars

    @property
    def description(self) -> str:
        shell = "PowerShell" if os.name == "nt" else "POSIX /bin/sh"
        return f"OS={platform.system()}; shell={shell}; workspace={self._workspace}"
```

`expanduser().resolve()` 把 `~` 和相对路径转换为明确位置。工作区必须已经存在，本章不隐式创建拼错的目录。

### 5. 固定 Shell 参数并收缩环境变量

跨平台差异集中在 `_argv()`：

```python
@staticmethod
def _argv(command: str) -> list[str]:
    if os.name == "nt":
        return [
            "powershell.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            command,
        ]
    return ["/bin/sh", "-c", command]
```

Windows 使用 PowerShell，并关闭 Logo、用户 Profile 和交互输入；其他系统使用 `/bin/sh -c`。命令始终是参数列表中的一个元素，没有使用 `shell=True`。

子进程环境采用白名单：

```python
@staticmethod
def _child_environment() -> dict[str, str]:
    names = (
        "PATH",
        "PATHEXT",
        "HOME",
        "USERPROFILE",
        "SYSTEMROOT",
        "WINDIR",
        "TMPDIR",
        "TEMP",
        "TMP",
        "LANG",
        "LC_ALL",
    )
    environment = {name: os.environ[name] for name in names if name in os.environ}
    environment["PYTHONIOENCODING"] = "utf-8"
    return environment
```

这意味着 `OPENAI_API_KEY` 等变量不会因为“父进程碰巧有”就被命令读取。`PYTHONIOENCODING=utf-8` 则让 Python 子进程更一致地产生 UTF-8 文本。

!!! tip "为什么 Windows 白名单里必须有 PATHEXT"
    `PATHEXT` 告诉 Windows 哪些扩展名可以作为可执行命令解析。实际开发中曾出现 PowerShell 5.1 返回成功、原生命令却没有预期输出的情况；恢复 `PATHEXT` 后才形成当前行为。这个案例说明：环境白名单不是越短越好，而是要**最小且足以维持平台语义**。

### 6. 启动进程并处理超时

执行主流程如下：

```python
def execute(self, command: str, *, timeout: float) -> CommandResult:
    if not command.strip():
        raise ValueError("command 不能为空")
    if timeout <= 0:
        raise ValueError("timeout 必须大于 0")

    argv = self._argv(command)
    try:
        completed = subprocess.run(
            argv,
            cwd=self._workspace,
            env=self._child_environment(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return self._result(
            exit_code=None,
            stdout=self._coerce_output(exc.stdout),
            stderr=self._coerce_output(exc.stderr),
            timed_out=True,
        )
    except OSError as exc:
        raise ExecutorError(f"无法启动 Shell 子进程: {exc}") from exc

    return self._result(
        exit_code=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
        timed_out=False,
    )
```

`capture_output=True` 分别捕获两个输出流；`check=False` 让非零退出码成为结果而不是异常；`errors="replace"` 防止无法解码的字节让整个 Agent 崩溃。

超时不是简单丢弃所有信息：已经产生的 stdout／stderr 仍被保留，`timed_out=True` 和 `exit_code=None` 则明确表达进程没有正常给出最终退出码。

!!! warning "M1 超时不等于完整进程树治理"
    当前实现依赖 `subprocess.run()` 的超时处理，没有额外设计进程组、作业对象或所有后代进程的回收策略。需要运行不可信或复杂派生进程时，必须补上操作系统级进程树管理，不能仅凭 `timed_out=True` 宣称所有后代都已消失。

### 7. 截断输出并保留原始长度

输出预算分别应用于 stdout 和 stderr：

```python
def _result(
    self,
    *,
    exit_code: int | None,
    stdout: str,
    stderr: str,
    timed_out: bool,
) -> CommandResult:
    short_stdout, stdout_truncated = self._truncate(stdout)
    short_stderr, stderr_truncated = self._truncate(stderr)
    return CommandResult(
        exit_code=exit_code,
        stdout=short_stdout,
        stderr=short_stderr,
        timed_out=timed_out,
        stdout_truncated=stdout_truncated,
        stderr_truncated=stderr_truncated,
        stdout_length=len(stdout),
        stderr_length=len(stderr),
    )


def _truncate(self, value: str) -> tuple[str, bool]:
    if len(value) <= self._max_output_chars:
        return value, False
    return value[: self._max_output_chars], True


@staticmethod
def _coerce_output(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value
```

这里限制的是 **Python 字符数**，不是 UTF-8 字节数，也不是模型 token 数。截断保留开头，并通过长度字段记录省略量。对于特别大的构建日志，后续版本可以增加尾部保留或专门日志文件，但当前不提前实现。

### 8. 格式化 Observation

最后，把结构化结果转换为模型可读文本：

```python
def format_observation(result: CommandResult) -> str:
    stdout = result.stdout if result.stdout else "(empty)"
    stderr = result.stderr if result.stderr else "(empty)"
    stdout_length = result.stdout_length or len(result.stdout)
    stderr_length = result.stderr_length or len(result.stderr)
    if result.stdout_truncated:
        omitted = stdout_length - len(result.stdout)
        stdout += f"\n[omitted {omitted} of {stdout_length} characters]"
    if result.stderr_truncated:
        omitted = stderr_length - len(result.stderr)
        stderr += f"\n[omitted {omitted} of {stderr_length} characters]"
    exit_code = "none" if result.exit_code is None else str(result.exit_code)
    return (
        "<observation>\n"
        f"exit_code: {exit_code}\n"
        f"timed_out: {str(result.timed_out).lower()}\n"
        f"<stdout>\n{stdout}\n</stdout>\n"
        f"<stderr>\n{stderr}\n</stderr>\n"
        "</observation>"
    )
```

一个成功的空输出命令会形成：

```text
<observation>
exit_code: 0
timed_out: false
<stdout>
(empty)
</stdout>
<stderr>
(empty)
</stderr>
</observation>
```

空输出显式写成 `(empty)`，可以避免模型把“没有内容”理解为 Observation 丢失。截断标记则告诉模型：它看到的是前缀，不是完整日志。

!!! note "这是一种模型消息格式，不是通用 XML 序列化"
    当前没有对命令输出做 XML 转义，也不应使用 XML 解析器反序列化这段文本。标签只是帮助模型区分字段的轻量约定。若以后要支持不可信输出中的伪造标签或机器级协议解析，需要重新设计转义与结构边界。

### 9. 看清本机执行边界

![父进程秘密、ShellExecutor 固定参数和环境白名单、子进程 CommandResult 之间的关系，以及 cwd 不是沙箱的警示](../assets/images/chapter-02/executor-boundary.svg)

*图 2-3　ShellExecutor 子进程边界。它减少隐式继承并固定执行参数，但不提供操作系统级安全隔离。*

!!! warning "只在可信工作区实验"
    模型生成的命令仍以当前操作系统用户权限运行。`cwd=workspace` 只改变启动目录，命令依然可以访问当前用户有权限访问的其他路径。不要把本章执行器用于不可信仓库、不可信命令或带有不必要凭据的环境。

## 测试

### 测试策略：解析离线，进程真实但受控

本章测试分成两组：

- `tests/unit/test_protocol.py`：只测试文本到 Action，不启动进程。
- `tests/unit/test_executor.py`：启动本机 Python 子进程，但不需要网络或真实模型。

第二组虽然会真实创建进程，仍是确定性的离线测试：命令只打印文本、休眠或读取一个专门设置的环境变量。

### 测试动作协议

```python
import pytest

from coding_agent.errors import ActionParseError
from coding_agent.protocol import parse_action


def test_plain_text_is_final_answer() -> None:
    action = parse_action("这是最终回答。\n\n```python\nprint('ok')\n```")

    assert action.kind == "final"
    assert "print('ok')" in action.content


def test_single_bash_block_is_command() -> None:
    action = parse_action("先查看目录。\n\n```bash\npwd\nls\n```")

    assert action.kind == "command"
    assert action.content == "pwd\nls"


def test_crlf_bash_block_is_supported() -> None:
    action = parse_action("```bash\r\necho ok\r\n```")

    assert action.kind == "command"
    assert action.content == "echo ok"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "空响应"),
        ("```bash\n\n```", "空命令"),
        ("```bash\npwd", "未闭合"),
        ("```bash\npwd\n```\n```bash\nls\n```", "多个"),
    ],
)
def test_invalid_action_is_rejected(content: str, message: str) -> None:
    with pytest.raises(ActionParseError, match=message):
        parse_action(content)
```

参数化测试把四类无效输入放在同一行为下：**都不能产生 Action**。错误消息分别保留具体原因，便于第 3 章生成协议反馈。

### 为不同操作系统构造同一条测试命令

执行器测试不应该在断言中假设所有人都在 Linux 上。下面的辅助函数为当前平台构造命令，并使用基础 Python 安装中的解释器：

```python
import os
import shlex
import sys
from pathlib import Path

import pytest

from coding_agent.errors import ExecutorError
from coding_agent.executor import ShellExecutor, format_observation


def shell_command(parts: list[str]) -> str:
    if os.name == "nt":
        quoted = " ".join("'" + part.replace("'", "''") + "'" for part in parts)
        return f"& {quoted}"
    return shlex.join(parts)


def python_command(source: str) -> str:
    if os.name == "nt":
        executable = Path(sys.base_prefix) / "python.exe"
    else:
        executable = Path(sys.base_prefix) / "bin" / "python"
    return shell_command([str(executable), "-c", source])
```

PowerShell 使用调用运算符 `&` 和单引号转义；POSIX 使用 `shlex.join()`。这样测试验证的是执行器，而不是某种 Shell 的碰巧语法。

### 测试工作目录与两个输出流

```python
def test_command_runs_in_workspace_and_captures_both_streams(
    tmp_path: Path,
) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(
        python_command(
            "import os, sys; print(os.getcwd()); print('warning', file=sys.stderr)"
        ),
        timeout=5,
    )

    assert result.exit_code == 0
    assert not result.timed_out
    assert str(tmp_path) in result.stdout
    assert "warning" in result.stderr
```

这里同时验证：进程在临时工作区启动，stdout 与 stderr 没有被合并。

### 测试超时是结构化结果

```python
def test_command_timeout_is_structured(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(
        python_command("import time; time.sleep(5)"),
        timeout=0.05,
    )

    assert result.timed_out
    assert result.exit_code is None
    observation = format_observation(result)
    assert "timed_out: true" in observation
```

测试不需要等待 5 秒；短命令睡眠和明确超时让行为快速复现。

### 测试截断与总长度

```python
def test_output_is_truncated_with_total_length(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path, max_output_chars=4)

    result = executor.execute(
        python_command("print('123456')"),
        timeout=5,
    )

    assert result.stdout == "1234"
    assert result.stdout_truncated
    assert result.stdout_length == 7
    observation = format_observation(result)
    assert "omitted 3 of 7 characters" in observation
```

`print()` 添加一个换行，所以总长度是 7，而不是 6。断言同时覆盖保留内容、截断标志、原始长度和 Observation 提示。

### 测试秘密变量不继承

```python
def test_api_key_is_not_inherited_by_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(
        python_command("import os; print(os.environ.get('OPENAI_API_KEY', 'absent'))"),
        timeout=5,
    )

    assert result.stdout.strip() == "absent"
    assert "must-not-leak" not in result.stdout
```

`must-not-leak` 只是 pytest 临时设置的假值，不是真实密钥。这个测试防止未来有人为了方便把 `env=os.environ` 写回去。

### 测试失败路径与空输出

```python
def test_missing_workspace_fails_before_spawning(tmp_path: Path) -> None:
    with pytest.raises(ExecutorError, match="工作区不存在"):
        ShellExecutor(workspace=tmp_path / "missing")


def test_empty_success_output_is_explicit(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(python_command("pass"), timeout=5)
    observation = format_observation(result)

    assert "exit_code: 0" in observation
    assert observation.count("(empty)") == 2
```

这两个测试分别固定“执行前失败”和“成功但没有输出”两种容易混淆的状态。

### 运行本章测试

常规环境运行：

```bash
uv run pytest \
  tests/unit/test_protocol.py \
  tests/unit/test_executor.py \
  -q
```

当前开发机使用：

```bash
PYTHONPATH=src uv run --no-sync pytest \
  tests/unit/test_protocol.py \
  tests/unit/test_executor.py \
  -q
```

本章测试基线为 **13 项通过**。其中 7 项来自协议测试，6 项来自执行器测试。它们不需要真实模型或网络；真实模型 API 仍未验证。

## 对照实验

### 实验 1：Python 代码块会不会被执行

把第 1 章 Fake Model 的响应设为只包含一个 Python 代码块，再直接调用 `parse_action()`。预期结果是 `final`，而不是 `command`。这验证了协议只把 Bash 块定义为动作。

### 实验 2：两个 Bash 块能否被隐式拼接

构造“先 `pwd`、再 `ls`”的两个独立 Bash 块。预期得到 `ActionParseError`，而不是两条命令。把错误反馈写回模型是第 3 章的职责。

### 实验 3：输出截断是否丢失总量信息

将 `max_output_chars` 分别设为 4 和 5，运行同一条 `print('123456')`。比较 `stdout`、`stdout_length` 和 Observation 中的省略字符数。截断预算变化不应影响原始长度记录。

### 实验 4：父进程秘密是否进入子进程

用 `monkeypatch` 设置一个明显的假 Token，再让子进程打印该变量是否存在。然后思考：为什么“命令没有主动打印密钥”不能替代“子进程根本没有继承密钥”这层防护？

### 实验 5：非零退出码为何不是执行器异常

让 Python 子进程输出一段模拟测试错误并 `sys.exit(2)`。预期 `execute()` 正常返回，`exit_code == 2`，错误文本仍在 stderr 中。编码 Agent 需要阅读并修复这类失败，而不是把它当作进程启动故障。

## 常见错误

1. **用字符串包含判断代替协议解析**：无法可靠处理多个块、未闭合块和空命令。
2. **把所有代码块都当作 Shell**：语言标签是动作语义的一部分。
3. **把非零退出码直接抛为 ExecutorError**：测试失败是正常观察，不是执行器失效。
4. **只保存 stdout**：大量编译器和测试诊断会写到 stderr。
5. **截断后不告诉模型**：模型可能误以为日志只有保留下来的前缀。
6. **复制整个父进程环境**：API Key 和其他秘密会无条件暴露给模型生成的命令。
7. **假设 POSIX Shell 无处不在**：Windows 需要明确的 PowerShell 参数和环境语义。
8. **把工作目录描述成沙箱**：cwd 不提供路径权限隔离。
9. **超时后自动重放命令**：命令可能已经产生副作用，重试不等于安全恢复。

## 练习

### 练习 1：Bash 大小写

增加参数化测试，验证 `` ```BASH `` 和 `` ```bash `` 都能被识别。指出实现中的哪个正则标志提供了这个行为。

### 练习 2：带首尾空白的命令

构造代码块内包含多行空白和 `pwd` 的响应，断言 `Action.content == "pwd"`。再解释为什么执行器仍然单独拒绝空命令。

### 练习 3：分别截断两个输出流

让同一条命令同时向 stdout 和 stderr 输出不同长度的文本。断言两个 `*_truncated` 和 `*_length` 字段互不影响。

### 练习 4：设计 Fake Executor

实现一个满足 `Executor` Protocol 的测试替身：记录 `command` 和 `timeout`，按脚本返回 `CommandResult`。不要启动子进程。第 3 章会用它测试 Agent 循环。

### 练习 5：Observation 中的伪造标签

思考如果命令输出本身包含 `</stdout>`，模型可能如何误读 Observation。写下一套改进方案，至少比较转义、长度前缀和结构化消息三种选择；本章不要求提前实现。

## 开源源码阅读

### Pi

阅读 [Pi](https://github.com/badlogic/pi-mono) 时，重点观察小内核与工具、扩展之间的边界。思考：哪些能力必须进入核心循环，哪些可以作为可替换组件？本章只借鉴边界意识，不提前复制其扩展系统。

### Kimi Code

阅读 [Kimi Code](https://github.com/MoonshotAI/kimi-code) 时，关注 Core／SDK 与不同界面之间如何共享执行能力，以及测试如何使用模型替身。本章的 `Executor` Protocol 是同一类分层思路的极简起点，不代表已经具备其产品能力。

### mini-SWE-agent

阅读 [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) 时，跟踪一条 Shell 动作怎样转化为环境观察，以及限制条件怎样进入主循环。比较它与本书的文本协议和结果字段。

### OpenHands

阅读 [OpenHands](https://github.com/OpenHands/OpenHands) 时，重点查找 Action、Observation 和执行环境的抽象。注意更完整系统需要表达的语义远多于本章两种 Action，不要为了“对齐概念”而一次性照搬全部类型。

## 本章小结

本章把“模型想做”与“环境实际做了什么”拆成了两条明确的数据流：

- **Action** 让最终回答和命令动作具有不同语义。
- **parse_action()** 在执行前拒绝空响应、多动作和格式歧义。
- **Executor Protocol** 让 Agent 不依赖具体进程实现。
- **CommandResult** 保留退出码、超时、双输出流和截断信息。
- **环境白名单与固定 argv** 减少隐式继承和平台差异。
- **Observation** 把环境事实转换为下一轮模型可以阅读的反馈。

下一章将把这些组件连接为最小 Agent 闭环，并加入步数、总时间和连续错误限制，防止模型在错误协议或失败命令中无限循环。

## 本章检查点

完成本章后，确认：

- [ ] 非空普通文本解析为 `final`，包括非 Bash 代码块。
- [ ] 一个完整非空 Bash 块解析为 `command`，支持 LF 和 CRLF。
- [ ] 空响应、多个 Bash 动作、未闭合块和空命令均被拒绝。
- [ ] Agent 可以只依赖 `Executor.execute()`，不直接接触 `subprocess`。
- [ ] Windows 和 POSIX 使用明确的 Shell argv。
- [ ] 非零退出码、超时和无法启动进程具有不同处理方式。
- [ ] stdout 和 stderr 分别截断，并保留截断前长度。
- [ ] 子进程不会自动继承 `OPENAI_API_KEY`。
- [ ] 文档明确说明工作目录不是安全沙箱。
- [ ] 本章 13 项测试通过，全量离线测试保持通过。
- [ ] 如果没有运行真实 API，验证记录明确写“真实模型未验证”。

[下一章：最小 Agent 闭环与运行限制](03-agent-loop-and-limits.md)，我们会把 Action、Executor 和 Observation 接入同一个循环，并为步数、总时间和连续错误设置明确预算。
