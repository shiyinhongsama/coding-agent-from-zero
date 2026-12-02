# 第 7 章：Workspace 与仓库阅读工具 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans in the current session to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为现有原生 Tool Calling Agent 增加受 Workspace 边界约束的 `list_files`、`read_file`、`search_text`，使模型无需任意 Shell 即可完成确定性仓库阅读，并交付路径、符号链接、编码、大小、截断、结构化反馈测试和第 7 章中文书籍及原创配图。

**Architecture:** `workspace.py` 独占 Workspace 根目录、路径解析、边界检查、只读文件系统操作、文本有界化和领域结果；`file_tools.py` 只负责三个工具的 JSON Schema、handler 和 JSON 序列化；既有 `tools.py` 继续负责通用 JSON／Schema 校验与调度；`cli.py` 组合 Workspace、只读工具和可选 Shell。默认 CLI 只注册三个只读工具，只有显式传入 `--allow-shell` 才额外注册 `shell`。`agent.py` 不感知具体文件工具，也不新增权限框架。

**Tech Stack:** Python 3.12+、uv、pathlib、dataclasses、json、jsonschema、pytest、Ruff、Zensical、原创 SVG；不新增运行依赖，不依赖 ripgrep 或真实模型完成常规测试。

## Global Constraints

- 只完成 M2 第 7 章；不得提前实现 `write_file`、`edit_file`、综合 Bug 修复、权限矩阵、MCP、会话系统、扩展系统或后续章节骨架。
- 使用 Python 3.12+ 和 uv；核心循环和文件工具自行实现，不引入现成 Agent 框架，不维护第二套教程实现。
- 所有文件工具参数都是 **Workspace 相对路径**。POSIX 绝对路径、Windows 驱动器路径、驱动器相对路径、UNC 和根路径均拒绝，即使绝对路径指向 Workspace 内部也不例外；工具 Schema 和正文必须明确这一约定。
- 路径用 `pathlib` 和 `resolve()` 规范化，最终通过 `relative_to(root)` 验证；符号链接解析后逃逸必须失败关闭。不要只做字符串前缀比较。
- Workspace 是文件工具的工作目录边界，**不是安全沙箱**。Shell 一旦获授权仍以当前操作系统用户权限运行，不受本章文件边界约束。
- `list_files` 和目录搜索不跟随目录符号链接，也不列出符号链接；`read_file` 可以读取解析后仍位于 Workspace 内的符号链接目标。
- 搜索采用标准库、区分大小写的字面量子串匹配；本章不实现正则、`.gitignore`、并行遍历、文件监视或外部 `rg` 依赖。
- 固定默认限制：单文件最多 256 KiB；每个结果的人类可读 `content` 载荷最多 12,000 字符（JSON 元数据不计入该载荷）；列表默认 200 项、单次最多 500 项；读取默认 200 行、单次最多 2,000 行；搜索默认 200 条、单次最多 500 条；一次目录搜索最多访问 1,000 个候选普通文件。
- 截断必须显式设置 `truncated=true`；不得静默丢弃输出。单个超长行允许返回有标记的部分内容，本章不实现列级续读。
- 空文件、空目录和无匹配均为成功结果，`is_error=false`；`not_found`、`path_escape`、`invalid_encoding`、`file_too_large`、`read_failed` 等才是错误结果。
- 所有成功结果和预期领域错误均为可解析 JSON。预期领域错误使用 `ToolResult.is_error=True`；handler 只捕获 `WorkspaceError`，不得把编程异常包装成正常工具反馈。
- 读取采用严格 UTF-8，允许并用 `utf-8-sig` 去除 UTF-8 BOM；禁止 `errors="replace"`。行号为 1-based，返回文本带行号。
- 三个工具只读，不创建缓存、索引或溢出文件。测试前后仓库内容不得变化。
- `agent.py`、`model.py`、`messages.py`、`executor.py` 和通用 `tools.py` 原则上不改；不重构既有 editable install 或 ShellExecutor。
- 第 4 章是当时的 CLI 历史行为，不回改其叙述；第 7 章明确说明从本章起 `--allow-shell` 只控制 Shell 工具注册，不再是所有运行的前置条件。
- 所有核心测试默认离线，不访问真实模型或网络。真实模型闭环若未实际运行，交付时必须标为“未验证”。
- 本章完成仍只表示“M2 进行中，第 7 章完成”，不能宣称 M2 已验收；第 8 章精确编辑和第 9 章综合 Bug 修复不在范围内。
- 书籍按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织，示例必须来自最终实现。
- 未经用户明确要求，不执行 `git add`、`git commit`、`git push`、`git reset`、`git rebase` 或其他 Git 写操作；本计划不设置提交或推送步骤。

## Current State and File Map

当前 `main` 工作区干净。第 6 章已完成原生 Tool Calling、ToolRegistry 和 JSON Schema 执行前校验。`build_tools()` 目前只注册 `shell`，`main()` 在没有 `--allow-shell` 时直接退出。现有离线基线为 74 项通过、2 项 live 测试默认跳过；实施后的数量只能记录真实新输出，不能预先写死。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/workspace.py` | 新建：Workspace 根目录、路径边界、符号链接检查、有界列表／读取／搜索、领域错误和结果对象 |
| `src/coding_agent/file_tools.py` | 新建：三个工具的 Schema、handler、成功与错误 JSON 适配 |
| `src/coding_agent/cli.py` | 默认注册只读工具；`--allow-shell` 控制是否额外注册 Shell；删除全局强制授权退出 |
| `src/coding_agent/tools.py` | 不改；复用 ToolDefinition、ToolResult、ToolContext、ToolRegistry |
| `src/coding_agent/agent.py` | 不改；由新增离线测试证明通用主循环可完成无 Shell 阅读 |
| `tests/unit/test_workspace.py` | 新建：路径、跨平台路径形式、符号链接、编码、大小、范围、遍历、扫描和输出限制 |
| `tests/unit/test_file_tools.py` | 新建：Schema 调度、结构化成功／错误、空结果、异常边界和零副作用 |
| `tests/unit/test_agent.py` | 增加 Fake Model 驱动 `read_file`／`search_text` 的无 Shell 闭环 |
| `tests/unit/test_cli.py` | 更新旧授权测试和组合根断言；覆盖只读默认与 Shell 显式注册 |
| `book/foundations/07-workspace-and-read-tools.md` | 新建第 7 章正文，与已发布第 6 章保持同目录，不移动历史章节 |
| `book/assets/images/chapter-07/workspace-boundary.svg` | 新建：相对路径解析、根边界和符号链接逃逸示意 |
| `book/assets/images/chapter-07/read-tools-flow.svg` | 新建：Schema → Workspace → 有界结果 → tool 消息的数据流 |
| `book/index.md`、`zensical.toml` | 当前章节、后续章节与站点导航 |
| `README.md` | 当前能力、只读默认 CLI、安全边界、真实测试记录和第 7 章链接 |
| `AGENTS.md` | 当前阶段、真实基线、本章边界和下章约束 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 第 7 章实际进度与后续 M2 范围 |
| `pyproject.toml`、`uv.lock` | 不改；本章只使用现有依赖和标准库 |

## Fixed Public Contracts

### Workspace API

```python
class WorkspaceError(Exception):
    kind: str


class Workspace:
    def __init__(
        self,
        root: Path,
        *,
        max_file_bytes: int = 256 * 1024,
        max_content_chars: int = 12000,
        max_search_files: int = 1000,
    ) -> None: ...

    def resolve(self, path: str) -> Path: ...

    def list_files(self, path: str = ".", *, limit: int = 200) -> DirectoryListing: ...

    def read_file(
        self,
        path: str,
        *,
        start_line: int = 1,
        line_count: int = 200,
    ) -> FilePage: ...

    def search_text(
        self,
        query: str,
        path: str = ".",
        *,
        max_results: int = 200,
    ) -> SearchResult: ...
```

### Domain Results

```python
@dataclass(frozen=True, slots=True)
class DirectoryListing:
    path: str
    content: str
    entries: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class FilePage:
    path: str
    content: str
    start_line: int
    end_line: int
    total_lines: int
    truncated: bool
    next_start_line: int | None


@dataclass(frozen=True, slots=True)
class SearchResult:
    path: str
    query: str
    content: str
    matches: int
    files_searched: int
    skipped_files: int
    truncated: bool
```

- `path` 是解析后的 Workspace 相对 POSIX 风格路径，根目录为 `"."`。
- `DirectoryListing.content` 每行一个文件或目录，目录以 `/` 结尾；按每个目录中 `name.casefold()`、再按原始 `name` 排序，采用目录优先访问其子项的确定性前序遍历。
- `FilePage.content` 每行格式为 `行号<TAB>内容`。空文件为 `start_line=1`、`end_line=0`、`total_lines=0`、`content=""`。
- 请求起点超过 EOF 是成功的空页：`start_line` 保留请求值，`end_line=start_line-1`，`next_start_line=None`。
- `next_start_line` 只在还有后续完整行可请求时等于 `end_line+1`，否则为 `None`；`truncated` 独立表明本次未返回全部剩余内容。
- `SearchResult.content` 每行格式为 `Workspace相对路径:行号:匹配行原文`。`files_searched` 只计成功解码的文件，`skipped_files` 计因超过单文件上限或非严格 UTF-8 而跳过的文件。
- `truncated=true` 可来自条目／匹配数上限、12,000 字符上限或 1,000 个候选文件扫描上限；空结果也可能因扫描上限而带 `truncated=true`，不能把它解释为找到匹配。

### Tool JSON

成功示例：

```json
{"type":"directory_listing","path":".","content":"README.md\nsrc/","entries":2,"truncated":false}
{"type":"file_content","path":"a.py","content":"1\tprint('ok')","start_line":1,"end_line":1,"total_lines":1,"truncated":false,"next_start_line":null}
{"type":"search_results","path":"src","query":"Agent","content":"src/agent.py:56:class Agent:","matches":1,"files_searched":2,"skipped_files":0,"truncated":false}
```

错误沿用 Registry 的结构：

```json
{"error":{"type":"path_escape","message":"路径逃逸 Workspace: ../outside.txt"}}
```

### Reference Source Reading

以下来源已在制定本计划时读取，正文引用时保持固定提交，不把上游能力描述成本仓库已有能力：

- Pi `71474f5dd97855eb6a53e397514f72259a97754c`：
  - [`read.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/read.ts)：1-based offset、行／字节限制和续读提示。
  - [`ls.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/ls.ts)：确定性排序、条目限制和空目录结果。
  - [`grep.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/grep.ts)：ripgrep、匹配限制、长行与输出截断。
  - [`tools/index.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/index.ts)：`createReadOnlyToolDefinitions()` 将 `read/grep/find/ls` 组成只读集合。
- Kimi Code `8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d`：
  - [`tools.md`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/docs/en/reference/tools.md)：`Read/Grep/Glob` 默认自动允许，`Write/Edit/Bash` 默认需要批准。
  - [`readTool.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/tools/os/read/readTool.ts)：行号、读取预算、编码和续读结果。
  - [`path-access.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/tool/path-access.ts)：规范化、Workspace 判断与策略分离。上游策略与本章不同，不能据此声称其默认禁止所有 Workspace 外读取。
  - [`globTool.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/tools/os/glob/globTool.ts) 与 [`grepTool.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/tools/os/grep/grepTool.ts)：有界搜索、分页与部分结果警告。

本书只借鉴“独立只读工具组”和“所有输出有预算”两个设计点。本章选择更小的标准库实现、严格的 Workspace 相对路径和 JSON 结果，不复制上游权限模型、外部进程搜索或复杂续读协议。

---

### Task 1: 建立 Workspace 路径边界与领域错误

**Files:**
- Create: `tests/unit/test_workspace.py`
- Create: `src/coding_agent/workspace.py`

**Interfaces:**
- Produces: `WorkspaceError(kind, message)`，其中 `kind` 是稳定机器可读字符串。
- Produces: `Workspace(root, ...)` 和 `Workspace.resolve(path)`。
- Consumes: 仅标准库 `pathlib`。

- [x] **Step 1: 写入根目录、规范化和跨平台绝对路径失败测试**

在 `tests/unit/test_workspace.py` 写入：

```python
from pathlib import Path

import pytest

from coding_agent.workspace import Workspace, WorkspaceError


def error_kind(exc: pytest.ExceptionInfo[WorkspaceError]) -> str:
    return exc.value.kind


def test_workspace_requires_existing_directory(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="工作区"):
        Workspace(tmp_path / "missing")

    file_root = tmp_path / "file.txt"
    file_root.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="工作区"):
        Workspace(file_root)


def test_resolve_normalizes_relative_path(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    assert workspace.resolve("./pkg/../a.py") == tmp_path.resolve() / "a.py"
    assert workspace.resolve(".") == tmp_path.resolve()


@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        "nested/../../outside.txt",
        "/tmp/outside.txt",
        r"C:\outside.txt",
        r"C:outside.txt",
        r"\\server\share\outside.txt",
        r"\outside.txt",
    ],
)
def test_parent_and_cross_platform_absolute_paths_are_rejected(
    tmp_path: Path,
    path: str,
) -> None:
    workspace = Workspace(tmp_path)
    with pytest.raises(WorkspaceError) as caught:
        workspace.resolve(path)
    assert error_kind(caught) == "path_escape"


def test_absolute_path_is_rejected_even_inside_workspace(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    with pytest.raises(WorkspaceError) as caught:
        workspace.resolve(str(tmp_path / "a.py"))
    assert error_kind(caught) == "path_escape"


@pytest.mark.parametrize("path", ["", "   ", "bad\0name"])
def test_blank_or_nul_path_is_invalid(tmp_path: Path, path: str) -> None:
    workspace = Workspace(tmp_path)
    with pytest.raises(WorkspaceError) as caught:
        workspace.resolve(path)
    assert error_kind(caught) == "invalid_path"
```

- [x] **Step 2: 运行测试并确认模块尚不存在**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: FAIL；导入 `coding_agent.workspace` 失败。

- [x] **Step 3: 实现最小路径边界**

在 `workspace.py` 实现 `WorkspaceError`、构造参数校验和 `resolve()`。核心判断采用以下逻辑，不用宿主机 `Path.is_absolute()` 代替跨平台检查：

```python
from pathlib import Path, PurePosixPath, PureWindowsPath


class WorkspaceError(Exception):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class Workspace:
    def __init__(
        self,
        root: Path,
        *,
        max_file_bytes: int = 256 * 1024,
        max_content_chars: int = 12000,
        max_search_files: int = 1000,
    ) -> None:
        resolved = root.expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"工作区不存在或不是目录: {resolved}")
        if min(max_file_bytes, max_content_chars, max_search_files) <= 0:
            raise ValueError("Workspace 限制必须大于 0")
        self._root = resolved
        self._max_file_bytes = max_file_bytes
        self._max_content_chars = max_content_chars
        self._max_search_files = max_search_files

    def resolve(self, path: str) -> Path:
        if not path.strip() or "\0" in path:
            raise WorkspaceError("invalid_path", "路径不能为空或包含 NUL")
        windows = PureWindowsPath(path)
        if windows.drive or windows.root or PurePosixPath(path).is_absolute():
            raise WorkspaceError("path_escape", f"只允许 Workspace 相对路径: {path}")
        try:
            candidate = (self._root / Path(path)).resolve()
            candidate.relative_to(self._root)
        except ValueError as exc:
            raise WorkspaceError("path_escape", f"路径逃逸 Workspace: {path}") from exc
        except (OSError, RuntimeError) as exc:
            raise WorkspaceError("invalid_path", f"无法解析路径: {path}") from exc
        return candidate

    def _relative(self, path: Path) -> str:
        return path.relative_to(self._root).as_posix()
```

保留异常链。`relative_to()` 必须在 `resolve()` 之后执行；不要改成 `str.startswith()`。

- [x] **Step 4: 增加符号链接失败关闭测试**

增加一个可复用夹具；Windows 无符号链接权限时明确跳过该用例，不放宽断言：

```python
def make_symlink(link: Path, target: Path, *, directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(f"当前平台无法创建符号链接: {exc}")


def test_symlink_target_outside_workspace_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = root / "link.txt"
    make_symlink(link, outside)

    with pytest.raises(WorkspaceError) as caught:
        Workspace(root).resolve("link.txt")
    assert error_kind(caught) == "path_escape"


def test_symlink_target_inside_workspace_is_accepted(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    target = root / "target.txt"
    target.write_text("ok", encoding="utf-8")
    link = root / "alias.txt"
    make_symlink(link, target)

    assert Workspace(root).resolve("alias.txt") == target.resolve()
```

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: PASS；不支持符号链接的平台只跳过对应两项，其余全部通过。

---

### Task 2: 实现确定性、有界的递归列表

**Files:**
- Modify: `tests/unit/test_workspace.py`
- Modify: `src/coding_agent/workspace.py`

**Interfaces:**
- Produces: `DirectoryListing(path, content, entries, truncated)`。
- Consumes: `Workspace.resolve()` 和共享 `_bounded_lines()`。

- [x] **Step 1: 写入目录结构、空目录和错误分类测试**

```python
from coding_agent.workspace import DirectoryListing


def test_list_files_returns_stable_recursive_paths(tmp_path: Path) -> None:
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "empty").mkdir()
    (tmp_path / "README.md").write_text("read me", encoding="utf-8")
    (tmp_path / "src" / "main.py").write_text("main", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "mod.py").write_text("mod", encoding="utf-8")

    result = Workspace(tmp_path).list_files()

    assert isinstance(result, DirectoryListing)
    assert result.path == "."
    assert result.content.splitlines() == [
        "empty/",
        "README.md",
        "src/",
        "src/main.py",
        "src/pkg/",
        "src/pkg/mod.py",
    ]
    assert result.entries == 6
    assert result.truncated is False


def test_empty_directory_is_success_not_error(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    result = Workspace(tmp_path).list_files("empty")
    assert result.content == ""
    assert result.entries == 0
    assert result.truncated is False


def test_list_missing_path_and_file_have_different_errors(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError) as missing:
        workspace.list_files("missing")
    with pytest.raises(WorkspaceError) as not_directory:
        workspace.list_files("a.txt")

    assert error_kind(missing) == "not_found"
    assert error_kind(not_directory) == "not_a_directory"
```

- [x] **Step 2: 确认列表接口尚未实现**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: FAIL；`Workspace` 没有 `list_files`，`DirectoryListing` 尚不存在。

- [x] **Step 3: 实现共享文本预算和确定性列表**

新增不可变 `DirectoryListing`。实现 `_bounded_lines(lines, limit)`，返回 `(content, returned_count, truncated)`：

1. 逐行接收字符串，最多保留 `limit` 行。
2. 计算换行符后的总字符数；超过 `_max_content_chars` 时停止，必要时保留当前行的部分文本。
3. 只有发现额外行或切掉字符时才设置 `truncated=true`；恰好等于上限不能误报。
4. 用 `"\n".join()` 生成最终内容，空输入返回 `("", 0, False)`。

列表先验证 `1 <= limit <= 500`，再解析目录；使用 `iterdir()` 和上述排序规则。每个子项先判断 `is_symlink()` 并跳过；真实目录先输出带 `/` 的相对路径再递归，普通文件只输出路径，其他特殊文件不输出。捕获遍历中的 `OSError` 并转为 `WorkspaceError("read_failed", ...)`，不要捕获 `WorkspaceError` 后重复包装。

核心形状：

```python
def list_files(self, path: str = ".", *, limit: int = 200) -> DirectoryListing:
    if not 1 <= limit <= 500:
        raise ValueError("limit 必须在 1 到 500 之间")
    directory = self.resolve(path)
    if not directory.exists():
        raise WorkspaceError("not_found", f"路径不存在: {path}")
    if not directory.is_dir():
        raise WorkspaceError("not_a_directory", f"不是目录: {path}")
    try:
        lines = self._walk_entries(directory)
        content, count, truncated = self._bounded_lines(lines, limit=limit)
    except OSError as exc:
        raise WorkspaceError("read_failed", f"无法列出目录: {path}") from exc
    return DirectoryListing(self._relative(directory), content, count, truncated)
```

- [x] **Step 4: 写入数量、字符和符号链接限制测试**

```python
def test_list_limit_and_character_budget_are_explicit(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")

    limited = Workspace(tmp_path).list_files(limit=1)
    assert limited.content == "a.txt"
    assert limited.entries == 1
    assert limited.truncated is True

    exact = Workspace(tmp_path).list_files(limit=2)
    assert exact.entries == 2
    assert exact.truncated is False

    chars = Workspace(tmp_path, max_content_chars=5).list_files()
    assert chars.content == "a.txt"
    assert chars.entries == 1
    assert chars.truncated is True


def test_list_does_not_follow_or_report_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    make_symlink(root / "linked", outside, directory=True)

    result = Workspace(root).list_files()
    assert result.content == ""
    assert result.entries == 0
    assert result.truncated is False
```

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: PASS；列表稳定、空结果为成功、截断有标记、目录符号链接不进入遍历。

---

### Task 3: 实现严格编码、大小受限的行范围读取

**Files:**
- Modify: `tests/unit/test_workspace.py`
- Modify: `src/coding_agent/workspace.py`

**Interfaces:**
- Produces: `FilePage` 和内部 `_read_text(path) -> str`。
- Consumes: `Workspace.resolve()`、`_bounded_lines()`。

- [x] **Step 1: 写入 UTF-8、BOM、空文件和范围测试**

```python
def test_read_file_decodes_utf8_bom_and_numbers_lines(tmp_path: Path) -> None:
    (tmp_path / "utf8.txt").write_bytes("第一行\nsecond\n".encode("utf-8-sig"))
    page = Workspace(tmp_path).read_file("utf8.txt")

    assert page.content == "1\t第一行\n2\tsecond"
    assert page.start_line == 1
    assert page.end_line == 2
    assert page.total_lines == 2
    assert page.truncated is False
    assert page.next_start_line is None


def test_read_empty_file_is_success(tmp_path: Path) -> None:
    (tmp_path / "empty.txt").write_bytes(b"")
    page = Workspace(tmp_path).read_file("empty.txt")
    assert page.content == ""
    assert page.start_line == 1
    assert page.end_line == 0
    assert page.total_lines == 0
    assert page.truncated is False


def test_read_range_and_beyond_eof_are_deterministic(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one\ntwo\nthree", encoding="utf-8")
    workspace = Workspace(tmp_path)

    page = workspace.read_file("a.txt", start_line=2, line_count=1)
    assert page.content == "2\ttwo"
    assert page.end_line == 2
    assert page.truncated is True
    assert page.next_start_line == 3

    beyond = workspace.read_file("a.txt", start_line=9)
    assert beyond.content == ""
    assert beyond.start_line == 9
    assert beyond.end_line == 8
    assert beyond.total_lines == 3
    assert beyond.truncated is False
    assert beyond.next_start_line is None
```

- [x] **Step 2: 确认读取接口尚未实现**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: FAIL；`read_file` 和 `FilePage` 尚不存在。

- [x] **Step 3: 实现有界字节读取和严格解码**

`_read_text()` 必须先确认目标存在且为普通文件，再以二进制方式最多读取 `_max_file_bytes + 1` 字节：

```python
with path.open("rb") as file:
    data = file.read(self._max_file_bytes + 1)
if len(data) > self._max_file_bytes:
    raise WorkspaceError("file_too_large", f"文件超过 {self._max_file_bytes} 字节: {path}")
try:
    return data.decode("utf-8-sig", errors="strict")
except UnicodeDecodeError as exc:
    raise WorkspaceError("invalid_encoding", f"文件不是有效 UTF-8: {path}") from exc
```

这样无需先信任可能变化的 `stat().st_size`，也不会为了拒绝大文件而先把整个文件读入内存。`OSError` 转为 `read_failed`，`FileNotFoundError` 转为 `not_found`，目录转为 `not_a_file`。

`read_file()` 验证 `start_line >= 1` 和 `1 <= line_count <= 2000`，使用 `splitlines()` 得到确定性的逻辑行；从请求起点生成 `f"{line_number}\t{text}"`，交给 `_bounded_lines(limit=line_count)`。根据实际返回行数计算 `end_line`、`truncated` 和 `next_start_line`，遵守 Fixed Public Contracts，不重新猜测 EOF。

- [x] **Step 4: 写入大文件、非法编码和输出截断测试**

```python
def test_read_rejects_large_and_non_utf8_files(tmp_path: Path) -> None:
    (tmp_path / "large.txt").write_bytes(b"12345")
    (tmp_path / "binary.bin").write_bytes(b"\xff\xfe\x00")
    workspace = Workspace(tmp_path, max_file_bytes=4)

    with pytest.raises(WorkspaceError) as large:
        workspace.read_file("large.txt")
    with pytest.raises(WorkspaceError) as encoding:
        workspace.read_file("binary.bin")

    assert error_kind(large) == "file_too_large"
    assert error_kind(encoding) == "invalid_encoding"


def test_read_content_budget_sets_truncation_and_next_line(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("12345\n12345", encoding="utf-8")
    page = Workspace(tmp_path, max_content_chars=8).read_file("a.txt")

    assert page.content == "1\t12345"
    assert page.end_line == 1
    assert page.total_lines == 2
    assert page.truncated is True
    assert page.next_start_line == 2


def test_read_missing_and_directory_errors_differ(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    with pytest.raises(WorkspaceError) as missing:
        workspace.read_file("missing.txt")
    with pytest.raises(WorkspaceError) as directory:
        workspace.read_file(".")

    assert error_kind(missing) == "not_found"
    assert error_kind(directory) == "not_a_file"
```

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: PASS；没有替换字符解码，空文件与错误可区分，读取字节和输出均有上限。

---

### Task 4: 实现无外部进程的有界文本搜索

**Files:**
- Modify: `tests/unit/test_workspace.py`
- Modify: `src/coding_agent/workspace.py`

**Interfaces:**
- Produces: `SearchResult`。
- Consumes: `_read_text()`、`_bounded_lines()` 和不跟随符号链接的普通文件遍历。

- [x] **Step 1: 写入匹配、无匹配和跳过文件测试**

```python
def test_search_returns_root_relative_paths_and_line_numbers(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text(
        "alpha\nbeta alpha\n", encoding="utf-8"
    )
    (tmp_path / "src" / "b.py").write_text("beta\n", encoding="utf-8")

    result = Workspace(tmp_path).search_text("alpha", "src")

    assert result.content.splitlines() == [
        "src/a.py:1:alpha",
        "src/a.py:2:beta alpha",
    ]
    assert result.matches == 2
    assert result.files_searched == 2
    assert result.skipped_files == 0
    assert result.truncated is False


def test_search_no_matches_is_success(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    result = Workspace(tmp_path).search_text("missing")
    assert result.content == ""
    assert result.matches == 0
    assert result.files_searched == 1
    assert result.truncated is False


def test_search_reports_skipped_large_and_non_utf8_files(tmp_path: Path) -> None:
    (tmp_path / "large.txt").write_bytes(b"123456")
    (tmp_path / "binary.bin").write_bytes(b"\xff")
    (tmp_path / "ok.txt").write_text("alpha", encoding="utf-8")

    result = Workspace(tmp_path, max_file_bytes=5).search_text("alpha")

    assert result.content == "ok.txt:1:alpha"
    assert result.matches == 1
    assert result.files_searched == 1
    assert result.skipped_files == 2
```

- [x] **Step 2: 确认搜索接口尚未实现**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: FAIL；`search_text` 和 `SearchResult` 尚不存在。

- [x] **Step 3: 实现字面量搜索与三类预算**

验证非空 `query`、`1 <= max_results <= 500`。搜索路径可以是普通文件或目录；目录复用 Task 2 的确定性遍历，但只产出普通文件且不跟随任何符号链接。

按以下顺序实现：

1. 维护候选文件 `visited`、成功解码 `files_searched`、跳过 `skipped_files`。
2. 在访问下一个候选文件前检查 `visited >= _max_search_files`；若是，设置 `truncated=true` 并停止。
3. 调用 `_read_text()`；只把 `file_too_large` 和 `invalid_encoding` 转为 `skipped_files += 1`，其他 `WorkspaceError` 继续抛出。
4. 对成功解码文件的 `splitlines()` 做区分大小写的 `query in line` 判断，记录 `f"{root_relative}:{line_number}:{line}"`。
5. 在追加第 `max_results + 1` 条匹配前停止并设置 `truncated=true`；恰好 `max_results` 条且没有额外结果时不误报。
6. 将已收集匹配行交给 `_bounded_lines(limit=max_results)`，合并字符截断标志，`matches` 使用实际返回条数。
7. 其他文件系统 `OSError` 统一转为 `read_failed`，不要因一个权限错误而返回看似完整的空结果。

- [x] **Step 4: 写入结果数、扫描数和字符截断测试**

```python
def test_search_match_limit_requires_one_extra_match(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hit\nhit", encoding="utf-8")

    limited = Workspace(tmp_path).search_text("hit", max_results=1)
    assert limited.matches == 1
    assert limited.truncated is True

    exact = Workspace(tmp_path).search_text("hit", max_results=2)
    assert exact.matches == 2
    assert exact.truncated is False


def test_search_candidate_file_budget_is_explicit(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("none", encoding="utf-8")
    (tmp_path / "b.txt").write_text("hit", encoding="utf-8")

    result = Workspace(tmp_path, max_search_files=1).search_text("hit")
    assert result.matches == 0
    assert result.files_searched == 1
    assert result.truncated is True


def test_search_character_budget_is_explicit(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hit-12345\nhit-67890", encoding="utf-8")
    result = Workspace(tmp_path, max_content_chars=17).search_text("hit")

    assert result.content == "a.txt:1:hit-12345"
    assert result.matches == 1
    assert result.truncated is True
```

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: PASS；无匹配不是错误，跳过文件可观测，数量、扫描和字符预算均有测试。

---

### Task 5: 将三个只读操作注册为结构化工具

**Files:**
- Create: `tests/unit/test_file_tools.py`
- Create: `src/coding_agent/file_tools.py`

**Interfaces:**
- Produces: `register_file_tools(registry: ToolRegistry, workspace: Workspace) -> None`。
- Consumes: `ToolDefinition`、`ToolResult`、`ToolRegistry`、三个 Workspace 领域结果。
- Does not modify: `src/coding_agent/tools.py`。

- [x] **Step 1: 写入工具定义、成功 JSON 和空结果测试**

```python
import json
from pathlib import Path

import pytest

from coding_agent.file_tools import register_file_tools
from coding_agent.messages import ToolCall
from coding_agent.tools import ToolContext, ToolRegistry
from coding_agent.workspace import Workspace


def registry_for(root: Path) -> ToolRegistry:
    registry = ToolRegistry()
    register_file_tools(registry, Workspace(root))
    return registry


def dispatch(registry: ToolRegistry, name: str, arguments: str):
    return registry.dispatch(
        ToolCall(id="call-1", name=name, arguments=arguments),
        context=ToolContext(timeout=1.0),
    )


def test_file_tools_are_registered_with_bounded_schemas(tmp_path: Path) -> None:
    definitions = registry_for(tmp_path).definitions
    assert [item.name for item in definitions] == [
        "list_files",
        "read_file",
        "search_text",
    ]
    assert all(item.parameters["additionalProperties"] is False for item in definitions)
    assert definitions[0].parameters["properties"]["limit"]["maximum"] == 500
    assert definitions[1].parameters["properties"]["start_line"]["minimum"] == 1
    assert definitions[2].parameters["required"] == ["query"]


def test_empty_file_and_no_matches_are_successful_json(tmp_path: Path) -> None:
    (tmp_path / "empty.txt").write_bytes(b"")
    registry = registry_for(tmp_path)

    empty = dispatch(registry, "read_file", '{"path":"empty.txt"}')
    no_match = dispatch(registry, "search_text", '{"query":"missing"}')

    assert empty.is_error is False
    assert json.loads(empty.content)["type"] == "file_content"
    assert json.loads(empty.content)["content"] == ""
    assert no_match.is_error is False
    assert json.loads(no_match.content)["matches"] == 0
```

- [x] **Step 2: 确认工具适配模块尚不存在**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_file_tools.py -q`

Expected: FAIL；导入 `coding_agent.file_tools` 失败。

- [x] **Step 3: 实现 Schema、handler 和 JSON 适配**

三个 Schema 都设置 `"type": "object"` 和 `"additionalProperties": False`：

- `list_files`：`path` 默认 `"."`；`limit` 为 1–500 的整数，handler 默认 200。
- `read_file`：必填 `path`；`start_line >= 1` 默认 1；`line_count` 为 1–2000 的整数，默认 200。
- `search_text`：必填非空 `query`，`maxLength=1000`；`path` 默认 `"."`；`max_results` 为 1–500 的整数，默认 200。

JSON Schema 的 `default` 只用于说明，handler 必须自行应用默认值。每个 handler 仅捕获 `WorkspaceError`：

```python
def read_file(arguments: dict[str, object], _context: ToolContext) -> ToolResult:
    try:
        result = workspace.read_file(
            str(arguments["path"]),
            start_line=int(arguments.get("start_line", 1)),
            line_count=int(arguments.get("line_count", 200)),
        )
    except WorkspaceError as exc:
        return error_result(exc.kind, str(exc))
    return success_result("file_content", result)
```

`success_result()` 用 `dataclasses.asdict()` 加 `type` 字段，`json.dumps(..., ensure_ascii=False)`。`error_result()` 生成与 Registry 一致的 `{"error":{"type":...,"message":...}}` 和 `is_error=True`。不要捕获 `Exception`、`ValueError` 或未知编程错误。

- [x] **Step 4: 写入错误、Schema 拒绝和零副作用测试**

```python
def test_domain_error_and_empty_result_are_distinguishable(tmp_path: Path) -> None:
    registry = registry_for(tmp_path)
    missing = dispatch(registry, "read_file", '{"path":"missing.txt"}')
    escape = dispatch(registry, "read_file", '{"path":"../secret.txt"}')

    assert missing.is_error is True
    assert json.loads(missing.content)["error"]["type"] == "not_found"
    assert escape.is_error is True
    assert json.loads(escape.content)["error"]["type"] == "path_escape"


def test_schema_rejects_before_workspace_handler(tmp_path: Path) -> None:
    registry = ToolRegistry()

    class NoCallsWorkspace:
        def read_file(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("非法参数不应进入 Workspace")

    register_file_tools(registry, NoCallsWorkspace())  # type: ignore[arg-type]
    result = dispatch(registry, "read_file", '{"path":"a.txt","start_line":0}')

    assert result.is_error is True
    assert json.loads(result.content)["error"]["type"] == "invalid_arguments"


def test_read_only_calls_do_not_change_workspace(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    registry = registry_for(tmp_path)

    dispatch(registry, "list_files", "{}")
    dispatch(registry, "read_file", '{"path":"a.txt"}')
    dispatch(registry, "search_text", '{"query":"alpha"}')

    after = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert after == before


def test_programming_errors_are_not_converted_to_tool_feedback(tmp_path: Path) -> None:
    registry = ToolRegistry()

    class BrokenWorkspace:
        def list_files(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("programming bug")

        def read_file(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("programming bug")

        def search_text(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("programming bug")

    register_file_tools(registry, BrokenWorkspace())  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="programming bug"):
        dispatch(registry, "list_files", "{}")
```

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_file_tools.py -q`

Expected: PASS；通用 Registry 校验不被重写，空结果与错误清晰区分，只读调用零副作用。

---

### Task 6: 完成默认只读 CLI 与无 Shell Agent 闭环

**Files:**
- Modify: `tests/unit/test_cli.py`
- Modify: `src/coding_agent/cli.py`
- Modify: `tests/unit/test_agent.py`

**Interfaces:**
- Changes: `build_tools(*, executor: ShellExecutor, workspace: Workspace, allow_shell: bool) -> ToolRegistry`。
- Consumes: `register_file_tools()`、既有 Shell handler、既有 Agent 和 FakeModel。

- [x] **Step 1: 先修改组合根与旧 CLI 行为测试**

把 `test_shell_requires_explicit_opt_in` 改为“未传 `--allow-shell` 时仍进入正常配置校验”：清除 `OPENAI_API_KEY`、设置模型名，调用 `cli.main(["--prompt", "读取仓库"])`，预期返回 2 且错误包含 `OPENAI_API_KEY`，不再预期 `SystemExit`。

增加直接组合根测试：

```python
from coding_agent.executor import ShellExecutor
from coding_agent.workspace import Workspace


def tool_names(root: Path, allow_shell: bool) -> list[str]:
    registry = cli.build_tools(
        executor=ShellExecutor(workspace=root),
        workspace=Workspace(root),
        allow_shell=allow_shell,
    )
    return [tool.name for tool in registry.definitions]


def test_shell_is_opt_in_and_read_tools_are_always_available(tmp_path: Path) -> None:
    assert tool_names(tmp_path, allow_shell=False) == [
        "list_files",
        "read_file",
        "search_text",
    ]
    assert tool_names(tmp_path, allow_shell=True) == [
        "list_files",
        "read_file",
        "search_text",
        "shell",
    ]
```

更新 `test_cli_passes_budget_overrides_and_current_workspace`：启用 Shell 时工具列表应为上述四项，Shell Schema 从 `definitions[-1]` 读取。另将 `test_cli_prints_only_final_answer_to_stdout` 的 argv 中 `--allow-shell` 删除，证明普通运行不再要求该标志；保留其他带标志用例覆盖授权路径。

- [x] **Step 2: 运行 CLI 测试并确认旧实现失败**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_cli.py -q`

Expected: FAIL；旧 `main()` 仍强制要求 `--allow-shell`，`build_tools()` 也没有新签名和只读工具。

- [x] **Step 3: 修改 CLI 组合根而不扩散权限概念**

将签名改为：

```python
def build_tools(
    *,
    executor: ShellExecutor,
    workspace: Workspace,
    allow_shell: bool,
) -> ToolRegistry:
```

先创建 Registry 并调用 `register_file_tools(registry, workspace)`，再只在 `allow_shell=True` 时注册既有 `shell` handler，Shell Schema 和执行逻辑原样保留。删除 `main()` 中的全局 `parser.error()`，使用同一个 `root = Path.cwd()` 构造 `Workspace(root)` 和 `ShellExecutor(workspace=root)`，调用：

```python
tools = build_tools(
    executor=executor,
    workspace=Workspace(root),
    allow_shell=args.allow_shell,
)
```

更新 parser 描述和 `--allow-shell` help：未传时只读文件工具可用，传入后才额外允许模型生成的 Shell 命令。不要新增 `--read-only`、`--permission` 或其他模式。

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_cli.py -q`

Expected: PASS。

- [x] **Step 4: 写入 Fake Model 无 Shell 仓库阅读闭环**

在 `tests/unit/test_agent.py` 增加 `from pathlib import Path`、`Workspace` 和 `register_file_tools` 导入，并新增：

```python
def test_agent_reads_repository_without_shell(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "example.py").write_text(
        "needle = 42\n", encoding="utf-8"
    )
    calls = (
        ToolCall(
            id="read-1",
            name="read_file",
            arguments='{"path":"src/example.py","line_count":10}',
        ),
        ToolCall(
            id="search-1",
            name="search_text",
            arguments='{"path":"src","query":"needle"}',
        ),
    )
    model = FakeModel([
        tool_response(*calls),
        response("example.py 第 1 行包含 needle。"),
    ])
    registry = ToolRegistry()
    register_file_tools(registry, Workspace(tmp_path))
    agent = Agent(
        model=model,
        tools=registry,
        environment="OS=test; workspace=read-only",
        config=config(),
    )

    result = agent.run("阅读 example.py 并定位 needle")

    assert result.answer == "example.py 第 1 行包含 needle。"
    assert result.steps == 2
    assert [tool.name for tool in model.requests[0].tools] == [
        "list_files",
        "read_file",
        "search_text",
    ]
    assert [message.role for message in result.messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "assistant",
    ]
    observations = [json.loads(message.content) for message in result.messages[3:5]]
    assert observations[0]["content"] == "1\tneedle = 42"
    assert observations[1]["content"] == "src/example.py:1:needle = 42"
    assert model.requests[1].messages[-2].tool_call_id == "read-1"
    assert model.requests[1].messages[-1].tool_call_id == "search-1"
```

该测试不创建 StubExecutor、不注册 `shell`、不启动子进程，断言本身就是“无任意 Shell”的可执行证据。

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_agent.py tests/unit/test_cli.py -q`

Expected: PASS；既有 Shell 控制流测试也全部保留并通过。

---

### Task 7: 编写第 7 章、配图、导航并完成全量验证

**Files:**
- Create: `book/foundations/07-workspace-and-read-tools.md`
- Create: `book/assets/images/chapter-07/workspace-boundary.svg`
- Create: `book/assets/images/chapter-07/read-tools-flow.svg`
- Modify: `book/index.md`
- Modify: `zensical.toml`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`

- [x] **Step 1: 运行实现层完整检查并记录真实结果**

Run:

```bash
PYTHONPATH=src uv run --no-sync ruff check .
PYTHONPATH=src uv run --no-sync ruff format --check .
PYTHONPATH=src uv run --no-sync pytest -m "not live" -q
PYTHONPATH=src uv run --no-sync pytest -q
```

Expected: 静态检查与格式检查通过，离线测试全部通过，live 测试维持默认隔离。若格式检查失败，只对本章改动文件运行明确的 Ruff format，再重跑全量检查；不得顺手格式化无关文件。记录实际 passed／skipped／deselected 数量供文档使用。

- [x] **Step 2: 编写第 7 章正文**

按既有技术书籍风格撰写完整章节，至少包含：

1. **学习目标**：三个只读工具、路径边界、严格编码、有界结果、无 Shell 阅读。
2. **故障演示**：只有 Shell 时读文件也要求命令授权；`../` 和符号链接逃逸；非法 UTF-8；把空结果误报为不存在；无限制遍历耗尽上下文。
3. **原理**：解释词法路径与真实路径、`resolve()` 后再 `relative_to()`、为什么字符串前缀不足、为什么 Workspace 不是沙箱。
4. **CLI 行为演进**：本章前 `--allow-shell` 是所有运行前提；本章后默认只有只读工具，标志仅额外注册 Shell。说明这是显式演进，不回改第 4 章历史。
5. **实现**：展示 `WorkspaceError`、`resolve()`、共享文本预算、严格 `utf-8-sig` 解码、三个 Schema、`register_file_tools()` 和新组合根的真实关键代码，配必要中文注释。
6. **结果契约**：列出三个成功 JSON 和一个错误 JSON；用表格区分空文件、空目录、无匹配、不存在、非 UTF-8、大文件、路径逃逸和截断成功。
7. **测试**：引用真实测试名称和本步实际输出；解释 Fake Model 无 Shell 测试为什么比真实模型偶然选对工具更确定。
8. **对照实验**：路径穿越、Workspace 内符号链接、Workspace 外符号链接、空文件、BOM、非法 UTF-8、结果恰好等于上限与多一项。
9. **Tips／注意事项**：至少包括“不要 `errors='replace'`”“绝对路径即使位于根内也拒绝”“`default` 不会由 jsonschema 自动填入”“`truncated` 不等于错误”“长行部分返回不等于完整读取”。
10. **练习**：增加 glob 过滤的设计讨论、为搜索结果增加分页草案、比较严格拒绝外部绝对路径与显式授权的取舍；只写练习，不在主线提前实现。
11. **源码阅读**：使用 Fixed Public Contracts 中的固定提交链接，明确 Pi／Kimi Code 的事实观察与本项目不同决策；不得声称上游与本书具有相同边界策略。
12. **检查点**：无 Shell 阅读、路径逃逸拒绝、空与错误区分、输出有界、M2 仍在进行；真实模型和线上发布未验证时不写成已完成。

运行示例与当前 CLI 保持一致：

```bash
# 默认只有 list_files、read_file、search_text
uv run coding-agent --prompt "阅读 src 并说明 Agent 的结构"

# 只有明确授权才额外注册 shell
uv run coding-agent --prompt "读取代码并运行相关测试" --allow-shell
```

正文注明示例需要读者自己的模型环境变量，但本章常规测试不需要 API Key；不把示例输出伪造成已执行结果。

- [x] **Step 3: 绘制两张原创 SVG 技术图**

`workspace-boundary.svg`：左侧为用户相对路径，中部为 `resolve()` 与 Workspace 根，右侧分支出“根内普通文件允许”“根内符号链接目标允许”“`../` 拒绝”“外部符号链接拒绝”。用中文标签、箭头、图例和足够对比度，不只靠红绿表达状态。

`read-tools-flow.svg`：展示 `ToolCall → Registry JSON/Schema → file_tools → Workspace → bounded content → JSON ToolResult → tool 消息`，旁注 256 KiB、12,000 字符、200 默认项和 `truncated`。

两张图使用统一画布、字体回退和书籍既有 SVG 风格；正文用相对路径引用，并配替代文本。不要下载或嵌入上游项目图片。

- [x] **Step 4: 同步导航与项目文档**

- `book/index.md`：把第 7 章移入“当前章节”并链接，`后续章节` 改为“第 8 章：安全写入与精确编辑（M2，尚未开始）”。安全提示改为默认只读、Shell 仍需显式授权。
- `zensical.toml`：在“基础”导航第 6 章后加入第 7 章；不移动已发布文件。
- `README.md`：状态改为“M1 已验收，M2 进行中（第 7 章完成）”；列出三个工具、Workspace 边界和默认只读 CLI；加入第 7 章链接和第 8 章预告；测试数量只使用真实结果；删除“第 7 章尚未开始”。保留 DeepSeek 第 6 章历史验证记录，不把它写成本章真实模型验证。
- `AGENTS.md`：更新当前阶段、实现事实和真实基线；明确第 8 章之前不得提前加入写入工具。未执行 CI／Pages 时不增加其成功声明。
- 路线设计：更新 2026-12-01 当前进度为第 7 章已完成及本计划路径，保留 M2 综合成果到第 9 章验收，不修改第 8–35 章范围。

- [x] **Step 5: 构建书籍并检查入口和改动范围**

Run:

```bash
PYTHONPATH=src uv run --no-sync python -m coding_agent --help
PYTHONPATH=src uv run --no-sync zensical build --clean
git diff --check
git status --short
```

Expected: help 展示新的 `--allow-shell` 语义；Zensical 构建成功；无空白错误；状态只包含本章代码、测试、书籍、配图、导航、项目文档和本计划，不包含 `.venv`、`site`、密钥、临时文件或无关格式化。

- [x] **Step 6: 做最终需求与证据复核**

逐项确认：

- 三个工具均有 Schema、实现、成功、空结果、错误和限制测试。
- POSIX／Windows 路径形式、`../`、根内／根外符号链接均按约定覆盖；平台不支持符号链接时只明确跳过对应测试。
- 无 Shell Agent 闭环没有 Executor 和子进程；CLI 未授权时 Registry 中不存在 `shell`。
- 没有宽泛异常吞没、自动重试、副作用文件、外部搜索依赖或真实模型网络调用。
- 正文、README、AGENTS、路线中的测试数字与实际命令输出一致。
- 本章不宣称精确编辑、Bug 修复、M2 验收、CI、Pages 或真实模型闭环已完成。
- 未执行任何 Git 提交或推送；等待用户审阅和明确后续指令。
