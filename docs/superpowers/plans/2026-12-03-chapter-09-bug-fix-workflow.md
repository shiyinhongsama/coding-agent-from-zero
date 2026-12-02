# 第 9 章：复现失败测试，完成第一次 Bug 修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans in the current session to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在现有同步小内核上完成第一个可验证的 Bug 修复闭环：Agent 读取代码、运行失败测试、精确编辑、用同一命令重跑测试，最后由 `finish` 工具基于真实命令记录和真实 Git diff 生成最终报告；同时交付离线综合场景、第 9 章中文正文和两张原创 SVG。

**Architecture:** `Agent` 只识别通用 `ToolResult.final_answer`，不硬编码 `finish`；`CommandJournal` 保存 Shell 的原始命令与真实 `CommandResult`，`FinishTool` 只接受同一验证命令最近一次执行成功且未超时的证据；`GitDiffProvider` 用固定 argv 直接启动 Git，不接受模型提供的 diff。`cli.py` 负责组合这些组件，`--allow-shell` 与 `--allow-write` 继续独立。所有能力继续保持同步、线性历史和单工作区，不引入后续章节的 Executor 抽象、统一权限、事件系统或检查点。

**Tech Stack:** Python 3.12+、uv、dataclasses、subprocess、json、pathlib、pytest、Ruff、Zensical、原创 SVG；不新增运行依赖，常规测试不依赖真实模型。

## Global Constraints

- 只完成 M2 第 9 章，不提前实现异步循环、事件、会话、统一权限矩阵、检查点、MCP、扩展系统或子 Agent。
- 核心循环和工具自行实现，不引入 Agent 框架，不维护第二套教程实现。
- `Agent` 不得出现 `call.name == "finish"` 之类的工具名特判；终止只由通用 `ToolResult.final_answer` 表达。
- 工具终止结果必须先作为对应 `tool` 消息追加到线性历史，再返回 `AgentResult`；终止后不得额外请求一次模型。
- 普通纯文本模型回答保持兼容，仍按原路径结束；普通非终止工具的顺序调度和错误反馈保持不变。
- 同一个模型响应中，如果某个工具本会返回 `final_answer`，但同时还有其他工具调用，则把该终止结果改成可恢复的 `invalid_finish` 错误反馈，不结束 Agent；其他普通工具仍按原顺序执行。
- `ToolResult.final_answer` 非空时 `is_error` 必须为 `False`；空白终止回答无效。`content` 仍保存发给模型的工具观察，可与最终回答相同。
- Shell handler 必须在每次正常获得 `CommandResult` 后、返回前写入 `CommandJournal`，包括退出码非零和超时结果。进程根本无法启动、没有产生 `CommandResult` 时不伪造记录。
- 验证证据按**原始命令字符串精确匹配**，取该命令最近一次记录。不能用不同命令的成功结果替代，也不能用更早的成功覆盖最近一次失败或超时。
- `finish(summary, verification_command)` 只收集证据并生成报告，没有文件副作用，不自行运行测试，不自行修复代码。
- 找不到验证记录返回 `verification_required`；最近一次记录失败或超时返回 `verification_failed`；空 diff 返回 `empty_diff`；Git 收集失败返回 `git_diff_failed`。这些错误均不终止 Agent。
- 只有 `allow_shell=True` 时才注册 `finish`。没有 Shell 时无法取得本章要求的测试执行证据，因此即使 `allow_write=True` 也不注册 `finish`。
- 默认工具组合不变；Shell 工具组合只在末尾追加 `finish`。`--allow-shell` 不隐含 `--allow-write`，两个标志仍可独立使用。
- Git diff 使用固定参数 `git diff --no-ext-diff --no-color -- .`，通过 argv 和 `cwd=workspace.resolve(".")` 直接启动，明确 `shell=False`，不得经过 PowerShell、`cmd` 或 `/bin/sh`。
- Git 子进程必须有超时、UTF-8 `errors="replace"`、字符预算和明确错误。不得把模型提供的文本当作 diff。
- 本章 diff 定义为**当前工作树相对 Git 索引的 tracked 文件差异**。它可能包含用户已有修改，也不包含 untracked 文件；不得称为“仅 Agent 修改”，也不冒充检查点或基线快照系统。
- 不得在真实项目仓库自动执行 `git add`、`git commit`、`git reset`、`git clean` 或其他 Git 写操作。测试中的 `git init/config/add/commit` 只能发生在 pytest 临时目录。
- 空 diff 不能宣称 Bug 修复完成。截断 diff 必须保留真实总字符数、已省略字符数和明显截断说明。
- 最终报告必须包含用户摘要、实际验证命令、`exit_code: 0`、`timed_out: false`、真实 diff 及 diff 截断元数据；不能只复述模型自称“测试通过”。
- 编辑失败不得留下部分写入。继续复用第 8 章的完整读取授权、摘要检查、唯一匹配和原子替换，不在本章放宽这些约束。
- Workspace 仍是路径边界而不是 Shell 安全沙箱；获授权 Shell 的权限边界不在本章扩大或重写。
- 综合场景使用 Fake Model 驱动决策，但使用真实 `ShellExecutor`、真实文件工具、真实 pytest 子进程和临时 Git 仓库，不能只 mock 掉测试与 diff。
- 跨平台测试命令使用 `shell_command([sys.executable, "-m", "pytest", "-q"])`；不得写死 Windows 可执行路径或 POSIX shell 语法。
- 默认 `max_consecutive_errors=2` 足够完成“一次失败测试 → 成功编辑 → 成功测试”。恢复场景若连续包含失败测试和模糊编辑失败，必须显式设为 3，避免安全预算提前终止。
- 核心测试默认离线。真实模型、CI、Pages 和已安装脚本入口只有实际运行并核对后才能写为通过，否则写“未验证”。
- 第 9 章正文继续放在 `book/foundations/`，不移动第 6–8 章历史文件，不为未来章节提前创建空正文。
- 上游 Pi／Kimi Code 只阅读已固定提交的源码。正文写作时必须定位真实路径后再陈述源码事实；未核实的行为只能写成“本书设计”，不得编造引用。
- 书籍按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织，代码来自最终实现，测试数量来自真实输出。
- 不修复与本章无关的 editable install 问题。本机优先使用 `PYTHONPATH=src uv run --no-sync ...`；若 Python 仍在启动时发生既有 GBK 解码错误，如实记录，不扩大排障。
- 未经用户明确要求，不执行项目仓库的 Git 写操作；本计划不设置提交或推送步骤。

## Current State and File Map

计划写入前已确认工作区无未提交改动，最新提交为 `4f2dd3a Organize book navigation by milestone`。第 8 章已经提供安全写入与精确编辑，第 7 章已经提供 Workspace 和只读文件工具，第 6 章已经提供原生工具调用。本章只组合并补足验证与终止能力。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/tools.py` | 修改：为 `ToolResult` 增加通用终止回答字段及不变量 |
| `src/coding_agent/agent.py` | 修改：通用终止处理、多工具响应中的 `invalid_finish`，保留现有限额与普通文本回答 |
| `src/coding_agent/review.py` | 新建：固定 argv 的 Git diff 收集、超时、错误和字符预算 |
| `src/coding_agent/completion.py` | 新建：命令日志、最近验证证据、`FinishTool` Schema、错误 JSON 与最终报告 |
| `src/coding_agent/cli.py` | 修改：Shell 结果写入日志，按授权组合注册 `finish` |
| `src/coding_agent/executor.py` | 不改；复用真实 `CommandResult` 和 `ShellExecutor` |
| `src/coding_agent/workspace.py` | 不改；通过 `resolve(".")` 获得 Git 工作目录 |
| `src/coding_agent/file_tools.py` | 原则上不改；复用第 8 章安全编辑能力 |
| `tests/unit/test_tools.py` | 修改：`ToolResult` 终止字段不变量与兼容性 |
| `tests/unit/test_agent.py` | 修改：终止后不多调模型、历史顺序、多工具 `invalid_finish`、普通回答回归 |
| `tests/unit/test_review.py` | 新建：临时 Git 仓库、固定 argv、空 diff、untracked、非仓库、超时与截断 |
| `tests/unit/test_completion.py` | 新建：最近命令证据、成功／失败／超时、Schema、报告和异常边界 |
| `tests/unit/test_cli.py` | 修改：授权组合、工具顺序、Shell 记录与 `finish` 接线 |
| `tests/scenarios/test_bug_fix.py` | 新建：Fake Model＋真实工具完成两次临时仓库 Bug 修复闭环 |
| `book/foundations/09-bug-fix-workflow.md` | 新建第 9 章正文 |
| `book/assets/images/chapter-09/bug-fix-loop.svg` | 新建：读取、复现、编辑、重跑、完成闭环图 |
| `book/assets/images/chapter-09/verified-completion.svg` | 新建：命令日志、最近证据、Git diff 与最终报告关系图 |
| `book/index.md`、`book/roadmap.md`、`zensical.toml` | 更新第 9 章正文、M2 状态和站点导航 |
| `README.md`、`AGENTS.md` | 更新当前能力、真实验证记录、M2 状态和第 10 章范围 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 更新第 9 章实际进度；只有实际通过验收才勾选 M2 |
| `docs/superpowers/plans/2026-12-03-chapter-09-bug-fix-workflow.md` | 本计划；实施时逐项勾选并记录实际偏差 |
| `pyproject.toml`、`uv.lock` | 不改；本章只使用现有依赖和标准库 |

## Fixed Public Contracts

### 通用工具终止结果

```python
@dataclass(frozen=True, slots=True)
class ToolResult:
    content: str
    is_error: bool = False
    final_answer: str | None = None

    def __post_init__(self) -> None:
        if self.final_answer is not None and not self.final_answer.strip():
            raise ValueError("final_answer 不能为空")
        if self.is_error and self.final_answer is not None:
            raise ValueError("错误工具结果不能同时结束 Agent")
```

`AgentResult` 的现有字段不变：

```python
@dataclass(frozen=True, slots=True)
class AgentResult:
    answer: str
    steps: int
    messages: tuple[Message, ...]
```

单个终止工具的返回语义固定为：`answer == tool_result.final_answer`，`steps` 是当前模型响应序号，历史最后一条消息是与该工具调用 ID 对应的 `tool` 消息。

### 命令日志

```python
@dataclass(frozen=True, slots=True)
class CommandRecord:
    command: str
    result: CommandResult


class CommandJournal:
    def record(self, command: str, result: CommandResult) -> None: ...

    def latest(self, command: str) -> CommandRecord | None: ...

    @property
    def records(self) -> tuple[CommandRecord, ...]: ...
```

`latest()` 反向查找精确相同的原始命令，不 shell 解析、不规范化空白、不合并等价命令。

### Git diff 收集器

```python
class GitDiffError(AgentError):
    """Git diff could not be collected."""


@dataclass(frozen=True, slots=True)
class GitDiffResult:
    content: str
    truncated: bool
    total_chars: int


class GitDiffProvider:
    def __init__(
        self,
        workspace: Workspace,
        *,
        max_chars: int = 20_000,
        timeout: float = 10.0,
    ) -> None: ...

    def collect(self) -> GitDiffResult: ...
```

`content` 是最多 `max_chars` 个字符的真实 diff 前缀；`total_chars` 始终是截断前完整 stdout 的字符数。`truncated == (total_chars > max_chars)`。最终报告另行添加省略说明，不把说明伪装成 Git 输出。

### FinishTool

```python
class DiffProvider(Protocol):
    def collect(self) -> GitDiffResult: ...


class FinishTool:
    def __init__(
        self,
        *,
        journal: CommandJournal,
        diff_provider: DiffProvider,
    ) -> None: ...

    @property
    def definition(self) -> ToolDefinition: ...

    def __call__(
        self,
        arguments: dict[str, object],
        context: ToolContext,
    ) -> ToolResult: ...
```

固定 Schema：

```python
{
    "type": "object",
    "properties": {
        "summary": {"type": "string", "minLength": 1},
        "verification_command": {"type": "string", "minLength": 1},
    },
    "required": ["summary", "verification_command"],
    "additionalProperties": False,
}
```

成功时 `ToolResult.content` 与 `final_answer` 是同一份 UTF-8 JSON 文本，结构如下：

```json
{
  "summary": "修复整数除法并重新运行测试",
  "verification": {
    "command": "python -m pytest -q",
    "exit_code": 0,
    "timed_out": false
  },
  "diff": "diff --git a/calculator.py b/calculator.py\n...",
  "diff_truncated": false,
  "diff_total_chars": 180,
  "diff_omitted_chars": 0,
  "diff_note": "完整 Git diff"
}
```

截断时 `diff_note` 必须明确写出“已截断”、完整字符数、展示字符数和省略字符数。错误结果统一为现有风格的 JSON：`{"error": {"type": "...", "message": "..."}}`，`is_error=True`、`final_answer=None`。

---

## Task 1: 让通用工具结果能够终止 Agent

**Files:**
- Modify: `tests/unit/test_tools.py`
- Modify: `tests/unit/test_agent.py`
- Modify: `src/coding_agent/tools.py`
- Modify: `src/coding_agent/agent.py`

- [x] **Step 1: 先写 `ToolResult` 不变量测试**

在 `tests/unit/test_tools.py` 增加：

```python
def test_terminal_result_must_be_non_empty_and_successful() -> None:
    assert ToolResult(content="done", final_answer="完成").final_answer == "完成"

    with pytest.raises(ValueError, match="final_answer"):
        ToolResult(content="bad", final_answer="  ")

    with pytest.raises(ValueError, match="错误"):
        ToolResult(content="bad", is_error=True, final_answer="不能终止")
```

保留已有 `ToolResult(content="ok")` 和位置参数测试，证明新增字段不破坏旧调用。

- [x] **Step 2: 先写 Agent 终止与混合调用测试**

使用 `tests/conftest.py` 的 `FakeModel` 和 `test_agent.py` 现有 `response()`、`tool_response()`、`config()` 助手。新增一个名为 `finish` 的普通注册工具，但 Agent 实现不得读取这个工具名。

核心测试如下：

```python
def test_terminal_tool_appends_observation_and_stops_without_extra_call() -> None:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="finish",
            description="Finish",
            parameters={"type": "object", "properties": {}},
        ),
        lambda arguments, context: ToolResult(
            content='{"status":"done"}',
            final_answer="修复完成",
        ),
    )
    model = FakeModel([tool_response("finish", {})])

    result = Agent(
        model=model,
        tools=registry,
        environment="test",
        config=config(),
    ).run("修复 Bug")

    assert result.answer == "修复完成"
    assert result.steps == 1
    assert len(model.requests) == 1
    assert result.messages[-1].role == "tool"
    assert result.messages[-1].content == '{"status":"done"}'
```

另加混合响应测试：第一个 `ModelResponse` 同时包含一个记录顺序的 `shell` 调用和一个会返回 `final_answer` 的 `finish` 调用，第二个响应是纯文本 `response("已修正")`。断言：

```python
assert observed == ["shell", "finish"]
assert result.answer == "已修正"
assert len(model.requests) == 2
finish_messages = [
    message
    for message in result.messages
    if message.role == "tool" and message.tool_call_id == "finish-call"
]
assert len(finish_messages) == 1
assert json.loads(finish_messages[0].content)["error"]["type"] == "invalid_finish"
```

实际构造时让 `ToolCall.id` 明确等于 `"finish-call"`。再保留／补充普通纯文本回答测试，确保没有工具调用时仍在一步后返回。

- [x] **Step 3: 运行测试，确认先失败**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_tools.py tests/unit/test_agent.py -q`

Expected: 新测试因 `ToolResult` 没有 `final_answer` 或 Agent 没有终止逻辑而失败；既有测试的失败只能由新测试集合尚未实现的新契约引起。如果出现无关失败，先定位是否误改测试助手。

- [x] **Step 4: 实现 `ToolResult` 不变量**

在 `tools.py` 增加字段和 `__post_init__`，不改 `ToolRegistry.dispatch()` 的 Schema 校验和普通错误 JSON 结构。不要把 `final_answer` 塞进 `content` 后再由 Agent 猜测。

- [x] **Step 5: 在 Agent 中实现通用终止，不特判工具名**

对同一响应的工具调用保持顺序调度并先收集 `(ToolCall, ToolResult)`：

1. 若只有一个结果且 `final_answer is not None`，先追加 assistant 与 tool 消息，再直接返回 `AgentResult`。
2. 若有多个结果，普通工具结果照常追加；任何带 `final_answer` 的结果替换为 `ToolResult(content=<invalid_finish JSON>, is_error=True)`，然后继续下一轮模型请求。
3. 没有任何终止结果时走原路径。
4. 保持步骤、时间、连续错误预算的现有计算方式；`invalid_finish` 是一次可恢复工具错误，不能直接抛出领域异常。

`invalid_finish` 消息明确告诉模型：“完成工具必须独占一次模型响应；请先处理其他工具结果，再单独调用完成工具。”

- [x] **Step 6: 重跑单元测试并检查历史**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_tools.py tests/unit/test_agent.py -q`

Expected: 全部通过；终止测试的模型请求数为 1，混合调用测试为 2，assistant／tool 消息顺序和调用 ID 完整。

---

## Task 2: 用固定 Git 子进程收集真实 diff

**Files:**
- Create: `tests/unit/test_review.py`
- Create: `src/coding_agent/review.py`

- [x] **Step 1: 建立只操作临时目录的 Git 测试助手**

在 `tests/unit/test_review.py` 写入：

```python
import subprocess
from pathlib import Path

import pytest

from coding_agent.review import GitDiffError, GitDiffProvider
from coding_agent.workspace import Workspace


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def make_repo(root: Path) -> None:
    git(root, "init")
    git(root, "config", "user.email", "reader@example.com")
    git(root, "config", "user.name", "Book Reader")
    (root / "calculator.py").write_text(
        "def divide(a: float, b: float) -> float:\n    return a // b\n",
        encoding="utf-8",
    )
    git(root, "add", "calculator.py")
    git(root, "commit", "-m", "Initial calculator")
```

这些命令只接收 pytest 的 `tmp_path`，不得指向项目根目录。

- [x] **Step 2: 先写 tracked diff、untracked 和空 diff 测试**

```python
def test_collects_tracked_diff_but_not_untracked_files(tmp_path: Path) -> None:
    make_repo(tmp_path)
    (tmp_path / "calculator.py").write_text(
        "def divide(a: float, b: float) -> float:\n    return a / b\n",
        encoding="utf-8",
    )
    (tmp_path / "scratch.txt").write_text("not tracked\n", encoding="utf-8")

    result = GitDiffProvider(Workspace(tmp_path)).collect()

    assert "-    return a // b" in result.content
    assert "+    return a / b" in result.content
    assert "scratch.txt" not in result.content
    assert result.truncated is False
    assert result.total_chars == len(result.content)


def test_clean_repository_has_empty_diff(tmp_path: Path) -> None:
    make_repo(tmp_path)
    result = GitDiffProvider(Workspace(tmp_path)).collect()
    assert result.content == ""
    assert result.total_chars == 0
    assert result.truncated is False
```

再增加非仓库测试：`Workspace(tmp_path)` 下不执行 `git init`，`collect()` 必须抛出 `GitDiffError`，错误不得泄露项目环境信息。

- [x] **Step 3: 先写固定 argv、超时和截断测试**

用 `monkeypatch.patch("coding_agent.review.subprocess.run", fake_run)` 捕获参数。`fake_run` 返回 `SimpleNamespace(returncode=0, stdout="diff\n", stderr="")`，断言：

```python
assert captured["args"] == [
    "git", "diff", "--no-ext-diff", "--no-color", "--", ".",
]
assert captured["cwd"] == Workspace(tmp_path).resolve(".")
assert captured["shell"] is False
assert captured["encoding"] == "utf-8"
assert captured["errors"] == "replace"
assert captured["check"] is False
```

`fake_run` 应按 `def fake_run(args: list[str], **kwargs: object) -> object` 接收实参，并另外保存 `args`、`kwargs`，避免断言助手本身写错。

截断测试在真实临时仓库制造较长修改，使用 `GitDiffProvider(..., max_chars=40).collect()`，断言：

```python
assert len(result.content) == 40
assert result.total_chars > 40
assert result.truncated is True
```

再模拟 `subprocess.TimeoutExpired`，断言转换为 `GitDiffError`；模拟非零 returncode，断言错误包含 Git 的简要 stderr，但不把完整环境 dump 进消息。

- [x] **Step 4: 运行测试，确认模块尚不存在**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_review.py -q`

Expected: 收集阶段因 `coding_agent.review` 不存在而失败。

- [x] **Step 5: 实现 GitDiffProvider**

`collect()` 固定执行：

```python
completed = subprocess.run(
    ["git", "diff", "--no-ext-diff", "--no-color", "--", "."],
    cwd=self._workspace.resolve("."),
    shell=False,
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
    timeout=self._timeout,
    check=False,
)
```

实现要求：

- 构造器拒绝 `max_chars <= 0` 和 `timeout <= 0`。
- `FileNotFoundError` 转为“未找到 Git 可执行文件”的 `GitDiffError`。
- `TimeoutExpired` 转为“Git diff 超时”的 `GitDiffError`。
- 非零返回码转为包含有限 stderr 的 `GitDiffError`；非仓库也属于这一路径。
- 先记录 `total_chars = len(completed.stdout)`，再截取内容并计算 `truncated`。
- 不自动 stage、不自动提交、不读取真实项目仓库状态作为测试前置条件。

- [x] **Step 6: 重跑 review 测试**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_review.py -q`

Expected: 全部通过，且测试结束后临时目录由 pytest 清理，项目仓库状态没有被修改。

---

## Task 3: 用最近命令证据守住 finish

**Files:**
- Create: `tests/unit/test_completion.py`
- Create: `src/coding_agent/completion.py`

- [x] **Step 1: 先写 CommandJournal 最近记录测试**

```python
from coding_agent.completion import CommandJournal, FinishTool
from coding_agent.executor import CommandResult


def command_result(
    exit_code: int | None,
    *,
    timed_out: bool = False,
) -> CommandResult:
    return CommandResult(
        exit_code=exit_code,
        stdout="",
        stderr="",
        timed_out=timed_out,
    )


def test_journal_returns_latest_exact_command_only() -> None:
    journal = CommandJournal()
    journal.record("pytest -q", command_result(1))
    journal.record("python -m pytest -q", command_result(0))
    journal.record("pytest -q", command_result(0))

    assert journal.latest("pytest -q").result.exit_code == 0
    assert journal.latest("python -m pytest -q").result.exit_code == 0
    assert journal.latest("pytest") is None
    assert len(journal.records) == 3
```

另外让同一命令先成功后失败，断言 `latest()` 返回失败，防止旧成功覆盖新失败。

- [x] **Step 2: 先写 finish 拒绝无证据、失败和超时的测试**

使用 stub diff provider，只有命令证据通过后才应被调用：

```python
class StubDiffProvider:
    def __init__(self, result: GitDiffResult) -> None:
        self.result = result
        self.calls = 0

    def collect(self) -> GitDiffResult:
        self.calls += 1
        return self.result


def invoke_finish(
    journal: CommandJournal,
    provider: StubDiffProvider,
) -> ToolResult:
    return FinishTool(journal=journal, diff_provider=provider)(
        {
            "summary": "修复除法",
            "verification_command": "python -m pytest -q",
        },
        ToolContext(timeout=5.0),
    )
```

参数化覆盖：

1. 没有记录：`verification_required`，provider 未调用。
2. 最近 `exit_code=1`：`verification_failed`，provider 未调用。
3. 最近 `timed_out=True`：`verification_failed`，provider 未调用。
4. 同一命令较早成功、最近失败：仍为 `verification_failed`。
5. 只有另一命令成功：`verification_required`。

每个结果都断言 `is_error is True`、`final_answer is None`，并解析错误 JSON 的 `type`。

- [x] **Step 3: 先写成功报告、空 diff、截断和 Git 异常测试**

成功用例：

```python
journal.record("python -m pytest -q", command_result(0))
provider = StubDiffProvider(
    GitDiffResult(
        content="diff --git a/calculator.py b/calculator.py\n+    return a / b\n",
        truncated=False,
        total_chars=75,
    )
)

result = invoke_finish(journal, provider)
payload = json.loads(result.content)

assert result.is_error is False
assert result.final_answer == result.content
assert payload["verification"] == {
    "command": "python -m pytest -q",
    "exit_code": 0,
    "timed_out": False,
}
assert "+    return a / b" in payload["diff"]
assert payload["diff_omitted_chars"] == 0
assert provider.calls == 1
```

实际断言中的 `total_chars` 应由测试先计算 `len(diff)` 并同时用于构造与断言，不要保留示例里的示意数字。

空 diff 返回 `empty_diff` 且 `final_answer=None`。provider 抛出 `GitDiffError("not a repo")` 时返回 `git_diff_failed`，不得把异常逃逸成未知崩溃。截断用例断言总字符数、省略字符数和 `diff_note` 中的“已截断”。

- [x] **Step 4: 先写 Schema 与空白参数测试**

把 `FinishTool.definition` 注册进 `ToolRegistry`，通过公开 `dispatch()` 验证：缺字段、额外字段、错误类型都不会进入 handler。直接调用 handler 时，`summary="   "` 或空白验证命令返回 `invalid_arguments`，不读取 diff。

- [x] **Step 5: 运行测试，确认先失败**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_completion.py -q`

Expected: 收集阶段因 `coding_agent.completion` 不存在而失败。

- [x] **Step 6: 实现 CommandJournal 和 FinishTool**

按 Fixed Public Contracts 实现。错误 JSON 可复用小组件内的 `_error(error_type, message)`，但不得复制一套 Registry Schema 校验。

成功处理顺序固定为：

1. 检查两个字符串去除首尾空白后非空。
2. `record = journal.latest(verification_command)`；无记录返回 `verification_required`。
3. 只有 `record.result.exit_code == 0 and not record.result.timed_out` 才继续，否则返回包含真实退出码和超时状态的 `verification_failed`。
4. 调用一次 `diff_provider.collect()`；`GitDiffError` 转为 `git_diff_failed`。
5. 空内容返回 `empty_diff`。
6. 用 `json.dumps(..., ensure_ascii=False, indent=2)` 生成报告，同时放入 `content` 和 `final_answer`。

不要自动重跑验证命令，不要自动重试 Git，不要忽略未知编程异常。

- [x] **Step 7: 重跑 completion 与相关单元测试**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_completion.py tests/unit/test_review.py tests/unit/test_tools.py tests/unit/test_agent.py -q`

Expected: 全部通过；没有证据时 diff provider 的调用数严格为 0。

---

## Task 4: 在 CLI 组合中连接 Shell、日志和 finish

**Files:**
- Modify: `tests/unit/test_cli.py`
- Modify: `src/coding_agent/cli.py`

- [x] **Step 1: 先写授权组合和工具顺序测试**

保留现有四种 `allow_shell`／`allow_write` 组合断言，并明确：

```python
assert "finish" not in tool_names(allow_shell=False, allow_write=False)
assert "finish" not in tool_names(allow_shell=False, allow_write=True)
assert tool_names(allow_shell=True, allow_write=False)[-2:] == ["shell", "finish"]
assert tool_names(allow_shell=True, allow_write=True)[-2:] == ["shell", "finish"]
```

`tool_names()` 测试助手调用公开 `build_tools(...).definitions` 并转为名称列表；若现有助手已存在则扩展它，不重复创建。除 Shell 组合末尾新增 `finish` 外，其余相对顺序不得变化。

- [x] **Step 2: 先写 Shell 结果入日志的接线测试**

使用现有 Stub／Fake Executor 返回退出码 1 的 `CommandResult`，通过 Registry 公开 dispatch 依次调用：

1. `shell(command="python -m pytest -q")`；
2. `finish(summary="...", verification_command="python -m pytest -q")`。

第二个结果必须是 `verification_failed`，证明失败结果已记录。再用 Executor 返回成功结果并 monkeypatch `coding_agent.cli.GitDiffProvider` 为非空 stub，验证 `finish` 能成功；未执行 Shell 直接 finish 时必须是 `verification_required`。

测试不得读取 handler 闭包或 Registry 私有字典来获取 journal，全部通过公开工具调用观察行为。

- [x] **Step 3: 运行 CLI 测试，确认先失败**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_cli.py -q`

Expected: Shell 组合缺少 `finish`，且当前 Shell 结果没有接入验证日志。

- [x] **Step 4: 修改 build_tools，保持现有签名**

在 `build_tools()` 内每次调用创建独立的 `CommandJournal`，避免不同 Registry／不同运行共享命令证据。Shell handler 中保存原始命令：

```python
command = str(arguments["command"])
result = executor.execute(command, timeout=context.timeout)
journal.record(command, result)
```

随后沿用现有 Shell JSON 和 `is_error` 语义返回，不改变退出码、stdout／stderr 截断字段。

`allow_shell=True` 时，在 Shell 注册后创建 `FinishTool(journal=journal, diff_provider=GitDiffProvider(workspace))` 并注册；`allow_shell=False` 时不要创建 finish，也不要因此要求工作区必须是 Git 仓库。

- [x] **Step 5: 重跑 CLI 和完成工具测试**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_cli.py tests/unit/test_completion.py -q`

Expected: 全部通过；默认只读模式仍可在非 Git 目录构建工具，只有显式调用 finish 才收集 diff。

---

## Task 5: 用真实命令完成临时仓库 Bug 修复综合场景

**Files:**
- Create: `tests/scenarios/test_bug_fix.py`

- [x] **Step 1: 建立临时 Python 仓库与真实工具组合**

复用 `test_review.py` 的思路，但在本文件保留独立、精简的 `git()`／`make_repo()` 助手，不让测试通过跨测试文件 import 形成隐式耦合。初始文件固定为：

```python
# calculator.py
def divide(a: float, b: float) -> float:
    return a // b
```

```python
# test_calculator.py
from calculator import divide


def test_divide_returns_fraction() -> None:
    assert divide(5, 2) == 2.5
```

初始提交后构造：

```python
workspace = Workspace(tmp_path)
executor = ShellExecutor(workspace=workspace.resolve("."))
tools = build_tools(
    executor=executor,
    workspace=workspace,
    allow_shell=True,
    allow_write=True,
)
verification_command = shell_command([sys.executable, "-m", "pytest", "-q"])
```

在本文件中定义与 `tests/unit/test_executor.py` 完全相同的本地测试助手，不跨测试文件 import，也不改动既有 Executor 测试：

```python
import os
import shlex


def shell_command(parts: list[str]) -> str:
    if os.name == "nt":
        quoted = " ".join("'" + part.replace("'", "''") + "'" for part in parts)
        return f"& {quoted}"
    return shlex.join(parts)
```

- [x] **Step 2: 写完整成功闭环测试**

Fake Model 严格按以下六个响应行动：

1. `read_file({"path": "calculator.py"})`；
2. `read_file({"path": "test_calculator.py"})`；
3. `shell({"command": verification_command})`，真实测试应失败；
4. `edit_file` 把唯一的 `return a // b` 改为 `return a / b`；
5. `shell` 用完全相同的 `verification_command` 重跑，真实测试应通过；
6. 单独调用 `finish`，`summary="修复浮点除法并通过回归测试"`，命令仍为同一字符串。

运行真实 Agent 后断言：

```python
assert result.steps == 6
assert len(model.requests) == 6
assert result.answer
report = json.loads(result.answer)
assert report["summary"] == "修复浮点除法并通过回归测试"
assert report["verification"]["command"] == verification_command
assert report["verification"]["exit_code"] == 0
assert report["verification"]["timed_out"] is False
assert "-    return a // b" in report["diff"]
assert "+    return a / b" in report["diff"]
assert "test_calculator.py" not in report["diff"]
assert (tmp_path / "calculator.py").read_text(encoding="utf-8").count("return a / b") == 1
```

还要从 `result.messages` 找到两次 Shell 的工具观察，解析并确认第一次 `exit_code != 0`、第二次 `exit_code == 0`。这证明 Agent 确实经历了“复现失败”而不是只运行最终成功测试。

- [x] **Step 3: 写模糊编辑失败后恢复的场景**

新建同样的临时仓库，Fake Model 顺序为：完整读取 → 失败测试 → 模糊编辑 → 精确编辑 → 同命令成功测试 → 单独 finish。

模糊编辑使用：

```python
{
    "path": "calculator.py",
    "old_text": " ",
    "new_text": "  ",
}
```

源文件中有多个空格，因此必须由第 8 章工具拒绝，不得修改文件。Agent 配置显式使用：

```python
config = AgentConfig(
    model="fake-model",
    max_steps=8,
    max_seconds=120.0,
    command_timeout=30.0,
    max_consecutive_errors=3,
)
```

最终断言：历史包含模糊编辑的结构化错误；成功报告 diff 只有 `//` 到 `/` 的一行变化，不包含额外空格变化；最终文件没有 `//`，且只有唯一 `return a / b`。这与第 8 章“失败时原字节不变”的单元测试共同证明恢复路径没有残留破坏。

- [x] **Step 4: 写 finish 不能伪造证据的场景**

在干净但有未提交修改的临时仓库中，让 Fake Model 直接调用 `finish(verification_command="python -m pytest -q")`，随后用普通文本“无法完成”结束。断言第一次 finish 为 `verification_required`，Agent 没有终止，最终没有伪造报告。

再准备“同一命令先成功、后失败”的日志场景可复用 Task 3 单元测试，无需在综合测试中故意破坏代码两次。

- [x] **Step 5: 运行综合场景并观察真实失败／成功输出**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/scenarios/test_bug_fix.py -q -s`

Expected: 全部通过；pytest 捕获的嵌套测试输出可按需查看，但断言必须以结构化工具观察为准，不依赖终端文案。Fake Model 没有剩余响应，也没有因额外模型调用抛出 `AssertionError`。

- [x] **Step 6: 运行完整离线回归**

Run: `PYTHONPATH=src uv run --no-sync pytest -m "not live" -q`

Expected: 全部离线测试通过；记录真实通过、跳过和取消选择数量，不沿用第 8 章数字。Windows 若无符号链接权限，已有相关跳过可保留，但不得新增本章测试跳过。

---

## Task 6: 写第 9 章正文、图示和项目文档

**Files:**
- Create: `book/foundations/09-bug-fix-workflow.md`
- Create: `book/assets/images/chapter-09/bug-fix-loop.svg`
- Create: `book/assets/images/chapter-09/verified-completion.svg`
- Modify: `book/index.md`
- Modify: `book/roadmap.md`
- Modify: `zensical.toml`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`

- [x] **Step 1: 根据最终实现撰写正文**

第 9 章至少包含：

1. **本章目标**：在临时 Python 仓库完成第一次有证据的 Bug 修复。
2. **先制造一个可信故障**：`//` 导致浮点除法测试失败，先观察真实失败再编辑。
3. **为什么“模型说通过”不够**：语言回答不是执行证据；引出命令日志。
4. **Agent Loop 回顾**：读取 → 行动 → 观察 → 修正 → 再验证。
5. **通用终止结果**：解释 `final_answer`，说明 Agent 不知道 finish 的业务含义。
6. **为什么 finish 必须独占响应**：避免同响应中尚未观察的工具结果与最终回答竞争。
7. **最近执行证据**：精确命令、最近一次记录、失败与超时不能被旧成功覆盖。
8. **真实 Git diff**：固定 argv、tracked 相对索引、untracked 限制和字符预算。
9. **完整实现**：从最终 `tools.py`、`agent.py`、`review.py`、`completion.py`、`cli.py` 提取必要代码并加中文注释，不在正文粘贴无关测试样板。
10. **综合测试**：解释 Fake Model 只替身决策，Shell、文件编辑、pytest 和 Git 都是真实执行。
11. **故障实验**：无验证、旧成功新失败、空 diff、模糊编辑、多工具 finish、diff 截断。
12. **安全边界**：Shell 与写授权独立；不自动 Git 写操作；本章不是检查点系统。
13. **练习**：让读者增加“验证后文件又变化则拒绝完成”的实验，但明确这是练习，不冒充已实现能力。
14. **源码阅读**：只引用实际定位后的 Pi／Kimi Code 固定提交路径；本书 `finish` 与证据设计若不同，明确标为本书决策。
15. **检查点与下一章**：列出真实 M2 验收结果，引出第 10 章，不提前写后续正文。

保留技术书籍风格的提示框，至少使用“提示”“注意”“实验”三类；提示必须解释具体权衡，不放空泛口号。

- [x] **Step 2: 绘制两张原创 SVG**

`bug-fix-loop.svg`：展示“读代码和测试 → 运行测试失败 → 精确编辑 → 同命令重跑 → finish → 最终报告”，并画出工具错误返回 Agent Loop 的恢复边。

`verified-completion.svg`：展示 Shell 同时输出 `CommandResult` 给 Agent 观察和 `CommandJournal`，`FinishTool` 读取最近记录与 `GitDiffProvider`，只有验证成功且 diff 非空才产生 `final_answer`。

要求：中文标签、浅色可读背景、深浅色对比清楚、箭头方向明确、无外部图片依赖；图中不得出现 API Key、真实用户信息或未经证实的性能数字。

- [x] **Step 3: 更新书籍导航与 M2 状态**

- `zensical.toml`：在现有基础章节分组中加入第 9 章，保持当前 M1／M2 一级分组结构。
- `book/index.md`：加入第 9 章链接和本章成果，下一章指向第 10 章但不创建空链接。
- `book/roadmap.md`：只有离线综合场景和本章验收实际完成后，才把第 9 章和 M2 标为完成；否则保留“进行中”并列出缺口。
- 路线设计文档：记录第 9 章实际实现与计划偏差，不重写整本书路线，不把真实模型、CI、Pages 的历史结果冒充本章结果。

- [x] **Step 4: 更新 README 与 AGENTS**

README 当前能力增加“命令证据验证的 finish、真实 Git diff、临时仓库 Bug 修复闭环”，运行说明继续强调两个授权标志独立。测试与发布记录只写本轮真实输出；未运行项写“未验证”。

AGENTS 更新当前阶段、核心模块职责、命令证据与 diff 约束，并将下一章范围推进到第 10 章。保留既有安全约束和 Git 写操作授权要求。

- [x] **Step 5: 构建书籍并检查链接与图片**

Run: `PYTHONPATH=src uv run --no-sync zensical build --clean`

Expected: 构建成功且无 Broken link；第 9 章 HTML 和两张 SVG 进入构建产物。随后检查导航文本、正文相对图片路径和 roadmap 状态，不凭源文件存在就宣称线上 Pages 已更新。

---

## Task 7: 最终验证与证据记录

**Files:**
- Modify only if evidence needs correction: `book/foundations/09-bug-fix-workflow.md`
- Modify only if evidence needs correction: `README.md`
- Modify only if evidence needs correction: `book/roadmap.md`
- Modify only if evidence needs correction: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`

- [x] **Step 1: 运行静态检查和格式检查**

Run:

```bash
PYTHONPATH=src uv run --no-sync ruff check .
PYTHONPATH=src uv run --no-sync ruff format --check .
```

Expected: 两条命令均退出码 0。若格式检查失败，只格式化本章触及的 Python 文件，再重跑相关测试；不对全仓库做无关重排。

- [x] **Step 2: 运行默认全量和离线全量**

Run:

```bash
PYTHONPATH=src uv run --no-sync pytest -q
PYTHONPATH=src uv run --no-sync pytest -m "not live" -q
```

Expected: 默认全量只跳过既有环境相关测试和未启用的 live 测试；离线全量无本章失败。把两套真实数字分别记录，不能混写。

- [x] **Step 3: 检查 CLI 入口和授权帮助**

Run:

```bash
PYTHONPATH=src uv run --no-sync python -m coding_agent --help
PYTHONPATH=src uv run --no-sync coding-agent --help
```

Expected: 两个入口的帮助都分别展示 `--allow-shell` 和 `--allow-write`，不把二者描述为绑定开关。若本机 editable install 仍导致 console 入口失败，保留失败事实并标记“本机未验证”，不得用模块入口的成功替代 console 入口结果。

- [x] **Step 4: 可选但推荐的真实模型验证**

只有环境中已经提供密钥时才运行，不把密钥写进命令、计划、正文、测试或 Git：

```bash
CODING_AGENT_RUN_LIVE_TESTS=1 PYTHONPATH=src uv run --no-sync pytest tests/e2e/test_live_model.py -q
```

DeepSeek 使用现有 `DEEPSEEK_API_KEY` 环境变量及当前 live 测试配置。随后可在一个新的临时 Python Git 仓库中人工运行本章完整 CLI，让真实模型修复同一除法 Bug；必须保存脱敏后的验证命令、退出码、步骤数和 diff 摘要，临时目录随后清理。若未执行或模型未按协议完成，写“未验证”或“失败及原因”，不能用 Fake Model 结果代替。

- [x] **Step 5: 最终书籍构建**

Run: `PYTHONPATH=src uv run --no-sync zensical build --clean`

Expected: 构建成功，正文中的测试数量与 Steps 1–4 的实际输出一致。

- [x] **Step 6: 核对变更范围和 M2 验收清单**

Run: `git status --short`

Expected: 只出现本计划文件地图中本章应修改／新增的文件，没有临时仓库、密钥、缓存、构建产物或无关格式化变更。此命令只是只读核对，不执行提交或推送。

逐项确认：

- Fake Model 已驱动真实 Agent 复现失败测试并完成修复。
- 同一命令重跑成功，且最近一次证据不能被旧成功替代。
- 模糊编辑失败没有残留 diff，后续精确编辑可恢复。
- finish 单独调用时直接终止，不多调模型；混合调用返回 `invalid_finish`。
- 最终报告包含真实验证结果、摘要和真实 Git diff。
- 空 diff、非 Git 目录、超时、截断和未跟踪文件行为都有测试。
- 默认授权组合与既有普通文本回答保持兼容。
- 只有上述 M2 核心项全部通过，路线文档才标记 M2 验收完成。

- [x] **Step 7: 记录尚待用户授权的发布验证**

CI、Publish book 和线上 Pages 只能在用户另行授权提交／推送后验证。实施结束时尚未发生这些操作，就在文档与回复中明确写“未验证”，并列出后续需要核对的完整 `head_sha`、Ubuntu／Windows CI、书籍部署和第 9 章线上 URL；本计划不自动执行这些 Git 写操作。

---

## Coverage Self-Check

实施者在勾选完成前必须逐项映射证据：

| 验收点 | 主要证据文件 |
| --- | --- |
| 通用终止、不多调模型、历史完整 | `tests/unit/test_agent.py` |
| 多工具响应拒绝 finish、普通工具仍执行 | `tests/unit/test_agent.py` |
| 非空且成功的 final_answer 不变量 | `tests/unit/test_tools.py` |
| 最近命令成功、失败、超时与精确匹配 | `tests/unit/test_completion.py` |
| 固定 argv、非仓库、空 diff、untracked、截断 | `tests/unit/test_review.py` |
| Shell 记录和授权组合 | `tests/unit/test_cli.py` |
| 真实失败测试 → 编辑 → 同命令成功 → 报告 | `tests/scenarios/test_bug_fix.py` |
| 模糊编辑零额外 diff 并恢复 | `tests/scenarios/test_bug_fix.py` 加第 8 章既有零副作用测试 |
| 最终验证结果与真实 diff | `tests/scenarios/test_bug_fix.py` |
| 正文、图示、导航和真实进度 | 第 9 章、两张 SVG、README、AGENTS、roadmap 与路线设计 |
| 真实模型、CI、Pages | 仅实际运行后的脱敏输出；未运行则明确未验证 |

计划本身不声称第 9 章或 M2 已完成；只有实施、测试和证据核对完成后才能更新完成状态。

---

## 实施结果记录（2026-12-03）

- 任务 1–7 均已按范围执行；M2 核心离线综合场景已验收。实施阶段未执行 Git 写操作；发布阶段经用户确认后，实现提交 `edb92dc` 已推送到 `main`。
- 本机 `uv run` 和已安装 console 入口仍受既有 `.pth` GBK 解码问题影响。测试与构建改用项目 `.venv` 的 Python，以 `-S` 和显式 `PYTHONPATH=src;.venv/Lib/site-packages` 运行；没有修改生产代码来规避这个本地环境问题。
- 本机综合场景的嵌套 pytest 子进程沿用 `-S` 并显式传递 PYTHONPATH；普通环境和 CI 仍使用跨平台的 `sys.executable -m pytest -q`。
- 初次最终静态检查发现两个导入顺序问题和三处格式问题，只修正了本章测试与第 9 章正文。最终 `ruff check .` 为 `All checks passed!`，`ruff format --check .` 为 `44 files already formatted`。
- 最终默认全量：**185 项通过、7 项跳过**；最终离线全量：**185 项通过、5 项跳过、2 项取消选择**。5 项 Workspace 跳过均为既有 Windows `WinError 1314` 符号链接权限限制，默认全量另外跳过 2 项真实模型测试。
- `python -m coding_agent --help` 成功，帮助分别展示 `--allow-write` 与 `--allow-shell`。已安装 `coding-agent.exe --help` 被上述 GBK 解码问题阻断，本机 console 入口未验证；CI 已在 Ubuntu 和 Windows 分别验证 console 与 module 入口。
- 两次 `zensical build --clean` 均成功并报告 `No issues found`；最终构建复核同样成功。`site/foundations/09-bug-fix-workflow/index.html` 与两张 chapter-09 SVG 均存在，两张 SVG 均通过 XML 解析。
- 当前进程未设置 `DEEPSEEK_API_KEY` 或 `OPENAI_API_KEY`，本章真实模型测试与真实模型完整 Bug 修复场景均未运行，不能沿用历史章节结果。
- 实现提交 `edb92dc6c0b6ca7e541529fb151e27af5a534303` 的 CI 运行 `46927685235` 已成功，Ubuntu 与 Windows 的全部步骤均通过；Publish book 运行 `46927685320` 的 build 和 deploy 均成功。线上第 9 章正文、路线页和两张 SVG 已核对，SVG 均加载成功。
