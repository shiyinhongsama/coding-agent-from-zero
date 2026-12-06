# 第 16 章：崩溃恢复与副作用不重放 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans in the current session to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking. Do not use subagents for this repository task.

**Goal:** 为现有 JSONL 会话树增加跨平台崩溃写锁、显式恢复分析、只追加中断诊断和不重放副作用的新 Run 恢复入口，并用真实操作系统进程崩溃测试、双平台 CI、中文正文与真实 dogfooding 完成 M3 验收。

**Architecture:** 将操作系统锁放入独立 `session_lock.py`，将活动 Run 检查和恢复计划放入不写文件、不执行工具的 `recovery.py`。`JsonlSessionStore` 负责严格加载和应用只追加恢复计划，Agent 正常循环不变；CLI 只增加 `--recover` 与安全诊断输出。损坏记录始终失败关闭，旧工具 handler 不参与恢复。

**Tech Stack:** Python 3.12+、uv、asyncio、dataclasses、pathlib、JSONL、POSIX `fcntl.flock`、Windows `msvcrt.locking`、pytest 真实子进程、Ruff、Zensical、原创 SVG、GitHub Actions；不新增第三方运行依赖。

## Global Constraints

- 只完成第 16 章“崩溃恢复与副作用不重放”和 M3 验收，不实现第 17 章流式终端、Git 检查点、SQLite、扩展、MCP、子 Agent、ACP、SSH 或后台任务。
- 已确认设计位于 `docs/superpowers/specs/2026-12-05-chapter-16-crash-recovery-design.md`；改变公开语义前先说明原因和影响。
- 不自动重放或重试旧工具，不回滚文件、Git、网络或外部副作用，不伪造未决调用的真实 `ToolResultReceived`。
- `FORMAT_VERSION` 保持 1；新增 kind 为 `tool_call_interrupted` 和 `run_interrupted`，并显式注册到事件编解码与 SessionTree。
- `--resume` 仍只恢复最后正常完成或 header-only 会话；`--recover` 处理异常 Run 与尚未开启新 Run 的选择边界，二者和 fork／switch 互斥。
- 恢复诊断只写会话与 stderr；成功 stdout 仍只有最终回答。报告不包含完整工具参数或秘密。
- 不自动截断、跳过或修复损坏 JSONL；格式错误必须带路径与行号，加载失败不得改变原文件。
- 锁文件持久存在不代表有活跃写入者；测试必须检查能否重新获取操作系统锁，而不是检查文件是否消失。
- 普通测试不需要真实模型、Docker、网络或真实用户目录；真实模型单独标记并默认隔离。
- 本机 console 入口已知受 `.pth` GBK 问题阻断，使用既定 `python -S -m ...` 与显式 PYTHONPATH 替代；不在本章修复无关环境。
- 本机没有 Docker，第 15 章真实 Docker 结果来自已核对的 Ubuntu CI；不得把本机恢复测试描述成 Docker 测试。
- 新章节按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织，示例来自最终实现。
- 未经用户另行明确要求，不执行 commit、push 或其他 Git 写操作；各 Task 完成后保留可审阅差异。
- 不提前写入通过数量、CI、Pages 或 dogfooding 结果；最终文档只记录实际命令输出。

---

## Current State and File Map

计划基线为 `2c0eb3c`，第 1–15 章已发布。当前 `Agent` 在工具 handler 前持久化 `ToolCallStarted`，在 handler 后先写 tool message、再写 `ToolResultReceived`；`resume_latest()` 拒绝异常 Run；`.lock` 独占创建会在崩溃后留下逻辑锁。本计划开始前只有第 16 章设计文档是未跟踪文件，不覆盖它。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/session_lock.py` | 新建：POSIX／Windows 非阻塞排他锁、持有描述符、幂等释放 |
| `src/coding_agent/sessions.py` | 修改：接入 OS 锁、严格行级加载、复用活动 Run 检查、应用恢复计划、暴露报告 |
| `src/coding_agent/events.py` | 修改：新增 ToolCallInterrupted、RunInterrupted 和联合类型 |
| `src/coding_agent/session_records.py` | 修改：两类事件的显式编码／解码 |
| `src/coding_agent/session_tree.py` | 修改：注册两类内容节点 |
| `src/coding_agent/recovery.py` | 新建：活动 Run 检查、恢复报告、恢复动作、诊断消息；不执行 I/O |
| `src/coding_agent/cli.py` | 修改：新增 `--recover`、选择 recover_latest、输出安全诊断 |
| `src/coding_agent/agent.py` | 不改公共契约；只运行回归证明正常循环不漂移 |
| `tests/unit/test_session_lock.py` | 新建：同进程互斥、释放后重取、持久锁文件语义 |
| `tests/scenarios/test_session_lock_processes.py` | 新建：活跃进程冲突、异常退出后重新获取锁 |
| `tests/unit/test_sessions.py` | 修改：锁断言、行级错误、普通 resume 提示与恢复 Store 行为 |
| `tests/unit/test_events.py` | 修改：新事件字段校验 |
| `tests/unit/test_session_records.py` | 修改：新事件 round-trip 和非法载荷 |
| `tests/unit/test_session_tree.py` | 修改：新内容节点接受与非法信封拒绝 |
| `tests/unit/test_recovery.py` | 新建：纯恢复分析、多调用、选择边界、冲突和诊断消息 |
| `tests/unit/test_cli.py` | 修改：参数互斥、recover 分派和 stderr／stdout 契约 |
| `tests/scenarios/test_crash_recovery.py` | 新建：真实 `os._exit()` 副作用崩溃、跨进程恢复与第三进程核对 |
| `book/core/16-crash-recovery.md` | 新建：第 16 章正文 |
| `book/assets/images/chapter-16/crash-window.svg` | 新建：副作用与结果之间的崩溃窗口 |
| `book/assets/images/chapter-16/recovery-flow.svg` | 新建：严格加载、只追加恢复与新 Run 流程 |
| `book/index.md`、`book/roadmap.md`、`zensical.toml` | 修改：第 16 章入口、导航与实际 M3 状态 |
| `README.md`、`AGENTS.md` | 修改：recover 用法、安全边界、实际测试结果 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 修改：第 16 章实际进度与 M3 验收事实 |
| `docs/superpowers/plans/2026-12-06-chapter-16-crash-recovery.md` | 本计划；实施时逐项勾选并记录真实偏差与结果 |

不修改 `pyproject.toml`、`uv.lock`、`.github/workflows/ci.yml` 或 `.github/workflows/book.yml`：现有离线测试和书籍构建命令已经覆盖本章。

## Fixed Public Contracts

```python
@dataclass(frozen=True, slots=True)
class RecoveryCall:
    call_id: str
    name: str
    step: int


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    session_id: str
    run_id: str | None
    previous_state: Literal[
        "unfinished", "failed", "cancelled", "interrupted", "selected"
    ]
    interrupted_calls: tuple[RecoveryCall, ...] = ()
    not_started_calls: tuple[RecoveryCall, ...] = ()
    result_event_missing_calls: tuple[RecoveryCall, ...] = ()
```

`RecoveryReport.run_id is None` 只表示选择边界。`interrupted_calls` 包含本次新发现及此前已有中断标记的未决调用；`not_started_calls` 包含本次及此前已补诊断的未开始调用；`result_event_missing_calls` 表示 tool 内容已保存、结果事件缺失，不属于副作用未知。

```python
@dataclass(frozen=True, slots=True)
class RecoveryAction:
    call: RecoveryCall
    disposition: Literal["interrupted", "not_started"]
    needs_marker: bool
    needs_message: bool


@dataclass(frozen=True, slots=True)
class RecoveryPlan:
    report: RecoveryReport
    turn_id: str | None
    next_sequence: int
    active_step: int | None
    append_run_interrupted: bool
    actions: tuple[RecoveryAction, ...]
```

`plan_recovery(tree: SessionTree, *, session_id: str) -> RecoveryPlan` 是纯函数。正常完成或 header-only 会话抛 `SessionRecoveryError`；选择边界返回空 actions；异常 Run 返回需要追加的最小动作集合。

`SessionWriter.recovery_report` 对普通 Writer 返回 None，对 recover 返回报告。`SessionSink` 和 `AgentResult` 不变。

### Task 1: 操作系统级会话锁

**Files:**
- Create: `src/coding_agent/session_lock.py`
- Create: `tests/unit/test_session_lock.py`
- Create: `tests/scenarios/test_session_lock_processes.py`
- Modify: `src/coding_agent/sessions.py:86-107,113-129,247,359`
- Modify: `tests/unit/test_sessions.py`
- Modify: `tests/scenarios/test_session_resume.py:100-105`

**Interfaces:**
- Consumes: 现有 `SessionLockError`、SessionWriter 生命周期和 `.jsonl.lock` 路径。
- Produces: `SessionLock(path: Path)`、`acquire() -> None`、`release() -> None`；后续所有 Store 打开方式使用同一锁实现。

- [x] **Step 1: 写同进程失败测试**

```python
from pathlib import Path

import pytest

from coding_agent.errors import SessionLockError
from coding_agent.session_lock import SessionLock


def test_lock_rejects_second_holder_and_can_be_reacquired(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl.lock"
    first = SessionLock(path)
    first.acquire()
    try:
        with pytest.raises(SessionLockError, match="写入者"):
            SessionLock(path).acquire()
    finally:
        first.release()
        first.release()

    second = SessionLock(path)
    second.acquire()
    second.release()
    assert path.exists()
```

- [x] **Step 2: 运行测试确认模块尚不存在**

Run: `uv run pytest tests/unit/test_session_lock.py -q`
Expected: FAIL，导入 `coding_agent.session_lock` 失败；不得先创建空实现让红灯消失。

- [x] **Step 3: 实现最小跨平台锁**

```python
from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO

from coding_agent.errors import SessionLockError


class SessionLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._stream: BinaryIO | None = None

    def acquire(self) -> None:
        if self._stream is not None:
            raise SessionLockError(f"会话锁已获取: {self.path}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("a+b")
        try:
            stream.seek(0)
            if stream.read(1) == b"":
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            stream.close()
            raise SessionLockError(f"会话已有写入者或无法加锁: {self.path}") from exc
        except BaseException:
            stream.close()
            raise
        self._stream = stream

    def release(self) -> None:
        stream = self._stream
        if stream is None:
            return
        self._stream = None
        try:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()
```

在 `sessions.py` 删除旧 `_SessionLock`，导入 `SessionLock`，把所有类型标注和构造位置替换为新类。锁释放时不 unlink。

- [x] **Step 4: 写真实进程冲突与崩溃释放测试**

子进程程序使用三种模式：`hold` 获取锁后打印 READY 并等待；`crash` 获取锁、打印 READY、刷新 stdout 后 `os._exit(17)`；`acquire` 获取并释放锁后退出 0。父测试必须先读到 READY，再发起下一次操作。

```python
def test_crashed_holder_does_not_block_next_process(tmp_path: Path) -> None:
    lock = tmp_path / "session.jsonl.lock"
    crashed = run_lock_process(lock, "crash")
    assert crashed.returncode == 17
    acquired = run_lock_process(lock, "acquire")
    assert acquired.returncode == 0, acquired.stdout + acquired.stderr
    assert lock.exists()
```

活跃 `hold` 场景使用 `Popen`，确认 READY 后运行 `acquire` 并非零、stderr 含“写入者”，最后在 finally 中 terminate／wait。命令构造沿用现有场景测试：`sys.executable`，父进程 `sys.flags.no_site` 时添加 `-S`，环境设置 `PYTHONUTF8=1`，超时 30 秒。

- [x] **Step 5: 更新旧锁断言并运行锁回归**

把 `assert not Path(f"{path}.lock").exists()` 改为获取并释放 `SessionLock` 的辅助函数，同时保留 JSONL 字节未改变断言。`test_session_resume.py` 不再要求 `sessions_dir.glob("*.lock") == []`，改为逐个获取／释放锁。

Run: `uv run pytest tests/unit/test_session_lock.py tests/scenarios/test_session_lock_processes.py tests/unit/test_sessions.py tests/scenarios/test_session_resume.py -q`
Expected: 全部 PASS；崩溃模式返回 17，活跃锁冲突不通过删除文件解决。

### Task 2: 中断事件及显式序列化

**Files:**
- Modify: `src/coding_agent/events.py`
- Modify: `src/coding_agent/session_records.py`
- Modify: `src/coding_agent/session_tree.py:13-24`
- Modify: `tests/unit/test_events.py`
- Modify: `tests/unit/test_session_records.py`
- Modify: `tests/unit/test_session_tree.py`

**Interfaces:**
- Consumes: 现有 Event、StepEvent、PermissionChecked 的校验和 round-trip 模式。
- Produces: `ToolCallInterrupted`、`RunInterrupted`；kind 分别为 `tool_call_interrupted`、`run_interrupted`。

- [x] **Step 1: 写字段校验与 round-trip 失败测试**

```python
def test_interrupted_events_validate_and_round_trip() -> None:
    from coding_agent.events import RunInterrupted, ToolCallInterrupted
    from coding_agent.session_records import event_from_record, event_to_payload

    events = [
        ToolCallInterrupted(
            run_id="run-test", turn_id="turn-test", sequence=8, step=2,
            call_id="call-2", reason="结果未持久化",
        ),
        RunInterrupted(
            run_id="run-test", turn_id="turn-test", sequence=9, step=2,
            reason="恢复时发现未完成 Run",
        ),
    ]
    for event in events:
        kind, payload = event_to_payload(event)
        assert event_from_record(record(kind, payload)) == event

    with pytest.raises(ValueError, match="call_id"):
        ToolCallInterrupted(
            run_id="run-test", turn_id="turn-test", sequence=1, step=1,
            call_id=" ", reason="结果未持久化",
        )
    with pytest.raises(ValueError, match="reason"):
        RunInterrupted(
            run_id="run-test", turn_id="turn-test", sequence=2, step=None,
            reason="",
        )
```

在 `test_session_tree.py` 添加合法 `tool_call_interrupted`／`run_interrupted` 记录可提交，以及缺少 run_id／turn_id 时拒绝的参数化用例。

- [x] **Step 2: 运行测试确认新类型尚不存在**

Run: `uv run pytest tests/unit/test_events.py tests/unit/test_session_records.py tests/unit/test_session_tree.py -q`
Expected: FAIL，导入新事件失败。

- [x] **Step 3: 实现事件与注册**

```python
@dataclass(frozen=True, slots=True)
class ToolCallInterrupted(StepEvent):
    call_id: str
    reason: str

    def __post_init__(self) -> None:
        StepEvent.__post_init__(self)
        if not self.call_id.strip():
            raise ValueError("中断工具事件 call_id 不能为空")
        if not self.reason.strip():
            raise ValueError("中断工具事件 reason 不能为空")


@dataclass(frozen=True, slots=True)
class RunInterrupted(Event):
    step: int | None
    reason: str

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if self.step is not None and self.step < 1:
            raise ValueError("中断事件 step 必须为 None 或大于 0")
        if not self.reason.strip():
            raise ValueError("中断事件 reason 不能为空")
```

将两类加入 `AgentEvent`。编码载荷分别包含 `sequence/step/call_id/reason` 与 `sequence/step/reason`；解码通过 `event_from_record()` 显式分支恢复，布尔 sequence、空 reason、无效 step 均转成 `SessionFormatError`。把两个 kind 加入 `_CONTENT_KINDS`。

- [x] **Step 4: 运行事件回归**

Run: `uv run pytest tests/unit/test_events.py tests/unit/test_session_records.py tests/unit/test_session_tree.py tests/unit/test_agent.py -q`
Expected: 全部 PASS；既有事件类型和 Agent 正常顺序不变。

### Task 3: JSONL 严格行级诊断

**Files:**
- Modify: `src/coding_agent/sessions.py:278-312`
- Modify: `tests/unit/test_sessions.py`

**Interfaces:**
- Consumes: `record_from_json()` 和 SessionTree 既有结构校验。
- Produces: `_load()` 对空白行、非法 UTF-8、非法 JSON、无换行末行的路径＋行号错误；后续 recover 自动继承该严格加载。

- [x] **Step 1: 写损坏输入参数化失败测试**

先创建正常会话并保存 `original = path.read_bytes()`，再分别注入 `b"\n"`、`b"{\"format_version\":"`、`b"\xff\n"`；另将原文件最后一个换行删除。每个用例在调用前保存损坏字节，调用后再次比较。

```python
with pytest.raises(SessionFormatError) as caught:
    store.resume_latest(tmp_path)
message = str(caught.value)
assert str(path) in message
assert "行" in message
assert expected_fragment in message
assert path.read_bytes() == damaged
```

`expected_fragment` 分别为“空白”、“JSON”、“UTF-8”、“换行”；无换行用例必须定位原文件最后一行。

- [x] **Step 2: 确认当前加载器未满足诊断**

Run: `uv run pytest tests/unit/test_sessions.py -q`
Expected: 新用例 FAIL；特别是空白行会被跳过、非法 JSON 没有统一行号、无换行末行会被接受。

- [x] **Step 3: 使用二进制逐行读取并附加上下文**

```python
records: list[SessionRecord] = []
with path.open("rb") as stream:
    for line_number, raw_line in enumerate(stream, start=1):
        if not raw_line.endswith(b"\n"):
            raise SessionFormatError(
                f"会话 {path} 第 {line_number} 行未以换行结束，可能发生截断"
            )
        if not raw_line.strip():
            raise SessionFormatError(f"会话 {path} 第 {line_number} 行为空白记录")
        try:
            line = raw_line.decode("utf-8")
            records.append(record_from_json(line))
        except UnicodeError as exc:
            raise SessionFormatError(
                f"会话 {path} 第 {line_number} 行不是合法 UTF-8"
            ) from exc
        except SessionFormatError as exc:
            raise SessionFormatError(
                f"会话 {path} 第 {line_number} 行 JSON 或信封无效: {exc}"
            ) from exc
```

保留之后的版本头、事件和 SessionTree 校验；结构校验异常也应在 `_load` 外层补充同一路径和对应行号。不得把损坏行过滤掉。

- [x] **Step 4: 运行会话格式回归**

Run: `uv run pytest tests/unit/test_sessions.py tests/unit/test_session_records.py tests/unit/test_session_tree.py tests/scenarios/test_session_resume.py -q`
Expected: 全部 PASS；损坏输入字节保持不变。

### Task 4: 纯活动 Run 检查与恢复计划

**Files:**
- Create: `src/coding_agent/recovery.py`
- Create: `tests/unit/test_recovery.py`
- Modify: `src/coding_agent/sessions.py:314-341`

**Interfaces:**
- Consumes: SessionTree.active_path／messages／run_reset_index、Task 2 新事件、Task 3 严格记录。
- Produces: `inspect_active_run()`、`plan_recovery()`、`diagnostic_message()`、`RecoveryPlan`；Task 5 只消费这些接口。

- [x] **Step 1: 定义活动 Run 检查结果**

```python
@dataclass(frozen=True, slots=True)
class RunInspection:
    state: Literal[
        "empty", "selected", "unfinished", "completed",
        "failed", "cancelled", "interrupted",
    ]
    run_id: str | None
    turn_id: str | None
    records: tuple[SessionRecord, ...]
    next_sequence: int
    active_step: int | None
```

检查普通路径时验证顺序 Run 和匹配终态，最后返回最后一个 Run；选择边界之后没有新 RunStarted 时返回 selected，不分析旧前缀。普通嵌套 Run 抛 `SessionFormatError`。终态映射为 completed／failed／cancelled／interrupted，未完成返回 unfinished。

- [x] **Step 2: 写单调用与多调用失败测试**

测试辅助函数用真实 SessionWriter 写记录，再构造 `SessionTree(writer.records)`。单调用写 assistant＋ToolCallStarted，不写 tool 结果：

```python
plan = plan_recovery(SessionTree(writer.records), session_id=writer.session_id)
assert plan.report.previous_state == "unfinished"
assert plan.report.interrupted_calls == (
    RecoveryCall(call_id="call-1", name="write_file", step=1),
)
assert plan.append_run_interrupted is True
assert plan.actions == (
    RecoveryAction(
        call=RecoveryCall(call_id="call-1", name="write_file", step=1),
        disposition="interrupted", needs_marker=True, needs_message=True,
    ),
)
```

多调用 fixture 包含 call-1 完整结果、call-2 只有 started、call-3 只有 assistant 调用。断言 dispositions 只有 interrupted 与 not_started，call-1 没有 action，call-3 `needs_marker=False`。

- [x] **Step 3: 写结果已保存、冲突和选择边界测试**

覆盖：

```python
assert plan.report.result_event_missing_calls == (
    RecoveryCall(call_id="call-1", name="write_file", step=1),
)
assert plan.report.interrupted_calls == ()
assert plan.actions == ()
```

另有重复 started、重复 tool message、无 assistant 对应调用、结果事件无 tool message 等冲突，均断言 `SessionFormatError`。选择边界通过 `writer.select()` 后直接构造树，断言 state 为 selected、run_id 为 None、不追加 RunInterrupted。

增加非活动异常分支用例：先在主线写入未完成 call-old，再从正常完成的历史节点 fork 并完成 call-new；重新构造树后，plan 只包含活动路径的 call-new，报告和 actions 均不包含 call-old。该用例证明恢复器不会把离开的旧分支当成当前故障。

- [x] **Step 4: 运行纯分析测试确认红灯**

Run: `uv run pytest tests/unit/test_recovery.py -q`
Expected: FAIL，`coding_agent.recovery` 尚不存在。

- [x] **Step 5: 实现确定性分析和诊断消息**

按 assistant 消息中的调用顺序建立 expected；分别索引 started、tool messages、result events 和 interrupted markers，所有索引都拒绝重复。无 started 却有结果／marker 属于格式错误。已有 marker 且缺消息只生成 `needs_marker=False, needs_message=True` 的动作；有真实 tool message 但缺结果事件只进入 result_event_missing 报告。

```python
def diagnostic_message(action: RecoveryAction) -> Message:
    if action.disposition == "interrupted":
        text = "工具结果未持久化；副作用状态未知，旧调用未被自动重放。"
    else:
        text = "该工具调用从未进入执行；旧调用未被自动重放。"
    content = json.dumps(
        {
            "error": {
                "type": f"tool_{action.disposition}",
                "call_id": action.call.call_id,
                "message": text,
            }
        },
        ensure_ascii=False,
    )
    return Message(role="tool", content=content, tool_call_id=action.call.call_id)
```

解析已有恢复消息时只接受上述两种稳定 error.type；未开始调用却含普通 tool message 属于冲突。报告不包含 arguments。普通 resume 改为消费 `inspect_active_run()`：empty／completed 通过，其余错误建议 `--recover`，不再维护第二套 Run 状态机。

- [x] **Step 6: 运行分析与普通恢复回归**

Run: `uv run pytest tests/unit/test_recovery.py tests/unit/test_sessions.py tests/scenarios/test_session_resume.py -q`
Expected: 全部 PASS；普通 resume 的拒绝行为保留，错误新增 `--recover` 建议。

### Task 5: Store 应用只追加恢复并保证幂等

**Files:**
- Modify: `src/coding_agent/sessions.py`
- Modify: `tests/unit/test_recovery.py`
- Modify: `tests/unit/test_sessions.py`

**Interfaces:**
- Consumes: Task 4 RecoveryPlan／RecoveryAction／diagnostic_message。
- Produces: `JsonlSessionStore.recover_latest()`、`SessionWriter.recovery_report`；Task 6 和书籍使用该公开入口。

- [x] **Step 1: 写端到端 Store 失败测试**

```python
with store.recover_latest(tmp_path) as recovered:
    report = recovered.recovery_report
    assert report is not None
    assert report.run_id == "run-1"
    assert [call.call_id for call in report.interrupted_calls] == ["call-1"]
    kinds = [record.kind for record in recovered.records]
    assert kinds[-2:] == ["message", "run_interrupted"]
    assert json.loads(recovered.messages[-1].content)["error"]["type"] == (
        "tool_interrupted"
    )
    first_bytes = recovered.path.read_bytes()

with store.recover_latest(tmp_path) as repeated:
    assert repeated.recovery_report is not None
    assert repeated.recovery_report.previous_state == "interrupted"
    assert repeated.path.read_bytes() == first_bytes
```

另对正常完成和 header-only 调用 recover，断言 `SessionRecoveryError` 且字节不变；对 failed／cancelled 未决调用断言不新增第二个 Run 终态。

- [x] **Step 2: 写恢复途中再次失败的可恢复测试**

在 writer 应用第一个 marker 后模拟下一次 fsync 失败；关闭并重新 recover。断言已有 marker 不重复，缺失诊断消息和 RunInterrupted 被补齐。保留现有“失败写盘不推进内存父链”测试。

用 Task 4 的三调用 fixture 再做一次部分恢复：允许 call-2 的 marker 和消息写入，在 call-3 的诊断消息前失败。重新 recover 后，call-2 仍各只有一份 marker／消息，call-3 只有一份 `tool_not_started` 消息，最终只有一份 RunInterrupted。

- [x] **Step 3: 运行 Store 测试确认入口缺失**

Run: `uv run pytest tests/unit/test_recovery.py tests/unit/test_sessions.py -q`
Expected: FAIL，`recover_latest` 或 `recovery_report` 尚不存在。

- [x] **Step 4: 实现恢复应用**

SessionWriter 构造参数增加 `recovery_report: RecoveryReport | None = None`，保存为只读属性。`recover_latest()` 通过 `_open_latest(require_resumable=False)` 获取 Writer，在 try 中生成 plan；失败时 close 并原样抛出。

```python
sequence = plan.next_sequence
for action in plan.actions:
    if action.needs_marker:
        writer.append_event(
            ToolCallInterrupted(
                run_id=plan.report.run_id,
                turn_id=plan.turn_id,
                sequence=sequence,
                step=action.call.step,
                call_id=action.call.call_id,
                reason="恢复时发现工具结果未完整持久化",
            )
        )
        sequence += 1
    if action.needs_message:
        writer.append_message(
            diagnostic_message(action),
            run_id=plan.report.run_id,
            turn_id=plan.turn_id,
        )
if plan.append_run_interrupted:
    writer.append_event(
        RunInterrupted(
            run_id=plan.report.run_id,
            turn_id=plan.turn_id,
            sequence=sequence,
            step=plan.active_step,
            reason="恢复时发现未完成 Run",
        )
    )
writer._recovery_report = plan.report
return writer
```

实际实现用断言保证异常 Run 的 run_id／turn_id 非 None；选择边界不进入追加循环。不要实例化 ToolRegistry、Executor 或 ApprovalService。

- [x] **Step 5: 运行 Store 与全部会话回归**

Run: `uv run pytest tests/unit/test_recovery.py tests/unit/test_sessions.py tests/unit/test_agent.py tests/scenarios/test_session_resume.py tests/scenarios/test_permission_scenarios.py -q`
Expected: 全部 PASS；重复 recover 字节不变，Agent 正常完成路径不变。

### Task 6: CLI `--recover` 与真实副作用崩溃场景

**Files:**
- Modify: `src/coding_agent/cli.py:130-151,245-270`
- Modify: `tests/unit/test_cli.py`
- Create: `tests/scenarios/test_crash_recovery.py`

**Interfaces:**
- Consumes: `recover_latest()`、RecoveryReport、现有 Agent／ToolRegistry／ApprovalService。
- Produces: CLI recover 分派与安全诊断；可观察“不重复执行 handler”的跨进程证据。

- [x] **Step 1: 写 CLI 失败测试**

解析器断言 `--recover` 与 `--resume` 同时出现退出 2。运行层使用现有 monkeypatch Store／Agent 模式，验证 args.recover 时调用 recover_latest 而非 create／resume；stderr 包含工具名和 call_id，不包含 arguments；最终回答仍是 stdout 唯一非空内容。

```python
assert "--recover" in parser.format_help()
assert "call-recover" in result.stderr
assert "secret-argument" not in result.stderr
assert result.stdout.strip() == "恢复后的回答"
```

- [x] **Step 2: 实现 CLI 分支和诊断**

在 session_group 增加 store_true 参数，帮助文字为“显式恢复当前工作区最近异常会话，不重放旧工具，再运行新提示”。分派顺序为 fork、switch、recover、resume、create。诊断函数只消费 RecoveryCall 的 call_id／name／step。

```python
if args.recover:
    session = store.recover_latest(root)
elif args.resume:
    session = store.resume_latest(root)
else:
    session = store.create(root)
if session.recovery_report is not None:
    print_recovery_report(session.recovery_report, stream=sys.stderr)
```

`print_recovery_report()` 分别输出旧状态、interrupted、not started 和结果事件缺失；选择边界只输出已选择历史节点。不要输出 RecoveryAction 或原始 ToolCall.arguments。

- [x] **Step 3: 写真实崩溃场景子进程程序**

注册 `crash_after_write` 自定义工具，access 为 WRITE；使用 `ApprovalService(PermissionPolicy(PermissionMode.AUTONOMOUS, trusted=True))` 让该临时测试工具通过权限。Fake Model 首次返回 ToolCall。handler 以追加方式写 marker，flush＋fsync 后执行：

```python
os._exit(17)
```

handler 不返回 ToolResult，因此不会经过正常取消或 finally。所有路径来自临时命令行参数，不写真实用户目录。

- [x] **Step 4: 写父进程断言**

```python
workspace = tmp_path / "workspace"
workspace.mkdir()
data_dir = tmp_path / "data"
marker = workspace / "calls.txt"

first = run_crash_process(data_dir=data_dir, workspace=workspace, marker=marker)
assert first.returncode == 17
assert marker.read_text(encoding="utf-8").splitlines() == ["called"]
session_path = next((data_dir / "sessions").glob("*.jsonl"))
raw = session_path.read_text(encoding="utf-8")
assert '"kind":"tool_call_started"' in raw
assert '"kind":"tool_result_received"' not in raw

second = run_recovery_process(data_dir=data_dir, workspace=workspace, marker=marker)
assert second.returncode == 0, second.stdout + second.stderr
assert marker.read_text(encoding="utf-8").splitlines() == ["called"]
records = session_records(session_path)
assert sum(r["kind"] == "tool_call_interrupted" for r in records) == 1
assert sum(r["kind"] == "run_interrupted" for r in records) == 1
assert sum(r["kind"] == "run_started" for r in records) == 2
```

恢复进程调用 recover_latest，先输出报告，再用新 Fake Model 的最终文本完成新提示。第三个独立进程使用普通 resume 打开并关闭，断言记录数与字节不变、新 Run ID 不同、tool 诊断消息能被下一次模型请求看到。

- [x] **Step 5: 运行场景确认在实现前失败，再运行完整场景**

Run: `uv run pytest tests/scenarios/test_crash_recovery.py -q`
Expected before CLI／scenario completion: FAIL，缺少 recover 或场景入口。
Expected after implementation: PASS；marker 始终只有一行，第二个进程退出 0，第三个进程无重复诊断。

Run: `uv run pytest tests/unit/test_cli.py tests/scenarios/test_crash_recovery.py tests/scenarios/test_session_lock_processes.py -q`
Expected: 全部 PASS；参数互斥、stdout／stderr 和真实锁行为同时成立。

### Task 7: 第 16 章正文、配图与导航

**Files:**
- Create: `book/core/16-crash-recovery.md`
- Create: `book/assets/images/chapter-16/crash-window.svg`
- Create: `book/assets/images/chapter-16/recovery-flow.svg`
- Modify: `book/index.md`
- Modify: `book/roadmap.md`
- Modify: `zensical.toml`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/specs/2026-12-05-chapter-16-crash-recovery-design.md`

**Interfaces:**
- Consumes: Tasks 1–6 最终实现与真实测试输出。
- Produces: 可构建的第 16 章、项目使用说明和与代码一致的当前状态。

- [x] **Step 1: 写正文与两张 SVG**

正文先展示“handler 已写 marker、进程在 tool message 前退出”的故障，再解释为什么不能自动重放。实现段严格使用最终类名、事件 kind、CLI 参数和持久化顺序；明确 RunInterrupted 时间戳是恢复判定时间，恢复只写会话、不回滚 Workspace。

`crash-window.svg` 至少标出 ToolCallStarted、handler、副作用、tool message、ToolResultReceived 和中间崩溃点。`recovery-flow.svg` 至少标出 OS lock、严格加载、活动 Run 分析、只追加诊断、新 Run／Turn，以及“损坏记录 → 报错，不修复”的拒绝分支。SVG 使用可读中文标签和原始 XML，不嵌入外部图片或脚本。

- [x] **Step 2: 更新导航和项目状态**

在 `book/index.md` 与 `book/roadmap.md` 将第 16 章改为真实链接，删除“尚未开始”；在 `zensical.toml` 第 15 章后追加：

```toml
{ "第 16 章：崩溃恢复与副作用不重放" = "core/16-crash-recovery.md" },
```

README 增加 `--recover` 示例及“不自动重放／不回滚／不自动修复损坏记录”提示。AGENTS 记录第 16 章实际实现与计划路径；只有 Task 8 的真实 dogfooding 完成后才把 M3 标为已验收。路线规格保留历史章节记录，不改写旧验证事实。

- [x] **Step 3: 构建并检查 HTML／SVG**

Run: `uv run zensical build --clean`
Expected: 构建成功，无 Broken link，`site/core/16-crash-recovery/index.html` 存在。

Run:

```bash
python -c "from pathlib import Path; import xml.etree.ElementTree as ET; paths=[Path('book/assets/images/chapter-16/crash-window.svg'),Path('book/assets/images/chapter-16/recovery-flow.svg'),Path('site/assets/images/chapter-16/crash-window.svg'),Path('site/assets/images/chapter-16/recovery-flow.svg')]; [ET.parse(p) for p in paths]; print('4 SVG files parsed')"
```

Expected: 输出 `4 SVG files parsed`，四份文件均存在且可解析。

### Task 8: 全量回归、真实 dogfooding 与最终核对

**Files:**
- Modify: `book/core/16-crash-recovery.md` 的实际检查点
- Modify: `README.md`、`AGENTS.md`、`book/roadmap.md` 的实际验证数字
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/plans/2026-12-06-chapter-16-crash-recovery.md` 的实施记录

**Interfaces:**
- Consumes: 所有先前任务和真实模型环境。
- Produces: 可审计的第 16 章完成记录；满足条件时给出 M3 验收结论。

- [x] **Step 1: 格式化并运行静态检查**

Run: `uv run ruff format .`
Run: `uv run ruff check .`
Run: `uv run ruff format --check .`
Expected: 三次退出 0。若格式化改变代码，之后重新运行全部测试。

- [x] **Step 2: 运行默认和离线全量**

Run: `uv run pytest`
Run: `uv run pytest -m "not live and not docker"`
Expected: 默认全量 PASS，live／docker 仍按既有标记跳过；离线全量 PASS，live／docker 取消选择。记录实际收集、通过、跳过和取消选择数，不沿用第 15 章数字。

本机若 console `.pth` 问题仍存在，使用：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest
```

- [x] **Step 3: 验证入口、帮助和秘密边界**

Run: `uv run python -m coding_agent --help`
Expected: 包含 `--recover`，四个会话参数仍在同一互斥组。

检查 recover 场景 stderr 不包含完整工具参数；扫描本次差异中的 API Key 样式和真实密钥，只有占位符。运行 `git diff --check` 并检查状态，确认没有临时 marker、会话 JSONL、site 或密钥进入变更清单。

- [x] **Step 4: 执行低风险真实模型 dogfooding**

只在用户受控环境已经提供密钥时运行，不写入计划、仓库、会话内容或回复。使用临时 Workspace 和 supervised 模式，选择只读检查或小文件修改；不启用无人值守 autonomous。模块入口命令为：

```bash
PYTHONPATH='C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/src;C:/Users/shiyi/OneDrive/文档/Kimi/Workspaces/从0构建编码智能体/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m coding_agent --permission-mode supervised --prompt "阅读当前小项目，指出一个可复现的问题；需要修改时先请求审批，完成后运行相关测试。"
```

记录实际模型、任务、工具步骤和验证结果。若凭据或审批环境不可用，明确写“真实 dogfooding 未验证”，M3 保持未验收，不用 Fake Model 冒充。

- [x] **Step 5: 回填实际结果并做最终构建**

把真实通过数、跨平台结果、dogfooding 和未验证限制写入正文、README、AGENTS、路线页和实施记录。重新执行书籍构建、HTML 检查和四份 SVG 解析；确认第 17 章仍未实现。

最终检查：

```bash
git diff --check
git status --short
```

Expected: 无空白错误；变更仅限本计划文件及设计文档。是否提交、推送和发布等待用户明确授权。CI／Pages 只有实际运行并核对后才记录为成功，M3 只有全部验收条件满足后才标记完成。

## 实施记录（2026-12-06）

- Task 1–6 已完成：OS 会话锁、中断事件与序列化、严格 JSONL 行级诊断、纯恢复计划、Store 幂等恢复、CLI `--recover` 和真实跨进程崩溃场景均已落地。
- Task 7 已完成：第 16 章正文、`crash-window.svg`、`recovery-flow.svg`、书籍导航、README 和项目状态已同步。本地 `zensical build --clean` 替代入口报告 `No issues found`，章节 HTML 存在，源目录与 `site/` 中四份 SVG 均通过 XML 解析。
- 格式化与静态检查已执行：首轮 `ruff format .` 格式化 4 个文件；修复导入、未用变量和类型判断后再次格式化 1 个文件。最终 `ruff check .` 通过，`ruff format --check .` 确认 75 个文件格式一致。
- 默认全量最终复跑：收集 421 项，412 项通过、9 项跳过。跳过为 5 项 Windows 符号链接权限、2 项真实模型和 2 项真实 Docker。
- 离线全量最终复跑：412 项通过、5 项跳过、4 项取消选择。通常的 `uv run pytest` 与 zensical 入口仍被本机既有 `.pth` GBK 解码问题阻断；计划中的 `python -S` 替代入口实际通过。
- 模块入口帮助已验证，`--recover` 与 resume／fork／switch 位于同一互斥组。真实崩溃场景断言 stderr 不包含旧工具参数；API Key 样式扫描无匹配，`git diff --check` 通过，状态中没有临时 marker、会话 JSONL 或 `site/`。
- 真实 dogfooding 未验证：受控环境中的 `OPENAI_API_KEY`、`OPENAI_MODEL` 与 `OPENAI_BASE_URL` 均未设置，因此没有运行真实模型，也没有以 Fake Model 代替。M3 保持未验收。
- 正文、README、AGENTS、路线页、路线设计规格和本章设计规格均已回填真实结果。第 17 章未实现。
- 原始实现提交 `1117071` 已推送；CI 运行 `47625768260` 的 Ubuntu 作业通过，Windows 在既有 `test_command_timeout_is_structured` 的第二次进程等待中失败，其余 416 项通过、4 项取消选择。Publish book 运行 `47625768256` 成功，线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。
- 发布后已定位并修复 Windows 重复等待：新增回归测试在旧实现上因第二次 `process.wait()` 失败，删除该等待后通过；进程完成由既有 `communicate()` 任务统一拥有。Python 3.12.10 下执行器 9 项通过；修复后默认全量 413 项通过、9 项跳过，离线全量 413 项通过、5 项跳过、4 项取消选择，Ruff 与 75 个文件格式检查通过。修复提交 `c7db88c` 已推送；CI 运行 `47629890850` 的 Ubuntu 与 Windows 作业全部通过，Ubuntu 真实 Docker 步骤成功；Publish book 运行 `47629890700` 的构建与 Pages 部署成功，线上第 10 章、第 16 章和路线页已核对。真实 dogfooding 仍未验证，M3 保持未验收。
