# 第 8 章：安全写入与精确编辑

> **本章主线**：为只读 Agent 增加 `write_file` 与 `edit_file`。已有文件必须先完整读取，修改前用原始字节的 SHA-256 检查版本；编辑只接受唯一精确匹配，实际写入通过同目录临时文件和一次 `os.replace()` 完成。CLI 只有显式传入 `--allow-write` 才注册写工具，`--allow-shell` 不隐含写入授权。

第 7 章让 Agent 能在不启动 Shell 的情况下阅读仓库，但它仍不能修改任何文件。一旦允许写入，问题就不再只是“路径是否位于 Workspace 内”：模型可能覆盖没有看过的文件、替换重复的短字符串、抹掉用户刚刚做出的修改，或在写入中断时留下半个文件。

本章把这些问题拆成可以测试的机制：**显式授权、完整读取、版本摘要、唯一匹配、原子替换和结构化反馈**。通用 `Agent` 与 `ToolRegistry` 不需要理解文件写入语义，所有约束仍集中在 `Workspace` 和很薄的工具适配层中。

!!! warning "Workspace 和写工具都不是安全沙箱"
    Workspace 只约束本章文件工具的路径；敏感路径清单也只作用于 `write_file` 和 `edit_file`。获授权的 Shell 仍以当前操作系统用户权限运行，可以绕过这些文件工具规则。本章没有实现统一审批、进程隔离、网络隔离或完整的并发控制。

!!! note "本章地图"
    **完整读取当前版本 → 记录原始字节摘要 → 显式写授权 → 唯一精确替换 → 同目录原子替换 → 结构化结果 → 成功后重新读取**

**本章关键词**：`--allow-write`、完整读取、SHA-256、stale read、精确匹配、重叠匹配、BOM、CRLF、原子替换、零副作用失败、Fake Model。

## 学习目标

完成本章后，你将能够：

1. 用独立的 `--allow-write` 开启文件写入，而不默认放开 Shell。
2. 区分“读取过文件”和“完整读取了当前版本”。
3. 用原始字节的 SHA-256 检测读取后发生的外部修改。
4. 实现严格唯一匹配，并正确识别 `aaa` 中 `aa` 这样的重叠多匹配。
5. 保留编辑文件的 BOM 和未修改区域的换行字节，不做隐式规范化。
6. 用同目录临时文件、`flush()`／`fsync()` 和一次 `os.replace()` 避免原地截断。
7. 为成功、领域失败和 Schema 失败提供可区分的结构化结果。
8. 用故障注入和 Fake Model 证明失败零副作用以及完整修改闭环。

## 前置知识

你需要已经完成第 1–7 章，并能读懂：

- `Workspace.resolve()`、严格 UTF-8 读取和输出预算。
- `ToolDefinition`、JSON Schema、`ToolRegistry.dispatch()` 和 `ToolResult`。
- assistant `tool_calls`、tool 结果消息和 Agent 顺序多轮循环。
- `pathlib.Path`、`hashlib.sha256()`、`tempfile.mkstemp()` 和 pytest 的 `monkeypatch`。

本章不新增运行依赖，也不实现 append、批量替换、补丁语言、diff 预览或统一权限矩阵。

## 故障或需求演示：写入为什么比读取更难

### 故障 1：模型没有看到全文，却覆盖已有文件

`write_file` 是全量重写接口。只要模型能传入路径和新内容，一段很短的调用就可能丢掉整个旧文件：

```json
{"path":"src/settings.py","content":"TIMEOUT = 30\n","overwrite":true}
```

`overwrite=true` 只说明调用者愿意覆盖，**不能证明调用者了解旧内容**。因此本章要求已有文件还必须先在同一个 `Workspace` 实例中完整读取。

### 故障 2：短字符串出现多次，模糊替换改错位置

假设文件内容是：

```text
alpha beta alpha
```

把 `alpha` 改成 `x` 没有唯一答案。直接调用 `str.replace()` 会替换两处；只替换第一处则是在暗中猜测。更隐蔽的是，`aaa` 中的 `aa` 有两个潜在起点，而 `str.count("aa")` 只报告一个非重叠匹配。

### 故障 3：读取之后，用户或另一个进程修改了文件

模型在 10:00 读取文件，用户在 10:01 修正了一行，Agent 在 10:02 根据旧快照覆盖文件。即使用户的新内容长度相同、mtime 也因文件系统粒度而没有可靠区分，这次覆盖仍会丢失真实修改。

### 故障 4：原地截断后写入失败

下面是危险写法：

```python
# 错误示例：目标先被截断，后续异常会留下空文件或半文件。
with target.open("wb") as file:
    file.write(new_data)
```

`write()`、磁盘、编码或操作系统都可能在目标已经截断后失败。本章改为先完整写入同目录临时文件，再替换目录项，不在原目标上执行截断写入。

### 故障 5：默认 CLI 意外具备写能力

如果只增加工具而不调整组合根，原先“默认只读”的 CLI 会突然允许模型修改仓库。权限变化必须是显式接口变化，不能隐藏在版本升级中。

## 原理一：授权对象是当前字节版本，不是路径名称

“模型读过 `a.txt`”是一个模糊说法。它可能只看过搜索结果、前 20 行，或者看过一个已经被外部修改的旧版本。本章把修改授权定义为：

> 同一个 `Workspace` 实例曾对解析后的目标路径完成一次未截断的全文读取，并保存那次原始字节的 SHA-256；修改前再次读取的完整字节必须与该摘要一致。

`_read_digests` 的键是 `resolve()` 后的真实路径，值是原始文件字节的摘要：

```python
self._read_digests: dict[Path, bytes] = {}
```

只有 `read_file(path, start_line=1, ...)` 返回 `truncated=false` 才记录授权。以下操作都不会授予修改权限：

- `list_files()` 或 `search_text()` 看到过路径或片段。
- 从 `start_line=2` 开始读取。
- 因行数限制或 `max_content_chars` 而截断的读取。
- 另一个 `Workspace` 实例完成的读取，即使根目录相同。

![完整读取建立版本授权，截断读取、外部修改和成功写入分别走向不同状态](../assets/images/chapter-08/read-before-write.svg)

*图 8-1　读取后写入的版本授权。摘要属于 Workspace 实例和真实路径；外部字节变化会拒绝写入，成功修改后旧授权失效。*

!!! tip "搜索不等于完整读取"
    搜索只证明某行包含查询文本，不能证明模型看过其余内容。`search_text()` 内部也会读取快照，但它不会写 `_read_digests`；只有公开的完整 `read_file()` 结果才能授权。

### 为什么使用内容摘要，而不是只比较 mtime 或文件大小

mtime 和文件大小可以作为其他系统的变化提示，但本章需要直接判断“当前字节是否仍等于读取时字节”：

- 内容可以改变而长度保持不变。
- 时间戳粒度和不同文件系统行为会影响 mtime 比较。
- 内容改回完全相同的字节时，本章可以把它视为同一版本；SHA-256 正好符合这个语义。

摘要比较不是完整并发锁。检查之后、替换之前仍可能发生跨进程竞争，本章明确保留这个限制。

## 原理二：精确编辑与原子替换解决不同问题

精确编辑回答“应该改哪里”；原子替换回答“怎样把完整结果交给文件系统”。两者不能互相替代：

- 即使替换位置正确，原地写入失败仍可能破坏文件。
- 即使写入方式具有原子性，模糊的匹配规则仍可能改错内容。

因此本章先对内存中的完整快照执行一次严格替换，检查结果大小，再把完整结果交给 `_atomic_write()`。

## 实现一：用快照同时保存文本、原始字节和版本信息

`_FileSnapshot` 把一次读取所需的信息放在一起：

```python
@dataclass(frozen=True, slots=True)
class _FileSnapshot:
    data: bytes
    text: str
    had_bom: bool
    digest: bytes
```

`_read_snapshot()` 先读取有界原始字节，再严格解码：

```python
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

`read_file()` 仍只读取一次快照。它先构造 `FilePage`，再根据实际页范围决定是否记录摘要：

```python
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

修改前的版本检查只需要两个分支：

```python
def _assert_current_read(self, path: Path, snapshot: _FileSnapshot) -> None:
    expected = self._read_digests.get(path)
    if expected is None:
        raise WorkspaceError(
            "read_required", f"修改前必须完整读取文件: {self._relative(path)}"
        )
    if snapshot.digest != expected:
        raise WorkspaceError(
            "file_changed",
            f"文件在读取后已变化，请重新读取: {self._relative(path)}",
        )
```

预期失败不会清除已有摘要；成功修改则执行 `self._read_digests.pop(target, None)`，强制下一次修改前重新读取。

!!! tip "成功修改后要重新读取"
    一次完整读取只授权一次基于该版本的修改。成功写入或编辑后，旧结果对象和旧摘要都不能继续授权下一次修改；必须先重新完整读取新文件。

## 实现二：全量写入采用显式覆盖和最小路径规则

`write_file()` 的行为矩阵如下：

| 场景 | 结果 |
| --- | --- |
| 新文件，父目录已存在 | 创建；`operation="created"`，不要求预先读取 |
| 新文件，父目录缺失 | `parent_not_found`；不递归创建目录 |
| 父路径不是目录 | `not_a_directory` |
| 目标是目录 | `not_a_file` |
| 已有文件，`overwrite=false` | `overwrite_required` |
| 已有文件，`overwrite=true`，未完整读取 | `read_required` |
| 完整读取后字节未变 | 原子覆盖；`operation="overwritten"` |
| 完整读取后字节改变 | `file_changed`；保留外部当前内容 |
| 输入超过 256 KiB | `file_too_large`；不修改目标 |

!!! warning "`overwrite=true` 不能替代读取"
    覆盖开关和读取授权是两个独立条件。即使模型明确传入 `overwrite=true`，没有完整当前读取仍必须失败。

### 敏感路径在写入前失败关闭

本章对解析后的 Workspace 相对路径逐段执行 `casefold()` 检查：

| 路径形式 | 行为 |
| --- | --- |
| 任意路径段为 `.git` | `protected_path` |
| `.env`、`.env.local`、`.env.production` 等 | `protected_path` |
| `.env.example` | 明确允许，作为安全示例模板 |
| `id_rsa`、`id_dsa`、`id_ecdsa`、`id_ed25519` | `protected_path` |
| `.pem`、`.key`、`.p12`、`.pfx` | `protected_path` |

这些检查发生在临时文件创建之前。它们只降低本章工具误改常见敏感文件的风险，不是秘密管理或整机防护。

!!! note "`.env.example` 是唯一明确列出的 env 模板例外"
    不要因为某个项目还有其他“看起来安全”的 env 文件就扩大例外。本章只有 `.env.example` 被明确允许，其余 `.env` 及变体默认拒绝。

## 实现三：用两次 `find()` 固定唯一匹配语义

`edit_file()` 先拒绝空 `old_text` 和 `old_text == new_text`，然后检查路径、当前快照和读取摘要。核心匹配代码如下：

```python
first = snapshot.text.find(old_text)
if first < 0:
    raise WorkspaceError("match_not_found", f"找不到精确 old_text: {path}")
if snapshot.text.find(old_text, first + 1) >= 0:
    raise WorkspaceError(
        "match_not_unique", f"old_text 匹配不唯一，请增加上下文: {path}"
    )

updated = snapshot.text[:first] + new_text + snapshot.text[first + len(old_text) :]
```

第二次搜索从 `first + 1` 开始，而不是从 `first + len(old_text)` 开始，因此能发现重叠匹配：

| 文本 | `old_text` | 结果 |
| --- | --- | --- |
| `alpha beta` | `missing` | `match_not_found` |
| `alpha beta` | `alpha` | 唯一匹配，可替换 |
| `alpha beta alpha` | `alpha` | `match_not_unique` |
| `aaa` | `aa` | `match_not_unique`，潜在起点为 0 和 1 |

本章不做空白、Unicode、大小写或换行规范化，也不提供 `replace_all`。调用者应增加足够上下文，让意图在文本中唯一可辨。

### BOM 和结果大小在原子写入前处理

```python
encoded = updated.encode("utf-8")
data = codecs.BOM_UTF8 + encoded if snapshot.had_bom else encoded
if len(data) > self._max_file_bytes:
    raise WorkspaceError("file_too_large", f"编辑结果超过 {self._max_file_bytes} 字节")
```

原文件有 BOM 时，只重新添加一个 BOM；`utf-8-sig` 解码已经移除了原 BOM，不会把它重复复制到正文。

## 实现四：同目录临时文件与一次原子替换

`_atomic_write()` 是写入和编辑共用的最后一步：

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

关键取舍是：

1. 临时文件与目标位于同一目录，避免跨文件系统替换。
2. 先完整写入并关闭临时文件，再调用一次 `os.replace()`。
3. 覆盖已有文件时尽量保留模式位。
4. 普通异常路径清理临时文件，并保留异常链。
5. 不在异常处理中再次替换或重写目标。

![精确编辑经过快照、唯一匹配、临时文件和原子替换，失败时清理且不自动重试](../assets/images/chapter-08/atomic-edit-flow.svg)

*图 8-2　精确编辑与原子替换流程。匹配失败发生在写入前；替换失败不会重放，目标保持原字节并清理临时文件。*

!!! warning "原子替换不等于没有竞态，也不等于崩溃持久化保证"
    本章证明的是特定普通异常与 `os.replace()` 注入失败下不会留下本章的部分写入。它没有消除所有 TOCTOU、硬链接、跨进程竞争、断电、磁盘或操作系统故障，也没有对目录项执行额外持久化协议。

!!! warning "不要对编辑失败自动重试"
    `match_not_unique` 需要更多上下文，`file_changed` 需要重新读取，`protected_path` 需要停止修改。对副作用调用在超时、重连或进程重试后自动重放，还可能重复执行用户并未再次确认的操作；本章不做这种重试。

## 编码与换行：把“精确保留”落实到字节

| 操作 | BOM | 换行与末尾换行 |
| --- | --- | --- |
| `read_file` | 接受并去除 UTF-8 BOM | 用 `splitlines()` 形成带行号页面 |
| `edit_file` | 原文件有 BOM 则保留一个 | 未编辑区域保持原样；不自动添加末尾换行 |
| `write_file` | 只写 `content` 自身包含的 BOM | 精确写入 `content.encode("utf-8")`，不自动换行规范化 |

例如，CRLF 文件中的跨行 `old_text` 必须包含 `\r\n`。只提供 `\n` 应得到 `match_not_found`，不能先把文件规范化后再编辑。

全量重写与精确编辑的 BOM 语义不同：覆盖带 BOM 文件时，只有调用者提供的 `content` 自身以 `\ufeff` 开头，结果才带 BOM。这是显式全量重写，而不是编辑保留规则。

## 实现五：Schema、结构化结果与独立 CLI 授权

### 写工具只在 `allow_write=true` 时注册

```python
def register_file_tools(
    registry: ToolRegistry,
    workspace: Workspace,
    *,
    allow_write: bool = False,
) -> None:
    # 先注册第 7 章的三个只读工具。
    ...
    if not allow_write:
        return
    # 再注册 write_file 和 edit_file。
```

两个 Schema 都设置 `additionalProperties=false`：

| 工具 | 必填 | 其他约束 |
| --- | --- | --- |
| `write_file` | `path`、`content` | `overwrite` 为 boolean、默认 `false`；`content` 最长 256 × 1024 字符 |
| `edit_file` | `path`、`old_text`、`new_text` | `old_text.minLength=1`；`new_text` 最长 256 × 1024 字符 |

Schema 的字符上限只是保守入口限制，Workspace 仍检查实际 UTF-8 字节数。Schema 中的 `default` 只作文档说明，handler 自己应用 `overwrite=False`。

handler 只捕获 `WorkspaceError`：

```python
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

未知编程异常继续抛出，不能伪装成模型可修复的文件错误。

### 成功与错误 JSON

以下是与离线测试场景一致的**契约示例**，不是本章真实模型运行日志：

```json
{"type":"file_written","path":"a.txt","operation":"created","bytes_written":10}
```

```json
{"type":"file_edited","path":"a.txt","replacements":1,"bytes_written":6}
```

典型领域错误包括：

```json
{"error":{"type":"read_required","message":"修改前必须完整读取文件: a.txt"}}
```

```json
{"error":{"type":"file_changed","message":"文件在读取后已变化，请重新读取: a.txt"}}
```

```json
{"error":{"type":"match_not_unique","message":"old_text 匹配不唯一，请增加上下文: a.txt"}}
```

实际实现还会返回 `match_not_found`、`protected_path`、`overwrite_required`、`invalid_edit`、`file_too_large` 和 `write_failed` 等稳定类型。领域错误结果的 `is_error=true`。

`invalid_arguments` 与领域错误处于不同层：前者由 Registry 在 Schema 校验阶段返回，handler 和 Workspace 都不会执行；后者表示参数形状合法，但文件状态或修改规则拒绝了操作。

### CLI 权限矩阵

`build_tools()` 现在同时接收两个独立布尔值：

| `allow_write` | `allow_shell` | 注册顺序 |
| --- | --- | --- |
| `false` | `false` | `list_files, read_file, search_text` |
| `false` | `true` | 三个只读工具 + `shell` |
| `true` | `false` | 三个只读工具 + `write_file, edit_file` |
| `true` | `true` | 五个文件工具 + `shell` |

配置自己的受控模型凭据后，默认只读：

```bash
uv run coding-agent --prompt "阅读 src 并说明 Agent 的结构"
```

只允许文件创建与编辑，不注册 Shell：

```bash
uv run coding-agent --prompt "把配置中的超时改为 30 秒" --allow-write
```

分别显式授权写工具和 Shell：

```bash
uv run coding-agent --prompt "修改代码并运行相关测试" --allow-write --allow-shell
```

这些命令是读者入口，不代表本章已经执行真实模型修改。Shell 一旦开启，就不受文件工具的敏感路径清单约束。

## 测试：用失败注入和确定性模型建立证据

### Workspace：拒绝路径与原始字节

`tests/unit/test_workspace.py` 覆盖了：

- `test_existing_file_requires_explicit_overwrite_and_full_read`：覆盖开关与读取缺一不可。
- `test_overwrite_requires_complete_current_read_in_same_workspace`：截断、尾部读取、跨实例、外部变化和成功后重读。
- `test_search_does_not_authorize_overwrite`：搜索不授权。
- `test_sensitive_write_targets_are_rejected_without_creating_files` 与 `test_edit_rejects_existing_sensitive_file_without_changing_bytes`：新建和已有敏感目标均受保护。
- `test_overlapping_matches_are_not_mistaken_for_unique`：重叠匹配不能误判为唯一。
- `test_edit_preserves_bom_and_untouched_crlf_bytes`：BOM、CRLF 和 LF 不匹配语义。
- `test_edit_rejects_oversized_result_and_requires_reread_after_success`：结果预算与授权失效。

每项预期失败都检查目标原字节不变；新建失败则检查目标没有被创建。

### 原子替换故障注入

`test_replace_failure_preserves_existing_file_and_cleans_temp` 用 `monkeypatch` 让 `os.replace()` 抛出 `OSError`，随后断言：

```python
assert error_kind(caught) == "write_failed"
assert replace_calls == 1
assert target.read_bytes() == b"old"
assert temporary_siblings(tmp_path, "a.txt") == []
```

这组断言分别证明：错误被分类、没有自动重试、旧目标没有被提前截断、临时文件得到清理。`test_replace_failure_does_not_leave_partial_new_file` 还证明新建失败不会留下目标半文件，读取缺失文件仍返回 `not_found`，不会被误报成写入故障。

### 工具适配层与 Fake Model

`tests/unit/test_file_tools.py` 证明默认注册保持只读、两个写工具 Schema 严格、成功和领域失败均为 JSON，非法 Schema 不会进入 Workspace，未知 `RuntimeError` 继续传播。

`tests/unit/test_agent.py` 新增三个确定性场景：

- `test_agent_reads_edits_and_rereads_without_shell`：读取 → 编辑 → 重读 → 最终回答，共 4 步。
- `test_agent_unread_overwrite_is_feedback_without_side_effects`：未读覆盖成为工具反馈，原字节不变。
- `test_agent_ambiguous_edit_is_feedback_without_side_effects`：多匹配成为工具反馈，原字节不变。

这些场景使用真实 `Agent` 和 `ToolRegistry` 顺序调度，没有 Executor、Shell、`finish` 或 Git diff。Fake Model 固定每次工具调用和最终回答，因此不会依赖真实模型碰巧选对参数。

本机实际验证结果：

```text
PYTHONPATH=src uv run --no-sync pytest -m "not live" -q
146 passed, 5 skipped, 2 deselected

PYTHONPATH=src uv run --no-sync pytest -q
146 passed, 7 skipped
```

5 项 Workspace 跳过均因为当前 Windows 用户没有创建符号链接所需的权限（`WinError 1314`），其中 2 项涉及写入符号链接；默认全量另外跳过 2 项真实模型测试。`ruff check .` 和 `ruff format --check .` 均已通过。`python -m coding_agent --help` 已确认两个授权标志独立展示，`zensical build --clean` 已成功完成且报告 `No issues found`。

2026-12-02 已使用 DeepSeek `deepseek-flash` 显式运行并通过当前 2 项 `live` 测试，结果为 `2 passed`。另在临时工作区使用真实 `Agent` 和 `ToolRegistry`，在 `allow_shell=False`、`allow_write=True` 下完成 `read_file → edit_file → read_file`，共 4 步；注册工具中没有 Shell，第二次读取确认 `timeout = 30`，最终字节为 `b"timeout = 30\nretries = 1\n"`，临时工作区已清理。本章提交 `01f5754` 的 CI 运行 `46911274275` 已在 Ubuntu 和 Windows 全部步骤通过，包括两个 CLI 入口、静态检查、格式检查、离线测试和书籍构建；Publish book 运行 `46911274063` 的构建与 Pages 部署均成功。线上主页的作者清单、创作缘起和第 8 章导航，以及本章正文与两张 SVG 均已核对。已安装脚本入口未在这台开发机验证。

## 对照实验

建议在临时目录中完成以下实验，不要在含有未提交工作的真实仓库中随意授权写入。

| 实验变量 | 操作 | 预期 |
| --- | --- | --- |
| 完整／截断读取 | 调整 `max_content_chars` 后覆盖 | 完整读取可进入后续检查；截断读取得到 `read_required` |
| 同／不同 Workspace | 一个实例读取，另一个实例覆盖 | 跨实例得到 `read_required` |
| 读取后外部修改 | 完整读取后用另一个路径句柄写字节 | 得到 `file_changed`，外部内容保留 |
| 零／一／多／重叠匹配 | 分别使用缺失、唯一、重复和 `aaa` 中的 `aa` | 对应 `match_not_found`、成功、`match_not_unique`、`match_not_unique` |
| LF／CRLF | 对 CRLF 文件分别传入 `\n` 与 `\r\n` 跨行文本 | 前者不匹配，后者可精确匹配 |
| BOM | 编辑带 BOM 文件，再全量覆盖 | 编辑保留一个 BOM；覆盖由 `content` 决定 |
| 新文件／已有文件 | 创建、无开关覆盖、读取后覆盖 | `created`、`overwrite_required`、`overwritten` |
| 写授权开／关 | 比较四种 CLI 标志组合 | 写工具和 Shell 互不隐含 |

### 实验 1：验证成功后必须重读

完整读取 `a.txt`，成功执行一次 `edit_file()`，然后不重新读取就再次编辑。第二次应得到 `read_required`，即使第一次结果对象仍在你手中。

### 实验 2：比较 `str.count()` 与重叠感知搜索

对 `aaa` 分别计算：

```python
text = "aaa"
old_text = "aa"
print(text.count(old_text))  # 1：非重叠计数
print(text.find(old_text))  # 0
print(text.find(old_text, text.find(old_text) + 1))  # 1：第二个潜在起点
```

这个对照说明为什么本章不能只用 `count() == 1` 判断唯一性。

### 实验 3：观察失败而不是只看异常类型

在 `os.replace()` 故障注入前后分别读取目标字节，并列出 `.{name}.*.tmp`。只断言“抛出异常”不足以证明安全；关键是旧内容仍在、新目标没有半文件、临时文件没有残留。

## 常见错误

1. **把搜索或截断读取当作完整读取**：模型并未看到整个当前版本。
2. **让 `overwrite=true` 绕过读取**：显式覆盖不等于理解旧内容。
3. **使用 `str.replace()` 或只替换第一处**：重复文本会被猜测性修改。
4. **用非重叠 `count()` 判断唯一**：重叠匹配会被漏掉。
5. **编辑前规范化空白或换行**：失败匹配被隐藏，未编辑区域也可能被改写。
6. **先截断原文件再写**：写入异常会留下空文件或半文件。
7. **失败后自动重放副作用工具**：领域错误需要修正条件，未知调用状态也不适合盲目重放。
8. **在 handler 中捕获所有异常**：编程 bug 会被错误地反馈给模型。
9. **把敏感路径清单当作沙箱**：Shell 和其他进程不受该清单约束。
10. **认为原子替换解决所有并发与崩溃问题**：本章只覆盖明确的写入与失败路径。

## 练习

### 练习 1：为 append 设计读取版本语义

如果未来增加 append，新文件和已有文件分别需要怎样的读取授权？追加后应返回什么版本信息？两个追加调用之间文件变化时如何处理？先写行为矩阵和测试，不要在本章主线直接添加 append。

### 练习 2：比较硬链接式 no-clobber 创建

研究“先创建硬链接、成功后删除临时项”的 no-clobber 创建思路，并与本章新文件路径比较。它试图避免什么竞态？在 Windows、不同文件系统和目录权限下有哪些限制？为什么它不能替代完整读取和摘要检查？

### 练习 3：讨论 diff 预览与统一审批的依赖

设计一个“先展示 diff，再由用户批准”的流程。diff 应基于哪份快照？预览后文件变化怎么办？批准应绑定路径、内容摘要还是完整操作？哪些部分应留给第 14 章统一权限，而不是在 `edit_file()` 内增加终端输入？

## 源码阅读：Pi 与 Kimi Code

本节区分固定提交的源码观察和本书决策。上游能力不等于本项目已经具备的能力。

### Pi：编辑队列、BOM 处理与模糊回退

以下来自 `earendil-works/pi` 固定提交 `71474f5dd97855eb6a53e397514f72259a97754c`：

- [`write.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/write.ts)：创建或覆盖、自动创建父目录，以及通过文件修改队列串行化同一目标。
- [`edit.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/edit.ts)：针对原始内容编辑、BOM／换行处理、写前生成 diff 和修改队列。
- [`edit-diff.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/edit-diff.ts)：精确失败后还有空白与 Unicode 模糊回退，并检查多匹配、重叠编辑和无变化。
- [`file-mutation-queue.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/tools/file-mutation-queue.ts)：真实路径键和每文件修改队列。

本书只借鉴读取版本和修改边界等设计点，**不复制 Pi 的模糊回退、多编辑数组、自动创建父目录、diff 子系统或修改队列**。本章严格匹配失败后，调用者必须提供更明确的上下文。

### Kimi Code：写入批准、读后变化与访问策略

以下来自 `MoonshotAI/kimi-code` 固定提交 `8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d`：

- [`tools.md`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/docs/en/reference/tools.md)：Write／Edit 默认需要批准，已有文件写入前要求 Read，文件读后变化会拒绝；Edit 默认唯一匹配。
- [`writeTool.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/tools/os/write/writeTool.ts)：路径访问解析、审批规则、写入执行和父目录处理分离。
- [`editTool.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/tools/edit/editTool.ts)：写入访问声明、无变化拒绝、环境代际检查和结构化执行结果。
- [`fileEditService.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/app/edit/fileEditService.ts)：严格读取、应用替换后写回以及错误结果。
- [`path-access.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/tool/path-access.ts)：路径解析与 Workspace 策略边界。

本章采用更小的同步 Python 契约，没有复制 Kimi Code 的依赖注入、完整审批系统、环境代际或远程环境抽象。`--allow-write` 只是本章组合根中的显式风险开关，不是统一 Approval Service。

## 本章小结

安全修改不是给只读工具随意增加一个写方法，而是建立一条完整证据链：用户显式授权，Agent 完整读取当前版本，Workspace 用摘要确认文件没有变化，编辑以唯一精确文本表达意图，完整结果通过同目录临时文件替换目标，最后把成功或失败结构化地反馈给模型。

这条链仍有明确边界：它不是沙箱、不是统一权限系统、不是完整并发控制，也不提供第 9 章所需的测试修复与 Git diff 工作流。

## 本章检查点

- [x] 新文件可创建；已有文件必须同时满足 `overwrite=true` 和同一 Workspace 的完整当前读取。
- [x] 截断读取、尾部读取、搜索和跨实例读取不授予修改权限。
- [x] 读取后字节变化返回 `file_changed`；成功修改后旧授权失效。
- [x] 空匹配、无变化、零匹配、多匹配和重叠匹配均有拒绝测试。
- [x] 编辑保留 BOM 和未编辑区域的 CRLF；结果超过文件预算会在写入前拒绝。
- [x] `.git`、常见秘密文件受保护，`.env.example` 是明确例外。
- [x] `os.replace()` 故障注入证明原文件不变、无半文件、无临时残留且只调用一次。
- [x] 成功与领域失败均有结构化 JSON；Schema 拒绝先于 Workspace，编程异常不被吞掉。
- [x] 默认 CLI 只读；`--allow-write` 与 `--allow-shell` 独立组合。
- [x] Fake Model 证明读取、编辑、重读确认及两类失败零副作用闭环。
- [x] 146 项默认测试通过；5 项符号链接权限跳过和 2 项真实模型隔离已记录。
- [x] DeepSeek 的 2 项 live 测试通过；真实模型在无 Shell 的临时工作区完成读取、编辑、重读闭环。
- [x] 本章提交 `01f5754` 的 CI 运行 `46911274275` 在 Ubuntu 和 Windows 全部步骤通过；Publish book 运行 `46911274063` 的构建与 Pages 部署成功，线上正文、主页导航和两张 SVG 已核对。
- [ ] 已安装脚本入口尚未在这台开发机验证；CI 已在两个操作系统验证 console 与 module 入口。
- [ ] 第 9 章综合 Bug 修复、`finish` 和 Git diff 尚未实现，**M2 仍在进行，不能验收为完成**。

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

本机开发环境使用 `PYTHONPATH=src uv run --no-sync ...` 绕过既有 editable install 权限／路径问题。本章 DeepSeek 结果来自上述显式 live 测试与临时工作区验证；第 6、7 章已有的 CI 和 Pages 记录只是历史验证，不构成本章的线上发布证据。

**M1 已验收；M2 进行中，第 8 章完成。** 下一章才会把阅读、编辑、失败测试、`finish` 和 Git diff 组合成第一次完整 Bug 修复。
