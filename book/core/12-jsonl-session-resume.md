# 第 12 章：JSONL 会话与断点恢复

> **本章主线**：第 11 章让运行过程产生了类型化事件，但进程退出后，这些事件和模型消息仍然全部消失。下一次启动只能看到新提示，无法知道上一轮为什么修改文件、运行过什么命令、得到什么回答。本章为 Agent 增加版本化、只追加的 JSONL 会话，让它在进程退出后恢复完整消息历史，并用写锁拒绝两个写入者同时破坏同一条历史。

本章不会实现会话树、自动崩溃续跑或工具重放。我们只做一件事：**在稳定边界保存事实，在当前工作区恢复消息，再以新的 Run／Turn 继续工作。**

!!! note "本章地图"
    **进程退出即遗忘 → 版本化信封 → 消息与事件分列 → 线性 parent 链 → 只追加 Writer → 单写入者锁 → 当前工作区最近会话 → 新 Run／Turn**

**本章关键词**：JSONL、版本头、`event_id`、`parent_id`、只追加、`SessionSink`、`SessionWriter`、`fsync`、写锁、用户数据目录、`--resume`。

## 学习目标

完成本章后，你将能够：

1. 解释为什么终端文本、pickle 和最终回答都不足以恢复编码 Agent。
2. 设计带版本、唯一 ID、时间戳和线性父链的 JSONL 信封。
3. 在同一文件中分别保存模型消息与运行事件，并只从消息记录重建模型上下文。
4. 显式序列化完整 `ModelResponse`、`Usage`、`ToolCall` 和 `ToolResult`。
5. 实现 UTF-8 单行 JSON 追加、`flush()`、`fsync()` 和写成功后的内存状态推进。
6. 用原子独占创建实现跨平台单写入者锁，并正确释放正常、异常和取消路径的资源。
7. 按平台定位用户数据目录，用 `CODING_AGENT_DATA_DIR` 隔离测试和便携运行。
8. 恢复当前工作区最近修改且最后正常完成的会话，并拒绝失败、取消和未完成 Run。
9. 用两个独立操作系统进程证明恢复真实发生，而不是在同一进程里重新打开文件自娱自乐。

## 前置知识

你需要已经完成第 1–11 章，并能读懂：

- `Message`、`ModelRequest`、`ModelResponse` 和 `ToolCall` 的职责。
- `ToolResult.is_error`、`ToolResult.final_answer` 与 tool 结果消息。
- 第 11 章八类 `AgentEvent`、`run_id`、`turn_id` 和运行内 `sequence`。
- `Agent.run()` 的异步取消、失败终态和事件发布顺序。
- CLI 中 `with`、`async with` 与 `asyncio.run()` 的资源生命周期。

本章只使用 Python 标准库实现存储与锁，不新增运行依赖，不引入 SQLite、文件锁库或 Agent 框架。

## 故障或需求演示：进程一退出，Agent 就失忆

此前的调用方式如下：

```python
result = await agent.run("修复配置解析")
print(result.answer)
```

第一次进程可能完成了这些工作：

1. 用户要求修复配置解析。
2. 模型读取源码并指出边界条件。
3. 工具返回测试结果。
4. 模型给出最终回答。
5. 进程退出。

第二次进程收到“继续处理刚才的问题”时，却只构造出：

```text
system
user: 继续处理刚才的问题
```

“刚才”存在于人的记忆里，不存在于新进程的 `ModelRequest` 中。即使我们在终端保存了最终回答，也仍然丢失工具参数、tool 消息、空响应反馈和运行边界。

一种快速办法是 pickle 整个 Python 对象：

```python
# 不采用：格式与类版本、Python 环境和反序列化信任边界紧紧绑在一起。
pickle.dump(messages, stream)
```

它不适合作为本书的长期会话格式：记录难以审查，结构演进缺少显式版本，加载不可信 pickle 还可能执行任意代码。我们需要的是可逐行阅读、可显式校验、可逐步演进的数据格式。

## 原理一：事实来源与模型视图不是同一张表

本章把三类记录放进同一个 JSONL 文件：

| 记录 | 回答的问题 | 是否进入恢复后的模型上下文 |
| --- | --- | --- |
| `session_header` | 这是哪个会话、属于哪个工作区、使用什么格式版本 | 否 |
| `message` | 下一次模型调用应该看到哪条 user／assistant／tool 消息 | 是 |
| 八类运行事件 | Run 如何开始、推进、失败、取消或完成 | 否 |

运行事件与消息相关，却不能互相替代。`ModelResponseReceived` 保存完整响应，适合审计模型当时返回了什么；assistant `message` 保存模型协议所需的消息形状。`RunCompleted` 表示运行已经结束，却不一定等价于一条 assistant 最终回答——终止工具也可以产生完成事件。

![JSONL 只追加与进程重启后的新 Run](../assets/images/chapter-12/jsonl-append-resume.svg)

*图 12-1　旧行只追加、不重写。重启后只加载 message，再为新提示生成新的 Run／Turn。*

恢复时，当前 system 提示会根据当前环境重新生成：

```text
新 system
历史 user
历史 assistant
历史 tool
……
新 user
```

旧 system 不持久化，也不会在恢复时重复注入。这样既能调整当前环境说明，又不会让历史里堆叠多份系统提示。

!!! tip "JSONL 的价值是可审查，不是“看起来像日志”"
    每行都是一个完整 JSON 对象，因此可以用普通文本工具查看，用标准 JSON 解析器逐行处理，也可以在测试中精确修改临时副本制造损坏。真正让它可靠的不是扩展名，而是显式字段、版本检查和追加顺序。

## 原理二：断点不是时间倒流

“恢复会话”至少有两种含义：

1. **恢复上下文**：加载已经保存的消息，然后提交一个新提示。
2. **恢复执行**：从中断的模型请求或工具调用继续跑，好像进程没有退出。

本章只实现第一种。一个 Run 最后必须是 `run_completed`，才允许下一次自动恢复：

| 最后状态 | `--resume` 行为 |
| --- | --- |
| 只有版本头，还没有 Run | 允许恢复空会话 |
| 最后一个 Run 为 `run_completed` | 加载消息，创建新 Run／Turn |
| 最后一个 Run 为 `run_failed` | 抛出 `SessionRecoveryError` |
| 最后一个 Run 为 `run_cancelled` | 抛出 `SessionRecoveryError` |
| Run 已启动但没有终态 | 抛出 `SessionRecoveryError` |

恢复后不复用旧 `run_id` 或 `turn_id`。旧 ID 继续标识旧事实，新 ID 标识这次新提示产生的执行。

这不是保守地少写几行代码，而是在明确副作用边界。若进程在“删除文件”工具已经执行、结果尚未落盘时崩溃，自动重放可能再次删除或修改其他状态。第 16 章才会系统讨论崩溃诊断与副作用不重放；本章遇到不确定边界就直接拒绝。

## 实现一：版本化 JSONL 信封

新建 `src/coding_agent/session_records.py`，先定义版本和不可变信封：

```python
FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True)
class SessionRecord:
    format_version: int
    session_id: str
    event_id: str
    parent_id: str | None
    run_id: str | None
    turn_id: str | None
    timestamp: str
    kind: str
    payload: dict[str, Any]
```

每条记录都具有同一组外层字段：

```text
format_version: 1
session_id: 当前会话 ID
event_id: 当前记录的唯一 ID
parent_id: 上一条记录的 event_id；版本头为 null
run_id / turn_id: 所属运行与回合；版本头为 null
timestamp: ISO 8601 UTC 时间
kind: 记录类型
payload: 具体 JSON 对象
```

版本头示例：

```json
{"format_version":1,"session_id":"session-1","event_id":"event-1","parent_id":null,"run_id":null,"turn_id":null,"timestamp":"2026-12-04T12:00:00+00:00","kind":"session_header","payload":{"workspace":"/tmp/project"}}
```

用户消息示例：

```json
{"format_version":1,"session_id":"session-1","event_id":"event-2","parent_id":"event-1","run_id":"run-1","turn_id":"turn-1","timestamp":"2026-12-04T12:00:01+00:00","kind":"message","payload":{"role":"user","content":"继续修复","tool_calls":[],"tool_call_id":null}}
```

`SessionRecord.__post_init__()` 拒绝空 ID、空类型、非整数版本和非字典 payload。这里使用 `type(value) is not int` 检查版本和运行序号，是因为 Python 的 `bool` 是 `int` 子类；不能把 `true` 当成版本 1 或序号 1。

JSON 输出固定为单行 UTF-8 友好的形式：

```python
def record_to_json(record: SessionRecord) -> str:
    return json.dumps(
        {
            "format_version": record.format_version,
            "session_id": record.session_id,
            "event_id": record.event_id,
            "parent_id": record.parent_id,
            "run_id": record.run_id,
            "turn_id": record.turn_id,
            "timestamp": record.timestamp,
            "kind": record.kind,
            "payload": record.payload,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
```

`ensure_ascii=False` 保留可读中文，`separators=(",", ":")` 避免无意义空格，`allow_nan=False` 阻止 NaN 这类非标准 JSON 数值。真正的文件写入由 Writer 负责，本函数只返回不含换行符的字符串。

`record_from_json()` 做反向校验：JSON 顶层必须是对象，版本必须是当前支持的 1，信封字段必须完整。未知版本抛出 `SessionFormatError`，本章不自动迁移，也不假装能够读懂未来格式。

!!! note "parent_id 现在只构成一条链"
    版本头的 `parent_id = null`，之后每一行都指向紧邻的上一行。加载器会检查这个线性关系，但本章没有活动叶、树索引、分叉或分支切换 API。不要把第 13 章的语义提前塞进本章字段。

## 实现二：显式序列化消息、响应和工具结果

Python 数据类与 JSON 类型并非一一对应：

| Python | JSON |
| --- | --- |
| `tuple[ToolCall, ...]` | 对象数组 |
| `None` | `null` |
| `Usage` | 包含两个 token 字段的对象 |
| `ToolResult` | 包含 `content`、`is_error`、`final_answer` 的对象 |

消息编码明确列出所有字段：

```python
def encode_message(message: Message) -> dict[str, Any]:
    return {
        "role": message.role,
        "content": message.content,
        "tool_calls": [_encode_call(call) for call in message.tool_calls],
        "tool_call_id": message.tool_call_id,
    }
```

读取时把调用数组恢复为 tuple，并重新经过 `Message` 和 `ToolCall` 自身校验。这样恢复结果仍然是领域对象，而不是到处传递无类型字典。

完整响应必须保留：

```python
def _encode_response(response: ModelResponse) -> dict[str, Any]:
    return {
        "content": response.content,
        "model": response.model,
        "stop_reason": response.stop_reason,
        "usage": None
        if response.usage is None
        else {
            "prompt_tokens": response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
        },
        "tool_calls": [_encode_call(call) for call in response.tool_calls],
    }
```

工具结果不能只保存 `content`。`is_error` 决定这一步是否失败，`final_answer` 决定它是否是终止结果；丢掉其中任何一个，审计时都会改变事实。

八类事件使用 `event_to_payload()` 和 `event_from_record()` 显式分派。这里不使用 `dataclasses.asdict()` 猜结构，也不使用 pickle。新增事件时，编译期和测试都应该迫使作者决定它的持久格式，而不是悄悄得到一份碰巧能 JSON 化的字典。

## 实现三：只追加 Writer 与线性父链

新建 `src/coding_agent/sessions.py`。`SessionWriter` 保存以下内存状态：

- `_records`：已经确认写入的记录。
- `_messages`：已经确认写入的消息。
- `_parent_id`：下一条记录应该指向的末行 ID。
- `_closed`：Writer 是否已经关闭。
- `_lock`：当前 Writer 持有的锁。

共同追加路径很短，但顺序不能交换：

```python
def _append(self, record: SessionRecord) -> None:
    if self._closed:
        raise SessionError("会话 Writer 已关闭")
    line = record_to_json(record) + "\n"
    with self.path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
    self._records.append(record)
    self._parent_id = record.event_id
```

只有写入、刷新和 `fsync()` 都成功后，才推进内存记录和父链。若磁盘写入失败，异常原样传播，Writer 不自动重试；内存仍指向最后确认成功的记录。

`append_message()` 在 `_append()` 成功后才把消息加入 `_messages`；`append_event()` 则从事件对象取得 `run_id` 和 `turn_id`。两个入口共享同一个父链，所以消息和事件在文件中保持真实交错顺序。

一个直接回答的 Run 会形成：

```text
E run_started
M user(task)
E step_started
M assistant(response)
E model_response_received
E run_completed
```

若模型发起工具调用，则还会出现：

```text
E tool_call_started
M tool(result)
E tool_result_received
```

若模型返回空响应，Agent 追加的内部 user 反馈也是一条独立 `message`。这项细节很重要：只保存八类事件再投影消息，很容易把这条反馈漏掉，恢复后的下一步模型请求就与原运行不一致。

!!! warning "flush + fsync 不等于解决了所有崩溃"
    `flush()` 把 Python 缓冲区交给操作系统，`os.fsync()` 请求把文件数据同步到存储设备。但本章没有证明目录项在所有文件系统上的崩溃持久性，也没有实现损坏末行修复。写失败后可能留下部分行，所以调用者必须立即中止运行，而不是重试追加。

## 实现四：用户数据目录与单写入者锁

会话默认不放进项目仓库。`user_data_dir()` 按平台选择位置：

| 平台 | 默认数据目录 |
| --- | --- |
| Windows | `%LOCALAPPDATA%/coding-agent`；未设置时回退到用户目录下的 `AppData/Local` |
| macOS | `~/Library/Application Support/coding-agent` |
| Linux | `$XDG_DATA_HOME/coding-agent`；未设置时为 `~/.local/share/coding-agent` |

统一覆盖项：

```bash
CODING_AGENT_DATA_DIR=/path/to/portable-data
```

实际文件布局：

```text
<data-dir>/sessions/<session-id>.jsonl
<data-dir>/sessions/<session-id>.jsonl.lock
```

锁通过 `open("x")` 原子独占创建：

```python
try:
    with self.path.open("x", encoding="utf-8") as stream:
        stream.write(f"pid={os.getpid()}\n")
except FileExistsError as exc:
    raise SessionLockError(f"会话已有写入者或遗留锁: {self.path}") from exc
```

第二个 Writer 不会因为“看起来没有人在写”就覆盖锁。锁中的 PID 只用于诊断，不是进程存活证明；本章不自动删除遗留锁，因为无法安全判断它属于活跃进程还是崩溃残留。

![会话写锁与自动恢复边界](../assets/images/chapter-12/session-lock-boundary.svg)

*图 12-2　同一 JSONL 同时只有一个 Writer；自动恢复还要求最后一个 Run 正常完成。*

`close()` 幂等释放自己持有的锁。CLI 把 `with session:` 放在 `async with client:` 外层，因此正常返回、模型异常、存储异常和取消都能走完关闭路径。

所有测试都由自动 fixture 把 `CODING_AGENT_DATA_DIR` 指向测试临时目录。即使某个 CLI 测试忘记显式创建 Store，也不会误写开发者真实会话。

## 实现五：严格加载、最近会话与稳定边界

`JsonlSessionStore.create()` 的顺序是：

1. 解析并保存当前工作区。
2. 创建 sessions 目录。
3. 生成 session ID 和 JSONL 路径。
4. 获取相邻锁文件。
5. 用 `"x"` 创建 JSONL，拒绝覆盖同名文件。
6. 写入并同步版本头；失败则释放刚获取的锁。

`resume_latest()` 则先枚举 `.jsonl`，读取版本头，只保留 `Path(header.workspace).resolve()` 等于当前工作区的文件，再按以下键选择最大项：

```python
(path.stat().st_mtime_ns, header.session_id)
```

纳秒修改时间相同的时候，以 session ID 作为确定性 tie-break。mtime 只用于发现“最近”候选，不被当作运行是否完成的事实；真正的事实仍在记录内容里。

选定候选后先获取锁，再完整加载。加载器检查：

- 首行必须是版本头，版本头 `parent_id` 必须为 `null`。
- 所有行的 session ID 一致，`event_id` 不重复。
- 每行 `parent_id` 等于前一行的 `event_id`。
- 非版本头必须包含 `run_id` 和 `turn_id`。
- 消息必须能通过显式消息解码，运行事件必须能通过事件解码。
- 不得出现嵌套 Run，终态必须匹配当前活动 Run。
- 最后不能是失败、取消或未完成 Run。

完整加载放在 `try / except BaseException` 中，失败先释放刚获取的锁，再裸 `raise` 保留原异常。格式损坏和恢复边界不满足都不会留下一个新锁。

## 实现六：用窄接口接入 Agent

Agent 不依赖具体文件路径，只依赖 `SessionSink`：

```python
class SessionSink(Protocol):
    @property
    def messages(self) -> tuple[Message, ...]: ...

    def append_message(
        self, message: Message, *, run_id: str, turn_id: str
    ) -> None: ...

    def append_event(self, event: AgentEvent) -> None: ...
```

构造器尾部增加可选参数：

```python
session: SessionSink | None = None
```

不传 session 时，Agent 保持原来的纯内存行为。传入时，每次 `run()` 仍生成新 ID，并在 system 之后展开历史：

```python
history = [] if self._session is None else list(self._session.messages)
messages = [
    Message(
        role="system",
        content=_SYSTEM_PROMPT.format(environment=self._environment),
    ),
    *history,
]
```

统一的消息追加助手同时维护内存与持久记录：

```python
def append_message(message: Message) -> None:
    nonlocal publication_failed
    messages.append(message)
    if self._session is None:
        return
    try:
        self._session.append_message(message, run_id=run_id, turn_id=turn_id)
    except BaseException:
        publication_failed = True
        raise
```

`publish()` 先写 session，再广播 Dispatcher：

```python
if self._session is not None:
    self._session.append_event(event)
if self._events is not None:
    self._events.emit(event)
```

同步持久化或监听器失败都会设置 `publication_failed` 并原样传播。外层不会把这类失败再次包装成伪造的 `RunFailed` 或 `RunCancelled`。普通 Core 失败与主动取消仍沿用第 10–11 章的终语义。

## 实现七：CLI 默认新会话，显式恢复最近会话

每次 CLI 调用默认创建新会话：

```bash
uv run coding-agent --prompt "分析当前仓库"
```

显式恢复当前工作区最近修改且正常完成的会话：

```bash
uv run coding-agent --prompt "继续上一个任务" --resume
```

`--prompt` 仍然必需。本章没有增加指定 session ID、会话列表、重命名、导出、删除或分支切换参数。

CLI 先校验 prompt 和模型配置，再创建 Writer，避免缺少 API Key 时留下空会话。随后：

```python
root = Path.cwd().resolve()
store = JsonlSessionStore(user_data_dir())
session = store.resume_latest(root) if args.resume else store.create(root)
with session:
    # 构造工具、异步客户端和 Agent。
    ...
```

成功时 stdout 仍然只有最终回答；session ID、文件路径和诊断不会混入 stdout。没有匹配会话、锁冲突、格式损坏和恢复边界错误都通过现有 `AgentError` 分类进入 stderr 和非零退出码。

!!! warning "会话文件可能包含敏感信息"
    提示词、代码、文件内容、工具参数、命令输出和绝对工作区路径都会进入会话，且没有脱敏。程序不会主动把 API Key 写入记录，但如果你把秘密粘贴进提示或工具输出，它同样会被保存。不要直接公开 JSONL，不要把真实会话目录提交到仓库。

## 测试：从 round-trip 到真实进程边界

本章按行为分层验证。

### 1. 编解码测试

`tests/unit/test_session_records.py` 覆盖：

- 版本头单行 JSON、中文内容和版本号。
- user、带工具调用的 assistant、带调用 ID 的 tool 消息 round-trip。
- 完整响应、Usage、ToolCall、ToolResult 和八类事件 round-trip。
- `None` usage、`None` 取消 Step。
- 未知版本、未知事件、非对象 payload、空信封字段和布尔序号。

本机目标测试结果：**18 项通过**。

### 2. Writer、锁与恢复边界测试

`tests/unit/test_sessions.py` 覆盖平台目录、环境覆盖、UTF-8 追加、父链、header-only 会话、第二 Writer 拒绝、幂等关闭、工作区隔离、mtime tie-break、损坏父链、失败／取消／未完成 Run，以及写失败不推进内存父链。

记录与存储目标测试合计：**29 项通过**。测试过程中还实际发现并修复了一个顺序问题：关闭后的 Writer 必须先报告“已关闭”，不能先消耗下一个 ID 才失败。

### 3. Agent 与事件回归

新增测试验证两次 Run 的历史恢复、新 Run ID、空响应反馈、消息与事件同时落盘，以及 Session 异常不被重新标记为运行失败。

Agent、事件和存储目标回归：**53 项通过**。不传 session 的既有直接回答、finish、取消、监听器异常和多消费者测试继续保留。

### 4. CLI 生命周期

`tests/unit/test_cli.py` 验证：

- 第一次调用创建会话，第二次 `--resume` 恢复历史。
- 默认两次调用创建两个不同会话。
- 成功 stdout 只有最终回答。
- 无匹配会话返回 1，且不泄露测试 API Key。
- 最后失败的会话拒绝恢复，第二次模型不会被构造。
- 配置错误不创建空会话。
- 运行异常和 Ctrl+C 后没有 `.jsonl.lock` 遗留。

完整 CLI 与跨进程场景测试：**24 项通过**。

### 5. 两个独立操作系统进程

`tests/scenarios/test_session_resume.py` 不把“同进程关闭再打开”冒充进程恢复。父测试执行两次：

```python
subprocess.run([sys.executable, "-c", PROGRAM, ...], ...)
```

第一个进程创建会话并正常完成；第二个进程以 `--resume` 对应的 Store 路径加载它。第二个模型实际收到的角色为：

```text
system → user → assistant → user
```

内容依次包含第一任务、第一回答和第二任务。sessions 目录只有一个 JSONL，两个进程退出后没有锁文件。该场景本机 **1 项通过**。

### 6. 当前完整检查点

截至本章实施记录：

- 默认全量：**250 项通过、7 项跳过**。
- 离线筛选：**250 项通过、5 项跳过、2 项取消选择**。
- 5 项 Workspace 跳过均因当前 Windows 用户没有创建符号链接的权限；默认全量另外跳过 2 项真实模型测试。
- 全仓 `ruff check .` 与 `ruff format --check .` 均已通过。
- 模块入口 `python -m coding_agent --help` 已通过，帮助包含 `--resume`，没有分叉或指定 session ID 参数。
- 书籍构建报告 **No issues found**；本章 HTML 和两张 SVG 均存在，两张 SVG 均通过 XML 解析。
- 本机 console 入口仍被既有 `.pth` GBK 解码问题阻断，**未验证**。
- 实现提交 `1f6d008` 的 CI 运行 `47345357447` 已通过，Ubuntu 和 Windows 的 console／module 入口、Ruff、离线测试和书籍构建全部成功。
- Publish book 运行 `47345357467` 的构建与 Pages 部署均成功，线上本章正文和两张 SVG 已核对。
- 真实模型：**未验证**。

本机既有 `.pth` GBK 解码问题会阻断普通 `uv run` 入口，因此上述 pytest、Ruff、模块入口和书籍构建使用项目既定的 `python -S -m ...` 与显式 `PYTHONPATH` 替代命令执行；没有修复无关环境。

## 对照实验：观察拒绝，而不是绕过拒绝

### 实验一：第二个 Writer

在临时目录创建 Writer，保持它存活，再尝试 `resume_latest()`：

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from coding_agent.sessions import JsonlSessionStore

with TemporaryDirectory() as temporary:
    root = Path(temporary)
    store = JsonlSessionStore(root / "data")
    writer = store.create(root)
    try:
        store.resume_latest(root)  # 应抛出 SessionLockError。
    finally:
        writer.close()

    with store.resume_latest(root) as restored:
        assert restored.messages == ()
```

第二个 Writer 被拒绝；第一个关闭后，空会话可以恢复。不要把实验指向真实用户目录。

### 实验二：未完成 Run

在一个临时 JSONL 副本中删除最后的 `run_completed` 行，保留此前的 `run_started`，再调用 `resume_latest()`。加载器应抛出包含“未完成”的 `SessionRecoveryError`，而不是重放消息中的工具调用。

实验只操作临时副本。原始会话的正常读写路径没有重写、排序后回写或自动修复功能。

## 常见错误

1. **把事件直接塞进 `ModelRequest.messages`**：事件用于事实审计，消息用于模型协议，二者不能混用。
2. **恢复时重复 system**：旧 system 不持久化，每次按当前环境重新生成。
3. **只保存最终回答**：工具结果和空响应反馈都会丢失，下一次模型请求不再是同一份上下文。
4. **用覆盖写“更新”会话**：本章原始 JSONL 只追加，正常路径不重写旧行。
5. **先推进 parent，再写文件**：写失败会让内存指向并不存在的已确认记录。
6. **静默跳过损坏记录**：未知版本、重复 ID 和断裂父链必须明确报错。
7. **根据 PID 自动清锁**：PID 可能复用，遗留锁不能靠猜测处理。
8. **把恢复理解为工具续跑**：本章只从正常完成边界开启新 Run，不自动重放副作用。
9. **把会话当成脱敏日志**：会话可能包含代码、路径和秘密，不应直接公开。
10. **在测试里写真实用户目录**：所有测试都必须使用临时目录或 `CODING_AGENT_DATA_DIR` 隔离。

## 练习

1. **只读统计器**：写一个脚本逐行读取 JSONL，统计 message 与每类 event 数量。不要调用 Store 的写接口，不要修改文件。
2. **便携目录测试**：为 `CODING_AGENT_DATA_DIR` 设计一个 Windows／Linux／macOS 都能运行的测试，断言 Store 的文件全部位于覆盖目录。
3. **发现与事实**：思考为什么 mtime 适合选择“最近候选”，却不能证明最后 Run 正常完成。如果用户手工 `touch` 一个旧会话，会发生什么？
4. **消息完整性**：在 Fake Model 中连续制造空响应、工具调用和最终回答，列出恢复后的所有消息角色，解释每一条来自哪里。
5. **故障边界**：让 `os.fsync()` 在临时测试中抛出异常，观察运行是否立即停止、内存父链是否保持不变、Writer 是否仍能关闭。

## 开源源码阅读

以下链接固定到具体提交。这里区分参考项目的事实、源码观察和本书自己的最小决策，不宣称格式兼容。

### Pi：版本化、只追加与会话树

- [Pi session-manager.ts](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/session-manager.ts)
- [Pi session-format.md](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/docs/session-format.md)

该版本的 `CURRENT_SESSION_VERSION = 3`，header 包含版本、ID、timestamp 和 cwd；消息 entry 具有 id、parentId 和 timestamp。SessionManager 以 append-only tree 构建活动分支，并支持压缩与 ContextEdit。

本书本章只借鉴**定版、只追加和消息记录**。我们暂不复制树、自动迁移、压缩或扩展事件类型；当前 `parent_id` 只校验线性链。

### Kimi Code：按工作目录继续最近会话

- [Kimi Code sessions 指南](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/docs/en/guides/sessions.md)

该版本文档将会话放在 `$KIMI_CODE_HOME/sessions/`，按工作目录分组，并区分 `state.json` 元数据与 `agents/*/wire.jsonl` 事件流；`--continue` 恢复当前目录最近会话。

本书采用**工作区筛选和显式继续**的交互思想，但不复制它的目录结构、请求 trace、fork 或导入导出。本章用单个 JSONL 同时保存消息和运行事件，并新增最小写锁；这是本书自己的设计，不是与 Pi 或 Kimi Code 兼容的格式。

## 本章小结

现在，Agent 已具备以下能力：

- [x] 首行 `format_version = 1`，所有记录有唯一 `event_id`。
- [x] `parent_id` 构成可校验的线性追加链。
- [x] 完整消息、Usage、ToolCall、ToolResult 和八类运行事件显式 round-trip。
- [x] 原始 JSONL 以 UTF-8 单行对象追加，写成功后才推进内存状态。
- [x] 同一会话第二个 Writer 被锁拒绝，正常、异常和取消路径释放锁。
- [x] 会话位于平台用户数据目录，并支持便携目录覆盖。
- [x] 只恢复当前工作区最近修改且最后正常完成的会话。
- [x] 恢复消息而不是重放旧工具，新提示使用新 Run／Turn。
- [x] 空响应内部反馈也能跨进程恢复。
- [x] CLI 默认新会话，`--resume` 显式恢复，stdout 契约不变。
- [x] CI 和 GitHub Pages 已验证：Ubuntu／Windows CI 通过，线上正文和两张 SVG 已核对。
- [ ] 真实模型：本章尚未验证。
- [ ] 会话树、分叉、统一权限、Executor 多后端和崩溃副作用恢复：留给第 13–16 章。

下一章才会把线性历史扩展成会话树。届时可以讨论活动分支与历史分叉，但仍必须保留本章已经建立的原始记录不可改写原则。
