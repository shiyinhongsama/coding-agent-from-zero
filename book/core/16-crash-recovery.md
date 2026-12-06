# 第 16 章：崩溃恢复与副作用不重放

> **本章主线**：第 12 章的 `--resume` 只接受正常完成的会话，第 13 章又能从历史节点选择新分支，但进程仍可能死在工具执行途中。本章处理最危险的一段空窗：**工具已经产生副作用，Agent 还没来得及写入 tool 消息和结果事件。** 恢复的目标不是假装崩溃从未发生，而是保存可确认的事实、明确标记未知状态，并让下一次模型请求看见这些事实。

本章不会尝试撤销任意文件、Git、网络或外部系统副作用，也不会自动修复损坏的 JSONL。我们只解决一个问题：**如何在不重放旧工具的前提下，把异常会话变成一个可审计、可继续的新 Run 起点。**

!!! note "本章地图"
    **副作用后的崩溃窗口 → 操作系统会话锁 → 严格 JSONL 加载 → 活动 Run 分析 → ToolCallInterrupted → tool 诊断消息 → RunInterrupted → 显式 `--recover` → 新 Run／Turn**

**本章关键词**：崩溃一致性、副作用未知、不重放、OS file lock、失败关闭、`ToolCallInterrupted`、`RunInterrupted`、`--recover`、幂等恢复。

## 学习目标

完成本章后，你将能够：

1. 指出工具调用从“模型提出”到“结果完整持久化”之间的各个崩溃点。
2. 解释为什么 `ToolCallStarted` 不能证明副作用已经发生，也不能证明它尚未发生。
3. 区分已完成、未开始、已中断和仅缺结果事件的工具调用。
4. 用操作系统文件锁拒绝同一会话的第二个写入者。
5. 对空白行、非法 UTF-8、非法 JSON 和无换行末行给出带路径与行号的错误，并保持原文件不变。
6. 只分析活动 Run，通过追加中断标记和诊断消息完成幂等恢复。
7. 使用 `--recover` 显式恢复异常会话，并以新 Run／Turn 继续，而不是续跑旧工具。
8. 说明恢复、回滚、损坏修复和真实模型 dogfooding 是四件不同的事。

## 前置知识

你需要已经完成第 10、11、12、13 和 14 章，并能读懂：

- `Agent.run()` 中消息和运行事件的发布顺序。
- `RunStarted`、`ToolCallStarted`、`ToolResultReceived` 与 Run 终态。
- `SessionWriter._append()` 的单行 JSON、`flush()`、`fsync()` 和内存树提交。
- `SessionTree.active_path`、内容叶节点和 `branch_selected` 选择边界。
- 权限审批只能决定工具能否执行，不能撤销获准执行后的副作用。

本章继续使用 Python 标准库和现有依赖，不引入数据库、事务框架或新的会话格式版本。

## 故障演示：marker 已经写盘，进程却没有留下工具结果

我们给测试工具安装一个真实 handler。它先追加一行 marker，刷新并同步文件，然后直接终止当前临时进程：

```python
def crash_after_write(arguments, context):
    with marker.open("a", encoding="utf-8") as stream:
        stream.write("called\n")
        stream.flush()
        os.fsync(stream.fileno())
    os._exit(17)
```

`os._exit(17)` 不运行正常的异常处理、`finally` 或异步清理，因此它比“handler 抛出一个普通异常”更接近进程崩溃。测试中的模型只提出一个 `crash_after_write` 调用，真实 `Agent` 和 `ToolRegistry` 则仍按正常路径执行。

崩溃前，会话已经保存了这些事实：

```text
run_started
message(user)
step_started
message(assistant, tool_calls=[call-crash])
tool_call_started(call-crash)
```

但磁盘上没有：

```text
message(tool, tool_call_id=call-crash)
tool_result_received(call-crash)
run_completed / run_failed / run_cancelled
```

与此同时，Workspace 中的 `calls.txt` 已经有一行 `called`。这证明至少本次 handler 走到了写 marker 之后；会话却只能证明工具已经开始，不能证明它执行到了哪一步。

![工具副作用与结果持久化之间的崩溃窗口](../assets/images/chapter-16/crash-window.svg)

*图 16-1　`ToolCallStarted` 在进入 handler 前持久化，tool 消息和 `ToolResultReceived` 在 handler 返回后才写入。中间的崩溃既可能发生在副作用前，也可能发生在副作用后。*

### 为什么不能直接再执行一次

假设旧调用是“创建支付订单”“发送邮件”或“向文件追加一行”。恢复进程只看到 `ToolCallStarted`，如果自动重新 dispatch：

- 旧调用其实没进入 handler，新调用可能第一次产生副作用；
- 旧调用已经产生副作用，新调用可能产生第二次副作用；
- 旧调用部分完成，新调用可能基于一个未知中间状态继续修改。

通用 Agent 无法从一条 started 记录推导出外部世界的真实状态。**自动重放把“结果未知”错误地改成了“假定可以再做一次”。** 本章选择把不确定性交给下一次模型决策，而不是藏在恢复代码里。

普通 `--resume` 也不适合悄悄处理它。未完成 Run 会失败关闭，并提示使用显式的 `--recover`；已失败、已取消或已经恢复过的异常活动路径同样需要显式恢复。选择到正常完成历史叶节点的既有分支行为保持兼容。

## 原理一：先锁住会话，再读取和修改

两个进程同时恢复同一个 JSONL，可能写出重复诊断、交叉记录或相互覆盖的内存树。本章新增相邻锁文件：

```text
<sessions>/<session-id>.jsonl
<sessions>/<session-id>.jsonl.lock
```

`SessionLock` 在 Windows 使用 `msvcrt.locking(..., LK_NBLCK, 1)`，在 POSIX 使用 `fcntl.flock(..., LOCK_EX | LOCK_NB)`。核心结构如下：

```python
class SessionLock:
    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("a+b")
        # 初始化一个字节并 seek(0)，再按平台获取非阻塞排他锁。
        # 成功后才把 stream 保存到 self._stream。

    def release(self) -> None:
        # 幂等释放；先解锁，再关闭文件描述符。
        ...
```

创建、普通恢复、显式恢复、fork 和 switch 都通过同一个 Store 打开路径获取锁。锁的整个生命周期覆盖加载、分析、追加和后续 Agent 运行；`SessionWriter.close()` 最终释放它。

!!! note "锁文件存在，不代表仍被锁定"
    锁由打开的文件描述符和操作系统维护。`release()` 不删除 `.jsonl.lock`，因为删除和重建锁文件会引入额外竞态。判断能否写入的标准是能否重新获取 OS 锁，而不是目录里有没有这个文件。

这把锁协调的是当前系统认可该锁语义的 Agent 写入者，不是分布式锁，也不能阻止无关程序直接改写 JSONL。

## 原理二：严格加载，不把损坏记录当成可恢复崩溃

“进程正常留下了一个未完成 Run”和“会话文件本身已损坏”需要不同处理。Store 现在以二进制逐行读取，再显式解码 UTF-8：

```python
with path.open("rb") as stream:
    for line_number, raw_line in enumerate(stream, start=1):
        records.append(self._parse_line(path, line_number, raw_line))
```

以下情况全部失败关闭：

| 输入 | 错误中必须包含 | 是否改写原文件 |
| --- | --- | --- |
| 空文件或缺少版本头 | 会话路径与版本头问题 | 否 |
| 空白行 | 路径与行号 | 否 |
| 非法 UTF-8 | 路径与行号 | 否 |
| 非法 JSON 或非法信封 | 路径与行号 | 否 |
| 最后一行没有换行 | 路径、行号与可能截断 | 否 |
| 记录违反 SessionTree 结构 | 路径与行号 | 否 |

无换行末行尤其重要：它可能只是一次写盘途中崩溃留下的半条 JSON。本章不截掉它、不补一个逗号，也不跳过它继续加载。**只有格式和结构都可信的记录，才进入恢复分析。**

## 原理三：恢复是事实分类，不是旧调用的第二次执行

本章新增两类运行事实：

```python
@dataclass(frozen=True, slots=True)
class ToolCallInterrupted(StepEvent):
    call_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class RunInterrupted(Event):
    step: int | None
    reason: str
```

它们分别编码为 `tool_call_interrupted` 和 `run_interrupted`，并注册到 `AgentEvent`、会话编解码和 `SessionTree` 内容节点中。`FORMAT_VERSION` 仍为 `1`：新增可识别事件 kind，不改变既有信封和消息结构。

`RunInterrupted` 的记录时间戳表示**恢复进程判定旧 Run 中断的时间**，不是猜测的原进程崩溃时刻。原进程没有留下终态，我们不应伪造一个看似精确的崩溃时间。

### 工具调用的分类

`recovery.py` 使用五个公开数据契约：`RecoveryCall`、`RecoveryReport`、`RecoveryAction`、`RecoveryPlan` 和 `RunInspection`。`inspect_active_run()` 找出当前活动 Run，`plan_recovery()` 再按 assistant 消息中的调用顺序分类。

| assistant 调用与已有记录 | 分类 | 恢复动作 |
| --- | --- | --- |
| 没有 `ToolCallStarted` | `not_started_calls` | 只补 `tool_not_started` 诊断消息，不写中断标记 |
| 有 started，没有 tool 消息、结果事件或中断标记 | `interrupted_calls` | 追加 `ToolCallInterrupted` 和 `tool_interrupted` 诊断消息 |
| 有 started 和真实 tool 消息，只缺结果事件 | `result_event_missing_calls` | 不伪造副作用未知，不重复 tool 消息 |
| 有 started、普通 tool 消息和结果事件 | 已完成 | 无工具恢复动作 |
| 已有中断标记但缺诊断 | 已中断的部分恢复 | 只补缺失诊断 |
| 已有中断标记和诊断 | 已恢复的工具调用 | 不重复追加 |

最后一组说明恢复必须是幂等的：恢复自身也可能在追加途中崩溃。下一次 `--recover` 根据已有记录补齐缺口，而不是从头再写一套标记。

诊断消息是普通的 `role="tool"` 消息，这样下一次模型请求能够理解旧调用没有可用结果：

```json
{
  "error": {
    "type": "tool_interrupted",
    "call_id": "call-crash",
    "message": "工具结果未持久化；副作用状态未知，旧调用未被自动重放。"
  }
}
```

未开始的调用使用 `tool_not_started`，文本明确说明它从未进入执行。诊断只包含类型、`call_id` 和固定说明，不复制旧工具参数。

### 不一致记录必须拒绝

恢复分析不会“凑合着修”。以下情况会抛出 `SessionFormatError`：

- 重复 started、结果、tool 消息或中断标记；
- started 的调用内容与 assistant 调用冲突；
- 工具记录引用了不存在的 assistant 调用；
- 未开始调用却带结果或中断标记；
- 中断诊断、普通 tool 消息和结果事件互相矛盾；
- 嵌套 Run、跨 Run 事件或选择边界后的非法运行记录。

这些不是可安全推断的崩溃空窗，而是会话结构已经不可信。

## 原理四：只分析活动 Run，不泄漏旁支异常

第 13 章的会话可以包含多个分支。恢复只应观察 `SessionTree.active_path` 上的活动 Run：

```python
inspection = inspect_active_run(tree)
plan = plan_recovery(tree, session_id=session_id)
```

如果当前位置是 fork／switch 形成的选择边界，状态为 `selected`，不需要给旧 Run 写恢复动作，可以直接开始新 Run。非活动旁支中的旧异常不会被追加到当前上下文，也不会触发当前分支的恢复报告。

普通 `--resume` 与 `--recover` 共用这套活动 Run 检查，避免两个入口各自实现一套略有差异的状态判断。

![从加锁加载到新 Run 的恢复流程](../assets/images/chapter-16/recovery-flow.svg)

*图 16-2　恢复先获取 OS 锁并严格加载；损坏记录直接报错，可信的活动 Run 才进入分类。恢复只追加诊断事实，随后由 Agent 创建全新的 Run／Turn。*

## 实现一：把恢复计划变成只追加写入

`JsonlSessionStore.recover_latest()` 的消费顺序是：

1. 获取会话 OS 锁并完整加载 JSONL；
2. 构造 `RecoveryPlan`，在任何恢复写入前完成全部分析；
3. 按 assistant 调用顺序处理 `RecoveryAction`；
4. 必要时先追加 `ToolCallInterrupted`，再追加对应 tool 诊断消息；
5. 对未完成的旧 Run 最后追加 `RunInterrupted`；
6. 把 `RecoveryReport` 暴露给 CLI；
7. 返回仍持有锁的 `SessionWriter`，由 `Agent.run()` 创建新的 Run ID 和 Turn ID。

核心追加逻辑保持直接：

```python
for action in plan.actions:
    if action.needs_marker:
        writer.append_event(ToolCallInterrupted(...))
    if action.needs_message:
        writer.append_message(
            diagnostic_message(action),
            run_id=run_id,
            turn_id=turn_id,
        )

if plan.append_run_interrupted:
    writer.append_event(RunInterrupted(...))
```

每条记录仍经过原有 `_append()`：单行 UTF-8 JSON、换行、`flush()`、`fsync()` 成功后才提交内存树。恢复过程没有实例化旧 `ToolDefinition`，没有查找旧 handler，也没有调用 `ToolRegistry.dispatch()`。

!!! warning "恢复不等于回滚"
    `recover_latest()` 只写会话文件。它不会删除 marker、还原 `write_file` 的旧字节、撤销 Shell、回滚 Git、删除 Docker 已修改的挂载文件，更不会撤销网络请求。调用者必须根据诊断和真实环境决定下一步。

## 实现二：显式 CLI 恢复与最小报告

四个会话入口位于同一互斥组：

```text
--resume
--fork EVENT_ID
--switch EVENT_ID
--recover
```

恢复当前工作区最近修改的异常会话：

```bash
uv run coding-agent --prompt "恢复异常会话并继续" --recover
```

CLI 分派顺序为 fork、switch、recover、resume、create。恢复报告写入 stderr，只展示：

- session ID 与旧 Run ID；
- 旧 Run 状态；
- 工具名、`call_id` 和 step；
- 已中断、未开始、结果事件缺失三个分类。

它不打印旧工具参数，成功时 stdout 仍只有最终回答。恢复之后的新提示词不是旧任务的自动续跑指令；它和历史诊断一起进入一个新的 Run，由模型重新决定需要哪些只读检查或新操作。

## 测试：先证明会重放的风险，再证明恢复没有重放

### 1. 锁、事件与严格格式

专项回归实际运行结果如下。不同命令的测试集合有重叠，数字不能相加为“总测试数”：

| 专项命令覆盖 | 实际结果 |
| --- | --- |
| 同进程与跨进程锁回归 | 24 项通过 |
| 中断事件、序列化、SessionTree、Agent | 101 项通过 |
| 严格 JSONL 与会话恢复 | 79 项通过 |
| 纯恢复计划与普通恢复 | 37 项通过 |
| Store 恢复单元 | 42 项通过 |
| Store、Agent、会话与权限综合 | 92 项通过 |
| CLI | 48 项通过 |
| CLI、真实崩溃与锁组合 | 51 项通过 |

跨进程锁测试让一个真实子进程持有锁，再验证另一个 Store 打开失败；释放后，新持有者可重新获取锁。旧测试中“锁文件必须消失”的断言已经改成“锁文件可以存在，但 OS 锁必须可重新获取”。

格式测试逐一注入空白行、坏 UTF-8、坏 JSON 和截断末行，并比较错误前后的原始字节，确认失败关闭没有顺手重写损坏文件。

### 2. 纯恢复计划测试

`tests/unit/test_recovery.py` 不启动模型或真实工具，直接构造会话事实并检查计划：

- 多调用按 assistant 顺序分类；
- 已开始、未开始与仅缺结果事件不会混淆；
- 已有标记或诊断时只补缺口；
- 选择边界不产生旧 Run 动作；
- 非活动异常分支不进入当前恢复；
- 重复、孤儿和冲突记录失败关闭。

这层测试把“应该追加什么”与“如何写文件”分开，因此故障定位不需要每次都启动进程。

### 3. 真实进程崩溃场景

`tests/scenarios/test_crash_recovery.py` 当前 **1 项通过**，使用三个独立 Python 进程：

1. 第一进程运行真实 Agent，handler 写 marker、`fsync()` 后以退出码 17 终止；
2. 第二进程调用 `recover_latest()`，再完成一个新 Run；
3. 第三进程普通 `resume_latest()`，只读打开后关闭。

断言包括：

- marker 始终只有一行，旧 handler 没有重放；
- 会话中只有一份 `tool_call_interrupted` 和一份 `run_interrupted`；
- 两个 `run_started` 的 Run ID 不同；
- 恢复诊断进入第二次模型请求；
- stderr 有 `call-crash`，没有旧参数中的 `side-effect`；
- 第三进程普通恢复后，JSONL 原始字节完全不变。

这才是本章的核心反事实：如果恢复偷偷重新执行旧 handler，marker 会变成两行，测试立即失败。

## 对照实验：改变崩溃点，而不是只测试一种结局

### 实验一：在副作用前崩溃

把 `os._exit(17)` 移到 marker 写入之前。恢复报告仍应把调用分类为已中断，因为 started 无法证明 handler 内每一行是否执行；marker 应不存在，恢复也不得自行执行旧工具。

### 实验二：在 tool 消息后、结果事件前崩溃

让一个测试 SessionSink 在追加 tool 消息后终止，保留 started 和 tool 消息，但不写结果事件。恢复应报告 `result_event_missing_calls`，不应把真实结果改写成“副作用未知”，也不应再写一条 tool 消息。

### 实验三：恢复途中再次崩溃

分别在第一次恢复的中断标记后、诊断消息后终止。再次恢复应只补缺失记录，最终每种标记和消息仍各一份。这个实验直接检验恢复是否幂等。

### 实验四：复制一份会话再制造截断

只在临时副本中删除最后一行的换行或写入半条 JSON。加载应报告准确行号，副本字节不变；不要把故障注入指向真实会话。

### 实验五：让旁支包含异常 Run

先创建正常完成的内容节点，再在另一分支留下未完成 Run，最后 fork 回正常节点。活动路径恢复不应把旁支异常工具带入新模型上下文。

## 常见错误

1. **把 started 当成已完成**：它只表示 Agent 即将 dispatch，不表示 handler 已返回。
2. **把 started 当成尚未产生副作用**：handler 可能在结果落盘前已经写完文件或发出请求。
3. **恢复时自动重新 dispatch**：这会把未知副作用变成重复副作用。
4. **只写 RunInterrupted，不补 tool 消息**：下一次模型上下文会留下没有对应 tool 结果的 assistant 调用。
5. **为未开始调用写 ToolCallInterrupted**：未进入执行与执行状态未知是不同事实。
6. **已有真实 tool 消息仍报副作用未知**：只缺结果事件时，结果内容已经可恢复。
7. **恢复每次都重写全部诊断**：这既不幂等，也会污染历史并可能破坏消息配对。
8. **恢复旁支而不是活动 Run**：旧分支的异常不应泄漏到当前上下文。
9. **删除锁文件作为解锁方式**：锁语义属于文件描述符；锁文件可以长期存在。
10. **跳过非法 JSON 或截断末行**：这会把损坏文件伪装成正常崩溃。
11. **把恢复时间写成原崩溃时间**：`RunInterrupted` 只记录恢复判定发生的时刻。
12. **宣称恢复了 Workspace**：本章只追加会话，文件、Git 和外部副作用都没有通用回滚。
13. **让恢复报告输出完整工具参数**：参数可能包含秘密，报告只需要定位调用所需的最小字段。
14. **用 Fake Model 场景冒充真实 dogfooding**：真实模型行为、离线崩溃测试、CI 和 Pages 是不同证据。

## 练习

1. **画出全部崩溃点**：从 assistant 工具调用消息到 `RunCompleted` 标出每次持久化之间的窗口，并写出每个窗口可确认的事实。
2. **增加只读校验命令**：设计一个独立命令检查会话结构但不追加恢复记录，讨论它为什么仍需要读取锁或一致的快照。
3. **注入第二次恢复崩溃**：复用本章三进程场景，让第二进程只写中断标记后退出，再用第四进程完成恢复。
4. **比较两种诊断策略**：让诊断包含完整旧参数与只包含 `call_id`，分析模型可用性、秘密泄漏和报告体积的取舍。
5. **设计人工回滚清单**：针对 `write_file`、`edit_file` 和 Shell 分别列出恢复后需要人工核对的真实状态，不要实现一个宣称通用的自动回滚器。
6. **审查格式演进**：讨论未来新增事件 kind 时，何时可以保持 `FORMAT_VERSION = 1`，何时必须提升版本并拒绝旧读取器。

## 源码阅读：沿真实调用链核对恢复边界

本章不另造一套教学实现，建议按以下顺序阅读仓库：

1. `src/coding_agent/agent.py`：确认 `ToolCallStarted → dispatch → tool message → ToolResultReceived` 的真实顺序。
2. `src/coding_agent/session_lock.py`：比较 Windows 与 POSIX 的非阻塞锁和释放路径。
3. `src/coding_agent/sessions.py`：从 `_open_latest()` 跟到 `_load()`、`resume_latest()` 和 `recover_latest()`。
4. `src/coding_agent/recovery.py`：先读 `RunInspection` 和 `RecoveryPlan`，再读分类矩阵与失败关闭分支。
5. `src/coding_agent/events.py` 与 `session_records.py`：核对事件类名和 JSONL kind 的一一对应。
6. `src/coding_agent/session_tree.py`：确认两类中断事件是内容节点，但不会直接变成模型消息。
7. `src/coding_agent/cli.py`：核对互斥参数、stderr 报告和 stdout 最终回答。
8. `tests/scenarios/test_crash_recovery.py`：从真实退出码、marker 和原始字节断言反推整个设计。

阅读时可以追问：哪一段代码可能产生外部副作用，哪一段只写运行事实，哪一段把事实投影给模型？把这三者分开，比记住“支持崩溃恢复”更重要。

## 本章小结

现在，Agent 已具备以下能力：

- [x] 用真实进程退出复现“副作用已发生、结果未持久化”的崩溃窗口。
- [x] 创建、恢复、fork、switch 和显式恢复都持有同一会话的 OS 排他锁。
- [x] 锁文件可保留，释放后另一写入者可以重新获取锁。
- [x] 严格加载 JSONL，损坏记录带路径和行号失败关闭，原文件不被改写。
- [x] 新增 `ToolCallInterrupted` 与 `RunInterrupted`，保持 `FORMAT_VERSION = 1`。
- [x] 只分析活动 Run，选择边界与非活动旁支不会混入当前恢复。
- [x] 区分已中断、未开始和仅缺结果事件，拒绝重复、孤儿和冲突记录。
- [x] 恢复只追加必要标记和 tool 诊断，重复恢复保持幂等。
- [x] `--recover` 显式恢复异常会话，随后以新 Run／Turn 执行新提示。
- [x] 旧工具不被实例化或重放，恢复报告不输出工具参数。
- [x] 恢复不回滚 Workspace、Git 或外部副作用，也不自动修复损坏记录。

## 本章检查点

本章实现、专项场景、全量回归和书籍构建已经完成，原始实现随提交 `1117071` 发布。发布后的 Windows CI 暴露了一个既有执行器竞态，修复提交 `c7db88c` 已发布并完成双平台验证。

- 锁与同进程／跨进程回归：24 项通过。
- 中断事件、序列化、SessionTree、Agent：101 项通过。
- 严格 JSONL 与会话恢复：79 项通过。
- 纯恢复计划与普通恢复：37 项通过；Store 恢复单元：42 项通过。
- Store、Agent、会话与权限综合：92 项通过。
- CLI：48 项通过；CLI、真实崩溃与锁组合：51 项通过。
- 真实崩溃场景：1 项通过，退出码 17、marker 不重放、诊断进入新请求、新 Run ID 和普通恢复字节不变均已断言。
- 原始实现默认全量：收集 421 项，412 项通过、9 项跳过；离线全量 412 项通过、5 项跳过、4 项取消选择。
- 原始实现的 Ruff、模块入口、本地书籍构建和四份 SVG 解析均通过；通常的 pytest 与 zensical 入口仍受本机既有 `.pth` GBK 解码问题阻断，替代入口通过。
- 提交 `1117071` 的 CI 运行 `47625768260`：Ubuntu 全部通过；Windows 在既有 `test_command_timeout_is_structured` 的第二次进程等待中失败，其余 416 项通过、4 项取消选择。
- Publish book 运行 `47625768256` 成功；线上正文、路线页和两张 SVG 均已核对，线上 SVG 均通过 XML 解析。
- 发布后回归测试确认 Windows 清理会重复等待进程完成；修复删除第二个 `process.wait()`，统一交给既有 `communicate()` 任务。新测试在旧实现上失败、修复后通过，Python 3.12.10 下执行器 9 项通过。
- 修复后默认全量：413 项通过、9 项跳过；离线全量：413 项通过、5 项跳过、4 项取消选择。Ruff 和 75 个文件格式检查通过。
- 修复提交 `c7db88c` 已推送；CI 运行 `47629890850` 的 Ubuntu 与 Windows 作业全部通过，Ubuntu 真实 Docker 步骤成功；Publish book 运行 `47629890700` 的构建与 Pages 部署成功，线上第 10 章、第 16 章和路线页已核对。真实模型 dogfooding 未验证，M3 保持未验收。
- 第 17 章流式交互终端已在本机实现，具体检查点以第 17 章正文为准。

下一章是流式交互终端。无论界面如何实时展示，都必须继续复用本章的持久事实和恢复边界，不能让更漂亮的输出掩盖工具副作用状态。
