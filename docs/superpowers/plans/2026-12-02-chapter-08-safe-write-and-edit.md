# 第 8 章：安全写入与精确编辑 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans in the current session to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为现有 Workspace 文件工具增加 `write_file` 与 `edit_file`，以显式授权、完整读取快照、内容摘要变化检测、严格唯一匹配和同目录原子替换保证可解释的修改行为，并交付零副作用失败路径、结构化结果、Fake Model 修改闭环、第 8 章中文正文和两张原创 SVG。

**Architecture:** `workspace.py` 继续独占真实路径边界、UTF-8 快照、敏感路径判断、读写前置条件、精确替换和原子文件操作；`file_tools.py` 只增加两个可选工具的 JSON Schema、handler 与 JSON 适配；`cli.py` 通过独立的 `--allow-write` 显式注册写工具，`--allow-shell` 仍只控制 Shell。通用 `ToolRegistry` 和 `Agent` 不感知文件写入语义，本章不引入第 14 章的统一权限系统。

**Tech Stack:** Python 3.12+、uv、pathlib、dataclasses、hashlib、tempfile、os、json、jsonschema、pytest、Ruff、Zensical、原创 SVG；不新增运行依赖，不依赖真实模型完成常规测试。

## Global Constraints

- 只完成 M2 第 8 章；不得提前实现第 9 章综合 Bug 修复、`finish`、Git diff、测试修复工作流，也不得提前实现统一权限矩阵、会话、检查点、MCP、扩展系统或后续章节骨架。
- 使用 Python 3.12+ 和 uv；核心循环和文件工具自行实现，不引入 Agent 框架，不维护第二套教程实现。
- 所有工具路径仍为 Workspace 相对路径；继续拒绝 `..` 逃逸、POSIX／Windows 绝对路径、驱动器路径、UNC 和根外符号链接目标。
- Workspace 是文件工具的工作目录边界，**不是安全沙箱**。获授权的 Shell 仍以当前操作系统用户权限运行，不受写工具的敏感路径清单约束。
- 默认 CLI 保持只读。新增 `--allow-write` 才注册 `write_file`、`edit_file`；`--allow-shell` 不隐含写入授权，两个标志可独立组合。
- `write_file` 可创建新文件或显式覆盖已有文件；已有文件必须同时满足 `overwrite=true` 和同一 `Workspace` 实例中的完整读取授权。`edit_file` 修改已有文件前也必须完整读取。
- 读取授权以原始文件字节的 SHA-256 摘要为准，不以 mtime、文件大小或模型自称“已经读过”为准。`search_text`、目录列表和截断读取不授予修改权限。
- 完整读取指 `read_file(path, start_line=1, ...)` 返回 `truncated=false`；从中间开始、被行数限制或被字符预算截断都不授权覆盖／编辑。
- 修改前重新读取当前完整字节并与授权摘要比较；外部修改后返回 `file_changed`，不得自动合并或覆盖。内容改回相同字节时摘要相同，可视为同一版本。
- 每次成功写入或编辑后使该路径的旧读取授权失效；后续修改必须重新完整读取。失败调用不改变读取授权，也不改变文件。
- `edit_file` 只替换一个精确且唯一的 `old_text`。不做空白、Unicode、大小写或换行模糊规范化，不实现 `replace_all`、多编辑数组或补丁语言。
- 匹配计数必须能发现重叠匹配；例如 `aaa` 中的 `aa` 有多个潜在起点，不能用 `str.count()` 的非重叠计数误判为唯一。
- `old_text=""` 和 `old_text == new_text` 均拒绝。零匹配、多匹配、无变化、未读、过期读取和敏感路径错误都不得修改文件。
- 文本严格 UTF-8。读取继续接受并去除 BOM；编辑保留原 BOM，未匹配区域和换行保持原样。`write_file` 写入调用者提供的精确 UTF-8 内容，不自动追加 BOM 或末尾换行。
- 新文件父目录必须已经存在且为目录；本章不递归创建父目录，不提供 append 模式。目录目标返回 `not_a_file`。
- 写入与编辑结果均不得超过 `max_file_bytes=256 KiB`；超限在任何文件变更前拒绝。结果 JSON 只返回路径、操作类型、字节数、替换次数等元数据，不回传整份文件内容。
- 所有实际写入采用同目录临时文件，完整写入并 `flush()`／`fsync()` 后调用一次 `os.replace()`；普通异常路径清理临时文件。不得原地截断目标后再写，也不得因失败自动重试。
- 原子替换不等于完整并发控制或崩溃持久化保证。本章检测“读取后已变化”，但不声称消除所有 TOCTOU、跨进程竞态、磁盘或操作系统故障。
- 至少保护 `.git` 控制路径、`.env` 及变体、常见私钥文件；明确允许 `.env.example`。保护发生在任何写入前，稳定错误类型为 `protected_path`。
- 成功与预期领域失败均为结构化 JSON；预期错误使用 `ToolResult.is_error=True`。handler 只捕获 `WorkspaceError`，不吞掉未知编程异常。
- 文件副作用工具不设置自动重试；不得因超时、重连或进程重试而自动重放。本章也不把第 16 章的恢复机制提前搬入。
- `agent.py`、`model.py`、`messages.py`、`executor.py` 和通用 `tools.py` 原则上不改；不修复与本章无关的 editable install 问题。
- 核心测试默认离线。真实模型、CI、Pages 和已安装脚本入口只有实际运行并核对后才能写为通过，否则标为“未验证”。
- 书籍按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织，示例来自最终实现，测试数字来自真实输出。
- 未经用户明确要求，不执行 `git add`、`git commit`、`git push`、`git reset`、`git rebase` 或其他 Git 写操作；本计划不设置提交或推送步骤。

## Current State and File Map

当前 `main` 工作区干净，最新提交为 `7939774`。第 7 章离线基线为 111 项通过、3 项跳过、2 项取消选择；默认全量为 111 项通过、5 项跳过。这些仅是实施前基线，第 8 章完成后的数量必须重新统计。

`Workspace` 已提供 `resolve()`、`list_files()`、`read_file()`、`search_text()`，使用真实路径边界、严格 `utf-8-sig`、256 KiB 文件预算和 12,000 字符输出预算。`register_file_tools()` 固定注册三个只读工具；`build_tools()` 仅在 `allow_shell=True` 时追加 Shell。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/workspace.py` | 修改：完整读取摘要、敏感路径保护、写入／编辑结果对象、唯一匹配、同目录原子替换；保留既有只读 API |
| `src/coding_agent/file_tools.py` | 修改：增加 `allow_write=False` 参数及两个可选工具的 Schema、handler、结构化成功／错误结果 |
| `src/coding_agent/cli.py` | 修改：增加独立 `--allow-write`，组合根显式传入写授权；Shell 语义不变 |
| `src/coding_agent/tools.py` | 不改；复用 JSON／Schema 校验和同步顺序调度 |
| `src/coding_agent/agent.py` | 不改；由 Fake Model 场景证明通用循环可完成读取、编辑、重读确认 |
| `tests/unit/test_workspace.py` | 修改：完整／截断读取、读后覆盖、stale-read、敏感路径、目录与父目录、BOM／CRLF、唯一匹配和原子失败测试 |
| `tests/unit/test_file_tools.py` | 修改：可选注册、写工具 Schema、成功／错误 JSON、执行前拒绝、零副作用和异常边界 |
| `tests/unit/test_cli.py` | 修改：默认只读、写与 Shell 独立授权、四种工具组合和 CLI 参数传递 |
| `tests/unit/test_agent.py` | 修改：Fake Model 的读取 → 编辑 → 重读确认，以及未读覆盖／模糊编辑零副作用场景 |
| `book/foundations/08-safe-write-and-edit.md` | 新建第 8 章正文；不移动第 6、7 章历史文件 |
| `book/assets/images/chapter-08/read-before-write.svg` | 新建：完整读取、摘要、外部变化与写入授权状态图 |
| `book/assets/images/chapter-08/atomic-edit-flow.svg` | 新建：精确匹配、同目录临时文件、原子替换和失败清理流程图 |
| `book/index.md`、`zensical.toml` | 增加第 8 章正文与站点导航，下一章更新为第 9 章 |
| `README.md` | 当前能力、独立写授权、安全边界、真实验证记录与第 8 章链接 |
| `AGENTS.md` | 当前阶段、真实基线、写工具约束和第 9 章范围 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 第 8 章实际进度，保留 M2 综合成果到第 9 章 |
| `docs/superpowers/plans/2026-12-02-chapter-08-safe-write-and-edit.md` | 本计划；实施时逐项勾选并记录实际偏差 |
| `pyproject.toml`、`uv.lock` | 不改；本章只使用现有依赖和标准库 |

## Fixed Public Contracts

### Workspace API

新增不可变结果：

```python
@dataclass(frozen=True, slots=True)
class FileWriteResult:
    path: str
    operation: str  # "created" 或 "overwritten"
    bytes_written: int


@dataclass(frozen=True, slots=True)
class FileEditResult:
    path: str
    replacements: int  # 本章固定为 1
    bytes_written: int
```

公共方法保持既有读取签名，并新增：

```python
class Workspace:
    def write_file(
        self,
        path: str,
        content: str,
        *,
        overwrite: bool = False,
    ) -> FileWriteResult: ...

    def edit_file(
        self,
        path: str,
        old_text: str,
        new_text: str,
    ) -> FileEditResult: ...
```

内部快照形状固定为：

```python
@dataclass(frozen=True, slots=True)
class _FileSnapshot:
    data: bytes
    text: str
    had_bom: bool
    digest: bytes
```

`Workspace` 实例增加 `_read_digests: dict[Path, bytes]`，键为 `resolve()` 后的真实路径。另一个 `Workspace` 实例即使指向同一根目录，也不共享授权。

### 写入与编辑前置条件

| 场景 | 行为 |
| --- | --- |
| 新文件，`overwrite=false` 或 `true` | 创建；不要求预先读取；`operation="created"` |
| 已有文件，`overwrite=false` | `overwrite_required`；即使读过也不覆盖 |
| 已有文件，`overwrite=true`，未完整读取 | `read_required` |
| 已有文件，`overwrite=true`，完整读取后字节未变 | 原子覆盖；`operation="overwritten"` |
| 已有文件，完整读取后外部字节改变 | `file_changed`；目标保持当前外部内容 |
| `edit_file` 未完整读取 | `read_required`，在匹配前拒绝 |
| `edit_file` 完整读取且匹配唯一 | 精确替换一次；`replacements=1` |
| 缺失父目录 | `parent_not_found`；不递归创建 |
| 父路径不是目录 | `not_a_directory` |
| 目标是目录 | `not_a_file` |
| 输入或结果超过 256 KiB | `file_too_large`；零修改 |
| 成功修改后再次修改而未重读 | `read_required` |

覆盖判断顺序为：路径与敏感路径检查 → 目标类型 → `overwrite` 显式开关 → 完整读取与摘要检查 → 内容大小 → 原子写入。编辑先拒绝空 `old_text` 和无变化参数，再执行路径、读取版本和匹配检查。

### 精确文本与编码

- `edit_file` 对 `_FileSnapshot.text` 做 Python 字面量匹配，保留所有空格、制表符和换行语义。
- 第一次起点用 `text.find(old_text)`，第二次用 `text.find(old_text, first + 1)`；没有第一次为 `match_not_found`，存在第二次为 `match_not_unique`。
- 成功结果由 `text[:first] + new_text + text[first + len(old_text):]` 构造，不调用模糊匹配。
- `old_text` 跨行时，CRLF 文件要求调用者提供 `\r\n`；只提供 `\n` 应返回 `match_not_found`，不得自动规范化后写入。
- `_FileSnapshot.had_bom=true` 时，编辑结果为 `codecs.BOM_UTF8 + new_text.encode("utf-8")`；否则直接编码。编辑不会把原有 BOM 复制到正文两次。
- `write_file` 直接执行 `content.encode("utf-8")`。覆盖 BOM 文件时，只有 `content` 自身以 `\ufeff` 开头才保留 BOM，这是显式全量重写语义。

### 敏感路径保护

对解析后的 Workspace 相对路径逐段做 `casefold()` 检查：

| 路径形式 | 本章行为 |
| --- | --- |
| 任意路径段为 `.git` | `protected_path` |
| 文件名 `.env`、`.env.local`、`.env.production` 等 | `protected_path` |
| 文件名 `.env.example` | 允许，作为安全示例模板的明确例外 |
| `id_rsa`、`id_dsa`、`id_ecdsa`、`id_ed25519` | `protected_path` |
| 后缀 `.pem`、`.key`、`.p12`、`.pfx` | `protected_path` |

清单大小写不敏感，避免跨平台大小写差异形成绕过。只限制本章文件修改工具，不宣称改变既有读取策略，也不限制已授权 Shell。

### 稳定领域错误

在既有 `path_escape`、`invalid_path`、`not_found`、`not_a_file`、`not_a_directory`、`invalid_encoding`、`file_too_large`、`read_failed` 之上，本章新增：

```text
protected_path
parent_not_found
overwrite_required
read_required
file_changed
invalid_edit
match_not_found
match_not_unique
write_failed
```

错误消息面向读者说明恢复动作，例如重新完整读取、增加更长的唯一上下文或设置 `overwrite=true`；消息不包含文件内容或秘密值。

### 工具注册与 JSON

```python
def register_file_tools(
    registry: ToolRegistry,
    workspace: Workspace,
    *,
    allow_write: bool = False,
) -> None: ...
```

- `allow_write=False`：只注册 `list_files`、`read_file`、`search_text`，保持既有调用兼容。
- `allow_write=True`：在原三个工具后追加 `write_file`、`edit_file`。
- `write_file` Schema：`path`、`content` 必填；`overwrite` 为 boolean、默认 `false`；`additionalProperties=false`。
- `edit_file` Schema：`path`、`old_text`、`new_text` 必填；`old_text.minLength=1`；`additionalProperties=false`。
- `content` 和 `new_text` 的 Schema `maxLength=256 * 1024` 只是保守字符入口限制，Workspace 仍必须检查实际 UTF-8 字节数。
- Schema 的 `default` 只作文档说明，handler 自己应用 `overwrite=False`。

成功 JSON：

```json
{"type":"file_written","path":"src/example.py","operation":"created","bytes_written":18}
{"type":"file_written","path":"src/example.py","operation":"overwritten","bytes_written":24}
{"type":"file_edited","path":"src/example.py","replacements":1,"bytes_written":24}
```

错误沿用 Registry 结构：

```json
{"error":{"type":"read_required","message":"覆盖前必须在同一 Workspace 中完整读取文件: src/example.py"}}
{"error":{"type":"match_not_unique","message":"old_text 匹配不唯一，请增加上下文: src/example.py"}}
```

上述字节数只是格式示例，正文实际运行示例必须按真实内容重新计算，不能直接照抄为验证结果。

### CLI 组合

```python
def build_tools(
    *,
    executor: ShellExecutor,
    workspace: Workspace,
    allow_shell: bool,
    allow_write: bool,
) -> ToolRegistry: ...
```

| `allow_write` | `allow_shell` | 工具顺序 |
| --- | --- | --- |
| false | false | `list_files, read_file, search_text` |
| false | true | 上述三项 + `shell` |
| true | false | 上述三项 + `write_file, edit_file` |
| true | true | 上述三项 + `write_file, edit_file, shell` |

CLI 示例：

```bash
# 默认只读
uv run coding-agent --prompt "阅读 src 并说明 Agent 的结构"

# 允许文件创建与编辑，但不注册 Shell
uv run coding-agent --prompt "把配置中的超时改为 30 秒" --allow-write

# 写工具和 Shell 分别显式授权
uv run coding-agent --prompt "修改代码并运行相关测试" --allow-write --allow-shell
```

### Reference Source Reading

以下来源已在制定本计划时实际读取；正文引用保持固定提交，并区分上游事实与本书决策：

- Pi `71474f5dd97855eb6a53e397514f72259a97754c`：
  - [`write.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/write.ts)：创建或覆盖、自动创建父目录，以及通过文件修改队列串行化同一目标。
  - [`edit.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/edit.ts)：针对原始内容的编辑、BOM／换行处理、写前生成 diff 和修改队列。
  - [`edit-diff.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/edit-diff.ts)：精确失败后还有空白与 Unicode 模糊回退，并检查多匹配、重叠编辑和无变化。
  - [`file-mutation-queue.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/file-mutation-queue.ts)：真实路径键和每文件修改队列。
- Kimi Code `8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d`：
  - [`tools.md`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/docs/en/reference/tools.md)：Write／Edit 默认需要批准，已有文件写入前要求 Read，文件读后变化会拒绝；Edit 默认唯一匹配。
  - [`writeTool.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/tools/os/write/writeTool.ts)：路径访问解析、审批规则、写入执行和父目录处理分离。
  - [`editTool.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/tools/edit/editTool.ts)：写入访问声明、无变化拒绝、环境代际检查和结构化执行结果。
  - [`fileEditService.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/app/edit/fileEditService.ts)：严格读取、应用替换后写回以及错误结果。
  - [`path-access.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/tool/path-access.ts)：路径解析与 Workspace 策略边界。

本书不复制 Pi 的模糊回退、多编辑数组或完整 diff 子系统，也不复制 Kimi Code 的依赖注入、审批规则和远程环境抽象。只借鉴“写入是显式风险边界”“读后文件变化要拒绝”“精确替换必须可解释”三个设计点，并用本书更小的同步 Python 契约实现。

## Assumptions

以下开放项在本计划中直接定为第 8 章契约，实施时不再临时改变：

1. 新文件不自动创建父目录；读者须先创建明确的目标目录，避免路径笔误悄悄生成目录树。
2. 写工具由 `--allow-write` 独立授权，而不是让既有 `--allow-shell` 隐式放开文件修改。
3. 完整读取是修改已有文件的必要条件；截断读取和搜索不算“看过全文”。
4. 每次成功修改都作废旧读取授权，宁可要求一次明确重读，也不在本章推断模型仍掌握最新文件。
5. 不实现 append、批量替换、模糊匹配和 diff 输出；这些不是本章检查点的必要条件。
6. 原子替换测试覆盖普通写入异常与 `os.replace()` 失败；并发竞争和崩溃持久化只作为限制说明，不作超出证据的保证。

---

### Task 1: 建立完整读取授权、敏感路径保护与安全写入

**Files:**
- Modify: `tests/unit/test_workspace.py`
- Modify: `src/coding_agent/workspace.py`

**Interfaces:**
- Produces: `FileWriteResult`、`Workspace.write_file()`、内部 `_FileSnapshot` 与读取摘要表。
- Consumes: 既有 `Workspace.resolve()`、文件大小和 UTF-8 限制。

- [x] **Step 1: 写入新建、父目录和显式覆盖失败测试**

在 `tests/unit/test_workspace.py` 增加：

```python
from coding_agent.workspace import FileWriteResult


def test_write_creates_exact_utf8_content_without_creating_parents(
    tmp_path: Path,
) -> None:
    workspace = Workspace(tmp_path)

    created = workspace.write_file("notes.txt", "第一行\nsecond")
    empty = workspace.write_file("empty.txt", "")

    assert isinstance(created, FileWriteResult)
    assert created.path == "notes.txt"
    assert created.operation == "created"
    assert created.bytes_written == len("第一行\nsecond".encode("utf-8"))
    assert (tmp_path / "notes.txt").read_bytes() == "第一行\nsecond".encode("utf-8")
    assert empty.bytes_written == 0
    assert (tmp_path / "empty.txt").read_bytes() == b""


def test_write_rejects_missing_or_non_directory_parent(tmp_path: Path) -> None:
    (tmp_path / "plain.txt").write_text("x", encoding="utf-8")
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError) as missing:
        workspace.write_file("missing/a.txt", "x")
    with pytest.raises(WorkspaceError) as not_directory:
        workspace.write_file("plain.txt/a.txt", "x")

    assert error_kind(missing) == "parent_not_found"
    assert error_kind(not_directory) == "not_a_directory"
    assert not (tmp_path / "missing").exists()


def test_existing_file_requires_explicit_overwrite_and_full_read(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    target.write_text("old", encoding="utf-8")
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError) as overwrite:
        workspace.write_file("a.txt", "new")
    with pytest.raises(WorkspaceError) as unread:
        workspace.write_file("a.txt", "new", overwrite=True)

    assert error_kind(overwrite) == "overwrite_required"
    assert error_kind(unread) == "read_required"
    assert target.read_bytes() == b"old"


def test_write_rejects_directory_target_and_large_content(tmp_path: Path) -> None:
    (tmp_path / "directory").mkdir()
    workspace = Workspace(tmp_path, max_file_bytes=4)

    with pytest.raises(WorkspaceError) as directory:
        workspace.write_file("directory", "x")
    with pytest.raises(WorkspaceError) as large:
        workspace.write_file("large.txt", "12345")

    assert error_kind(directory) == "not_a_file"
    assert error_kind(large) == "file_too_large"
    assert not (tmp_path / "large.txt").exists()
```

- [x] **Step 2: 运行测试并确认写接口尚不存在**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: FAIL；导入 `FileWriteResult` 或调用 `Workspace.write_file()` 失败，既有只读测试不应被删除来绕过失败。

- [x] **Step 3: 重构读取快照并记录完整读取摘要**

新增 `hashlib`、`codecs`、`os`、`tempfile` 等本章所需标准库导入。把当前 `_read_text()` 拆成“有界读取原始字节”和“严格解码”两步：

```python
def _read_bytes(self, path: Path) -> bytes:
    if not path.exists():
        raise WorkspaceError("not_found", f"路径不存在: {self._relative(path)}")
    if not path.is_file():
        raise WorkspaceError("not_a_file", f"不是文件: {self._relative(path)}")
    try:
        with path.open("rb") as file:
            data = file.read(self._max_file_bytes + 1)
    except FileNotFoundError as exc:
        raise WorkspaceError(
            "not_found", f"路径不存在: {self._relative(path)}"
        ) from exc
    except OSError as exc:
        raise WorkspaceError(
            "read_failed", f"无法读取文件: {self._relative(path)}"
        ) from exc
    if len(data) > self._max_file_bytes:
        raise WorkspaceError(
            "file_too_large",
            f"文件超过 {self._max_file_bytes} 字节: {self._relative(path)}",
        )
    return data


def _read_snapshot(self, path: Path) -> _FileSnapshot:
    data = self._read_bytes(path)
    try:
        text = data.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkspaceError(
            "invalid_encoding", f"文件不是有效 UTF-8: {self._relative(path)}"
        ) from exc
    return _FileSnapshot(
        data=data,
        text=text,
        had_bom=data.startswith(codecs.BOM_UTF8),
        digest=hashlib.sha256(data).digest(),
    )
```

`_read_text()` 变为 `_read_snapshot(path).text`，供搜索继续复用。`read_file()` 只读取一次快照，构造 `FilePage` 后按以下规则记录：

```python
file_path = self.resolve(path)
snapshot = self._read_snapshot(file_path)
lines = snapshot.text.splitlines()
numbered = (
    f"{line_number}\t{line}"
    for line_number, line in enumerate(
        lines[start_line - 1 :], start=start_line
    )
)
content, returned, truncated = self._bounded_lines(numbered, limit=line_count)
end_line = start_line + returned - 1
next_start_line = end_line + 1 if truncated and end_line < len(lines) else None
page = FilePage(
    path=self._relative(file_path),
    content=content,
    start_line=start_line,
    end_line=end_line,
    total_lines=len(lines),
    truncated=truncated,
    next_start_line=next_start_line,
)
if page.start_line == 1 and not page.truncated:
    self._read_digests[file_path] = snapshot.digest
return page
```

不要在 `_read_snapshot()` 内自动记录，否则搜索和修改前内部检查会错误地授予权限。不要在截断读取时清空此前仍有效的完整读取摘要；真正的版本变化由修改前摘要比较捕获。

- [x] **Step 4: 实现敏感路径、当前版本校验和原子写入助手**

```python
def _assert_mutable_path(self, path: Path) -> None:
    relative = path.relative_to(self._root)
    for part in relative.parts:
        lowered = part.casefold()
        if lowered == ".git":
            raise WorkspaceError("protected_path", f"禁止修改 Git 控制路径: {relative}")
    name = relative.name.casefold()
    private_names = {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
    private_suffixes = {".pem", ".key", ".p12", ".pfx"}
    is_env = name == ".env" or (
        name.startswith(".env.") and name != ".env.example"
    )
    if name in private_names or is_env or Path(name).suffix in private_suffixes:
        raise WorkspaceError("protected_path", f"禁止修改敏感文件: {relative}")


def _assert_current_read(self, path: Path, snapshot: _FileSnapshot) -> None:
    expected = self._read_digests.get(path)
    if expected is None:
        raise WorkspaceError(
            "read_required", f"修改前必须完整读取文件: {self._relative(path)}"
        )
    if snapshot.digest != expected:
        raise WorkspaceError(
            "file_changed", f"文件在读取后已变化，请重新读取: {self._relative(path)}"
        )
```

```python
def _atomic_write(self, target: Path, data: bytes) -> None:
    temporary: Path | None = None
    failure: OSError | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
        )
        temporary = Path(temporary_name)
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if target.exists():
            shutil.copymode(target, temporary)
        os.replace(temporary, target)
        temporary = None
    except OSError as exc:
        failure = exc
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                if failure is None:
                    failure = exc
    if failure is not None:
        raise WorkspaceError(
            "write_failed", f"无法安全写入文件: {self._relative(target)}"
        ) from failure
```

临时文件与目标同目录，完整写入并 `flush()`／`fsync()` 后只调用一次 `os.replace()`。覆盖时用 `shutil.copymode()` 尽量保留既有模式。清理失败不覆盖更早的写入异常；最终统一转为保留异常链的 `WorkspaceError`。不得在异常处理中再次调用 `os.replace()` 或重写目标。

- [x] **Step 5: 实现 `write_file` 并验证读后覆盖与摘要失效**

```python
def write_file(
    self,
    path: str,
    content: str,
    *,
    overwrite: bool = False,
) -> FileWriteResult:
    target = self.resolve(path)
    self._assert_mutable_path(target)
    existed = target.exists()
    if existed:
        if not target.is_file():
            raise WorkspaceError("not_a_file", f"不是文件: {self._relative(target)}")
        if not overwrite:
            raise WorkspaceError(
                "overwrite_required", f"覆盖已有文件必须显式设置 overwrite=true: {path}"
            )
        self._assert_current_read(target, self._read_snapshot(target))
    else:
        if not target.parent.exists():
            raise WorkspaceError("parent_not_found", f"父目录不存在: {path}")
        if not target.parent.is_dir():
            raise WorkspaceError("not_a_directory", f"父路径不是目录: {path}")

    data = content.encode("utf-8")
    if len(data) > self._max_file_bytes:
        raise WorkspaceError("file_too_large", f"写入内容超过 {self._max_file_bytes} 字节")
    self._atomic_write(target, data)
    self._read_digests.pop(target, None)
    return FileWriteResult(
        path=self._relative(target),
        operation="overwritten" if existed else "created",
        bytes_written=len(data),
    )
```

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: 新增创建与拒绝测试通过，既有读取／搜索测试保持通过。

- [x] **Step 6: 写入完整／截断读取、stale-read、跨实例与敏感路径测试**

```python
def test_overwrite_requires_complete_current_read_in_same_workspace(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    target.write_text("one\ntwo\nthree", encoding="utf-8")
    workspace = Workspace(tmp_path, max_content_chars=8)

    page = workspace.read_file("a.txt")
    assert page.truncated is True
    with pytest.raises(WorkspaceError) as partial:
        workspace.write_file("a.txt", "new", overwrite=True)
    assert error_kind(partial) == "read_required"

    full_workspace = Workspace(tmp_path)
    other_workspace = Workspace(tmp_path)
    full_workspace.read_file("a.txt")
    with pytest.raises(WorkspaceError) as other_instance:
        other_workspace.write_file("a.txt", "new", overwrite=True)
    assert error_kind(other_instance) == "read_required"

    target.write_text("external", encoding="utf-8")
    with pytest.raises(WorkspaceError) as changed:
        full_workspace.write_file("a.txt", "new", overwrite=True)
    assert error_kind(changed) == "file_changed"
    assert target.read_bytes() == b"external"

    full_workspace.read_file("a.txt")
    result = full_workspace.write_file("a.txt", "new", overwrite=True)
    assert result.operation == "overwritten"
    with pytest.raises(WorkspaceError) as stale_success:
        full_workspace.write_file("a.txt", "again", overwrite=True)
    assert error_kind(stale_success) == "read_required"


def test_search_does_not_authorize_overwrite(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("needle", encoding="utf-8")
    workspace = Workspace(tmp_path)
    workspace.search_text("needle", "a.txt")

    with pytest.raises(WorkspaceError) as caught:
        workspace.write_file("a.txt", "new", overwrite=True)
    assert error_kind(caught) == "read_required"


@pytest.mark.parametrize(
    "path",
    [
        ".git/config",
        "nested/.git/HEAD",
        ".env",
        ".env.local",
        "id_ed25519",
        "certs/server.pem",
        "keys/prod.KEY",
    ],
)
def test_sensitive_write_targets_are_rejected_without_creating_files(
    tmp_path: Path,
    path: str,
) -> None:
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError) as caught:
        workspace.write_file(path, "do-not-write")
    assert error_kind(caught) == "protected_path"
    assert not target.exists()


def test_env_example_is_explicitly_writable(tmp_path: Path) -> None:
    result = Workspace(tmp_path).write_file(".env.example", "OPENAI_API_KEY=\n")
    assert result.operation == "created"
    assert (tmp_path / ".env.example").read_text(encoding="utf-8") == "OPENAI_API_KEY=\n"
```

再补充根内符号链接目标允许修改、根外符号链接拒绝，以及“替换解析后的目标而不是链接本身”的断言；Windows 无符号链接权限时只跳过对应用例。

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: PASS；所有未授权与过期读取失败前后目标字节不变，`.env.example` 是明确例外。

---

### Task 2: 实现严格唯一匹配与保留原字节的精确编辑

**Files:**
- Modify: `tests/unit/test_workspace.py`
- Modify: `src/coding_agent/workspace.py`

**Interfaces:**
- Produces: `FileEditResult`、`Workspace.edit_file()`。
- Consumes: `_FileSnapshot`、读取摘要、敏感路径和 `_atomic_write()`。

- [x] **Step 1: 写入唯一匹配、零匹配、多匹配和无变化测试**

```python
from coding_agent.workspace import FileEditResult


def test_edit_replaces_one_exact_unique_match(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    target.write_text("def value():\n    return 1\n", encoding="utf-8")
    workspace = Workspace(tmp_path)
    workspace.read_file("sample.py")

    result = workspace.edit_file("sample.py", "return 1", "return 2")

    assert isinstance(result, FileEditResult)
    assert result.path == "sample.py"
    assert result.replacements == 1
    assert result.bytes_written == target.stat().st_size
    assert target.read_text(encoding="utf-8") == "def value():\n    return 2\n"


def test_edit_requires_read_and_rejects_invalid_or_missing_matches(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    original = b"alpha beta alpha"
    target.write_bytes(original)
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError) as unread:
        workspace.edit_file("a.txt", "alpha", "x")
    assert error_kind(unread) == "read_required"

    workspace.read_file("a.txt")
    cases = [
        ("", "x", "invalid_edit"),
        ("alpha", "alpha", "invalid_edit"),
        ("missing", "x", "match_not_found"),
        ("alpha", "x", "match_not_unique"),
    ]
    for old_text, new_text, kind in cases:
        with pytest.raises(WorkspaceError) as caught:
            workspace.edit_file("a.txt", old_text, new_text)
        assert error_kind(caught) == kind
        assert target.read_bytes() == original


def test_overlapping_matches_are_not_mistaken_for_unique(tmp_path: Path) -> None:
    target = tmp_path / "overlap.txt"
    target.write_text("aaa", encoding="utf-8")
    workspace = Workspace(tmp_path)
    workspace.read_file("overlap.txt")

    with pytest.raises(WorkspaceError) as caught:
        workspace.edit_file("overlap.txt", "aa", "b")
    assert error_kind(caught) == "match_not_unique"
    assert target.read_bytes() == b"aaa"
```

- [x] **Step 2: 确认编辑接口尚不存在**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -k "edit or overlapping" -q`

Expected: FAIL；`FileEditResult`／`edit_file` 尚未实现。

- [x] **Step 3: 实现字面量唯一匹配，禁止模糊回退**

```python
def edit_file(
    self,
    path: str,
    old_text: str,
    new_text: str,
) -> FileEditResult:
    if not old_text:
        raise WorkspaceError("invalid_edit", "old_text 不能为空")
    if old_text == new_text:
        raise WorkspaceError("invalid_edit", "old_text 与 new_text 不能相同")

    target = self.resolve(path)
    self._assert_mutable_path(target)
    snapshot = self._read_snapshot(target)
    self._assert_current_read(target, snapshot)

    first = snapshot.text.find(old_text)
    if first < 0:
        raise WorkspaceError("match_not_found", f"找不到精确 old_text: {path}")
    if snapshot.text.find(old_text, first + 1) >= 0:
        raise WorkspaceError(
            "match_not_unique", f"old_text 匹配不唯一，请增加上下文: {path}"
        )

    updated = (
        snapshot.text[:first] + new_text + snapshot.text[first + len(old_text):]
    )
    encoded = updated.encode("utf-8")
    data = codecs.BOM_UTF8 + encoded if snapshot.had_bom else encoded
    if len(data) > self._max_file_bytes:
        raise WorkspaceError("file_too_large", f"编辑结果超过 {self._max_file_bytes} 字节")

    self._atomic_write(target, data)
    self._read_digests.pop(target, None)
    return FileEditResult(
        path=self._relative(target), replacements=1, bytes_written=len(data)
    )
```

`_read_snapshot()` 会把不存在、目录、非法 UTF-8 和过大文件转为既有领域错误，不要在 `edit_file()` 中宽泛捕获后改写为匹配失败。

- [x] **Step 4: 写入 BOM、CRLF、结果大小和读后失效测试**

```python
def test_edit_preserves_bom_and_untouched_crlf_bytes(tmp_path: Path) -> None:
    target = tmp_path / "windows.txt"
    target.write_bytes(codecs.BOM_UTF8 + "one\r\ntwo\r\n".encode("utf-8"))
    workspace = Workspace(tmp_path)
    workspace.read_file("windows.txt")

    with pytest.raises(WorkspaceError) as wrong_newline:
        workspace.edit_file("windows.txt", "one\ntwo", "one\nchanged")
    assert error_kind(wrong_newline) == "match_not_found"

    workspace.edit_file("windows.txt", "two", "changed")
    assert target.read_bytes() == (
        codecs.BOM_UTF8 + "one\r\nchanged\r\n".encode("utf-8")
    )


def test_edit_rejects_oversized_result_and_requires_reread_after_success(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    target.write_text("ab", encoding="utf-8")
    workspace = Workspace(tmp_path, max_file_bytes=3)
    workspace.read_file("a.txt")

    with pytest.raises(WorkspaceError) as large:
        workspace.edit_file("a.txt", "ab", "abcd")
    assert error_kind(large) == "file_too_large"
    assert target.read_bytes() == b"ab"

    workspace.edit_file("a.txt", "ab", "abc")
    with pytest.raises(WorkspaceError) as unread:
        workspace.edit_file("a.txt", "abc", "ab")
    assert error_kind(unread) == "read_required"
    assert target.read_bytes() == b"abc"
```

测试文件导入 `codecs`。对敏感已有文件先读取再尝试编辑，确认仍为 `protected_path` 且原字节不变，覆盖“已有秘密文件”而不只是“新建秘密文件”。

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: PASS；精确失败、BOM／CRLF、大小限制和成功后重读契约均有可执行证据。

---

### Task 3: 证明原子替换失败不破坏目标且不会自动重放

**Files:**
- Modify: `tests/unit/test_workspace.py`
- Modify: `src/coding_agent/workspace.py`（仅在测试暴露真实缺陷时）

- [x] **Step 1: 写入覆盖与新建场景的原子失败注入测试**

```python
def temporary_siblings(root: Path, name: str) -> list[Path]:
    return sorted(root.glob(f".{name}.*.tmp"))


def test_replace_failure_preserves_existing_file_and_cleans_temp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"old")
    workspace = Workspace(tmp_path)
    workspace.read_file("a.txt")
    replace_calls = 0

    def fail_replace(source: Path, destination: Path) -> None:
        nonlocal replace_calls
        replace_calls += 1
        raise OSError("injected replace failure")

    monkeypatch.setattr("coding_agent.workspace.os.replace", fail_replace)
    with pytest.raises(WorkspaceError) as caught:
        workspace.write_file("a.txt", "new", overwrite=True)

    assert error_kind(caught) == "write_failed"
    assert replace_calls == 1
    assert target.read_bytes() == b"old"
    assert temporary_siblings(tmp_path, "a.txt") == []


def test_replace_failure_does_not_leave_partial_new_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "coding_agent.workspace.os.replace",
        lambda source, destination: (_ for _ in ()).throw(OSError("no replace")),
    )
    with pytest.raises(WorkspaceError) as caught:
        Workspace(tmp_path).edit_file("missing.txt", "a", "b")
    assert error_kind(caught) == "not_found"

    with pytest.raises(WorkspaceError) as write_caught:
        Workspace(tmp_path).write_file("new.txt", "complete content")
    assert error_kind(write_caught) == "write_failed"
    assert not (tmp_path / "new.txt").exists()
    assert temporary_siblings(tmp_path, "new.txt") == []
```

第二项先确认读取错误不会被误报为写入失败，再确认新建写入失败不会留下半文件。若 Windows 的打开文件句柄导致清理失败，应修复资源关闭顺序，而不是放宽目标字节断言。

- [x] **Step 2: 运行失败注入并修复真实实现缺陷**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -k "replace_failure" -q`

Expected: PASS。若失败，先定位是临时文件未清理、异常类型泄漏还是目标被提前截断，再只修改 `_atomic_write()`；不得删除故障注入或增加重试来制造通过。

- [x] **Step 3: 复核全部失败路径的字节不变断言**

逐项核对既有测试已经覆盖 `protected_path`、`overwrite_required`、`read_required`、`file_changed`、`match_not_found`、`match_not_unique`、`file_too_large` 和本任务注入的 `write_failed`。每项都必须断言调用后的目标 `read_bytes()` 与调用前相同；写入故障测试还要断言没有本章临时文件。若发现某项只有异常类型断言，就在对应用例补一行原字节断言，不新建重复的场景表。对已存在文件不要把“目录项相同”误当作原子性证据，核心断言是目标内容和目标路径仍然存在。

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_workspace.py -q`

Expected: PASS；失败路径零部分写入，且 `os.replace()` 故障注入只调用一次。

---

### Task 4: 将写入与编辑适配为可选的结构化工具

**Files:**
- Modify: `tests/unit/test_file_tools.py`
- Modify: `src/coding_agent/file_tools.py`

**Interfaces:**
- Changes: `register_file_tools(registry, workspace, *, allow_write=False)`。
- Produces: `file_written`、`file_edited` 成功 JSON 和稳定领域错误 JSON。
- Does not modify: `src/coding_agent/tools.py`。

- [x] **Step 1: 写入可选注册、Schema 和成功结果测试**

把测试助手改为：

```python
def registry_for(root: Path, *, allow_write: bool = False) -> ToolRegistry:
    registry = ToolRegistry()
    register_file_tools(registry, Workspace(root), allow_write=allow_write)
    return registry
```

新增：

```python
def test_write_tools_are_opt_in_with_strict_schemas(tmp_path: Path) -> None:
    assert [item.name for item in registry_for(tmp_path).definitions] == [
        "list_files", "read_file", "search_text"
    ]
    definitions = registry_for(tmp_path, allow_write=True).definitions
    assert [item.name for item in definitions] == [
        "list_files", "read_file", "search_text", "write_file", "edit_file"
    ]
    write = definitions[3].parameters
    edit = definitions[4].parameters
    assert write["required"] == ["path", "content"]
    assert write["properties"]["overwrite"]["default"] is False
    assert write["additionalProperties"] is False
    assert edit["required"] == ["path", "old_text", "new_text"]
    assert edit["properties"]["old_text"]["minLength"] == 1
    assert edit["additionalProperties"] is False


def test_write_and_edit_return_structured_json(tmp_path: Path) -> None:
    registry = registry_for(tmp_path, allow_write=True)
    created = dispatch(
        registry,
        "write_file",
        json.dumps({"path": "a.txt", "content": "alpha beta"}),
    )
    read = dispatch(registry, "read_file", '{"path":"a.txt"}')
    edited = dispatch(
        registry,
        "edit_file",
        json.dumps({"path": "a.txt", "old_text": "alpha", "new_text": "A"}),
    )

    assert created.is_error is False
    assert json.loads(created.content) == {
        "type": "file_written",
        "path": "a.txt",
        "operation": "created",
        "bytes_written": 10,
    }
    assert read.is_error is False
    assert json.loads(edited.content) == {
        "type": "file_edited",
        "path": "a.txt",
        "replacements": 1,
        "bytes_written": 6,
    }
    assert (tmp_path / "a.txt").read_bytes() == b"A beta"
```

- [x] **Step 2: 确认旧适配器没有可选写工具**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_file_tools.py -q`

Expected: FAIL；`register_file_tools()` 尚不接受 `allow_write`，新工具不存在。

- [x] **Step 3: 实现两个 Schema 和仅捕获领域错误的 handler**

扩展结果联合类型：

```python
FileToolResult = (
    DirectoryListing | FilePage | SearchResult | FileWriteResult | FileEditResult
)
```

让 `success_result(result_type, result)` 复用 `asdict()`。增加：

```python
def write_file(arguments: dict[str, object], _context: ToolContext) -> ToolResult:
    try:
        result = workspace.write_file(
            str(arguments["path"]),
            str(arguments["content"]),
            overwrite=bool(arguments.get("overwrite", False)),
        )
    except WorkspaceError as exc:
        return error_result(exc.kind, str(exc))
    return success_result("file_written", result)


def edit_file(arguments: dict[str, object], _context: ToolContext) -> ToolResult:
    try:
        result = workspace.edit_file(
            str(arguments["path"]),
            str(arguments["old_text"]),
            str(arguments["new_text"]),
        )
    except WorkspaceError as exc:
        return error_result(exc.kind, str(exc))
    return success_result("file_edited", result)
```

只在 `allow_write=True` 时注册。描述中明确“已有文件需完整读取并显式覆盖”“只替换唯一精确文本，不做模糊匹配”。不捕获 `Exception`，不增加重试，不在 handler 中另写文件逻辑。

- [x] **Step 4: 写入结构化失败、Schema 执行前拒绝与异常传播测试**

```python
def test_failed_mutations_are_json_and_preserve_bytes(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"alpha alpha")
    registry = registry_for(tmp_path, allow_write=True)

    unread = dispatch(
        registry,
        "write_file",
        '{"path":"a.txt","content":"new","overwrite":true}',
    )
    assert unread.is_error is True
    assert json.loads(unread.content)["error"]["type"] == "read_required"
    assert target.read_bytes() == b"alpha alpha"

    dispatch(registry, "read_file", '{"path":"a.txt"}')
    ambiguous = dispatch(
        registry,
        "edit_file",
        '{"path":"a.txt","old_text":"alpha","new_text":"x"}',
    )
    assert ambiguous.is_error is True
    assert json.loads(ambiguous.content)["error"]["type"] == "match_not_unique"
    assert target.read_bytes() == b"alpha alpha"


def test_invalid_write_schema_never_reaches_workspace(tmp_path: Path) -> None:
    registry = ToolRegistry()

    class NoCallsWorkspace:
        def write_file(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("非法参数不应进入 Workspace")

        def edit_file(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("非法参数不应进入 Workspace")

    register_file_tools(registry, NoCallsWorkspace(), allow_write=True)  # type: ignore[arg-type]
    extra = dispatch(registry, "write_file", '{"path":"a","content":"x","force":true}')
    empty = dispatch(registry, "edit_file", '{"path":"a","old_text":"","new_text":"x"}')

    assert json.loads(extra.content)["error"]["type"] == "invalid_arguments"
    assert json.loads(empty.content)["error"]["type"] == "invalid_arguments"


def test_mutation_programming_errors_are_not_tool_feedback(tmp_path: Path) -> None:
    registry = ToolRegistry()

    class BrokenWorkspace:
        def write_file(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("write bug")

        def edit_file(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("edit bug")

    register_file_tools(registry, BrokenWorkspace(), allow_write=True)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="write bug"):
        dispatch(registry, "write_file", '{"path":"a","content":"x"}')
    with pytest.raises(RuntimeError, match="edit bug"):
        dispatch(registry, "edit_file", '{"path":"a","old_text":"a","new_text":"b"}')
```

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_file_tools.py -q`

Expected: PASS；默认注册保持兼容，预期失败为结构化结果，未知编程错误继续抛出。

---

### Task 5: 完成独立 CLI 授权与 Fake Model 修改闭环

**Files:**
- Modify: `tests/unit/test_cli.py`
- Modify: `src/coding_agent/cli.py`
- Modify: `tests/unit/test_agent.py`

**Interfaces:**
- Changes: `build_tools(..., allow_shell: bool, allow_write: bool)`。
- Consumes: 既有 Agent、FakeModel、ToolRegistry 和文件工具；不创建 Executor 驱动的文件编辑旁路。

- [x] **Step 1: 先修改 CLI 组合测试，固定四种权限组合**

将 `tool_names()` 改为接收两个布尔值并传入 `build_tools()`，新增参数化断言：

```python
@pytest.mark.parametrize(
    ("allow_write", "allow_shell", "expected"),
    [
        (False, False, ["list_files", "read_file", "search_text"]),
        (False, True, ["list_files", "read_file", "search_text", "shell"]),
        (
            True,
            False,
            ["list_files", "read_file", "search_text", "write_file", "edit_file"],
        ),
        (
            True,
            True,
            [
                "list_files", "read_file", "search_text",
                "write_file", "edit_file", "shell",
            ],
        ),
    ],
)
def test_write_and_shell_have_independent_opt_ins(
    tmp_path: Path,
    allow_write: bool,
    allow_shell: bool,
    expected: list[str],
) -> None:
    assert tool_names(
        tmp_path, allow_write=allow_write, allow_shell=allow_shell
    ) == expected
```

更新既有组合根调用的默认参数，并在 `test_cli_passes_budget_overrides_and_current_workspace` 的 argv 增加 `--allow-write`，断言五工具加 Shell 的顺序和 `allow_write=True` 的实际组合。保留默认运行不需要任何授权标志的测试。

- [x] **Step 2: 运行 CLI 测试并确认旧组合根失败**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_cli.py -q`

Expected: FAIL；`build_tools()` 尚无 `allow_write`，parser 也无 `--allow-write`。

- [x] **Step 3: 实现独立标志而不扩散权限框架**

```python
def build_tools(
    *,
    executor: ShellExecutor,
    workspace: Workspace,
    allow_shell: bool,
    allow_write: bool,
) -> ToolRegistry:
    registry = ToolRegistry()
    register_file_tools(registry, workspace, allow_write=allow_write)
    if allow_shell:

        def shell(arguments: dict[str, object], context: ToolContext) -> ToolResult:
            result = executor.execute(
                str(arguments["command"]), timeout=context.timeout
            )
            return ToolResult(
                content=format_observation(result),
                is_error=result.timed_out or result.exit_code != 0,
            )

        registry.register(
            ToolDefinition(
                name="shell",
                description=(
                    "在当前工作目录执行一条 Shell 命令；"
                    "Windows 使用 PowerShell，其他系统使用 /bin/sh。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {
                            "type": "string",
                            "minLength": 1,
                            "description": "要执行的完整命令",
                        }
                    },
                    "required": ["command"],
                    "additionalProperties": False,
                },
            ),
            shell,
        )
    return registry
```

parser 增加：

```python
parser.add_argument(
    "--allow-write",
    action="store_true",
    help="允许模型通过 write_file 和 edit_file 修改 Workspace 内的文本文件",
)
```

更新 description，明确“默认只读；写文件和 Shell 分别显式授权；均不是沙箱”。`main()` 对同一个 `Workspace(root)` 调用：

```python
workspace = Workspace(root)
tools = build_tools(
    executor=executor,
    workspace=workspace,
    allow_shell=args.allow_shell,
    allow_write=args.allow_write,
)
```

不要新增 `--permission`、`--read-only`、审批服务或逐文件授权配置。

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_cli.py -q`

Expected: PASS；`--allow-shell` 单独使用时不出现写工具，`--allow-write` 单独使用时不出现 Shell。

- [x] **Step 4: 写入 Fake Model 的读取 → 精确编辑 → 重读确认闭环**

```python
def test_agent_reads_edits_and_rereads_without_shell(tmp_path: Path) -> None:
    target = tmp_path / "example.py"
    target.write_text("value = 1\n", encoding="utf-8")
    model = FakeModel(
        [
            tool_response(
                ToolCall(id="read-1", name="read_file", arguments='{"path":"example.py"}')
            ),
            tool_response(
                ToolCall(
                    id="edit-1",
                    name="edit_file",
                    arguments=json.dumps(
                        {"path": "example.py", "old_text": "value = 1", "new_text": "value = 2"}
                    ),
                )
            ),
            tool_response(
                ToolCall(id="read-2", name="read_file", arguments='{"path":"example.py"}')
            ),
            response("已将 value 改为 2，并重读确认。"),
        ]
    )
    registry = ToolRegistry()
    register_file_tools(registry, Workspace(tmp_path), allow_write=True)
    agent = Agent(
        model=model,
        tools=registry,
        environment="OS=test; workspace=write-enabled; shell=unavailable",
        config=config(),
    )

    result = agent.run("把 value 改为 2 并确认")

    assert result.answer == "已将 value 改为 2，并重读确认。"
    assert result.steps == 4
    assert target.read_bytes() == b"value = 2\n"
    observations = [
        json.loads(message.content)
        for message in result.messages
        if message.role == "tool"
    ]
    assert observations[0]["content"] == "1\tvalue = 1"
    assert observations[1]["type"] == "file_edited"
    assert observations[1]["replacements"] == 1
    assert observations[2]["content"] == "1\tvalue = 2"
    assert [tool.name for tool in model.requests[0].tools] == [
        "list_files", "read_file", "search_text", "write_file", "edit_file"
    ]
```

该测试不创建 StubExecutor、不注册 Shell、不启动子进程。

- [x] **Step 5: 写入 Fake Model 的未读覆盖与模糊编辑零副作用场景**

```python
def write_agent(model: FakeModel, root: Path) -> Agent:
    registry = ToolRegistry()
    register_file_tools(registry, Workspace(root), allow_write=True)
    return Agent(
        model=model,
        tools=registry,
        environment="OS=test; workspace=write-enabled; shell=unavailable",
        config=config(),
    )


def test_agent_unread_overwrite_is_feedback_without_side_effects(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"original")
    model = FakeModel(
        [
            tool_response(
                ToolCall(
                    id="write-1",
                    name="write_file",
                    arguments=json.dumps(
                        {"path": "a.txt", "content": "new", "overwrite": True}
                    ),
                )
            ),
            response("覆盖被拒绝；需要先完整读取文件。"),
        ]
    )

    result = write_agent(model, tmp_path).run("覆盖 a.txt")

    observation = json.loads(result.messages[3].content)
    assert result.messages[3].role == "tool"
    assert observation["error"]["type"] == "read_required"
    assert target.read_bytes() == b"original"
    assert result.answer == "覆盖被拒绝；需要先完整读取文件。"


def test_agent_ambiguous_edit_is_feedback_without_side_effects(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"alpha beta alpha")
    model = FakeModel(
        [
            tool_response(
                ToolCall(id="read-1", name="read_file", arguments='{"path":"a.txt"}')
            ),
            tool_response(
                ToolCall(
                    id="edit-1",
                    name="edit_file",
                    arguments=json.dumps(
                        {"path": "a.txt", "old_text": "alpha", "new_text": "x"}
                    ),
                )
            ),
            response("匹配不唯一；需要提供更多上下文。"),
        ]
    )

    result = write_agent(model, tmp_path).run("把 alpha 改为 x")

    observations = [
        json.loads(message.content)
        for message in result.messages
        if message.role == "tool"
    ]
    assert observations[0]["type"] == "file_content"
    assert observations[1]["error"]["type"] == "match_not_unique"
    assert target.read_bytes() == b"alpha beta alpha"
    assert result.answer == "匹配不唯一；需要提供更多上下文。"
```

两个场景均使用真实 `Agent` 和 `ToolRegistry` 顺序调度，而不是只调用 Workspace。不要增加 `finish`、测试执行、Git diff 或自动修复逻辑；第 9 章才组合这些能力。

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_agent.py tests/unit/test_cli.py -q`

Expected: PASS；成功闭环与失败零副作用都由确定性模型脚本验证。

---

### Task 6: 编写第 8 章、配图、导航并完成全量验证

**Files:**
- Create: `book/foundations/08-safe-write-and-edit.md`
- Create: `book/assets/images/chapter-08/read-before-write.svg`
- Create: `book/assets/images/chapter-08/atomic-edit-flow.svg`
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

Expected: 静态检查、格式检查和离线测试通过，live 测试维持默认隔离。若格式检查失败，只格式化本章改动文件，再重跑全量检查。把真实 passed／skipped／deselected 数量用于正文，不根据新增测试数量心算。

- [x] **Step 2: 编写完整技术书籍正文**

`book/foundations/08-safe-write-and-edit.md` 至少包含：

1. **学习目标**：显式写授权、读后覆盖、版本摘要、唯一匹配、原子替换、结构化反馈。
2. **故障演示**：模型未见全文就覆盖、重复短字符串误替换、外部修改被覆盖、原地写入中断留下半文件、默认 CLI 意外具备写能力。
3. **原理**：区分“读取过”与“完整读取当前版本”；解释内容摘要为何比 mtime／大小更适合本章；解释 Workspace 与权限、沙箱的不同。
4. **写授权**：`--allow-write` 与 `--allow-shell` 独立矩阵；强调 Shell 可绕过文件工具清单，因此不能把敏感路径保护描述为整机防护。
5. **实现**：展示 `_FileSnapshot`、完整读取记录、`_assert_current_read()`、重叠感知的两次 `find()`、BOM 处理和 `_atomic_write()` 的真实关键代码，配必要中文注释。
6. **编码与换行**：BOM 在编辑时保留、全量重写时由 `content` 决定；CRLF 不做隐式规范化；不自动追加末尾换行。
7. **结果契约**：列出实际成功 JSON 和 `read_required`、`file_changed`、`match_not_found`、`match_not_unique`、`protected_path`、`write_failed` 示例；区分 `invalid_arguments` 与领域错误。
8. **测试**：引用真实测试名称和本步真实输出；解释失败注入为什么能证明原文件未截断，以及 Fake Model 为什么能稳定重放修改闭环。
9. **对照实验**：完整／截断读取、同／不同 Workspace 实例、读取后外部修改、零／一／多／重叠匹配、LF／CRLF、BOM、新文件／已有文件、写授权开／关。
10. **Tips／注意事项**：至少包括“搜索不等于完整读取”“`overwrite=true` 不能替代读取”“原子替换不等于无竞态”“成功后要重读”“不要对编辑失败自动重试”“`.env.example` 是唯一明确列出的 env 模板例外”。
11. **练习**：设计 append 的读取版本语义、比较硬链接式 no-clobber 创建、讨论 diff 预览与统一审批的依赖；只写练习，不在主线提前实现。
12. **源码阅读**：使用固定提交链接，明确 Pi 的模糊回退与本书严格匹配不同，Kimi Code 的完整审批系统不是本章已有能力。
13. **检查点**：只声明实际完成的写入与编辑能力；明确 M2 综合 Bug 修复仍在第 9 章，真实模型／CI／Pages 未运行时标为未验证。

正文命令与最终实现一致，示例不写入任何真实 API Key。运行输出只能来自实际命令，格式示例明确标注为契约示意。

- [x] **Step 3: 绘制两张原创 SVG 技术图**

`read-before-write.svg`：展示 `完整 read_file → 原始字节 SHA-256 → Workspace 实例内授权`，并分出“截断读取不授权”“外部修改摘要不同拒绝”“成功修改后授权失效”三条路径。

`atomic-edit-flow.svg`：展示 `读取当前快照 → 唯一精确匹配 → 同目录临时文件 → flush/fsync → os.replace → 结构化结果`，失败分支回到“原目标不变 + 清理临时文件”，旁注“不自动重试”。

两张图使用统一画布、中文字体回退、箭头、图例和足够对比度，不只靠红绿区分状态；正文用相对路径引用并提供替代文本。不下载或嵌入上游图片。

- [x] **Step 4: 同步导航和项目文档**

- `book/index.md`：加入第 8 章链接；后续章节改为“第 9 章：复现失败测试：完成第一次 Bug 修复（M2，尚未开始）”；安全提示增加独立 `--allow-write`。
- `zensical.toml`：在第 7 章后加入第 8 章，不移动已发布文件。
- `README.md`：状态改为“M1 已验收，M2 进行中（第 8 章完成）”；列出两个写工具、完整读取、摘要变化检测、唯一匹配、原子替换和敏感路径保护；加入 `--allow-write` 示例与第 8 章链接；测试数字只使用真实结果。
- `AGENTS.md`：更新当前阶段、实现事实、真实基线和安全约束；明确第 9 章之前不得提前实现综合 Bug 修复、`finish` 或 Git diff。
- 路线设计：更新 2026-12-02 当前进度、计划路径和实际验证结果；保留 M2 综合成果到第 9 章，不修改第 9–35 章范围。
- 不删除第 6、7 章历史验证记录，也不把历史 DeepSeek／CI／Pages 成功写成本章验证。

- [x] **Step 5: 构建书籍并检查 CLI 和改动范围**

Run:

```bash
PYTHONPATH=src uv run --no-sync python -m coding_agent --help
PYTHONPATH=src uv run --no-sync zensical build --clean
git diff --check
git status --short
```

Expected: help 同时展示 `--allow-write` 和 `--allow-shell` 的独立语义；Zensical 构建成功；无空白错误；状态只包含本章代码、测试、书籍、配图、导航、项目文档和本计划，不包含 `.venv`、`site`、密钥、临时文件或无关格式化。

- [x] **Step 6: 做最终需求与证据复核**

逐项确认：

- 默认 CLI 和 `register_file_tools()` 仍只读，写与 Shell 授权互不隐含。
- 新文件、显式覆盖、完整／截断读取、跨实例、stale-read、成功后重读都有测试。
- 零匹配、多重匹配、重叠匹配、空匹配、无变化、BOM、CRLF 和结果大小均有测试。
- `.git`、秘密文件和 `.env.example` 例外按清单工作；根外符号链接仍拒绝。
- 所有预期失败保持目标字节不变；`os.replace()` 故障注入无部分文件、无临时残留且只调用一次。
- 成功与失败均为结构化 JSON；Schema 拒绝发生在 Workspace 副作用前；未知编程异常不被吞掉。
- Fake Model 证明读取 → 编辑 → 重读确认，以及未读覆盖／模糊编辑零副作用；没有 Executor、Shell、`finish` 或 Git diff。
- 正文、README、AGENTS、路线中的测试数字与实际输出一致，未执行的真实模型、CI、Pages 明确标为未验证。
- 本章不宣称 M2 已验收，不声称原子写入解决所有并发或崩溃问题。
- 未执行任何 Git 提交或推送；等待用户审阅和明确后续指令。
