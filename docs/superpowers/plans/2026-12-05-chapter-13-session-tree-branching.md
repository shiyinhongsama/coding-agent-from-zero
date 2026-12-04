# 第 13 章：会话树、分叉与分支切换 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans in the current session to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Do not use subagents for this repository task.

**Goal:** 把第 12 章的线性 JSONL 会话扩展为同一文件内的只追加会话树，使用户能够从任意历史内容节点分叉、切换到已有内容叶节点，并在进程重启后只恢复活动路径上的模型消息；交付严格的结构校验、确定性单元测试、三个独立操作系统进程场景、第 13 章中文正文和两张原创 SVG。

**Architecture:** 新增 `session_tree.py`，把原始记录顺序、树结构和活动路径分开处理。普通消息与运行事件仍通过 `parent_id` 形成内容树；新增的 `branch_selected` 记录只追加导航事实，不改写旧记录、不成为内容树节点、不产生模型消息。`SessionWriter` 在 flush／fsync 成功后才提交内存树变化；`Agent` 继续只消费 `SessionSink.messages`，无需理解分支。Store 保留最近工作区会话发现，新增显式 fork／switch 入口；CLI 以互斥的 `--resume`、`--fork EVENT_ID`、`--switch EVENT_ID` 选择恢复方式，默认仍创建新会话。

**Tech Stack:** Python 3.12+、uv、asyncio、dataclasses、typing、json、pathlib、os、pytest、Ruff、Zensical、原创 SVG；只使用标准库实现树索引与分支持久化，不新增运行依赖、Agent 框架、数据库或测试插件。

## Global Constraints

- 只完成第 13 章“会话树、分叉与分支切换”。不提前实现第 14 章权限矩阵／审批／工作区信任、第 15 章 Executor 多后端／Docker、第 16 章崩溃恢复与副作用不重放，也不实现压缩、ContextEdit、MCP、子 Agent、ACP、SSH、流式终端或后台任务。
- 不引入现成 Agent 框架。树索引、活动路径、分支选择、序列化和恢复均由本仓库实现，不增加第三方运行依赖。
- 单个会话仍是一个 UTF-8 JSONL 文件，`FORMAT_VERSION = 1` 不变。第 12 章已经存在的线性会话无需迁移即可读取；不自动改版本号，不重写 header，不创建 Pi 或 Kimi Code 格式的兼容层。
- 原始 JSONL 只追加。正常读写路径不得重写、截断、排序后回写或自动“修复”既有记录；分叉和切换都只能追加新记录。
- 所有记录继续具有全局唯一的 `event_id`。内容节点通过 `parent_id` 构树；`session_header` 是唯一根锚点，`branch_selected` 是导航元数据，不是模型消息，也不是内容树节点。
- 普通内容记录必须追加到当前活动节点。`branch_selected.parent_id` 表示选择发生时的活动节点，其 `payload.target_event_id` 表示选择后的活动节点；选择记录自身不会成为下一条内容记录的父节点。
- 活动路径从活动节点沿 `parent_id` 回溯到版本头，再反转。只有路径中的 `message` 记录进入 `ModelRequest.messages`；运行事件、版本头和选择元数据均不得直接进入模型上下文。
- fork 允许选择任意已存在的内容节点，包括非叶节点和某个 Run 中间的节点；switch 只允许选择已有内容叶节点。内容叶只根据内容节点 children 判断，追加选择元数据不会把旧叶变成非叶。
- “分叉／切换后运行”是显式选择一段历史，再创建全新的 Run／Turn；不是续跑旧请求，不重放旧工具，不复制工作区文件，也不回滚 Git 或文件系统副作用。
- 普通 `--resume` 仍只自动恢复活动路径最后正常完成的会话。活动路径以 `run_failed`、`run_cancelled` 或未完成 Run 结束时抛出 `SessionRecoveryError`；显式 fork／switch 可以先离开异常活动路径，但不因此获得自动崩溃恢复能力。
- `resume_latest()` 的当前工作区过滤、`(st_mtime_ns, session_id)` 确定性选择和 `SessionNotFoundError` 行为不变。本章不增加 session 列表、指定 session ID、交互式树浏览器、重命名、导出、导入、删除、标签或分支摘要。
- 同一时刻仍只允许一个 `SessionWriter`。fork、switch、格式错误、未知目标和非法叶选择失败时必须释放本次获取的锁；不得自动删除其他写入者或遗留锁。
- 每次追加仍执行单行写入、`flush()` 和 `os.fsync()`。记录必须在写盘前通过结构与目标校验；写盘成功后才更新原始记录列表、活动节点、活动路径和消息缓存。
- `SessionSink`、`Agent.run()`、`AgentResult`、事件类型和 Dispatcher 顺序不变。无 Session 的 Agent 行为不变；CLI 成功 stdout 仍只有最终回答，不输出会话树诊断。
- 保留第 9–12 章 finish、命令证据、异步取消、进程清理、事件顺序、完整消息恢复、空响应内部反馈、单写入者锁和平台用户数据目录契约。
- 会话包含敏感提示词、代码、工具参数、输出与绝对路径。文档继续提醒不要公开原始会话；测试与书籍示例不得写入真实 API Key。
- 默认测试使用 Fake Model、Stub Executor、临时目录和真实本机 Python 子进程，不需要网络或真实模型。真实模型、CI、Pages 只有实际执行并核对后才能记录为通过。
- 本机既有 `.pth` GBK 解码问题只使用既定替代命令绕过，不在本章修复无关环境问题。
- 第 6–11 章仍保留在 `book/foundations/`；第 13 章新建 `book/core/13-session-tree-branching.md`，不迁移旧章节，不创建后续章节空页面。
- 书籍按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织。代码来自最终实现，检查点只记录真实执行结果。
- 未经用户另行明确要求，不执行项目仓库的 commit、push 或其他 Git 写操作。下文提交检查点均不构成本计划自带的提交授权。

---

## Current State and File Map

计划写入前已确认工作区干净，当前分支为 `main...origin/main`，最新提交为 `e36ad83`。第 1–12 章已发布，M3 尚未验收。第 12 章本地 250 项通过、7 项跳过，CI 与 Pages 已核对；真实模型和本机 console 入口仍未验证。这些历史结果不属于第 13 章的新验证。

当前 `SessionWriter` 以 `_parent_id = records[-1].event_id` 强制线性追加；`JsonlSessionStore._load()` 拒绝任何非线性 `parent_id`，并恢复全部 message。`Agent.run()` 每次读取 `session.messages` 后创建新 Run／Turn，因此本章只需让 Writer 的 `messages` 和追加父节点切换到活动路径，不需要修改 Agent 核心循环。CLI 当前只有布尔 `--resume`，没有节点选择入口。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/session_tree.py` | 新建：内容树索引、children、活动路径、消息投影、fork／switch 目标规则和追加前／写盘后两阶段校验 |
| `src/coding_agent/session_records.py` | 不改：沿用版本化信封、消息与八类运行事件编解码；`FORMAT_VERSION` 保持 1 |
| `src/coding_agent/sessions.py` | 修改：Writer 使用 SessionTree；加载器接受旧线性链与新分支；新增显式 fork／switch 和选择记录追加 |
| `src/coding_agent/errors.py` | 不改：复用 SessionFormatError、SessionNotFoundError、SessionRecoveryError、SessionLockError |
| `src/coding_agent/agent.py` | 不改：继续从 SessionSink.messages 构造历史并创建新 Run／Turn |
| `src/coding_agent/events.py`、`messages.py`、`model.py` | 不改：运行事实、消息和模型契约保持稳定 |
| `src/coding_agent/cli.py` | 修改：互斥的 `--resume`／`--fork`／`--switch`，统一 Writer 生命周期 |
| `tests/unit/test_session_tree.py` | 新建：树、活动路径、叶判断、选择记录与损坏图校验 |
| `tests/unit/test_sessions.py` | 修改：旧线性兼容、任意节点分叉、切回旧叶、原始字节前缀、锁和恢复边界 |
| `tests/unit/test_agent.py` | 修改：分叉后真实 Agent 请求只含活动消息，空响应反馈不丢失 |
| `tests/unit/test_cli.py` | 修改：三个恢复参数、互斥错误、显式选择、stdout 与锁释放 |
| `tests/scenarios/test_session_resume.py` | 修改：保留两进程恢复，新增三进程创建／分叉／切换场景 |
| `tests/conftest.py` | 不改：继续隔离 `CODING_AGENT_DATA_DIR` |
| `book/core/13-session-tree-branching.md` | 新建第 13 章正文 |
| `book/assets/images/chapter-13/session-tree-active-path.svg` | 新建：内容树、活动叶、回溯路径和消息投影 |
| `book/assets/images/chapter-13/branch-selection-append-only.svg` | 新建：选择元数据、旧记录字节前缀和新分支追加 |
| `book/index.md`、`book/roadmap.md`、`zensical.toml` | 更新第 13 章链接、M3 实际进度和第三部分导航 |
| `README.md`、`AGENTS.md` | 更新真实分支能力、命令示例、限制和仅实际完成的验证记录 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 更新第 13 章实际进度，保留第 14–16 章和 M3 验收边界 |
| `docs/superpowers/plans/2026-12-05-chapter-13-session-tree-branching.md` | 本计划；实施时逐项勾选并记录真实偏差与验证结果 |
| `pyproject.toml`、`uv.lock`、`.github/workflows/*.yml` | 不改；沿用现有依赖和 Ubuntu／Windows CI 矩阵 |

## Fixed Public Contracts

### 原始记录与选择元数据

`SessionRecord` 信封字段及 JSON 编码完全沿用第 12 章。新增的唯一 `kind` 为 `branch_selected`，其固定约束为：

```text
run_id = null
turn_id = null
parent_id = 选择发生时的活动内容节点 ID；空会话时为版本头 ID
payload = {
  "target_event_id": 已存在的内容节点 ID,
  "reason": "fork" | "switch"
}
```

示例：

```json
{"format_version":1,"session_id":"session-1","event_id":"selection-1","parent_id":"run-1-completed","run_id":null,"turn_id":null,"timestamp":"2026-12-05T12:00:00+00:00","kind":"branch_selected","payload":{"target_event_id":"first-user-message","reason":"fork"}}
```

选择记录具有以下边界：

1. `event_id` 与所有原始记录一起参与唯一性检查。
2. `parent_id` 必须等于读取到该行时的活动节点，防止伪造选择来源。
3. 选择记录不加入内容节点索引，不成为任何内容记录的父节点，不进入活动路径或 messages。
4. 下一条普通记录的 `parent_id` 是 `target_event_id`，不是选择记录的 `event_id`。
5. 加载已有文件时，未知目标、非法 reason、非空 run／turn、额外或缺失 payload 字段均抛 `SessionFormatError`。
6. 用户命令指定未知节点时抛 `SessionNotFoundError`；目标为 header、选择记录或 switch 非叶时抛 `SessionRecoveryError`，错误信息不包含会话正文。

### SessionTree 与 Writer

公开或跨模块使用的签名固定为：

```python
class SessionTree:
    def __init__(self, records: Iterable[SessionRecord] = ()) -> None: ...

    @property
    def active_event_id(self) -> str: ...

    @property
    def active_path(self) -> tuple[SessionRecord, ...]: ...

    @property
    def messages(self) -> tuple[Message, ...]: ...

    def path_to(self, event_id: str) -> tuple[SessionRecord, ...]: ...

    def is_content_leaf(self, event_id: str) -> bool: ...

    def require_fork_target(self, event_id: str) -> SessionRecord: ...

    def require_switch_target(self, event_id: str) -> SessionRecord: ...

    def validate_append(self, record: SessionRecord) -> None: ...

    def commit(self, record: SessionRecord) -> None: ...


class SessionWriter(SessionSink):
    session_id: str
    workspace: Path
    path: Path

    @property
    def active_event_id(self) -> str: ...

    @property
    def messages(self) -> tuple[Message, ...]: ...

    @property
    def records(self) -> tuple[SessionRecord, ...]: ...

    def select(self, event_id: str, *, reason: Literal["fork", "switch"]) -> None: ...


class JsonlSessionStore:
    def create(self, workspace: Path) -> SessionWriter: ...

    def resume_latest(self, workspace: Path) -> SessionWriter: ...

    def fork_latest(self, workspace: Path, event_id: str) -> SessionWriter: ...

    def switch_latest(self, workspace: Path, event_id: str) -> SessionWriter: ...
```

`SessionTree` 可保存空状态以支持新文件创建，但对外读取 `active_event_id` 前必须已有版本头，否则抛 `SessionFormatError`。`active_path` 和 `path_to()` 返回版本头之后的内容记录，不含 header 和选择元数据。`messages` 只投影活动路径中的 message，并通过 `decode_message()` 生成新的不可变消息值。

`validate_append()` 不写盘、不改状态；`commit()` 只在 Writer 的 flush／fsync 成功后调用。两者使用同一内部校验函数，避免写盘前与提交后的规则漂移。Store 加载时逐条执行同一对校验／提交，保证新写入与重新加载走同一套状态机。

### CLI 与恢复语义

```text
无恢复参数：             创建新会话
--resume：               选择当前工作区最近会话，要求活动路径处于正常完成或空会话边界
--fork EVENT_ID：        选择当前工作区最近会话，从任意内容节点分叉
--switch EVENT_ID：      选择当前工作区最近会话，切换到已有内容叶节点
```

三个参数由 argparse 互斥组保证不能同时出现。`EVENT_ID` 去除首尾空白后必须非空：CLI 对空白值抛 `ConfigurationError` 并返回 2；直接调用 Store 时，空白值抛 `SessionNotFoundError`，不会创建选择记录。每个 CLI 调用只打开一个 Writer，并由现有 `with session` 覆盖正常、异常与取消退出。

普通自动恢复使用活动路径重新计算 Run 边界：空会话可恢复；已有 Run 时不得嵌套，终态 run_id 必须匹配，最后一个 Run 必须是 `run_completed`。显式 fork／switch 在加载原始结构时不受旧活动路径的 Run 终态限制，但只重建消息并开启新 Run，不重放旧工具。

---

## Task 1: 实现会话树、活动路径与目标规则

**Files:**
- Create: `src/coding_agent/session_tree.py`
- Create: `tests/unit/test_session_tree.py`

**Interfaces:**
- Consumes: 现有 `SessionRecord`、`decode_message()`、Message 和 Session 异常。
- Produces: `SessionTree`、活动路径投影、内容叶判断、fork／switch 目标规则、严格顺序加载。

- [x] **Step 1: 写旧线性路径与历史节点分叉失败测试**

创建 `tests/unit/test_session_tree.py`，用显式辅助函数生成合法信封，不依赖 Writer 或磁盘：

```python
from datetime import UTC, datetime

import pytest

from coding_agent.errors import (
    SessionFormatError,
    SessionNotFoundError,
    SessionRecoveryError,
)
from coding_agent.messages import Message
from coding_agent.session_records import FORMAT_VERSION, SessionRecord, encode_message
from coding_agent.session_tree import SessionTree


def record(
    event_id: str,
    parent_id: str | None,
    kind: str = "message",
    payload: dict[str, object] | None = None,
) -> SessionRecord:
    if payload is None:
        payload = encode_message(Message(role="user", content=event_id))
    is_metadata = kind in {"session_header", "branch_selected"}
    return SessionRecord(
        format_version=FORMAT_VERSION,
        session_id="session-1",
        event_id=event_id,
        parent_id=parent_id,
        run_id=None if is_metadata else "run-1",
        turn_id=None if is_metadata else "turn-1",
        timestamp=datetime(2026, 12, 5, tzinfo=UTC).isoformat(),
        kind=kind,
        payload=payload,
    )


def user(event_id: str, parent_id: str | None) -> SessionRecord:
    return record(event_id, parent_id)


def selection(
    event_id: str,
    parent_id: str,
    target_event_id: str,
    reason: str = "fork",
) -> SessionRecord:
    return record(
        event_id,
        parent_id,
        kind="branch_selected",
        payload={"target_event_id": target_event_id, "reason": reason},
    )


def test_linear_records_keep_chapter_12_message_order() -> None:
    tree = SessionTree([
        record("header", None, "session_header", {"workspace": "/tmp/project"}),
        user("user-1", "header"),
        user("user-2", "user-1"),
    ])

    assert tree.active_event_id == "user-2"
    assert [item.event_id for item in tree.active_path] == ["user-1", "user-2"]
    assert [message.content for message in tree.messages] == ["user-1", "user-2"]
    assert tree.is_content_leaf("user-2")
    assert not tree.is_content_leaf("user-1")


def test_fork_from_non_leaf_excludes_other_branch_messages() -> None:
    tree = SessionTree([
        record("header", None, "session_header", {"workspace": "/tmp/project"}),
        user("root-user", "header"),
        user("old-answer", "root-user"),
        selection("select-root", "old-answer", "root-user"),
        user("new-question", "root-user"),
    ])

    assert tree.active_event_id == "new-question"
    assert [item.event_id for item in tree.active_path] == [
        "root-user", "new-question"
    ]
    assert [message.content for message in tree.messages] == [
        "root-user", "new-question"
    ]
    assert tree.is_content_leaf("old-answer")
    assert tree.is_content_leaf("new-question")
```

第二个测试同时固定：选择记录不出现在 active_path；分叉后旧叶仍是内容叶；messages 不含旁支。

- [x] **Step 2: 写切换、非法目标与损坏图失败测试**

加入以下场景，所有输入都只在内存构造：

```python
def test_switch_requires_existing_content_leaf() -> None:
    records = [
        record("header", None, "session_header", {"workspace": "/tmp/project"}),
        user("root", "header"),
        user("old-leaf", "root"),
        selection("fork-root", "old-leaf", "root"),
        user("new-leaf", "root"),
    ]
    tree = SessionTree(records)

    assert tree.require_switch_target("old-leaf").event_id == "old-leaf"
    with pytest.raises(SessionRecoveryError, match="叶"):
        tree.require_switch_target("root")
    with pytest.raises(SessionNotFoundError, match="不存在"):
        tree.require_switch_target("missing")
    with pytest.raises(SessionRecoveryError, match="内容节点"):
        tree.require_fork_target("fork-root")


def test_selection_switches_back_to_old_leaf_without_entering_context() -> None:
    tree = SessionTree([
        record("header", None, "session_header", {"workspace": "/tmp/project"}),
        user("root", "header"),
        user("old-leaf", "root"),
        selection("fork-root", "old-leaf", "root"),
        user("new-leaf", "root"),
        selection("switch-old", "new-leaf", "old-leaf", reason="switch"),
    ])

    assert tree.active_event_id == "old-leaf"
    assert [message.content for message in tree.messages] == ["root", "old-leaf"]


def test_unknown_metadata_target_and_non_leaf_switch_are_rejected() -> None:
    header = record("header", None, "session_header", {"workspace": "/tmp/project"})
    root = user("root", "header")
    with pytest.raises(SessionFormatError, match="目标"):
        SessionTree([header, root, selection("bad", "root", "missing")])
    with pytest.raises(SessionFormatError, match="叶"):
        SessionTree([
            header,
            root,
            user("leaf", "root"),
            selection("bad-switch", "leaf", "root", reason="switch"),
        ])
```

再以参数化测试覆盖：重复 event_id、session_id 不一致、缺失 parent、parent 自引用、两个内容根、普通记录未接当前活动节点、选择来源 parent 不等于当前活动节点、选择记录带 run_id／turn_id、reason 非 fork／switch、payload 缺字段或多字段、target 指向 header／选择记录、未知 kind。环、缺父、多根可以统一报 `SessionFormatError`，但信息必须能区分 `parent_id`、`根` 或 `重复`，不得静默修复。

- [ ] **Step 3: 运行新测试并确认 RED**

Run: `uv run pytest tests/unit/test_session_tree.py -q`

Expected: 收集失败，提示无法导入 `coding_agent.session_tree`；不得用 skip 绕过。

- [x] **Step 4: 实现索引、路径回溯与活动消息投影**

创建 `session_tree.py`。内部至少维护：

```text
_seen_ids: 所有原始记录 ID，包括 header 和 branch_selected
_nodes: header + 内容节点，event_id -> SessionRecord
_children: 内容父节点 ID -> 内容子节点 ID 列表
_active_event_id: 当前内容节点；空会话为 header
_active_path: 缓存的活动内容路径
_messages: 缓存的活动消息
```

路径回溯必须使用已验证索引并设置防环保护，核心逻辑为：

```python
    def path_to(self, event_id: str) -> tuple[SessionRecord, ...]:
        target = self._nodes.get(event_id)
        if target is None or target.kind == "session_header":
            raise SessionNotFoundError(f"会话内容节点不存在: {event_id}")
        path: list[SessionRecord] = []
        visited: set[str] = set()
        current: SessionRecord | None = target
        while current is not None and current.kind != "session_header":
            if current.event_id in visited:
                raise SessionFormatError("会话 parent_id 存在环")
            visited.add(current.event_id)
            path.append(current)
            current = (
                None
                if current.parent_id is None
                else self._nodes.get(current.parent_id)
            )
        if current is None or current.kind != "session_header":
            raise SessionFormatError("会话内容路径没有唯一版本头根")
        path.reverse()
        return tuple(path)
```

普通 append 用 `_active_path + (record,)` 做 O(1) 路径更新；message 记录同步解码追加到 `_messages`。选择记录提交时只修改活动节点，并用 `path_to(target)` 重建路径和 messages。不得通过扫描全部原始记录并把 message 简单串成全文件历史。

- [x] **Step 5: 实现两阶段追加和顺序加载状态机**

`validate_append()` 与 `commit()` 共用内部 `_validate_record()`。首条记录只能是 parent 为 null 的 session_header；之后只接受普通内容记录或 branch_selected。普通记录必须 `parent_id == active_event_id` 且具有非空 run_id／turn_id，header 之后不能再有 header 或 parent 为 null 的新根。

对 branch_selected 按 Fixed Public Contracts 校验所有字段。`reason == "fork"` 调用内容节点目标规则；`reason == "switch"` 额外要求目标在 `_children` 中没有内容子节点。加载已有记录时把用户向异常转换为 `SessionFormatError`，保留损坏文件与错误命令的区别。

`commit()` 先再次校验，再更新 `_seen_ids`。普通记录加入 `_nodes`／`_children` 并推进活动路径；选择记录只更新 `_seen_ids` 与活动路径，绝不加入 `_children`。这样旧叶在选择后仍可被 switch 找回。

- [x] **Step 6: 运行树测试与静态检查**

Run: `uv run pytest tests/unit/test_session_tree.py -q`

Expected: 全部通过；旧线性、任意节点分叉、切回旧叶和损坏结构都有断言。

Run: `uv run ruff check src/coding_agent/session_tree.py tests/unit/test_session_tree.py`

Expected: 通过。

未获 Git 授权时只运行 `git diff --check`，不提交。

---

## Task 2: 把 SessionTree 接入只追加 Writer 与 Store

**Files:**
- Modify: `src/coding_agent/sessions.py`
- Modify: `tests/unit/test_sessions.py`

**Interfaces:**
- Consumes: Task 1 的 SessionTree 和现有 JSONL 编解码、锁、用户目录。
- Produces: 持久化 fork／switch、活动消息恢复、旧线性兼容、异常时锁释放。

- [x] **Step 1: 写任意历史节点分叉和原始字节前缀测试**

扩充 `store_for()` 的固定 ID 列表，新增一个完整 Run 后从第一条 user message 分叉的测试。测试先保存 `original = path.read_bytes()`，并从原始记录中确定目标和活动节点，再执行：

```python
original_records = [
    json.loads(line) for line in original.decode("utf-8").splitlines()
]
fork_target = next(
    item["event_id"]
    for item in original_records
    if item["kind"] == "message" and item["payload"]["role"] == "user"
)
original_active_id = original_records[-1]["event_id"]

with store.fork_latest(tmp_path, fork_target) as forked:
    assert forked.active_event_id == fork_target
    assert [message.content for message in forked.messages] == ["第一次任务"]
    start_and_finish(forked)
    forked_path = forked.path

updated = forked_path.read_bytes()
assert updated.startswith(original)
assert len(updated) > len(original)
records = [json.loads(line) for line in updated.decode("utf-8").splitlines()]
selection = records[len(original.decode("utf-8").splitlines())]
assert selection["kind"] == "branch_selected"
assert selection["parent_id"] == original_active_id
assert selection["payload"] == {
    "target_event_id": fork_target,
    "reason": "fork",
}
assert selection["run_id"] is None
assert selection["turn_id"] is None
```

断言分叉产生的新普通记录 parent 是 `fork_target`，不是 selection.event_id；重新 `resume_latest()` 后只得到分叉路径消息，且原始字节仍未被重写。这里的 `start_and_finish()` 可按测试需要扩展 run_id／turn_id 参数，避免不同分支复用运行 ID 造成审计歧义。

- [x] **Step 2: 写切回旧叶、重启保持活动分支和失败分支测试**

构造“根 → 旧叶”和“根 → 新叶”两个分支：

1. 从根 fork 后写入新叶，再 `switch_latest(..., old_leaf)`。
2. 断言当前 messages 只含根与旧叶，选择记录本身不产生消息。
3. 关闭 Writer，再 `resume_latest()`，断言活动节点和消息仍为旧叶路径。
4. 每次操作都断言文件字节以操作前字节为前缀，且 sessions 目录只有一个 JSONL。

新增异常活动路径场景：最近会话以 run_failed、run_cancelled 或未完成 Run 结束时，`resume_latest()` 仍抛 SessionRecoveryError；`fork_latest()` 能显式选择异常 Run 之前的正常节点并成功打开；选择失败和目标未知时均不遗留 `.jsonl.lock`，文件不增加任何字节。

另保留并调整 `test_append_only_records_form_a_linear_parent_chain()`，明确旧第 12 章纯线性文件仍按原顺序恢复，不需要插入选择记录。

- [x] **Step 3: 写 fsync 失败与锁不回归测试**

把现有 `test_failed_append_does_not_advance_in_memory_chain()` 扩展为同时断言：

```python
assert writer.active_event_id == "event-1"
assert writer.messages == ()
assert len(writer.records) == 1
```

新增 selection 写盘失败测试：monkeypatch `os.fsync` 抛 OSError 后，活动节点、messages 和 records 均保持选择前状态；不自动重试。保留第二 Writer 拒绝、close 幂等、异常加载释放锁和当前工作区最近选择测试。

- [ ] **Step 4: 运行目标测试并确认 RED**

Run: `uv run pytest tests/unit/test_sessions.py -k "fork or switch or branch or failed_append" -q`

Expected: FAIL；Store 尚无 `fork_latest()`／`switch_latest()`，Writer 尚无 `active_event_id`／`select()`。

- [x] **Step 5: 让 Writer 使用 SessionTree 并追加选择记录**

修改 `SessionWriter.__init__()`：删除独立 `_messages` 与 `_parent_id` 状态，接收 `tree: SessionTree | None = None`；空值时创建空 SessionTree。`messages` 委托 `self._tree.messages`，`active_event_id` 委托 `self._tree.active_event_id`。

共同追加方法固定为：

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

`_record()` 的 run_id／turn_id 类型改为 `str | None`，普通 append_message／append_event 仍传真实 ID。`select()` 先由 tree 按 reason 校验目标，再构造 kind 为 branch_selected、run／turn 为 None 的记录并调用 `_append()`。选择失败或写盘失败都不能推进活动路径。

`append_message()` 不再单独 `self._messages.append(...)`，消息由 tree.commit() 在活动路径上投影；system 消息拒绝规则不变。

- [x] **Step 6: 重写加载器为逐条树状态机**

把 `_load()` 返回类型改为：

```python
    def _load(self, path: Path) -> tuple[tuple[SessionRecord, ...], SessionTree]:
```

读取所有非空行后，从空 SessionTree 开始逐条 `validate_append()`／`commit()`，同时保留原始 records tuple。删除“所有非版本头必须有 run／turn”和“parent 必须等于上一行”的旧线性假设，改为按 kind 区分：

- message：由 tree 投影消息，decode_message 在 commit 中校验。
- 八类运行事件：仍调用 event_from_record 校验完整 payload。
- branch_selected：由 tree 校验，不调用 event_from_record。
- session_header：只允许首行，由 tree 和现有 workspace 检查共同验证。

新增 `_validate_resumable(tree: SessionTree) -> None`，只遍历 `tree.active_path` 检查嵌套 Run、终态 run_id、未完成 Run 和最后失败／取消。不要把不同分支的 RunStarted 当成同一全局序列，也不要仅检查物理文件最后一行。

- [x] **Step 7: 统一最近会话打开、自动恢复和显式选择**

抽出内部 `_open_latest(workspace, *, require_resumable: bool)`，负责候选发现、锁获取、完整加载、可选稳定边界校验和 Writer 构造；所有异常路径释放锁。`resume_latest()` 调用 `require_resumable=True`。

`fork_latest()`／`switch_latest()` 调用 `require_resumable=False`，创建 Writer 后立即执行：

```python
        try:
            writer.select(event_id.strip(), reason="fork")
        except BaseException:
            writer.close()
            raise
        return writer
```

switch 使用相同流程和 `reason="switch"`。Store 对 `not event_id.strip()` 直接抛 `SessionNotFoundError("会话内容节点不能为空")`，并在写选择记录前拒绝；CLI 在调用 Store 前把同一情况转换为 `ConfigurationError("EVENT_ID 不能为空")`。锁必须在 select 之前持有，select 失败必须释放。

- [x] **Step 8: 运行存储回归**

Run: `uv run pytest tests/unit/test_sessions.py tests/unit/test_session_tree.py -q`

Expected: 全部通过；第 12 章目录、锁、线性恢复和最近工作区测试不回归。

Run: `uv run pytest tests/unit/test_session_records.py tests/unit/test_agent.py -q`

Expected: 编解码和既有 Agent 测试通过；此时尚未加入新的 Agent 分叉集成断言。

Run: `uv run ruff check src/coding_agent/sessions.py src/coding_agent/session_tree.py tests/unit/test_sessions.py tests/unit/test_session_tree.py`

Expected: 通过。

---

## Task 3: 验证 Agent 活动消息并接入 CLI 选择参数

**Files:**
- Modify: `src/coding_agent/cli.py`
- Modify: `tests/unit/test_agent.py`
- Modify: `tests/unit/test_cli.py`

**Interfaces:**
- Consumes: SessionSink.messages、Store 的 fork／switch、现有 CLI 资源管理。
- Produces: 活动路径上的真实模型请求和三个互斥恢复参数；Agent 核心源代码不改。

- [x] **Step 1: 写 Agent 分叉与空响应反馈集成测试**

在 `test_agent.py` 新增两轮真实 Agent＋真实 JsonlSessionStore 测试。第一轮 FakeModel 依次返回空响应和正常回答，使 `_EMPTY_RESPONSE_FEEDBACK` 被持久化；从第一轮 `run_completed` 节点 fork 后，第二轮 Agent 使用新 FakeModel 和新 Run／Turn ID。

断言第二次请求的 roles 为：

```python
["system", "user", "assistant", "user", "assistant", "user"]
```

断言历史内容依次包含第一次任务、空 assistant、空响应反馈、正常回答和第二次任务；run_id 不复用，选择记录不出现在请求中。再从空响应反馈之前的 message 节点分叉一次，断言后续反馈和正常回答不进入新分支，证明上下文不是全文件 message 串联。

保留一个不传 session 的既有直接回答测试，证明内存模式不变。

- [x] **Step 2: 写 CLI fork／switch 与互斥参数失败测试**

扩展 RecordingModel 工厂，先创建第一轮，再从指定历史节点执行：

```python
assert cli.main([
    "--prompt", "分叉任务", "--fork", fork_target
]) == 0
assert cli.main([
    "--prompt", "切换任务", "--switch", old_leaf
]) == 0
```

分别从 RecordingModel.requests 断言只出现目标活动路径，不出现另一分支内容；stdout 每次只有最终回答，stderr 为空，数据目录只有一个 JSONL 且没有锁文件。

新增以下独立断言：

- `--resume` 与 `--fork`、 `--fork` 与 `--switch` 同用时 argparse 返回 2，不创建 Writer、不调用模型。
- `--fork ""` 和 `--switch ""` 返回 2，stderr 提示 EVENT_ID 不能为空。
- 未知 EVENT_ID 返回 1，stdout 为空，stderr 含“节点”且不包含测试 API Key。
- switch 非叶返回 1，文件字节不变且锁释放。
- 普通 `--resume` 遇到失败活动分支仍返回 1；显式 fork 到之前节点可正常运行。
- 运行时 AgentError 和 Ctrl+C 的既有 client 清理、锁释放和 stdout 契约不回归。

- [ ] **Step 3: 运行目标测试并确认 RED**

Run: `uv run pytest tests/unit/test_agent.py tests/unit/test_cli.py -k "fork or switch or branch or empty_response" -q`

Expected: 新增 Agent 测试因 Store 集成未完成处而失败或新 CLI 参数无法识别；根据失败修正实现，不删除历史断言。

- [x] **Step 4: 添加互斥参数并统一选择流程**

在 `build_parser()` 中把现有 `--resume` 移入互斥组，再添加：

```python
    session_group = parser.add_mutually_exclusive_group()
    session_group.add_argument(
        "--resume",
        action="store_true",
        help="恢复当前工作区最近修改且正常完成的会话，再运行新提示",
    )
    session_group.add_argument(
        "--fork",
        metavar="EVENT_ID",
        help="从当前工作区最近会话的任意历史内容节点分叉，再运行新提示",
    )
    session_group.add_argument(
        "--switch",
        metavar="EVENT_ID",
        help="切换到当前工作区最近会话的已有内容叶节点，再运行新提示",
    )
```

`_run()` 中保持配置校验先于会话创建，并使用单一选择流程：

```python
    for option_value in (args.fork, args.switch):
        if option_value is not None and not option_value.strip():
            raise ConfigurationError("EVENT_ID 不能为空")

    if args.fork is not None:
        session = store.fork_latest(root, args.fork)
    elif args.switch is not None:
        session = store.switch_latest(root, args.switch)
    elif args.resume:
        session = store.resume_latest(root)
    else:
        session = store.create(root)
```

`with session` 仍位于 `async with client` 之外。Agent 构造、result 输出、AgentError 和 KeyboardInterrupt 分类不变；不打印 event_id、树或恢复提示到 stdout。

- [x] **Step 5: 运行 Agent、CLI 与离线回归**

Run: `uv run pytest tests/unit/test_agent.py tests/unit/test_cli.py tests/unit/test_sessions.py -q`

Expected: 全部通过；完整消息、分叉、切换、错误和取消路径均有断言。

Run: `uv run pytest -m "not live"`

Expected: 全部离线测试通过。记录真实数量，不套用第 12 章的 250 项基线。

Run: `uv run ruff check src/coding_agent/cli.py tests/unit/test_agent.py tests/unit/test_cli.py`

Expected: 通过。

---

## Task 4: 添加三个独立操作系统进程的分支场景

**Files:**
- Modify: `tests/scenarios/test_session_resume.py`

**Interfaces:**
- Consumes: 真实 Agent、JsonlSessionStore、fork_latest／switch_latest 和 subprocess。
- Produces: 跨进程创建、历史节点分叉、切回旧叶、原始字节前缀与活动消息隔离证据。

- [x] **Step 1: 扩展子进程协议并保留两进程恢复测试**

保留现有 `test_session_resumes_across_two_operating_system_processes()` 不变或只做必要参数适配。扩展 PROGRAM，使 mode 支持 `create`、`resume`、`fork`、`switch`，目标 ID 通过独立 argv 传入；create／resume 传空字符串目标。子进程输出 JSON 增加：

```python
{
    "messages": [
        {"role": message.role, "content": message.content}
        for message in model.requests[0].messages
    ],
    "active_event_id": session.active_event_id,
}
```

子进程继续使用空 ToolRegistry 和 OneResponseModel。父进程 `run_process()` 保留 `[sys.executable]` 后在 `sys.flags.no_site` 时追加 `-S` 的逻辑，统一 `PYTHONUTF8=1`、30 秒超时和 UTF-8 捕获，不得在本机测试中意外去掉 `-S`。

- [x] **Step 2: 写三进程创建／分叉／切换测试**

新增 `test_session_fork_and_switch_across_three_operating_system_processes()`：

1. 进程一 create：任务“主线任务”，回答“主线回答”。父进程定位唯一 JSONL，保存 `first_bytes`，解析第一条 user message 的 event_id 为 `fork_target`，第一轮 run_completed 的 event_id 为 `main_leaf`。
2. 进程二 fork `fork_target`：任务“旁支任务”，回答“旁支回答”。断言第二次请求含 system、主线 user、旁支 user，不含“主线回答”；保存 `second_bytes` 并断言 `second_bytes.startswith(first_bytes)`。
3. 进程三 switch `main_leaf`：任务“主线继续”，回答“主线完成”。断言第三次请求含 system、主线任务、主线回答、主线继续，不含旁支任务／回答；最终文件以 `second_bytes` 为前缀。
4. 断言全程只有一个 `.jsonl`，每次进程退出后没有 `.lock`，三次 returncode 都为 0；失败断言包含对应 stdout／stderr。

这个场景故意从第一条 user message 分叉，使原 run_completed 仍是另一个内容叶，三次进程即可同时覆盖非叶 fork 和切回旧叶，不需要用同进程重开冒充第四个进程。

- [x] **Step 3: 运行场景与完整离线测试**

Run: `uv run pytest tests/scenarios/test_session_resume.py -q`

Expected: 两个场景均通过；一个验证两进程普通恢复，一个验证三进程分叉／切换。

Run: `uv run pytest -m "not live"`

Expected: 全部离线测试通过，无真实模型或网络依赖。

Run: `uv run ruff check tests/scenarios/test_session_resume.py`

Expected: 通过。

---

## Task 5: 写作第 13 章、原创配图与同步项目文档

**Files:**
- Create: `book/core/13-session-tree-branching.md`
- Create: `book/assets/images/chapter-13/session-tree-active-path.svg`
- Create: `book/assets/images/chapter-13/branch-selection-append-only.svg`
- Modify: `book/index.md`
- Modify: `book/roadmap.md`
- Modify: `zensical.toml`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/plans/2026-12-05-chapter-13-session-tree-branching.md`

- [x] **Step 1: 按最终实现撰写章节**

正文标题为“第 13 章：会话树、分叉与分支切换”，依次包含：

1. **学习目标**：解释 parent_id 树、内容叶、活动路径、消息投影、只追加分叉和分支切换。
2. **前置知识**：版本化 JSONL、完整消息恢复、运行事件与消息分离、写锁、新 Run／Turn。
3. **故障或需求演示**：一次回答后想尝试另一种方案，线性覆盖会丢失旧路线，复制整个文件又产生难管理的会话副本。
4. **原理一：树与活动路径**：从活动叶回溯根，旁支保留但不进入模型上下文；内容叶与物理最后一行不同。
5. **原理二：选择也是事实**：branch_selected 的 parent、target、reason，为什么它不能成为内容节点或消息。
6. **原理三：分叉不是时间倒流**：只切换模型历史，工作区、Git 和旧工具副作用不会回滚或重放。
7. **实现一：SessionTree**：ID／children 索引、路径回溯、消息缓存、严格结构校验。
8. **实现二：两阶段追加**：写盘前 validate，flush／fsync 后 commit，失败时不推进内存活动节点。
9. **实现三：Store 与 CLI**：最近工作区会话、任意节点 fork、叶节点 switch、互斥参数和锁释放。
10. **恢复边界**：普通 resume 仍要求活动路径正常完成；显式选择异常路径之前的历史不是自动崩溃恢复。
11. **测试**：列出实际树单元、Store、Agent、CLI 和跨进程场景，结果只按真实输出记录。
12. **对照实验**：在临时会话副本中从中间节点分叉，观察新请求不包含旁支；把 switch 指向非叶，观察拒绝和文件不变。
13. **常见错误**：把物理末行当活动叶、把全文件 message 当上下文、把选择记录当消息、让选择记录成为内容父节点、改写 header、把分支当文件回滚。
14. **练习**：只读打印内容树和各叶消息数量；为一个三分支文件手算活动路径；讨论为何本章不需要复制工作区。
15. **开源源码阅读**：使用固定提交，区分参考项目事实与本章最小决策。
16. **本章小结与检查点**：只勾选实际实现和验证项目；真实模型、CI、Pages 未执行时明确写“未验证”。

正文至少使用 `!!! tip`、`!!! warning`、`!!! note` 各一次，分别解释只追加历史可审计、分支不会回滚工作区副作用、旧线性文件无需迁移。代码与最终模块一致，不展示压缩、ContextEdit、分支摘要、交互树浏览器或会话导入导出 API。

- [x] **Step 2: 绘制两张原创 SVG**

`session-tree-active-path.svg` 展示根、两个内容分支、活动叶和回溯路径；用不同视觉编码区分“内容节点”“选择元数据”“进入模型的消息”，并明确物理最后一行不一定是活动叶。

`branch-selection-append-only.svg` 展示旧 JSONL 字节前缀保持不变、追加 branch_selected、从 target 追加新内容，以及 flush／fsync 成功后才更新内存活动路径；标注不重写、不回滚工作区、不重放工具。

两张图使用浅色背景、深色文字、统一圆角与箭头、UTF-8、合法 XML、足够对比度和字体回退，不使用外部图片、脚本、远程引用或项目 Logo。正文相对链接为：

```markdown
![会话树、活动路径与消息投影](../assets/images/chapter-13/session-tree-active-path.svg)

![只追加的分支选择与写盘提交边界](../assets/images/chapter-13/branch-selection-append-only.svg)
```

- [x] **Step 3: 写入固定源码阅读地图**

正文使用以下已核对的固定提交，不把参考项目能力描述成本仓库已有能力：

- Pi：`earendil-works/pi@71474f5dd97855eb6a53e397514f72259a97754c` 的 `packages/coding-agent/src/core/session-manager.ts` 与 `docs/session-format.md`。该版本用 entry id／parentId 在同一 JSONL 内构树，以当前 leaf 回溯构建活动路径；还包含 compaction、branch summary、ContextEdit、label 和扩展 entry。本书只借鉴单文件树、活动叶和只追加导航，不复制这些后续能力。
- Kimi Code：`MoonshotAI/kimi-code@8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d` 的 `docs/en/guides/sessions.md`。该版本文档以工作目录组织会话，区分 `state.json` 和 `agents/*/wire.jsonl`，提供 `--continue`、指定 session 和 `/fork`；其 `/fork` 创建独立副本且不会把用户切离原会话。本书本章采用同一文件内分叉，语义不同，不宣称兼容或复制其会话管理功能。
- 本书决策：`branch_selected` 是为当前最小内核定义的导航元数据，不声称来自 Pi 的同名字段；不引入 branch summary 或压缩。

固定链接：

```text
https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/session-manager.ts
https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/docs/session-format.md
https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/docs/en/guides/sessions.md
```

- [x] **Step 4: 同步导航、路线、README 与 AGENTS**

`zensical.toml` 在第三部分追加：

```toml
    { "第 13 章：会话树、分叉与分支切换" = "core/13-session-tree-branching.md" },
```

`book/index.md` 把第 13 章加入第三部分可点击列表，后续只展示第 14 章“统一权限、审批与工作区信任（尚未开始）”。`book/roadmap.md` 把第 13 章改为正文链接；只有实现、测试和构建实际通过后才写“第 1–13 章已完成”，只有推送和 Pages 核对后才写“已发布”。第 14–16 章保持未完成，M3 保持未验收。

`README.md` 当前能力增加同一 JSONL 会话树、活动路径恢复、fork／switch 和原始记录不改写；运行示例增加：

```bash
uv run coding-agent --prompt "从历史节点尝试另一种方案" --fork EVENT_ID
uv run coding-agent --prompt "回到另一个分支继续" --switch EVENT_ID
```

说明 EVENT_ID 目前来自会话记录，本章没有交互式节点浏览器；分支只切换模型历史，不回滚文件或 Git，不重放工具。验证数字和发布状态必须来自本任务真实输出。

`AGENTS.md` 当前阶段增加 SessionTree、选择记录、活动路径、CLI 参数和恢复边界；下一阶段只进入第 14 章，不提前实现权限矩阵。路线 spec 更新第三部分实际进度。本计划实施后追加 Implementation Record，记录实际文件、行为偏差、命令输出和未验证项；复选框只能在对应步骤真实完成后勾选。

- [x] **Step 5: 运行完整默认测试与静态检查**

Run: `uv run pytest`

Expected: 默认全量通过；live 测试按现有保护默认跳过。记录实际通过、跳过数量。

Run: `uv run pytest -m "not live"`

Expected: 离线全量通过，真实模型测试被取消选择。

Run: `uv run ruff check .`

Expected: 通过。

Run: `uv run ruff format --check .`

Expected: 通过。若只有本章 Python 文件需要格式化，先针对这些文件运行 `uv run ruff format <files>`，再重跑全仓检查，不格式化无关文件。

- [x] **Step 6: 验证两个 CLI 入口与帮助契约**

Run: `uv run coding-agent --help`

Expected: 通过；帮助包含 `--resume`、`--fork`、`--switch`，不包含权限矩阵、Docker、压缩、MCP 或交互式树浏览参数。

Run: `uv run python -m coding_agent --help`

Expected: 通过，stdout／stderr 和退出码符合既有 CLI 契约。

若本机 console 入口仍被 `.pth` GBK 问题阻断，记录原始错误和“本机 console 未验证”，使用模块入口完成本机检查；不得把历史 CI 成功写成本次本机结果。

- [x] **Step 7: 构建并检查书籍产物**

优先运行：

```bash
uv run zensical build --clean
```

若本机入口仍受既有 `.pth` GBK 问题阻断，使用既定替代命令：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m zensical build --clean
```

Expected: 构建成功且无 Broken link。随后运行：

```bash
.venv/Scripts/python.exe -S -c "from pathlib import Path; import xml.etree.ElementTree as ET; root=Path('site'); page=root/'core'/'13-session-tree-branching'/'index.html'; images=[root/'assets'/'images'/'chapter-13'/'session-tree-active-path.svg', root/'assets'/'images'/'chapter-13'/'branch-selection-append-only.svg']; assert page.is_file(), page; [ET.parse(image) for image in images]; assert all(image.is_file() for image in images); print('chapter HTML and 2 SVG files verified')"
```

Expected: 输出 `chapter HTML and 2 SVG files verified`。

- [x] **Step 8: 最终范围、敏感信息与差异审查**

Run: `git diff --check`

Expected: 无空白错误。

Run: `git status --short`

Expected: 只出现本计划 File Map 中第 13 章相关文件；`site/`、`.venv/`、缓存、临时会话、锁文件、API Key 和其他秘密不进入版本控制。

人工逐项核对：

- 旧线性会话可读；普通记录 parent 接活动节点，所有 event_id 唯一，缺失父、多根和环均被拒绝。
- 任意内容节点可 fork，只有内容叶可 switch；选择元数据不进入内容树、活动路径或模型消息。
- 恢复只投影活动路径 message，旁支不串入；空响应反馈在同一活动路径上仍完整。
- 文件原始字节前缀不变；flush／fsync 失败不推进内存状态；第二 Writer 和异常路径锁行为不回归。
- 普通 resume 的 Run 终态限制不变；显式选择只开启新 Run，不自动重放工具或回滚工作区。
- 三个独立操作系统进程场景真实运行；无 Session 的 Agent、CLI stdout、事件、取消、finish 和 Shell 清理不回归。
- 第 14–16 章及后续能力没有提前落地；书籍检查点、测试数字、CI、Pages 和真实模型状态均与实际执行一致。

未经用户明确授权，停在已验证的工作树，不提交、不推送、不宣称发布。

---

## Execution Acceptance

实施完成必须同时具备以下可观察结果：

1. `FORMAT_VERSION = 1` 和旧线性 JSONL 保持兼容；所有记录只追加，分叉和切换不重写任何旧字节。
2. SessionTree 能校验唯一 ID、单一根、父节点存在、无环和选择来源，并正确维护内容 children 与活动叶。
3. 用户可从任意历史内容节点 fork、切换到已有内容叶；重启后活动选择保持，普通恢复只读取活动路径。
4. branch_selected 持久化 parent、target_event_id 和 fork／switch reason，但不进入内容树、模型上下文或消息数量。
5. Agent 请求只包含活动路径上的 user／assistant／tool／内部反馈消息，不包含旁支和运行事件；新 Run／Turn ID 不复用旧 ID。
6. 普通 resume 仍拒绝活动路径失败、取消和未完成 Run；显式分支选择不自动重放工具，不回滚工作区或 Git。
7. CLI 三个恢复参数互斥，成功 stdout 仍只有最终回答；未知目标、非法叶、写盘失败和取消路径均不遗留新锁。
8. 两进程普通恢复和三进程创建／分叉／切换场景真实通过；原始字节前缀、消息隔离和单 JSONL 都有断言。
9. 默认测试、离线筛选、Ruff、两个 CLI 入口和书籍构建按实际环境验证；第 13 章正文、导航和两张 SVG 构建成功。
10. 第 14–16 章及后续能力没有提前落地；CI、Pages 和真实模型若未运行，明确保留为未验证。

---

## Implementation Record（2026-12-05）

### 实际交付

- 新建 `src/coding_agent/session_tree.py`，实现内容树索引、唯一 ID、活动路径、消息投影、内容叶、fork／switch 目标规则、严格选择记录校验与两阶段提交。
- 修改 `src/coding_agent/sessions.py`，Writer 使用 SessionTree；Store 新增 `fork_latest()`／`switch_latest()`，加载和显式选择失败均释放本次锁。
- 修改 `src/coding_agent/cli.py`，以互斥组接入 `--resume`、`--fork EVENT_ID`、`--switch EVENT_ID`；成功 stdout 仍只有最终回答。
- 未修改 `src/coding_agent/agent.py`、事件协议、消息协议、运行依赖或工作流。
- 新建并扩充树、Store、Agent、CLI 单元测试；跨进程场景保留两进程普通恢复，新增三进程创建／分叉／切换。
- 新建第 13 章正文和两张原创 SVG，同步首页、路线、Zensical 导航、README、AGENTS 和章节路线 spec。

### 设计补充：Run 中间分叉

计划正文之外补充了 `SessionTree.run_reset_index`。每次显式选择后把它设为当前活动路径长度；普通恢复校验只允许该位置之后的第一个新 `RunStarted` 替换旧未完成 Run，并立即消费这次重置机会。没有选择时行为与第 12 章一致，普通嵌套 Run 仍拒绝。正文“实现二”已经解释该边界，单元测试与跨进程场景均覆盖从旧 Run 中间分叉。

### 实际验证结果

| 检查 | 实际结果 |
| --- | --- |
| `tests/unit/test_session_tree.py` | 21 项通过 |
| 会话树与存储目标测试 | 40 项通过 |
| 编解码与既有 Agent 回归 | 56 项通过 |
| Agent 与 CLI 完整目标测试 | 71 项通过 |
| `tests/scenarios/test_session_resume.py` | 2 项通过：两进程恢复与三进程创建／分叉／切换 |
| 默认 `pytest -q` | 290 项通过、7 项跳过 |
| `pytest -m "not live" -q` | 290 项通过、5 项跳过、2 项取消选择 |
| `ruff check .` | 通过 |
| `ruff format --check .` | 通过，57 个文件已格式化 |
| `python -m coding_agent --help` | 通过，帮助包含互斥的 resume／fork／switch |
| `.venv/Scripts/coding-agent.exe --help` | 未验证：既有 `.pth` 在 site 初始化时触发 GBK `UnicodeDecodeError` |
| `python -m zensical build --clean` | 构建成功，No issues found |
| 本章 HTML 与两张 SVG | 文件存在，标题存在，两张 SVG 均通过 XML 解析 |
| `git diff --check` | 无空白错误；仅报告既有 LF→CRLF 提示 |
| 敏感信息扫描 | 工作区未发现匹配 `sk-` 长密钥的内容 |

本机 `uv run` 和普通 console 仍受既有 `.pth` GBK 问题阻断。pytest、Ruff、模块入口和书籍构建均使用 `python -S -m ...` 与显式项目 `PYTHONPATH` 执行，没有修改无关环境。

三个标记为“确认 RED”的历史步骤没有在本次最终记录中保留可独立核对的输出，因此保持未勾选；没有用最终 GREEN 结果倒填 RED 证据。所有最终实现、写入和回归步骤均已按实际结果勾选。

### 保留边界

- 真实模型测试未运行。实现提交 `48e5193` 的 CI 运行 `47407801666` 已在 Ubuntu 和 Windows 全部通过，包括 console 与 module 入口；Publish book 运行 `47407801554` 的构建与 Pages 部署均成功，线上正文和两张 SVG 已核对。
- 实现已提交并推送；本次发布验证记录将另行提交，不预先记录其提交 ID。
- 第 14–16 章、M3 验收、压缩、ContextEdit、分支摘要、交互式树浏览器、工作区回滚和副作用重放均未实现。
