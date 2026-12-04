# 第 13 章：会话树、分叉与分支切换

> **本章主线**：第 12 章的 JSONL 能跨进程恢复一条线性历史，但一次回答之后，我们往往想回到某个中间节点，尝试另一种方案，同时保留原来的路线。本章把线性父链升级为同一文件内的只追加会话树：从任意历史内容节点分叉，切换到已有内容叶，并只把活动路径上的消息交给模型。

本章不会实现交互式分支浏览器、上下文压缩、自动崩溃续跑或工作区回滚。我们只解决一个问题：**保留所有历史路线，同时明确下一次模型调用应该看到哪一条。**

!!! note "本章地图"
    **线性历史不能重来 → parent_id 构树 → 活动节点与内容叶 → 活动路径消息投影 → branch_selected 导航事实 → 两阶段只追加 → fork／switch → 跨进程分支隔离**

**本章关键词**：会话树、内容节点、内容叶、活动路径、消息投影、`branch_selected`、只追加、`SessionTree`、`--fork`、`--switch`。

## 学习目标

完成本章后，你将能够：

1. 用 `parent_id` 在同一个 JSONL 中表示多分支历史，而不是复制整个会话文件。
2. 区分原始记录顺序、内容树、活动路径和模型消息视图。
3. 解释为什么物理最后一行不一定是当前活动叶，为什么全文件消息不能直接作为上下文。
4. 从任意已存在的内容节点 fork，并只允许 switch 到已有内容叶。
5. 用 `branch_selected` 持久化导航事实，同时让它远离内容树和模型消息。
6. 在写盘前校验记录，在 `flush()`／`fsync()` 成功后提交内存树，保持只追加与失败边界。
7. 从旧 Run 中间分叉后开启全新 Run，不把新 `RunStarted` 误判为嵌套运行。
8. 用真实独立进程证明分叉与切换后的消息隔离、原始字节前缀和锁释放。

## 前置知识

你需要已经完成第 1–12 章，并能读懂：

- `SessionRecord` 的版本化信封、唯一 `event_id`、`parent_id` 和显式 JSON 编解码。
- `message` 与八类运行事件的职责差异。
- `SessionSink.messages`、`SessionWriter`、只追加写入和单写入者锁。
- `Agent.run()` 如何恢复历史，再为新提示创建新的 Run／Turn。
- 普通 `--resume` 为什么拒绝失败、取消和未完成 Run。

本章仍然只使用 Python 标准库实现树索引与存储，不新增数据库、文件格式兼容层或 Agent 框架。

## 故障或需求演示：想换一种方案，又不想丢掉旧路线

假设 Agent 已经完成一轮任务：

```text
用户：为配置解析增加默认值
助手：方案 A，修改 load_config()
运行：正常完成
```

你事后发现，方案 A 会让旧配置文件的行为发生变化，于是想回到最初的问题，让 Agent 改试“在调用层补默认值”的方案 B。

线性存储只有两种都不够好的做法：

1. **直接接着写**：方案 A 仍在上下文里，模型可能沿旧思路继续，难以得到真正独立的对照。
2. **复制整个文件再改写**：得到多份难以关联的会话副本，旧记录还被覆盖，失去统一审计历史。

我们真正需要的是：

```text
                    ┌─ 方案 A → 正常完成
最初用户任务 ───────┤
                    └─ 方案 B → 新的回答
```

两条路线都属于同一个会话；下一次调用只选择其中一条。

## 原理一：记录流、内容树与活动路径是三种视图

原始 JSONL 仍然是按写入先后排列的记录流。树不是把文件改成缩进文本，而是由内容记录之间的 `parent_id` 关系推导出来。

本章把记录分为三类：

| 记录 | 在内容树中 | 在活动路径中 | 进入模型消息 |
| --- | --- | --- | --- |
| `session_header` | 唯一根锚点 | 否 | 否 |
| `message` 与八类运行事件 | 是，称为内容节点 | 仅当前祖先链 | 仅其中的 `message` |
| `branch_selected` | 否，仅是导航元数据 | 否 | 否 |

活动路径的计算很直接：从当前活动节点沿 `parent_id` 回溯到版本头，再反转。随后只投影路径中的 `message`：

```python
messages = tuple(
    decode_message(item.payload) for item in active_path if item.kind == "message"
)
```

因此，旁支仍在磁盘和树索引中，却不会出现在 `ModelRequest.messages`。运行事件也仍只用于审计，不会因为处在活动路径上就混进模型协议。

![会话树、活动路径与消息投影](../assets/images/chapter-13/session-tree-active-path.svg)

*图 13-1　活动路径由当前内容节点回溯得到；选择元数据只改变导航，不成为内容节点或模型消息。*

### 内容叶不等于物理末行

**内容叶**是没有内容子节点的内容节点。选择元数据不算子节点，所以一次选择不会让旧叶突然变成非叶。

物理最后一行也可能只是 `branch_selected`。它有自己的 `event_id`，但下一条普通内容记录的父节点是选择目标，不是这条选择记录。不能再用“上一行 ID”推断“下一条内容父节点”。

!!! note "旧线性文件无需迁移"
    第 12 章的文件只有版本头和内容记录，没有 `branch_selected`。它天然就是一棵每个节点最多一个子节点的树，`FORMAT_VERSION = 1` 保持不变，加载时不需要重写 header 或插入导航记录。

## 原理二：选择也是事实，但不是工作内容

分叉和切换都不能改写旧记录。本章新增唯一一种记录类型：

```json
{"format_version":1,"session_id":"session-1","event_id":"selection-1","parent_id":"run-1-completed","run_id":null,"turn_id":null,"timestamp":"2026-12-05T12:00:00+00:00","kind":"branch_selected","payload":{"target_event_id":"first-user-message","reason":"fork"}}
```

字段语义固定为：

- `parent_id`：选择发生时的活动内容节点。
- `payload.target_event_id`：选择后的活动内容节点。
- `payload.reason`：严格为 `fork` 或 `switch`。
- `run_id` 与 `turn_id`：必须为 `null`，因为选择本身不属于某个 Agent Run。

选择记录与所有原始记录一起参与 `event_id` 唯一性检查，但不加入内容节点索引。加载时还会检查选择来源是否等于当时活动节点，防止伪造一条“从未知位置跳过来”的历史。

!!! tip "把导航留在原始历史里，才有可审计性"
    如果只把当前叶 ID 写进另一个可变状态文件，就无法仅凭 JSONL 解释用户何时从哪条路线离开、又选择了哪里。追加选择事实后，活动路径可以完整重放计算，而旧内容字节始终不变。

### fork 与 switch 为什么规则不同

| 操作 | 合法目标 | 用途 |
| --- | --- | --- |
| `fork` | 任意版本头之后的内容节点，包括非叶和 Run 中间节点 | 从历史位置长出新路线 |
| `switch` | 已有内容叶 | 回到已经存在的路线末端继续 |

fork 允许非叶，因为“从共同祖先尝试另一种方案”正是本章的核心。switch 要求内容叶，是为了避免把“切换”变成一次没有明确命名的隐式分叉；若目标是中间节点，应明确使用 fork。

版本头、选择记录和未知 ID 都不是合法内容目标。switch 到非叶、目标不存在或结构损坏都有不同错误分类，不会静默选择其他节点。

## 原理三：分叉不是时间倒流

分支切换只改变**下一次模型请求看到的历史**。它不会：

- 回滚工作区文件或 Git 提交；
- 撤销旧命令产生的副作用；
- 重放旧工具调用；
- 续跑旧模型请求；
- 复用旧 `run_id` 或 `turn_id`。

假设旧分支已经修改 `config.py`，从新分支开始时文件仍保持当前状态。模型看到的是另一条消息路线，但操作环境没有回到过去。

!!! warning "对话可分叉，副作用不会自动分叉"
    如果任务涉及文件、Shell、网络或外部服务，分支选择不代表事务回滚。第 16 章才会继续讨论崩溃恢复与副作用不重放；本章不会用“恢复上下文”冒充“恢复整个世界”。

普通 `--resume` 的保守边界也保持不变：活动路径最后为失败、取消或未完成 Run 时仍拒绝自动恢复。显式 fork／switch 可以离开异常活动路径，选择一段明确历史后开启新 Run，但这不是自动崩溃修复。

## 实现一：SessionTree 维护索引与活动投影

新建 `src/coding_agent/session_tree.py`。核心状态包括：

```python
self._seen_ids: set[str] = set()
self._nodes: dict[str, SessionRecord] = {}
self._children: dict[str, list[str]] = {}
self._header: SessionRecord | None = None
self._active_event_id: str | None = None
self._active_path: tuple[SessionRecord, ...] = ()
self._messages: tuple[Message, ...] = ()
self._run_reset_index: int | None = None
```

这里有意分开两个集合并：

- `_seen_ids` 包含版本头、内容节点和选择元数据，用于全局 ID 唯一性。
- `_nodes` 只包含版本头与内容节点，用于路径回溯和目标选择。
- `_children` 只记录内容父子关系，选择元数据不会让旧叶变成非叶。

### 路径回溯必须防环

```python
def path_to(self, event_id: str) -> tuple[SessionRecord, ...]:
    target = self.require_fork_target(event_id)
    path: list[SessionRecord] = []
    visited: set[str] = set()
    current: SessionRecord | None = target
    while current is not None and current.kind != "session_header":
        if current.event_id in visited:
            raise SessionFormatError("会话 parent_id 存在环")
        visited.add(current.event_id)
        path.append(current)
        current = (
            None if current.parent_id is None else self._nodes.get(current.parent_id)
        )
    if current is None or current.kind != "session_header":
        raise SessionFormatError("会话内容路径没有唯一版本头根")
    path.reverse()
    return tuple(path)
```

不能相信“文件通常是自己写的”就跳过校验。手工编辑、崩溃截断和工具缺陷都可能产生重复 ID、缺失父节点、多个根或环；加载器必须明确拒绝，而不是猜一个能用的子图。

### 普通追加与选择提交走不同路径

普通内容提交时：

```python
self._nodes[record.event_id] = record
self._children.setdefault(record.parent_id, []).append(record.event_id)
self._active_event_id = record.event_id
self._active_path += (record,)
if record.kind == "message":
    self._messages += (decode_message(record.payload),)
```

选择提交时则不修改 `_nodes` 和 `_children`，只切换活动节点并重建投影：

```python
target_id = record.payload["target_event_id"]
self._active_event_id = target_id
self._active_path = self.path_to(target_id)
self._messages = tuple(
    decode_message(item.payload) for item in self._active_path if item.kind == "message"
)
self._run_reset_index = len(self._active_path)
```

追加普通记录可以复用当前路径做 O(1) 扩展；选择发生时再回溯目标路径。没有必要每次追加都扫描全文件，更不能把全文件 message 简单串成历史。

## 实现二：从 Run 中间分叉，需要明确的新 Run 边界

实施过程中出现一个值得单独说明的边界：第 12 章的恢复校验会拒绝嵌套 Run，但若用户从旧 Run 中间的 user message 分叉，新活动路径可能变成：

```text
旧 RunStarted
旧 user message
新 RunStarted
新 user message
……
新 RunCompleted
```

从整条路径看有两个 `RunStarted`，但它们并不表示同一个运行里又启动了一个运行。选择点之前的旧 Run 已被显式离开，选择点之后允许第一个新 Run 替换它。

`SessionTree` 因此在每次选择时记录：

```python
self._run_reset_index = len(self._active_path)
```

普通恢复只在这个位置之后接受一次 Run 重置：

```python
starts_after_selection = run_reset_index is not None and index >= run_reset_index
if active_run is not None and not starts_after_selection:
    raise SessionFormatError("会话包含嵌套 Run")
active_run = event.run_id
if starts_after_selection:
    run_reset_index = None
```

一旦接受第一个新 `RunStarted`，重置机会立即消费；后续嵌套 Run 仍然拒绝。若没有发生选择，`run_reset_index` 为 `None`，第 12 章的嵌套检查完全不变。

这项规则只允许**选择后的新运行边界**，不会把旧 Run 标记为完成，也不会补写伪造终态。

## 实现三：严格校验与两阶段追加

`SessionWriter` 不再分别维护 `_messages` 和线性 `_parent_id`，而是委托给 `SessionTree`：

```python
@property
def active_event_id(self) -> str:
    return self._tree.active_event_id


@property
def messages(self) -> tuple[Message, ...]:
    return self._tree.messages
```

所有普通消息、运行事件和选择记录共用一条追加路径：

```python
def _append(self, record: SessionRecord) -> None:
    if self._closed:
        raise SessionError("会话 Writer 已关闭")
    self._tree.validate_append(record)
    line = record_to_json(record) + "\n"
    with self.path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
    self._tree.commit(record)
    self._records.append(record)
```

顺序仍然是本章正确性的关键：

1. 写盘前调用 `validate_append()`，不写文件、不改内存。
2. 单行写入、`flush()` 和 `fsync()` 全部成功。
3. 调用 `commit()` 再校验并推进树状态。
4. 最后把记录加入 Writer 的原始记录列表。

若 `fsync()` 失败，活动节点、活动路径、消息和已确认记录都保持不变；不会先在内存里“假装选择成功”。文件可能留下不完整末行，因此仍不自动重试追加。

![只追加的分支选择与写盘提交边界](../assets/images/chapter-13/branch-selection-append-only.svg)

*图 13-2　旧 JSONL 字节前缀不变；选择记录同步写盘后才提交内存活动路径，新内容从 target 继续追加。*

`SessionTree` 加载已有文件时也逐条执行同一对 `validate_append()`／`commit()`。这样“新写入合法”与“重启后仍可读取”使用同一套状态机，避免两套规则慢慢漂移。

## 实现四：Store 负责发现与选择，Agent 无需改变

`JsonlSessionStore` 保留第 12 章的最近会话发现规则：

1. 只考虑版本头中 resolved workspace 等于当前工作区的文件。
2. 以 `(st_mtime_ns, session_id)` 确定性选择最近候选。
3. 先取得相邻锁，再完整加载。
4. 加载或选择失败时释放本次锁，不自动删除其他锁。

三个公开入口分别是：

```python
def resume_latest(self, workspace: Path) -> SessionWriter:
    return self._open_latest(workspace, require_resumable=True)


def fork_latest(self, workspace: Path, event_id: str) -> SessionWriter:
    return self._select_latest(workspace, event_id, reason="fork")


def switch_latest(self, workspace: Path, event_id: str) -> SessionWriter:
    return self._select_latest(workspace, event_id, reason="switch")
```

显式选择共用 `_select_latest()`：去除目标 ID 首尾空白，拒绝空值，以 `require_resumable=False` 打开旧活动路径，再调用 `writer.select()`。如果选择失败，立即关闭 Writer 并释放锁；文件不会因为未知目标或非法叶而多出一条记录。

Agent 的核心循环不需要 if/else 理解树。它仍然只读取：

```python
history = [] if self._session is None else list(self._session.messages)
```

这是窄接口带来的收益：存储从线性链升级为树，模型请求构造、工具调度、取消和事件发布都不必跟着改写。

## 实现五：CLI 用互斥参数表达恢复意图

`--resume`、`--fork` 和 `--switch` 进入同一个 argparse 互斥组：

```python
session_group = parser.add_mutually_exclusive_group()
session_group.add_argument("--resume", action="store_true")
session_group.add_argument("--fork", metavar="EVENT_ID")
session_group.add_argument("--switch", metavar="EVENT_ID")
```

运行方式如下：

```bash
# 默认：创建新会话。
uv run coding-agent --prompt "分析当前仓库"

# 普通恢复：要求活动路径最后正常完成。
uv run coding-agent --prompt "继续上一个任务" --resume

# 从任意历史内容节点长出新分支。
uv run coding-agent --prompt "从历史节点尝试另一种方案" --fork EVENT_ID

# 回到已有内容叶继续。
uv run coding-agent --prompt "回到另一个分支继续" --switch EVENT_ID
```

目前 `EVENT_ID` 来自会话 JSONL 记录。本章没有交互式节点浏览器、会话列表或按分支名查找；不要编造一个并不存在的 `branch name` 参数。

CLI 对空白 ID 返回配置错误 2；未知节点、非叶 switch、格式问题和锁冲突沿用运行错误分类。成功 stdout 仍只有最终回答，不混入会话 ID、路径或树诊断。

## 测试：同时验证树、字节、消息和进程边界

本章按行为分层验证，而不是只测一个“fork 能返回”的 happy path。

### 1. 会话树结构

`tests/unit/test_session_tree.py` 覆盖：

- 旧线性记录保持消息顺序。
- 从非叶分叉后，新旧叶同时保留，旁支不进入 messages。
- switch 切回旧叶，选择记录不进入活动路径。
- 重复 ID、缺失父、自引用、多根、环和错误选择来源被拒绝。
- 选择记录的目标、reason、run／turn 和 payload 字段严格校验。
- fork 任意内容节点、switch 非叶拒绝与未知目标错误分类。

本机会话树目标测试：**21 项通过**。

### 2. Writer 与 Store

`tests/unit/test_sessions.py` 验证：

- 旧线性文件无需迁移。
- 分叉和切换前后的文件字节满足前缀关系，全程只有一个 JSONL。
- 下一条内容记录连接选择目标，而不是选择记录自身。
- 重启后保持已选活动分支。
- `fsync()` 失败不推进活动节点、messages 或 records。
- 普通 resume 仍拒绝失败、取消和未完成 Run。
- 显式选择可离开失败活动路径，未知目标与非法选择不遗留锁。
- 第二 Writer、工作区过滤和最近会话确定性选择不回归。

加入 Run 重置边界后，会话树与存储目标测试合计：**40 项通过**；编解码与既有 Agent 回归合计：**56 项通过**。

### 3. Agent 与 CLI

真实 Agent 配合临时 Store 验证：从旧 Run 分叉后，第二次模型请求只含活动消息；空响应内部反馈在同一活动路径上仍完整，另一分支的后续反馈不会串入。

CLI 测试覆盖三个参数、互斥错误、空白与未知 ID、非叶 switch、失败活动路径上的普通 resume 与显式 fork、锁释放，以及 stdout 仍只有最终回答。

Agent 与 CLI 完整目标测试：**71 项通过**。

### 4. 三个独立操作系统进程

`tests/scenarios/test_session_resume.py` 新增三进程场景：

1. 进程一创建“主线任务／主线回答”并正常完成。
2. 进程二从第一条 user message fork，提交“旁支任务／旁支回答”；实际请求不含主线回答。
3. 进程三 switch 到主线 `run_completed` 叶，提交“主线继续／主线完成”；实际请求含主线历史，不含旁支任务和回答。

父进程同时断言每一阶段的新字节以旧字节为前缀，目录只有一个 JSONL，每次进程退出都没有 `.lock`。原有“两进程普通恢复”场景继续保留，两项场景测试本机均通过。

### 5. 当前完整检查点

截至本章实施记录：

- 默认全量：**290 项通过、7 项跳过**。
- 离线筛选：**290 项通过、5 项跳过、2 项取消选择**。
- 5 项 Workspace 跳过均因当前 Windows 用户没有创建符号链接的权限；默认全量另外跳过 2 项真实模型测试。
- 全仓 `ruff check .` 与 `ruff format --check .` 均已通过。
- 模块入口 `python -m coding_agent --help` 已通过，帮助包含互斥的 `--resume`、`--fork` 和 `--switch`。
- 书籍构建报告 **No issues found**；本章 HTML 和两张 SVG 均存在，两张 SVG 均通过 XML 解析。
- 本机 console 入口仍被既有 `.pth` GBK 解码问题阻断，**未验证**。
- 真实模型：**未验证**。
- 实现提交 `48e5193` 的 CI 运行 `47407801666` 已在 Ubuntu 和 Windows 全部通过，包括 console 与 module 入口；Publish book 运行 `47407801554` 的构建与 Pages 部署均成功，线上正文和两张 SVG 已核对。

本机既有 `.pth` GBK 解码问题会阻断普通 `uv run` 和 console 入口，因此上述 pytest、Ruff、模块入口和书籍构建使用项目既定的 `python -S -m ...` 与显式 `PYTHONPATH` 替代命令执行；没有修复无关环境。

## 对照实验：让旁支和非法目标显形

### 实验一：从中间节点分叉

在临时目录创建两轮会话，找到第一条 user message 的 `event_id`，执行：

```bash
uv run coding-agent --prompt "换一种实现方案" --fork <USER_EVENT_ID>
```

用 Fake Model 或测试替身记录请求，观察：

- 目标 user message 仍在历史中；
- 原目标之后的 assistant、tool 和运行事件不进入新请求；
- 新提示以新 Run／Turn 追加；
- 旧分支记录字节不变。

实验应使用临时数据目录，不要公开真实会话：

```bash
# Windows PowerShell
$env:CODING_AGENT_DATA_DIR = "$env:TEMP\coding-agent-ch13"

# Linux／macOS
export CODING_AGENT_DATA_DIR="${TMPDIR:-/tmp}/coding-agent-ch13"
```

### 实验二：把 switch 指向非叶

构造“根节点同时有旧叶和新叶”的临时会话，再执行：

```bash
uv run coding-agent --prompt "不应开始" --switch <ROOT_EVENT_ID>
```

预期返回非零，错误指出只能切换内容叶。比较调用前后文件字节，应完全一致，且没有新增锁。若要从这个中间节点开始另一条路线，改用 `--fork`。

### 实验三：区分恢复上下文与回滚文件

在临时工作区让旧分支创建一个标记文件，再从该工具调用之前的节点 fork。新请求不应看到旧分支消息，但标记文件仍存在。这个小实验能直接说明：**消息路径和工作区状态是两条不同的时间线。**

## 常见错误

1. **把物理末行当活动叶**：末行可能是选择记录，也可能属于刚离开的旧分支。
2. **把全文件 message 串成上下文**：旁支会同时进入提示，模型看到从未真实发生的混合历史。
3. **让选择记录成为内容父节点**：之后路径会错误包含导航元数据，旧叶判断也会失真。
4. **选择记录进入 messages**：模型协议只接受消息，不接受内部导航事实。
5. **用覆盖写更新当前叶**：破坏原始事实，也无法审计选择发生前的位置。
6. **先提交内存再 fsync**：写失败后内存会指向未确认记录。
7. **switch 接受任意中间节点**：这会把显式分叉与切换混成同一种模糊操作。
8. **从 Run 中间 fork 后仍套用全局 Run 序列**：会把选择后的合法新 Run 误判为嵌套；也不能因此取消所有嵌套检查。
9. **显式选择等同于自动崩溃恢复**：本章不会诊断中断工具、修复损坏末行或重放副作用。
10. **认为分支会回滚文件和 Git**：会话导航只改变模型历史，不改变外部世界。

## 练习

1. **只读树打印器**：读取一个临时 JSONL，按内容 `parent_id` 打印树缩进、每个内容叶和活动路径。不要调用任何写接口。
2. **手算三条分支**：为一个具有三次 `branch_selected` 的记录流手算活动路径和消息数量，再用 `SessionTree` 对照。
3. **叶判断实验**：向旧叶追加一次选择元数据，解释为什么它仍是内容叶；再从它追加普通内容，观察叶集合如何变化。
4. **Run 边界证明**：构造“旧 RunStarted → user → 新 RunStarted → 新 RunCompleted”的合法路径，再增加第二个新 RunStarted，验证仍会被拒绝。
5. **副作用讨论**：假设旧分支执行过“创建文件并提交 Git”，列出仅靠会话树无法撤销的事实，说明为什么需要独立检查点机制。

## 开源源码阅读

以下链接固定到具体提交。这里区分参考项目事实与本书的最小设计，不宣称格式兼容。

### Pi：同一 JSONL 中的 entry 树与当前 leaf

- [Pi session-manager.ts](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/session-manager.ts)
- [Pi session-format.md](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/docs/session-format.md)

该版本使用 entry id／parentId 在同一 JSONL 内构树，并从当前 leaf 回溯构建活动路径。源码还包含 compaction、branch summary、ContextEdit、label 和扩展 entry。

本书只借鉴**单文件树、活动叶和只追加导航**。本章的 `branch_selected` 是为当前最小内核定义的导航元数据，不声称来自 Pi 的同名字段；压缩、ContextEdit 和分支摘要留待各自需求出现时再设计。

### Kimi Code：会话发现与独立副本式 fork

- [Kimi Code sessions 指南](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/docs/en/guides/sessions.md)

该版本文档以工作目录组织会话，区分 `state.json` 和 `agents/*/wire.jsonl`，提供 `--continue`、指定 session 和 `/fork`。其中 `/fork` 创建独立副本，且不会把用户切离原会话。

本书本章采用**同一文件内分叉并切换活动路径**，与其独立副本语义不同。我们复用的是“按工作目录发现、显式继续”的交互思路，不复制它的目录结构或宣称兼容。

## 本章小结

现在，Agent 已具备以下能力：

- [x] `FORMAT_VERSION = 1` 保持不变，旧线性 JSONL 无需迁移。
- [x] 内容记录以 `parent_id` 构树，所有原始记录 ID 全局唯一。
- [x] 活动路径从活动节点回溯根，只投影路径中的 message。
- [x] 任意内容节点可 fork，已有内容叶可 switch。
- [x] `branch_selected` 只追加导航事实，不进入内容树、活动路径或模型消息。
- [x] 普通内容接当前活动节点，选择后的下一条内容接 target。
- [x] 原始字节不被重写，flush／fsync 成功后才提交内存状态。
- [x] 从旧 Run 中间分叉后允许一个新 Run 替换旧边界，普通嵌套 Run 仍被拒绝。
- [x] 普通 resume 仍拒绝失败、取消和未完成活动路径。
- [x] 分支只恢复模型历史，不重放工具，不回滚工作区或 Git。
- [x] 三个 CLI 恢复参数互斥，成功 stdout 契约不变。
- [x] 两进程普通恢复和三进程创建／分叉／切换场景均已验证。
- [x] 实现提交 `48e5193` 的 Ubuntu／Windows CI、Pages 构建部署和线上正文／SVG 均已核对。
- [ ] 真实模型：尚未验证。
- [ ] 统一权限、Executor 隔离和崩溃副作用恢复：仍属于第 14–16 章。

下一章将进入统一权限、审批与工作区信任。会话树已经能保存多条历史路线，但“模型可以使用哪些工具、何时必须询问用户”仍需要独立于提示词的机制来保证。
