# 第 7 章：Workspace 与仓库阅读工具

> **本章主线**：为原生 Tool Calling Agent 增加 `list_files`、`read_file` 和 `search_text`。三个工具共享严格的 Workspace 相对路径边界、确定性遍历、严格 UTF-8 解码和有界输出；CLI 默认只注册这些只读能力，只有显式传入 `--allow-shell` 才额外注册 Shell。

第 6 章解决了“模型怎样结构化地表达动作”，但当前唯一工具仍是 Shell。让模型为了读一个文件而生成 `cat`、`Get-Content` 或 `find`，既带来跨平台差异，也把最简单的仓库阅读变成高风险操作。

本章不再用命令字符串模拟文件 API。我们会把路径检查、文件系统访问和结果限制放进 `Workspace`，再用一层很薄的适配器把它们注册为工具。

!!! warning "Workspace 不是沙箱"
    Workspace 只约束本章三个文件工具的路径。它不隔离进程、网络、环境变量或操作系统用户权限；获授权的 Shell 仍可访问 Workspace 之外的位置。真正的统一权限与隔离执行属于后续章节。

!!! note "本章地图"
    **Workspace 相对路径 → 真实路径边界 → 列表／读取／搜索 → 有界领域结果 → JSON ToolResult → 默认只读 Agent**

**本章关键词**：Workspace、`resolve()`、路径穿越、符号链接、严格 UTF-8、确定性遍历、输出预算、截断、只读工具、组合根。

## 学习目标

完成本章后，你将能够：

1. 用 `list_files`、`read_file` 和 `search_text` 阅读一个仓库，而不注册 Shell。
2. 解释词法路径与真实路径的区别，并用 `resolve()` 和 `relative_to()` 检查边界。
3. 拒绝 `../`、POSIX／Windows 绝对路径、驱动器相对路径、UNC 和符号链接逃逸。
4. 区分空文件、空目录、无匹配、读取失败和成功但截断的结果。
5. 为文件字节数、返回字符数、列表条目、读取行数、搜索匹配数和扫描文件数设置预算。
6. 将领域结果转换为结构化 JSON，同时让编程异常继续暴露。
7. 用 Fake Model 证明 Agent 能在没有 Executor、没有子进程的情况下完成阅读闭环。

## 前置知识

你需要已经完成第 1–6 章，并能读懂：

- `Agent.run()` 的 assistant `tool_calls` 与 tool 结果消息。
- `ToolDefinition`、JSON Schema、`ToolRegistry` 和 `ToolResult`。
- CLI 组合根以及 `--allow-shell` 的历史作用。
- `pathlib.Path`、临时目录和 pytest 的 `tmp_path`。

本章不新增依赖。遍历与搜索都使用 Python 标准库，不调用 `rg`、`grep`、PowerShell 或其他外部进程。

## 故障或需求演示：为什么读文件不该先过 Shell

假设模型只想读取 `src/coding_agent/agent.py`。只有 Shell 时，它必须先决定当前系统是 Windows 还是 POSIX，再生成一条命令；用户还必须为这次普通阅读授予任意命令执行能力。

这条链路把几个不同问题混在了一起：

- **能力**：读取文本不需要任意进程执行。
- **路径**：`../outside.txt` 不应逃出 Workspace。
- **编码**：把非法 UTF-8 静默替换后，模型看到的是被改写的“事实”。
- **空结果**：空文件不等于文件不存在，无匹配不等于搜索失败。
- **上下文**：无限制递归可能把整个依赖目录塞进消息历史。

如果只用一段提示词告诉模型“不要读取外部文件”，路径边界仍取决于模型自律。本章把约束放到实际访问文件系统的代码中。

## 原理一：先限定路径语言，再检查真实路径

### 所有工具只接受 Workspace 相对路径

本章有意缩小输入语言：绝对路径即使恰好指向 Workspace 内部，也一律拒绝。这样调用者不必猜测“这个绝对路径是否被特许”，测试结果也不会因 checkout 位置改变。

以下输入都不是合法工具路径：

```text
../outside.txt
/tmp/outside.txt
C:\outside.txt
C:outside.txt
\\server\share\outside.txt
\outside.txt
```

`C:outside.txt` 也值得单独拒绝：它是 Windows 驱动器相对路径，不等于普通的 Workspace 相对路径。

### 字符串前缀不足以证明路径在根内

下面的检查看似合理：

```python
# 错误示例：没有解析 ..、符号链接和路径大小写语义
if not candidate.startswith(str(root)):
    raise PermissionError("outside")
```

它既没有解析 `..`，也无法可靠处理符号链接；单纯字符串前缀还可能把相似目录名误认为父子关系。

本章先做词法拒绝，再解析真实路径：

```python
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
```

`resolve()` 会处理 `.`、`..` 和符号链接；`relative_to(self._root)` 再根据真实路径验证包含关系。路径逃逸采用失败关闭，不把无法判断的情况当成允许。

![Workspace 相对路径经过解析后分别进入允许或拒绝分支](../assets/images/chapter-07/workspace-boundary.svg)

*图 7-1　路径边界。根内普通文件与解析后仍在根内的符号链接目标可以读取；`../` 和指向根外的符号链接被拒绝。*

!!! tip "列表、搜索与单文件读取的符号链接策略并不相同"
    `read_file` 可以读取解析后仍位于 Workspace 内的符号链接目标。递归列表和目录搜索则跳过所有符号链接，避免环、重复遍历和不确定的扫描范围；它们不会把符号链接当作普通条目报告。

## 原理二：有界结果比“尽量多返回”更可靠

模型上下文是有限资源，文件系统又可能包含超大文件、二进制内容和极长生成文件。因此本章把预算放在 Workspace 层，而不是等工具结果进入消息历史后再补救。

| 预算 | 默认值 | 单次调用上限或行为 |
| --- | --- | --- |
| 单文件字节数 | 256 KiB | 超出则 `read_file` 报错；目录搜索跳过并计数 |
| 人类可读 `content` | 12,000 字符 | 超出则停止并设置 `truncated=true` |
| 列表条目 | 200 项 | 1–500 |
| 读取行数 | 200 行 | 1–2,000，行号从 1 开始 |
| 搜索匹配 | 200 条 | 1–500 |
| 目录搜索候选文件 | 1,000 个 | 达到上限后停止并标记截断 |

`_bounded_lines()` 同时负责条目／匹配数量和字符预算。只有发现额外内容或实际切掉字符时才设置截断；结果恰好达到上限不会误报。

搜索还有独立的候选文件预算。即使一个匹配都没找到，扫描被提前停止时也应返回 `truncated=true`：这表示“没有完成整个搜索”，而不是“找到了结果”。

!!! note "截断不是错误"
    `truncated=true` 的结果仍可以是 `is_error=false`。模型可以根据 `next_start_line` 继续读取后续完整行，或缩小列表、搜索路径。单个超长行可能只返回有标记的部分内容；本章没有列级续读协议，不能把部分长行当成完整文件内容。

## 实现一：用领域错误和结果对象固定语义

`WorkspaceError` 保存机器可读的 `kind`，成功结果则使用不可变数据对象：

```python
class WorkspaceError(Exception):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True, slots=True)
class FilePage:
    path: str
    content: str
    start_line: int
    end_line: int
    total_lines: int
    truncated: bool
    next_start_line: int | None
```

`DirectoryListing` 记录条目数，`SearchResult` 还记录成功解码文件数、跳过文件数和查询文本。这样工具适配层只负责序列化，不需要从一段格式化字符串反推状态。

### 确定性递归列表

每个目录按 `(name.casefold(), name)` 排序，再以前序方式输出目录及其子项；目录以 `/` 结尾。排序不依赖文件系统返回顺序，测试也不会因平台枚举顺序变化而随机失败。

```python
def _walk_entries(self, directory: Path) -> Iterable[str]:
    children = sorted(
        directory.iterdir(), key=lambda child: (child.name.casefold(), child.name)
    )
    for child in children:
        if child.is_symlink():
            continue
        relative = self._relative(child)
        if child.is_dir():
            yield f"{relative}/"
            yield from self._walk_entries(child)
        elif child.is_file():
            yield relative
```

### 严格 UTF-8 与行范围读取

读取先以二进制方式取 `max_file_bytes + 1` 字节，因此无需先把任意大文件完整载入内存。随后严格解码：

```python
with path.open("rb") as file:
    data = file.read(self._max_file_bytes + 1)
if len(data) > self._max_file_bytes:
    raise WorkspaceError("file_too_large", "文件超过字节限制")
try:
    return data.decode("utf-8-sig", errors="strict")
except UnicodeDecodeError as exc:
    raise WorkspaceError("invalid_encoding", "文件不是有效 UTF-8") from exc
```

`utf-8-sig` 会去除 UTF-8 BOM，其余内容仍必须是合法 UTF-8。`read_file` 使用 `splitlines()` 和 1-based 行号，输出格式为 `行号<TAB>内容`。请求起点超过 EOF 时返回成功的空页，而不是伪造 `not_found`。

!!! warning "不要使用 errors='replace'"
    替换字符会隐藏编码问题，让模型把损坏或二进制文件误认为可靠文本。本章选择明确报错；目录搜索则把超大文件和非 UTF-8 文件计入 `skipped_files`，不会假装已经读过它们。

### 无外部进程的字面量搜索

搜索使用区分大小写的 `query in line`，匹配格式为：

```text
Workspace相对路径:行号:匹配行原文
```

本章不实现正则、`.gitignore`、并行遍历或外部 `rg`。目录遍历复用相同稳定排序，只产出普通文件并跳过符号链接。读取时的 `file_too_large` 和 `invalid_encoding` 转为跳过计数，其他领域错误继续抛出；遍历中的其他 `OSError` 转为 `read_failed`，不能返回看似完整的空结果。

## 实现二：Schema、handler 与 JSON 结果

三个 Schema 都设置 `additionalProperties=false`。主要参数如下：

| 工具 | 必填 | 可选参数 |
| --- | --- | --- |
| `list_files` | 无 | `path="."`、`limit=200`，范围 1–500 |
| `read_file` | `path` | `start_line=1`、`line_count=200`，范围 1–2,000 |
| `search_text` | 非空 `query`，最长 1,000 字符 | `path="."`、`max_results=200`，范围 1–500 |

`register_file_tools()` 按 `list_files`、`read_file`、`search_text` 的顺序注册。handler 只捕获 `WorkspaceError`：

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

成功结果使用 `dataclasses.asdict()` 并添加 `type`。错误结构与 Registry 的参数错误保持一致：

```json
{"error":{"type":"path_escape","message":"路径逃逸 Workspace: ../outside.txt"}}
```

!!! tip "JSON Schema 的 default 不会自动填参"
    `jsonschema` 验证器会检查参数，却不会把 Schema 中的 `default` 写进输入字典。因此 handler 仍要使用 `arguments.get("line_count", 200)` 等默认值。只写 Schema 默认值会让合法的空对象在 handler 中缺字段。

![工具调用经 Schema 校验和 Workspace 有界处理后形成 tool 消息](../assets/images/chapter-07/read-tools-flow.svg)

*图 7-2　只读工具数据流。通用 Registry 先拒绝非法参数，Workspace 再执行文件系统操作并应用预算，最终以 JSON tool 消息反馈模型。*

### 成功、空结果与错误必须可区分

下面是结果形状示例，用于说明契约，不是本章真实模型运行日志：

```json
{"type":"file_content","path":"empty.txt","content":"","start_line":1,"end_line":0,"total_lines":0,"truncated":false,"next_start_line":null}
```

```json
{"type":"search_results","path":".","query":"missing","content":"","matches":0,"files_searched":1,"skipped_files":0,"truncated":false}
```

| 情况 | 成功还是错误 | 关键表现 |
| --- | --- | --- |
| 空文件 | 成功 | `content=""`、`total_lines=0` |
| 空目录 | 成功 | `entries=0`、`content=""` |
| 无匹配 | 成功 | `matches=0`；若扫描被截断仍会标记 |
| 路径不存在 | 错误 | `not_found` |
| 非 UTF-8 单文件读取 | 错误 | `invalid_encoding` |
| 超过单文件上限的读取 | 错误 | `file_too_large` |
| 搜索遇到大文件／非 UTF-8 | 整体可成功 | 增加 `skipped_files`，继续其他文件 |
| 路径逃逸 | 错误 | `path_escape`，handler 返回前不访问目标内容 |
| 输出或扫描达到限制后发现更多工作 | 成功但截断 | `truncated=true` |

## 实现三：CLI 从“必须授权 Shell”演进为“默认只读”

第 4 章的历史行为是：未传 `--allow-shell` 就拒绝启动，因为当时唯一能力就是 Shell。本章不回改那一章的历史叙述，而是明确演进当前实现。

组合根现在始终先注册只读工具，再根据标志决定是否注册 Shell：

```python
def build_tools(
    *,
    executor: ShellExecutor,
    workspace: Workspace,
    allow_shell: bool,
) -> ToolRegistry:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    if allow_shell:
        # 注册第 6 章已有的 shell handler 与 Schema，执行逻辑不变。
        ...
    return registry
```

`main()` 删除全局强制授权检查，用同一个 `Path.cwd()` 构造 `Workspace` 和 `ShellExecutor`：

```python
root = Path.cwd()
executor = ShellExecutor(workspace=root)
tools = build_tools(
    executor=executor,
    workspace=Workspace(root),
    allow_shell=args.allow_shell,
)
```

配置自己的 `OPENAI_API_KEY`、`OPENAI_MODEL` 和可选 `OPENAI_BASE_URL` 后，默认运行只有三个只读工具：

```bash
uv run coding-agent --prompt "阅读 src 并说明 Agent 的结构"
```

只有明确授权时才额外注册 Shell：

```bash
uv run coding-agent --prompt "读取代码并运行相关测试" --allow-shell
```

本章常规测试不需要 API Key，也不访问真实模型。上述命令是读者运行入口，不应被当作本章已经执行真实模型闭环的证据。

## 测试：用确定性场景证明路径与权限边界

### Workspace 与工具适配层

`tests/unit/test_workspace.py` 覆盖：

- `test_parent_and_cross_platform_absolute_paths_are_rejected`：跨平台路径形式。
- `test_absolute_path_is_rejected_even_inside_workspace`：根内绝对路径同样拒绝。
- `test_symlink_target_outside_workspace_is_rejected` 与 `test_symlink_target_inside_workspace_is_accepted`：真实目标决定边界。
- `test_empty_directory_is_success_not_error`、`test_read_empty_file_is_success` 和 `test_search_no_matches_is_success`：空不是错误。
- `test_read_file_decodes_utf8_bom_and_numbers_lines` 与 `test_read_rejects_large_and_non_utf8_files`：BOM、严格编码和字节预算。
- `test_search_match_limit_requires_one_extra_match`、`test_search_candidate_file_budget_is_explicit` 和 `test_search_character_budget_is_explicit`：三类截断。

`tests/unit/test_file_tools.py` 进一步证明 Schema 在 handler 之前拒绝非法参数，三个只读调用前后 Workspace 内容不变，且 `RuntimeError` 等编程异常不会被包装成工具反馈。

### 无 Shell Agent 闭环

`test_agent_reads_repository_without_shell` 让 Fake Model 在同一响应中调用 `read_file` 和 `search_text`，下一轮返回最终回答。测试只注册三个文件工具，没有 Stub Executor、Shell 工具或子进程，并检查：

```python
assert result.steps == 2
assert [message.role for message in result.messages] == [
    "system",
    "user",
    "assistant",
    "tool",
    "tool",
    "assistant",
]
assert observations[0]["content"] == "1\tneedle = 42"
assert observations[1]["content"] == "src/example.py:1:needle = 42"
```

这比真实模型“这次碰巧选对工具”更能确定地验证控制流：工具名称、调用参数、结果 ID、消息角色和最终回答全部固定，可重复运行。

本机实际验证结果：

```text
PYTHONPATH=src uv run --no-sync pytest -m "not live" -q
111 passed, 3 skipped, 2 deselected

PYTHONPATH=src uv run --no-sync pytest -q
111 passed, 5 skipped
```

3 项 Workspace 跳过均因为当前 Windows 用户没有创建符号链接所需的权限（`WinError 1314`）；默认全量另外跳过 2 项真实模型测试。静态检查 `ruff check .` 和格式检查 `ruff format --check .` 均已通过。

### DeepSeek 真实模型与默认只读 CLI 验证

2026-12-02，本章使用 DeepSeek `deepseek-flash`，通过 `https://api.deepseek.com` 的 OpenAI-compatible Chat Completions 端点进行了显式验证。两项 `live` 测试实际结果为 **2 项通过**：文本测试收到非空、已归一化的响应；工具测试收到一个带非空 ID 的 `shell` 调用，参数可解析为只含非空 `command` 的 JSON 对象。该协议测试没有创建 Executor，也没有执行模型给出的命令。

随后通过 `python -m coding_agent` 包入口、且不传 `--allow-shell` 完成一次默认只读 CLI 闭环。模型依次调用 `list_files` 查看 `src/coding_agent`，调用 `read_file` 读取 `workspace.py` 前 20 行，再调用 `search_text` 搜索 `class Workspace`，最终回答正确列出目录条目并定位 `WorkspaceError` 与 `Workspace`。该运行没有注册 Shell，也没有修改文件。

真实调用使用读者自己的受控密钥配置，密钥不得写入仓库。上述结果只证明本机、当日、该模型和这组提示下的行为，不替代离线确定性测试，也不覆盖所有模型版本或未来服务兼容性。

### CI 与 Pages 验证

第 7 章提交 `aca0bee` 的 CI 运行 `46890514259` 已成功，Ubuntu 与 Windows 两个矩阵任务均完成锁文件安装、两个 CLI 入口、静态检查、格式检查、离线测试和书籍构建。Publish book 运行 `46890514249` 的构建与 Pages 部署均成功；线上第 7 章正文、导航和两张 SVG 已实际打开核对。

## 对照实验

### 实验 1：路径穿越与根内绝对路径

在临时目录建立 Workspace，分别调用：

```python
workspace.read_file("../outside.txt")
workspace.read_file(str((tmp_path / "inside.txt").resolve()))
```

两者都应被拒绝，但原因不同：前者试图逃逸，后者违反“只接受相对路径”的统一输入语言。再比较 `./pkg/../a.py`，它应规范化为根内的 `a.py`。

### 实验 2：符号链接目标的位置

在支持创建符号链接且已获系统权限的环境中，分别建立指向 Workspace 内、外文件的链接。`resolve()` 应允许前者、拒绝后者；`list_files()` 则两者都不列出。

!!! note "Windows 开发者模式与权限"
    创建符号链接可能需要开发者模式或特定权限。测试无法创建链接时明确跳过，不应把跳过写成边界已在该环境验证；路径穿越、绝对路径等不依赖符号链接的测试仍会继续运行。

### 实验 3：空、BOM 与非法 UTF-8

分别创建零字节文件、带 UTF-8 BOM 的两行文本和包含 `b"\xff"` 的文件。预期依次是成功空页、去除 BOM 后的带行号内容、`invalid_encoding`。将非法文件放进目录搜索，则它应计入 `skipped_files`。

### 实验 4：恰好达到上限与多一项

用两个匹配测试 `max_results=2`，`truncated` 应为 `false`；保持两个匹配但改成 `max_results=1`，应为 `true`。对候选文件数和字符预算重复这个对照，确认边界不是简单的 `>=` 误报。

## 常见错误

1. **只检查原始字符串是否以根路径开头**：没有解析 `..` 和符号链接。
2. **允许“位于根内的绝对路径”**：破坏跨平台一致、可预测的相对路径契约。
3. **用 `errors="replace"` 继续读**：隐藏损坏内容，制造不可靠 Observation。
4. **把 `content=""` 当成不存在**：空文件、空目录和无匹配都有成功语义。
5. **只限制模型最终回答，不限制工具 Observation**：超大工具结果同样会耗尽上下文。
6. **把 `truncated` 当成失败**：截断是成功结果的完整性元数据。
7. **在 handler 捕获所有异常**：编程 bug 会被伪装成模型可恢复的工具错误。
8. **认为默认只读等于沙箱**：其他代码和显式授权的 Shell 仍拥有当前用户权限。

## 练习

### 练习 1：设计 glob 过滤，而不是立刻实现

讨论为列表和搜索增加 `include_glob` 时，应匹配 Workspace 相对 POSIX 路径还是只匹配文件名？多个模式如何组合？目录符号链接和扫描上限是否保持不变？先写出测试矩阵，尤其考虑 `**/*.py`、隐藏文件和 Windows 分隔符。

### 练习 2：为搜索结果起草分页契约

当前搜索在达到匹配或扫描预算后停止。设计一个不稳定文件系统中也尽量可解释的游标：它应记录路径、行号、已扫描位置，还是排序后的下一个文件？讨论文件在两次调用间变化、删除或新增时的语义，不要在本章主线提前实现。

### 练习 3：比较外部绝对路径授权策略

本章拒绝所有绝对路径。另一种设计是默认拒绝，但允许用户显式把额外目录加入授权集合。比较两者的配置、错误反馈、符号链接检查和最小权限成本，并说明为什么“模型保证只读”不能替代机制授权。

## 源码阅读：Pi 与 Kimi Code

本节区分固定提交的源码观察和本书决策。上游能力不等于本项目已经具备的能力，也不意味着上游采用相同的路径边界。

### Pi：只读工具组与有界结果

以下来自 `earendil-works/pi` 固定提交 `71474f5dd97855eb6a53e397514f72259a97754c`：

- [`read.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/read.ts)：1-based offset、行／字节限制和续读提示。
- [`ls.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/ls.ts)：确定性排序、条目限制和空目录结果。
- [`grep.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/grep.ts)：使用 ripgrep，并处理匹配限制、长行和输出截断。
- [`tools/index.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/index.ts)：`createReadOnlyToolDefinitions()` 将 `read/grep/find/ls` 组成只读集合。

本书借鉴“独立只读工具组”和“结果有预算”，但只用标准库实现三个工具，搜索不启动 ripgrep，续读协议也更小。

### Kimi Code：读取预算、搜索分页与策略分层

以下来自 `MoonshotAI/kimi-code` 固定提交 `8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d`：

- [`tools.md`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/docs/en/reference/tools.md)：`Read/Grep/Glob` 默认自动允许，`Write/Edit/Bash` 默认需要批准。
- [`readTool.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/tools/os/read/readTool.ts)：包含行号、读取预算、编码和续读结果。
- [`path-access.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/tool/path-access.ts)：规范化、Workspace 判断与策略分离；不能据此声称上游默认禁止所有 Workspace 外读取。
- [`globTool.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/tools/os/glob/globTool.ts) 与 [`grepTool.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/tools/os/grep/grepTool.ts)：展示有界搜索、分页和部分结果警告。

本章采用更严格的“仅 Workspace 相对路径”输入约定，但没有复制上游权限模型、工具集合或分页协议。统一审批将在后续章节单独设计。

## 本章小结

仓库阅读不需要从任意 Shell 开始。一个可靠的最小只读层由四部分组成：受限路径语言、真实路径边界、严格文件语义和显式输出预算。把它们放入 Workspace 后，ToolRegistry 和 Agent 主循环无需认识具体文件系统细节，CLI 也能把默认能力与高风险 Shell 分开注册。

## 本章检查点

- [x] `list_files`、`read_file`、`search_text` 均有 Schema、实现、成功、空结果、错误和限制测试。
- [x] `../`、POSIX／Windows 绝对路径、驱动器相对路径和 UNC 被拒绝。
- [x] 路径通过 `resolve()` 后验证；根外符号链接失败关闭，根内目标可读取。
- [x] 列表与目录搜索不跟随符号链接，遍历顺序确定。
- [x] 文件字节、内容字符、条目、行数、匹配和候选扫描均有上限。
- [x] 空文件、空目录和无匹配是成功；不存在、非法编码和路径逃逸是错误。
- [x] 默认 CLI 不含 `shell`；`--allow-shell` 只额外注册 Shell。
- [x] Fake Model 在没有 Executor 和子进程的情况下完成读取与搜索闭环。
- [x] 111 项默认测试通过；符号链接权限和真实模型隔离造成的跳过已明确记录。
- [x] DeepSeek 两项 live 测试和默认只读三工具 CLI 闭环已验证。
- [x] 第 7 章 CI、Pages 构建部署及线上正文和配图已验证。
- [ ] 精确编辑与 Bug 修复尚未实现，**M2 仍在进行，不能验收为完成**。

常用验证命令：

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest -m "not live" -q
uv run pytest -q
uv run python -m coding_agent --help
uv run zensical build --clean
```

本机开发环境使用 `PYTHONPATH=src uv run --no-sync ...` 绕过既有 editable install 权限／路径问题。已安装 `coding-agent` 脚本入口在这台开发机仍未验证。第 6 章已有的 DeepSeek、CI 和 Pages 记录是历史验证，不构成本章真实模型或线上发布证据。

**M1 已验收；M2 进行中，第 7 章完成。** 下一章才会加入安全写入与精确编辑；当前版本只能阅读，不能修改仓库。
