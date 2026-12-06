# 第 16 章：崩溃恢复与副作用不重放设计

- 日期：2026-12-05
- 状态：实现已随 `1117071` 发布；Windows CI 回归修复 `c7db88c` 已发布并完成双平台 CI 与 Pages 验证；真实 dogfooding 未验证
- 基线：`2c0eb3c`，第 1–15 章已发布
- 适用范围：M3 最后一章；恢复现有 JSONL 会话树，不实现后续交互终端或扩展体系

## 1. 目标

让编码 Agent 在进程于模型请求、权限审批或工具执行期间退出后，能够：

1. 重新获得会话写入权，同时继续拒绝真正并发的第二写入者。
2. 诊断活动分支上最后一个异常 Run，而不是把其他分支或已选择离开的旧 Run 当成当前故障。
3. 将已发起但没有持久结果的工具调用标记为 `interrupted`，明确其副作用状态未知。
4. 补齐恢复后模型上下文所需的 tool 消息，但不伪造真实工具结果。
5. 从用户的新提示创建新 Run／Turn，不自动重放旧工具。
6. 对损坏、截断或结构歧义的记录给出路径与行号等明确诊断，不静默丢弃历史。
7. 用真实跨进程崩溃场景证明副作用处理函数没有再次执行，并开始低风险真实 dogfooding。

本章完成的是**恢复上下文、标记不确定副作用并允许显式继续**，不是恢复进程现场，也不是回滚工作区。

## 2. 已确认方案

采用“显式恢复、只追加诊断、开启新 Run”的方案。

不采用自动重放：工具已经可能写文件、执行 Shell 或调用外部服务，重放会制造第二次副作用。

不满足于继续拒绝异常会话：现有 fork／switch 能离开异常分支，但不能处理崩溃遗留锁、缺失 tool 消息和恢复诊断，不足以支撑长期使用。

## 3. 当前事实与故障窗口

### 3.1 当前持久化顺序

正常工具调用顺序为：

1. 持久化 assistant 消息，其中包含模型返回的工具调用。
2. 持久化 `ModelResponseReceived`。
3. 持久化 `ToolCallStarted`。
4. 经过 JSON／Schema 校验和统一权限路径。
5. 执行 handler，可能产生副作用。
6. 持久化 role 为 tool 的消息。
7. 持久化 `ToolResultReceived`。
8. 处理下一个调用，或发起依赖这些结果的下一次模型请求。

因此，工具结果在下一次模型请求前已经持久化；但第 5 步之后、第 6 步完成之前崩溃，会留下“副作用可能已经发生，但结果没有落盘”的窗口。

### 3.2 当前恢复限制

- `resume_latest()` 拒绝未完成、失败和取消的活动 Run。
- `ToolCallStarted` 已包含调用 ID、名称和参数，可以作为恢复分析依据。
- tool 消息先于 `ToolResultReceived` 写入，因此“有 tool 消息、缺结果事件”表示结果内容已持久化，不应误报为副作用未知。
- 会话锁依赖 `.lock` 文件的独占创建；进程崩溃留下的文件会阻止后续恢复。
- 当前加载器会解析记录，但错误缺少统一的文件路径和行号上下文；末行损坏不会被自动修复，本章继续保持这一安全方向。

## 4. 范围

### 4.1 本章包含

- 跨平台操作系统级会话写锁。
- 活动 Run 的统一检查与恢复分析。
- 显式 `recover_latest()` 和 CLI `--recover`。
- `tool_call_interrupted` 与 `run_interrupted` 两类新持久事件。
- 恢复生成的 `tool_interrupted`／`tool_not_started` tool 消息。
- 恢复报告、stderr 诊断和恢复过程的幂等性。
- 损坏记录的行号诊断与失败关闭。
- 单元测试、真实操作系统进程崩溃场景、Ubuntu／Windows CI、书籍正文和两张原创 SVG。
- 在凭据可用时，使用真实模型完成一次低风险 supervised dogfooding；密钥只来自受控环境。

### 4.2 本章不包含

- 自动重放或自动重试旧工具。
- 撤销文件、Git、网络或其他外部副作用。
- Git 检查点、工作区快照或事务回滚。
- 自动截断、修复或重写损坏 JSONL。
- SQLite 索引、会话格式迁移或旧版本批量升级。
- 未知扩展事件的通用兼容层。
- 流式终端、交互式会话浏览器、MCP、子 Agent、ACP、SSH 或后台任务。
- 无人值守 autonomous 策略扩张；恢复后的新 Run 继续使用本次命令的权限与信任配置。

## 5. 公共入口与 CLI

### 5.1 Store API

`JsonlSessionStore` 新增：

```python
def recover_latest(self, workspace: Path) -> SessionWriter: ...
```

它只选择当前 resolved workspace 最近修改的会话，与现有 resume／fork／switch 的选择规则一致。

`SessionWriter` 新增只读属性：

```python
@property
def recovery_report(self) -> RecoveryReport | None: ...
```

create、普通 resume、fork 和 switch 返回的 Writer 为 `None`；recover 返回本次报告。`SessionSink` 协议不变，Agent 不依赖恢复报告。

`recovery.py` 中的报告不携带完整工具参数：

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

`run_id=None` 只用于尚未开始新 Run 的选择边界。报告中的 interrupted_calls 表示本次已确认的未决调用，包括“此前已有中断标记、本次只补消息”的调用；它描述当前恢复边界，不只统计本次新增的事件数量。

### 5.2 CLI

新增互斥参数：

```bash
coding-agent --recover --prompt "先检查当前状态，再继续修复"
```

- `--recover` 与 `--resume`、`--fork`、`--switch` 互斥。
- `--resume` 仍只自动恢复最后正常完成的会话和 header-only 空会话。
- `--recover` 处理未完成、失败、取消或已中断的最近活动 Run，也处理“已经选择历史节点，但尚未开始新 Run”的选择边界。
- 正常完成或 header-only 的会话使用 `--resume`；对它们调用 `--recover` 应明确报错，不追加重复诊断。
- 恢复诊断在发起新模型请求前写入 stderr；成功 stdout 仍只有最终回答。
- 诊断包含会话 ID、旧 Run ID、工具名称和调用 ID；不打印完整工具参数、API Key 或供应商请求内容。

`--resume` 遇到异常活动 Run 时，错误提示应建议使用 `--recover`，但仍不得自行改变恢复语义。

## 6. 锁设计

新增聚焦的 `session_lock.py`，替换“锁文件是否存在即写入者存在”的判断。

### 6.1 契约

- POSIX 使用 `fcntl.flock(fd, LOCK_EX | LOCK_NB)`。
- Windows 使用 `msvcrt.locking()` 的非阻塞锁，锁定文件中的固定字节。
- 锁在 Writer 的整个生命周期内持有；正常关闭时解锁并关闭文件描述符。
- 进程崩溃后由操作系统释放锁，不要求用户手工删除遗留文件。
- 锁文件可以持久存在；文件是否存在不再是活跃写入者的判据。
- 获取失败时关闭已打开的描述符，并抛出 `SessionLockError`。
- 不在锁释放后删除再重建锁文件，避免不同进程锁定不同 inode 的竞态。
- 活跃第二写入者仍必须失败；用真实双进程测试而不是仅在同进程调用两次来证明。

### 6.2 兼容性

已有目录中残留的 `.lock` 文件可以直接打开并重新加锁，不要求迁移会话 JSONL。测试不再以“关闭后锁文件不存在”为契约，而以“关闭后另一进程可以获取锁”为契约。

## 7. 恢复分析

新增 `recovery.py`，将会话检查与恢复分析做成不执行工具、不写文件的纯逻辑。Store 负责加锁、读取和应用恢复计划。

### 7.1 活动 Run 分段

分析只针对活动路径：

1. 若存在 `run_reset_index`，先尊重最近一次显式分支选择。
2. 若选择边界之后尚无新 `RunStarted`，这是一个可直接开启新 Run 的选择边界；不给旧分支追加中断记录。
3. 否则分析选择边界之后的第一个新 Run；普通路径则分析最后一个活动 Run。
4. 普通嵌套 Run、终态与不匹配 Run ID 等结构歧义继续报错，不由恢复器猜测修复。
5. 非活动分支的异常 Run 不阻塞当前恢复。

恢复分析和普通 resume 复用同一活动 Run 检查逻辑，避免两套状态机对“嵌套、选择边界和终态”作出不同解释。

### 7.2 工具调用分类

对当前活动 Run 中的 assistant tool calls，按原始顺序收集以下事实：

- `ToolCallStarted`；
- role 为 tool 且 `tool_call_id` 匹配的消息；
- `ToolResultReceived`；
- 此前恢复已经写入的 `ToolCallInterrupted`。

分类规则：

| 状态 | 判定与处理 |
| --- | --- |
| 已开始，无 tool 消息、无结果事件 | 标记 interrupted；副作用状态未知 |
| 已开始，有 tool 消息、缺结果事件 | 结果内容已经持久化；保留消息并报告缺失事件，不标记副作用未知 |
| 已开始，有中断标记但缺 tool 消息 | 不重复写标记，只补齐中断诊断消息 |
| 模型已返回但从未开始 | 不执行、不标记 interrupted；补 `tool_not_started` 消息 |
| 已开始且结果完整 | 不变 |
| 重复调用 ID、无对应 assistant 调用的开始／结果、重复或冲突结果 | 明确格式错误，不自动选择一份 |

恢复器不根据工具名称猜测是否安全，也不把 read 工具特例化为可重放。只要缺少持久结果，就按未决调用处理。

### 7.3 顺序多调用

一次 assistant 响应可以包含多个调用。若前一个调用中断：

- 已有结果的先前调用保持不变。
- 当前已开始的未决调用标记 interrupted。
- 后续从未开始的调用分别得到 `tool_not_started` 消息。
- 不为满足协议而伪造这些调用的真实 `ToolResultReceived`。
- 重复恢复不得重复追加已经存在的诊断消息。

## 8. 新事件与恢复消息

### 8.1 `ToolCallInterrupted`

新增不可变 Step 事件，至少包含：

- `run_id`、`turn_id`、`sequence`；
- `step`；
- `call_id`；
- `reason`。

持久 kind 为 `tool_call_interrupted`。它表示“恢复时发现该调用没有完整结果”，不表示观察到了工具内部的确切崩溃时刻。

### 8.2 `RunInterrupted`

新增不可变 Run 事件，至少包含：

- `run_id`、`turn_id`、`sequence`；
- 可空 `step`；
- `reason`。

持久 kind 为 `run_interrupted`。只有恢复时发现 Run 没有终态才追加；已有 failed、cancelled 或 interrupted 终态时不重复追加另一个终态。

`RunInterrupted` 的时间戳是恢复判定时间，不冒充进程崩溃时间。

### 8.3 恢复生成的 tool 消息

对缺少 tool 消息的未决调用，追加 role 为 tool 的消息：

- `tool_interrupted`：说明结果未持久化、可能存在未知副作用、系统没有自动重放。
- `tool_not_started`：说明该调用从未进入执行，系统没有自动重放。

消息使用结构化 JSON，包含稳定错误类型、调用 ID 和简洁说明。它们是会话恢复产生的诊断事实，不是真实 handler 返回值，因此不构造对应的 `ToolResultReceived`。

### 8.4 格式与注册

- `FORMAT_VERSION` 保持 1，与此前新增权限事件一样进行显式类型注册。
- 新事件加入 `AgentEvent`、`event_to_payload()`、`event_from_record()` 和 SessionTree `_CONTENT_KINDS`。
- 新事件带有原 Run／Turn ID；恢复后 Agent 的新提示使用全新 Run／Turn ID。
- 旧版本程序遇到新事件会明确报未知类型，本章不声称提供向后阅读兼容。

## 9. 应用恢复与持久化顺序

`recover_latest()` 的流程：

1. 选择当前 workspace 的最近会话。
2. 获取操作系统级排他锁。
3. 严格加载全部记录并构建 SessionTree。
4. 分析活动 Run，生成恢复计划和报告。
5. 按活动 Run 的原 Run／Turn ID 追加中断事件和缺失的诊断消息。
6. 若 Run 没有终态，最后追加 `RunInterrupted`。
7. 返回持有锁的 Writer 及恢复报告。
8. CLI 输出诊断，再由 Agent 用新 Run／Turn 处理新提示。

恢复过程本身也可能崩溃，因此必须可重复：

- 中断事件已写入、诊断消息未写入：下次只补消息。
- 部分多调用诊断已写入：下次从缺失项继续，不重复已有项。
- `RunInterrupted` 已写入、新 Run 尚未开始：下次不重复终态。
- 任一写盘失败仍遵循现有规则：flush／fsync 成功后才推进内存树；调用者立即中止，不在原 Writer 上盲目重试。

## 10. 损坏记录与错误处理

### 10.1 行级诊断

- 每个 JSONL 记录必须是非空、完整且以换行结束的 JSON 对象。
- 解析错误统一附带会话路径和从 1 开始的行号。
- 最后一行没有换行时，即使内容看似完整，也按“可能截断”拒绝直接追加，避免下一条记录与它拼接。
- 空白行、非法 UTF-8、非法 JSON、未知版本和结构错误均失败关闭。

### 10.2 不自动修复

- 不删除截断末行。
- 不跳过损坏记录后继续加载。
- 不用有效前缀覆盖原文件。
- 不自动删除未知事件或无法匹配的 tool 调用。
- 恢复失败时，除已经成功追加并可重复识别的恢复记录外，不改写任何旧字节；格式加载阶段的失败不得修改文件。

用户可以在副本上手工诊断或修复，但这不是本章自动行为。

## 11. 权限、事件与副作用边界

- 恢复只写会话存储，不调用工具 handler，不请求旧的权限审批，也不修改 Workspace。
- 恢复后的新 Run 重新应用当前 CLI 的权限模式、项目信任和 Executor 选择；旧信任不跨进程恢复。
- 内存 EventDispatcher 不需要重放旧事件；恢复事件由 Store 持久化，CLI 通过 RecoveryReport 展示。
- Agent 的正常运行循环和 `AgentResult` 契约不变。
- “不自动重放”指运行时不替旧调用再次执行 handler。新 Run 中模型根据诊断重新提出类似调用，属于新的可审计决策，不被称为运行时自动重放。
- 恢复不能证明副作用没有发生，也不能代替用户检查文件、Git 和外部服务状态。

## 12. 测试设计

### 12.1 纯分析与格式单元测试

覆盖：

1. 正常完成、header-only 和选择边界的分类。
2. 未完成、失败、取消和已中断 Run。
3. 单个工具在副作用后、结果前退出。
4. 多工具中“已完成／已中断／未开始”的组合。
5. tool 消息已保存但结果事件缺失。
6. 中断标记已保存但诊断消息缺失。
7. 恢复后再次恢复不产生重复事件或消息。
8. 非活动异常分支不影响当前恢复。
9. 嵌套 Run、重复 ID、冲突结果和断裂父链失败关闭。
10. 非法 JSON、空白行、非法 UTF-8、无换行末行均包含路径和行号，且文件字节不变。

### 12.2 锁测试

- 活跃第二进程无法获得锁。
- 正常关闭后另一进程可以获得锁。
- 子进程异常退出后另一进程可以直接获得锁。
- Ubuntu 与 Windows CI 都运行对应真实进程测试。
- 不用“锁文件消失”代替“锁已经释放”的断言。

### 12.3 真实崩溃恢复场景

新增独立操作系统进程场景：

1. 子进程创建临时 Workspace 和会话。
2. Fake Model 返回一个自定义副作用工具调用。
3. handler 写入一次标记后用 `os._exit()` 退出，避免 finally 和正常取消清理。
4. 父进程确认非零退出、标记只有一份、会话存在 `ToolCallStarted` 且没有结果。
5. 第二进程调用 recover，确认不需要手工删除锁，追加正确诊断，handler 没有再次执行。
6. 用新 Run 完成新提示，确认新 ID、活动路径和模型消息完整。
7. 第三进程再次加载，确认没有重复诊断或遗留活跃锁。

测试只操作临时目录，不接触真实用户会话。

### 12.4 回归、书籍与真实使用

- 运行默认全量与 `-m "not live and not docker"` 离线全量。
- 运行 Ruff check／format、模块入口和 CLI 参数测试。
- 构建书籍，检查第 16 章 HTML、导航和两张 SVG 的 XML 解析。
- Ubuntu／Windows CI 必须通过；本机不可用的能力明确标为未验证。
- 使用真实模型在临时 Workspace 做一次低风险 supervised 任务，优先选择只读检查或小文件修改；不启用无人值守 autonomous，不记录密钥。
- 只有真实 dogfooding 完成且阻断问题都有回归测试后，才能把 M3 标为验收。

## 13. 书籍结构

第 16 章正文使用既有结构：

1. 目标：为什么“会话还在”不等于“可以安全继续”。
2. 故障：工具已写文件，进程却在结果落盘前退出。
3. 原理：崩溃窗口、持久化边界、恢复上下文与恢复执行的区别。
4. 实现：操作系统锁、活动 Run 分析、中断事件、诊断消息和 `--recover`。
5. 测试：真实 `os._exit()` 跨进程场景和重复恢复。
6. 实验：崩溃前后记录对比、损坏末行诊断、分支恢复。
7. 练习：分析不同崩溃点及哪些调用可以确认未执行。
8. 源码阅读：对照当前真实模块和公开契约。
9. 检查点：只记录已经执行的验证和仍存在的限制。

两张原创 SVG：

- `crash-window.svg`：工具开始、副作用、tool 消息、结果事件之间的崩溃窗口。
- `recovery-flow.svg`：加锁、严格加载、活动 Run 分析、只追加诊断、新 Run 的流程。

## 14. 验收标准

第 16 章完成必须同时满足：

- 活跃写入者仍被互斥锁拒绝，崩溃进程不留下需要手工删除的逻辑锁。
- 未决工具获得明确 interrupted 记录，旧 handler 没有被自动再次执行。
- 未开始调用与结果已保存但事件缺失的情况不会被混为一谈。
- 恢复过程可重复，不重复追加诊断或 Run 终态。
- 分叉／切换边界只影响活动路径，不给离开的旧分支写入伪造事实。
- 损坏记录有路径、行号和失败关闭行为，原历史不被静默改写。
- `--recover` 诊断清晰，新提示使用新 Run／Turn，stdout 契约不变。
- 默认离线测试、真实跨进程测试、Ruff、CI 和书籍构建有实际结果。
- 正文、README、AGENTS 和路线规格与最终实现一致。
- M3 是否验收由真实 dogfooding 和最终回归结果决定，不因代码写完而提前标记完成。

## 15. 实施结果（2026-12-06）

实现已按本规格落地：`SessionLock` 使用 Windows `msvcrt.locking()` 与 POSIX `fcntl.flock()`；Store 严格按二进制行加载 JSONL，并为格式错误补充路径与行号。`recovery.py` 提供固定公开契约，只分析活动 Run，区分已中断、未开始和结果事件缺失；恢复追加 `tool_call_interrupted`、必要 tool 诊断和 `run_interrupted`，不执行旧 handler。CLI 新增互斥的 `--recover`，报告只写 stderr 且不包含旧工具参数。

真实 `os._exit(17)` 跨进程场景通过，确认 marker 只有一行、恢复诊断进入新模型请求、新 Run ID 不同、重复恢复不重复追加，普通 resume 后字节不变。默认全量收集 421 项，412 项通过、9 项跳过；离线全量 412 项通过、5 项跳过、4 项取消选择。Ruff、模块入口、本地书籍构建、本章 HTML 与四份 SVG 解析通过。通常的 pytest 与 zensical 入口仍受本机 `.pth` GBK 解码问题阻断，既定 `python -S` 替代入口通过。

实现提交 `1117071` 已推送，Publish book 运行 `47625768256` 的构建与 Pages 部署成功，线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。CI 运行 `47625768260` 的 Ubuntu 作业通过，Windows 在既有 `test_command_timeout_is_structured` 的第二次进程等待中失败；新增回归测试确认旧行为后，Windows 清理已移除重复 `process.wait()`，由既有 `communicate()` 任务统一拥有进程完成等待。修复后默认全量 413 项通过、9 项跳过，离线全量 413 项通过、5 项跳过、4 项取消选择，执行器 9 项、Ruff 和格式检查通过。修复提交 `c7db88c` 已推送；CI 运行 `47629890850` 的 Ubuntu 与 Windows 作业全部通过，Ubuntu 真实 Docker 步骤成功；Publish book 运行 `47629890700` 的构建与 Pages 部署成功，线上第 10 章、第 16 章和路线页已核对。真实 dogfooding 未验证，因此 M3 保持未验收；不能用离线结果或 Pages 成功替代该项验收条件。
