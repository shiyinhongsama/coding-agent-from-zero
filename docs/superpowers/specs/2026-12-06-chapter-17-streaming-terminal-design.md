# 第 17 章：流式交互终端设计

- 日期：2026-12-06
- 状态：已实现并随提交 `b99b33e` 发布，本机、双平台 CI 与 Pages 验证完成
- 基线：`c7db88c`，第 1–16 章已发布，Windows CI 回归修复已验证
- 验证范围：默认与离线全量、Ruff、格式、模块入口、本地书籍和 SVG 已验证；CI 运行 `47653483080` 的 Ubuntu／Windows 作业与 Ubuntu 真实 Docker 集成测试通过，Publish book 运行 `47653483148` 及线上正文、路线页、两张 SVG 已核对；真实流式模型和真实 REPL 人工 dogfooding 未验证，M3／M4 不因此自动验收
- 适用范围：M4 第一章；在现有持久内核上增加真实流式响应与轻量行式 REPL

## 1. 目标

让编码 Agent 从“一次性提交提示、等待最终答案”变为可以持续使用的终端工具，同时保持既有 Core、安全与持久化边界：

1. 在无 `--prompt` 的交互终端中启动轻量行式 REPL，连续处理多轮用户任务。
2. 通过 OpenAI-compatible Chat Completions SSE 接收真实文本与 Tool Calling 增量，而不是把完整响应切成片段伪装流式。
3. 在界面消费临时文本增量的同时，继续只持久化完整 assistant 消息和既有持久事件。
4. 保留 `Model.complete()` 完整响应契约，供现有 Fake Model、非流式模型和单次模式使用。
5. 显示有界工具摘要、审批提示、运行状态与可理解的成功／失败／取消结果。
6. 提供 `/help`、`/status`、`/new`、`/resume`、`/exit` 五个有真实后端支撑的命令。
7. 保持单次模式的 stdout／stderr、权限、finish、会话恢复、副作用不重放和运行限制契约。
8. 用离线确定性测试覆盖协议、渲染和交互状态，再以真实模型与真实终端检查补充验证。

本章交付的是**可连续使用、可取消、可恢复的轻量终端**，不是全屏 TUI，也不一次实现整个日常工具目标。

## 2. 已确认方案

采用“流式适配器＋临时增量事件＋完整响应持久化”的方案。

模型层负责 SSE 和供应商字段；Core 负责把临时增量与完整响应接到同一 Agent Loop；终端只消费事件并管理交互，不直接请求模型或执行工具。

不采用给 `Model.complete()` 增加终端回调：这会把模型协议和显示行为耦合。

不采用终端直接消费 SSE：这会绕过现有 Agent、权限、工具、finish 和会话主链路。

全屏 TUI 只在正文中说明与行式 REPL 的取舍，后续有独立需求时另行立项。

## 3. 当前事实与问题

### 3.1 当前调用链

当前 CLI 必须提供 `--prompt`，调用链为：

```text
cli.main()
  → asyncio.run(_run(args))
    → Agent.run(prompt)
      → Model.complete(request)
      → 完整 assistant Message
      → ModelResponseReceived
      → 顺序工具调用与持久化
    → print(result.answer)
```

`Agent` 已有异步取消、内存事件、SessionWriter、统一权限和崩溃恢复边界，本章复用这些能力。

### 3.2 当前限制

- 一次进程只处理一个提示，无法在同一客户端与会话中连续交互。
- `Model.complete()` 等待完整 HTTP JSON，首字节文本不能提前显示。
- `ModelResponseReceived` 只包含完整响应，没有临时文本增量。
- 当前终端审批是单次 CLI 的同步 `input()`，未定义 REPL 中取消当前 Run 后继续交互的行为。
- 当前 `CommandJournal` 与 Workspace 的读取授权都属于一次 CLI 组装出的状态，不能不经分析跨 `/new` 或 `/resume` 复用。
- 直接打印不可信文本可能把 ANSI／OSC 控制序列交给终端，流式显示必须明确处理这一边界。

## 4. 范围

### 4.1 本章包含

- OpenAI-compatible `chat/completions` 的 SSE 请求、解析、完整响应组装与严格校验。
- 文本增量、Tool Calling 参数片段、Usage、模型名和停止原因的处理。
- `Model.complete()` 保留及非流式回退。
- 临时 `ModelTextDelta` 内存事件；JSONL 不保存 delta，`FORMAT_VERSION` 保持 1。
- 行式 REPL、连续多轮、运行状态、工具摘要、审批和取消后的继续交互。
- `/help`、`/status`、`/new`、`/resume`、`/exit`。
- 有界、控制字符安全的终端渲染。
- 单元测试、Fake Model 综合场景、Ubuntu／Windows CI、书籍正文和两张原创 SVG。
- 凭据可用时的真实流式模型测试与低风险 supervised dogfooding。

### 4.2 本章不包含

- 全屏 TUI、鼠标、分栏、滚动视图、颜色主题或 Markdown 重排。
- steer、follow-up、运行中输入队列或后台任务；这些属于第 25、26 章。
- `/compact`、`/model`、`/permissions`、`/tasks`、`/fork`、`/switch`、`/tree` 等交互命令。
- Token 预算、上下文压缩、模型目录、运行时模型切换、Skills 或 Git 检查点。
- `stream-json` 和公开 Python API；这些属于第 23、24 章。
- 自动恢复损坏 JSONL、自动重放旧工具、工作区回滚或新权限模式。
- 为后续命令创建无行为占位符或提前注册扩展体系。
- 因本章实现而自动把 M3 或整个 M4 标为验收。

## 5. 公共模型契约

### 5.1 完整响应路径保持不变

现有契约继续有效：

```python
class Model(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResponse: ...
```

既有 Fake Model 不必为了本章全部实现流式方法。`AgentResult`、`ModelRequest` 和 `ModelResponse` 的公开结构不变。

### 5.2 新增流式协议

模型层增加面向 Core 的少量流式数据类型：

```python
@dataclass(frozen=True, slots=True)
class ModelStreamText:
    text: str


@dataclass(frozen=True, slots=True)
class ModelStreamDone:
    response: ModelResponse


ModelStreamEvent = ModelStreamText | ModelStreamDone


@runtime_checkable
class StreamingModel(Protocol):
    def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]: ...
```

约束如下：

- `ModelStreamText.text` 是非空字符串；空内容不制造无意义事件。
- 每个成功流恰好产生一个最终 `ModelStreamDone`，且它必须是最后一个事件。
- `ModelStreamDone.response` 是完整、经过校验的 `ModelResponse`，不是另一套响应结构。
- Tool Calling 的增量是适配器内部组装细节；本章只把文本增量暴露给界面，完整工具调用随最终响应交给 Agent。
- 出错时抛出既有 `ModelError` 子类或 `ModelResponseError`，不返回一个伪造成功响应。

### 5.3 Agent 的选择规则

`Agent.run()` 增加默认关闭的关键字参数：

```python
async def run(self, task: str, *, stream: bool = False) -> AgentResult: ...
```

- 默认 `False`，既有调用者与测试行为不变。
- REPL 使用 `True`；模型实现 `StreamingModel` 时消费 `stream()`。
- 请求流式但模型只有 `complete()` 时，回退完整响应路径，不产生临时 delta。
- 单次模式继续使用 `complete()`，因此输出与网络请求行为保持原样。
- 本章用结构化 Protocol 做最小能力判断；供应商能力目录、用户配置与运行时模型切换仍属于第 19 章。

## 6. SSE 解析与完整响应组装

### 6.1 请求

`OpenAICompatibleModel.stream()` 使用与 `complete()` 相同的模型、消息、max_tokens 和 tools 编码，只增加：

```json
{"stream": true}
```

本章不强制发送 `stream_options.include_usage`，避免把可选能力变成所有 OpenAI-compatible 供应商的启动条件。响应若带合法 Usage 就保留；没有 Usage 仍为合法响应。

HTTP 请求使用 `httpx.AsyncClient.stream()`，响应上下文必须在正常完成、错误和取消时关闭。

### 6.2 SSE 帧

解析器遵守本章需要的 SSE 规则：

- 以空行 dispatch 一个事件，同时接受 LF 与 CRLF。
- 忽略以 `:` 开头的注释行。
- 一个事件可包含多行 `data:`，按 SSE 规则用换行连接后再解析。
- 无 `data:` 的事件不产生模型输出。
- `data: [DONE]` 表示正常结束；其后只允许空行或注释，不再接受模型数据。
- JSON 必须来自完整 data 字段，不能按任意网络行直接猜测解析。
- 非法 UTF-8、非法 JSON、未知必需字段类型、缺失正常终止或结束后的额外数据均失败。

网络 chunk 与 SSE 事件不是同一层级；测试必须把 `\r\n`、多字节 UTF-8 和 JSON 文本拆到任意字节边界。

### 6.3 文本、Usage 与停止原因

- 只处理当前 Chat Completions 单响应选择；usage-only chunk 的 `choices=[]` 合法。
- 文本 delta 必须是字符串或 null；字符串累积为完整 content，并按到达顺序产生 `ModelStreamText`。
- 顶层 model 若存在必须是非空字符串；最终缺失时使用请求模型名。
- finish_reason 可为 null 或字符串；最终值进入 `ModelResponse.stop_reason`。
- Usage 若存在，沿用完整响应的非负整数校验。
- 最终仍执行“非空文本或至少一个工具调用”的既有响应约束。

### 6.4 Tool Calling 累积

每个 `tool_calls[]` 增量按整数 `index` 找到独立累积器：

- `id`、function name 和 arguments 的类型必须正确。
- ID 与名称可以在后续片段省略；重复出现时不得冲突。
- arguments 是字符串片段，严格按到达顺序追加，不进行中途 JSON 修复。
- 最终按 index 顺序构造不可变 `ToolCall`；必需 ID 或名称缺失时失败。
- 多调用之间不能串参数；一个调用的片段不能覆盖另一个调用。
- 工具只有在完整流、`[DONE]`、完整 `ModelResponse` 和停止原因检查全部通过后才能进入 Registry。

若最终 `stop_reason == "length"` 且响应包含工具调用，本次响应以模型响应错误失败，所有调用都不得执行。即使截断参数碰巧构成合法 JSON，也不能据此推断语义完整。

## 7. 重试、取消与失败

### 7.1 重试边界

沿用现有 429、500、502、503、504 分类、Retry-After、指数退避、上限与抖动：

- HTTP 非成功状态尚未产生模型增量时，可按既有预算重试。
- 在尚未向 Core 发布文本且尚未观察任何工具增量之前，既有机制归类为可重试的传输失败可重试；完整结束但为空的响应也沿用 `complete()` 的有限重试策略。
- 每次 HTTP attempt 使用独立累积器。决定重试时必须丢弃上一 attempt 的模型元数据、Usage、停止原因和内部组装状态，不能与下一次 attempt 拼接。
- 非法 JSON、非法字段、缺失 `[DONE]` 等协议或语义校验错误不冒充传输错误重试；唯一例外是上述完整空响应。
- 一旦向 Core 发布文本，或已经观察工具调用片段，不再自动重试。
- 已产生输出后的中断以 `ModelError` 或 `ModelResponseError` 失败，避免重复文本、拼接不同响应或让界面误认两次尝试是一条消息。
- 所有内部重试仍属于同一 Step，不新增 `StepStarted`。

### 7.2 中途失败

- 已显示的文本只是临时输出，不写入 assistant Message。
- 不保存不完整 ToolCall，不执行任何该响应中的工具。
- Agent 按现有规则发布并持久化 `RunFailed`。
- 终端补齐行边界、显示可理解错误并回到提示符；不自动重新提交用户任务。

### 7.3 取消

- 取消穿过 HTTP 流、SSE 解析与退避等待，响应上下文正常关闭。
- 不保存半截 assistant 消息，不伪造 tool Message 或 ToolResult。
- Agent 按现有规则发布并持久化 `RunCancelled`，随后重新抛出 `CancelledError`。
- REPL 捕获这次运行级取消，显示已取消并返回提示符；单次模式继续由现有入口映射为退出码 130。
- 审批等待中的 Ctrl+C 也进入同一取消路径，而不是留下未完成 Run。

## 8. 临时事件与持久化顺序

### 8.1 新事件

新增不可变 Step 事件：

```python
@dataclass(frozen=True, slots=True)
class ModelTextDelta(StepEvent):
    text: str
```

- `text` 必须非空。
- 它加入内存 `AgentEvent` 联合，供 EventDispatcher 消费者收窄类型。
- 它不加入 `session_records.py` 的持久事件编解码，也不加入 SessionTree 内容 kind。
- 持久编码器若被直接要求编码该事件，应明确拒绝，而不是静默写成未知记录。

### 8.2 发布通道

Agent 将“持久事实发布”和“临时界面通知”分成两个内部入口：

- 持久入口保持原顺序：先 SessionWriter 成功，再 EventDispatcher。
- 临时入口只调用 EventDispatcher，绝不调用 SessionWriter。
- 两者沿用同步订阅、监听器异常传播和取消语义；终端渲染器异常不能被静默吞掉。

所有内存事件仍获得同一次 Run 内严格递增的 sequence。临时事件不占磁盘，因此持久事件序列允许出现间隙；“严格递增”不等于“磁盘记录必须连续编号”。恢复逻辑继续使用持久记录中的最大 sequence 推导下一段恢复编号。

### 8.3 Step 顺序

```text
StepStarted                         持久
ModelTextDelta × N                  临时
完整 assistant Message              持久
ModelResponseReceived               持久
ToolCallStarted                     持久
权限检查与 handler
role=tool Message                   持久
ToolResultReceived                  持久
```

Core 可累积已发布文本，最终与 `ModelStreamDone.response.content` 比较；不一致时在写 assistant 消息和执行工具前失败。

`FORMAT_VERSION` 保持 1，因为磁盘没有新增记录类型。新 delta 不得成为旧版本读取器需要理解的内容。

## 9. 终端组件与依赖方向

### 9.1 `terminal.py`

负责：

- REPL 状态：无活动会话、空闲、等待模型、接收响应、等待审批、执行工具、完成、失败、取消。
- 逐行输入、空输入、Slash Command 分派与未知命令诊断。
- 当前 SessionWriter 和 Agent 生命周期。
- `/new`、`/resume` 时的会话关闭、打开和失败状态。
- 运行级取消后回到空闲，空闲输入的 Ctrl+C 与 Ctrl+D 行为。

### 9.2 `terminal_render.py`

负责：

- 消费内存事件并维护每个 Run／Step 的显示状态。
- 写模型文本、工具开始摘要、工具结束状态、审批前换行和 Run 终态。
- 区分流式、完整响应回退与 FinishTool 最终回答，保证每段文本只显示一次。
- 对所有模型、工具、路径和错误派生文本做控制字符安全处理与长度限制。

Renderer 不调用模型、不执行工具、不修改会话，也不根据终端文字反推 Core 状态。

### 9.3 `cli.py`

CLI 继续作为组合根：

- 解析环境变量、权限、Executor、会话启动参数和运行限制。
- 有 `--prompt` 时走现有 `_run()` 单次路径。
- 无 `--prompt` 且 stdin、stdout、stderr 均为 TTY 时走交互路径。
- 无 `--prompt` 但不是完整交互 TTY 时返回配置错误 2，并提示使用 `--prompt`。
- 启动时的 `--resume`、`--fork`、`--switch`、`--recover` 仍可用于 REPL 的初始会话；本章不增加对应 Slash Command。
- 模型客户端可由同一 REPL 的多轮运行复用，并在退出时统一关闭。

Core 不 import terminal；terminal 可以依赖公开 Core／Store 契约。

## 10. REPL 行为

### 10.1 输入与运行

- 默认提示符只在无活动 Run 时显示。
- 空输入忽略；普通非空输入创建一个新 Run／Turn。
- `/` 开头且位于空闲输入时按命令处理；单次 `--prompt` 中的斜杠文本仍只是提示词。
- 一次只运行一个 Agent Task；本章不读取或排队运行中的下一条任务。
- 运行期间 Ctrl+C 取消当前 Run 并回到提示符。
- 空闲时 Ctrl+C 放弃当前输入并重新显示提示符；Ctrl+D 或 `/exit` 正常退出。
- 正常 `/exit` 与 EOF 返回 0；未预期的进程级中断仍由最外层入口兜底。

### 10.2 五个命令

| 命令 | 行为 |
| --- | --- |
| `/help` | 只列出本章真实可用的五个命令及简短说明 |
| `/status` | 显示模型、权限模式、Executor、Workspace、会话 ID 或“无活动会话”、运行状态 |
| `/new` | 关闭当前 Writer，创建当前 resolved Workspace 的新会话 |
| `/resume` | 关闭当前 Writer，恢复当前 Workspace 最近正常完成的会话 |
| `/exit` | 关闭当前 Writer、模型客户端和其他资源并退出 |

约束：

- 命令多余参数、未知命令和空命令都给出简短错误，不调用模型。
- `/resume` 不自动恢复失败、取消或崩溃会话，不改变 `resume_latest()` 的既有含义。
- 需要显式崩溃恢复时，使用启动参数 `--recover`；本章不增加隐藏的 `/recover` 兼容命令。
- 会话切换先关闭旧 Writer，因此 `/resume` 可以选择刚刚关闭的当前会话，只要它仍是最近正常完成会话。
- 切换失败后进入“无活动会话”，普通提示被拒绝并提示 `/new` 或 `/resume`；不偷偷创建新会话。
- 打开新会话失败不会删除旧 JSONL，也不会把旧 Writer 伪装为仍然可用。

### 10.3 会话切换后的状态隔离

每次成功 `/new` 或 `/resume` 都重建：

- Workspace 实例及“完整读取后才允许修改”的授权状态；
- ToolRegistry、CommandJournal 与 FinishTool；
- Executor、ApprovalService、EventDispatcher 和 Agent；
- Renderer 的 Run／Step 显示状态。

静态配置、Workspace 根路径、权限规则、模型客户端和模型对象可以复用。任何上一会话的命令成功证据、文件读取收据、部分文本或工具调用关联都不得支持新会话的完成或显示。

## 11. 渲染与终端安全

### 11.1 输出契约

- 单次模式继续只在成功时把最终回答写 stdout，诊断写 stderr。
- REPL 是面向人的界面，正常对话、状态、命令结果和审批提示统一写 stdout；进程级致命诊断写 stderr。
- 本章没有 `stream-json`，不承诺 REPL stdout 可被机器逐行解析。

### 11.2 文本只显示一次

- 流式路径收到 delta 时写文本；后续 ModelResponseReceived 不再重复写相同 content。
- 完整响应回退路径在 ModelResponseReceived 写一次 content。
- 普通最终回答已经随模型响应显示，RunCompleted 不再次打印。
- FinishTool 的 final_answer 没有作为普通模型文本显示时，在 RunCompleted 显示一次。
- 失败或取消发生在部分文本后时，先结束当前行，再显示终态。

### 11.3 工具与审批摘要

- ToolCallStarted 显示工具名及可识别的目标摘要，例如文件 path 或 Shell command。
- 摘要为单行、有字符上限；write/edit 的正文、old_text、new_text 不进入摘要。
- ToolResultReceived 默认只显示成功／失败和必要的有界诊断，不倾倒完整 ToolResult.content。
- Renderer 通过 call_id 关联开始和结束；未知或重复关联给出内部显示诊断，不伪造工具状态。
- 审批仍复用 ApprovalService 与既有有限摘要；显示前确保模型部分文本已有正确行边界。
- 非交互单次模式没有审批界面时继续失败关闭，绝不因本章默认批准。

### 11.4 控制字符

所有不可信显示文本经过同一个终端安全函数：

- 保留普通 Unicode、空格、换行和制表符。
- CR 与其他控制字符被移除或替换为可见符号；ESC 不得原样写入终端。
- ESC 被替换后，其后续 `[`、字母等只作为普通文本显示，不构成 ANSI／OSC 指令。
- 工具摘要另将换行折叠为空格并截断到固定字符预算。
- 不引入依赖终端自动识别超链接、剪贴板或标题设置的输出。

这是一项显示保护措施，不替代内容脱敏、权限、Workspace 或 Executor 隔离。

## 12. 错误处理与资源生命周期

- 配置、鉴权、模型响应、工具、会话与终端输入错误保持各自分类。
- REPL 中一次普通 AgentError 不直接销毁整个进程；显示错误并允许用户决定下一提示、`/resume`、`/new` 或 `/exit`。
- SessionWriter 写盘或持久事件发布失败时不能假装会话仍健康；按既有失败关闭原则关闭当前 Writer、释放锁、显示诊断并进入“无活动会话”。普通提示必须被拒绝，直到用户显式执行 `/new` 或 `/resume`；异常恢复目标仍按 §10.2 拒绝，不能绕过 `--recover`。
- `/new`、`/resume`、EOF 和 `/exit` 都必须释放当前 OS 会话锁。
- 正常退出、运行错误和取消都关闭打开的流式响应；整个 REPL 退出时关闭 AsyncClient。
- 终端渲染错误不向模型反馈为可恢复工具错误，也不在失败后再打印一个伪造成功答案。
- 错误输出不包含 API Key、完整请求头、完整 write/edit 正文或无界工具输出。

## 13. 测试设计

### 13.1 SSE 与响应组装单元测试

1. 纯文本流、空 delta、CRLF、注释和多行 data。
2. 任意字节切分、跨 chunk UTF-8、跨行 JSON 和多个 SSE 帧粘连。
3. usage-only `choices=[]`、有／无 Usage、model 与 finish_reason。
4. `[DONE]` 正常结束、缺失 DONE、DONE 后额外数据、非法 JSON 和非法字段。
5. 单工具与多工具、参数跨帧、不同 index 交错、文本与工具混合。
6. 冲突 ID／名称、缺 ID／名称、错误 index 类型和参数类型。
7. `length` 加工具调用时所有 handler 均未执行。
8. 流式与等价的完整 JSON 响应产生相同 `ModelResponse`。

### 13.2 重试、取消与 Core

- 首增量前的状态错误、可重试传输错误与完整空响应可按预算重试；协议／语义错误不重试。
- 重试使用全新的 attempt 累积状态，不混入上一 attempt 的 Usage、停止原因或元数据。
- 首文本或工具片段之后失败不重试，请求总数有明确断言。
- 退避与流中取消传播，响应已关闭。
- 写盘或持久事件发布失败后关闭 Writer、释放 OS 锁并拒绝普通提示，直到显式 `/new` 或 `/resume`。
- 流式与 complete 回退产生相同最终消息、工具顺序和 AgentResult。
- delta 顺序和 sequence 严格递增，磁盘没有 delta kind。
- 持久事件 sequence 允许有间隙，加载、普通 resume、显式 recover 与 SessionTree 校验继续通过。
- delta 与最终 content 不一致时，在 assistant 消息和工具执行前失败。
- 部分文本后的 RunFailed／RunCancelled 不留下半截 assistant Message。
- 第 10–16 章取消、权限、会话树、Docker 与崩溃恢复回归继续通过。

### 13.3 Renderer

- 流式文本、complete 回退和 FinishTool final_answer 都只显示一次。
- 带工具调用的 assistant content、多个 Step 和普通最终回答的顺序正确。
- 部分文本后的工具开始、审批、失败和取消均有正确行边界。
- call_id 关联、未知结果与有界摘要。
- ANSI、OSC、CR、C0／C1 控制字符不会作为终端指令原样输出。
- 中文、emoji、组合字符、长文本和换行折叠不发生编码异常。

### 13.4 REPL 与 CLI

- 无 `--prompt` 的完整 TTY 进入 REPL；任一必需流不是 TTY 时失败并提示单次模式。
- 原单次参数、stdout／stderr 和退出码回归不变。
- 连续两个普通提示属于同一会话，第二个请求包含第一轮消息。
- `/help`、`/status`、空输入和未知命令不调用模型。
- `/new` 创建不同 session ID，历史、CommandJournal 和 Workspace 读取授权不跨会话。
- `/resume` 恢复最近正常完成会话；异常会话仍被拒绝。
- 会话切换失败后普通提示被拒绝，`/new` 可显式恢复可用状态。
- `/exit` 与 EOF 释放 Writer、OS 锁和模型客户端。
- 运行与审批中的模拟取消产生 RunCancelled，随后可处理下一提示。
- 空闲 Ctrl+C 的行为用可注入输入替身验证；真实信号另列人工验证，不能互相冒充。

### 13.5 综合场景、回归与书籍

- Fake Model 分别通过 complete 与 stream 驱动同一“读取 → 修改 → 测试 → finish”场景，比较归一化持久事实和最终 Workspace。
- 比较时排除事件 ID、时间戳及临时 delta 导致的持久 sequence 间隙，不断言两种模式 JSONL 字节完全相同。
- 运行默认全量和 `-m "not live and not docker"` 离线全量。
- 运行 Ruff check／format、console／module 入口、CLI 参数和书籍构建。
- 检查第 17 章 HTML、导航以及源目录和 `site/` 中两张 SVG 的 XML 解析。
- Ubuntu／Windows CI 必须通过；本机不可用能力明确标为未验证。

### 13.6 真实模型与真实终端

- live 测试继续默认跳过，只从受控环境读取密钥。
- 在临时 Workspace 用支持流式的 OpenAI-compatible 模型验证真实文本增量、Tool Calling、Usage 可选行为和最终持久消息。
- 做一次低风险 supervised REPL dogfooding，至少覆盖连续两轮、一次审批和一次只读或小型文件任务。
- 人工检查真实终端中的 Ctrl+C、Ctrl+D、中文编码、行边界和审批；未实际执行就不能标为通过。
- 真实模型或人工终端结果不替代离线确定性测试，也不自动完成 M3／M4 验收。

## 14. 参考源码阅读

正文固定到具体提交，区分源码观察与本书决策：

1. Pi `earendil-works/pi` 提交 `71474f5dd97855eb6a53e397514f72259a97754c` 的 `packages/agent/src/agent-loop.ts`：`streamAssistantResponse()` 消费文本／工具增量，维护 partial message，最终用完整消息替换 partial，并发出 message end。本书借鉴“临时增量与完整终态分离”，不复制其并行工具、steering、hooks 或事件类型。
2. Kimi Code `MoonshotAI/kimi-code` 提交 `8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d` 的 `docs/en/guides/sessions.md`：按工作目录继续最近会话的交互思路可作为 `/resume` 对照；本书仍使用自己的 JSONL Store、锁和正常完成约束，不宣称目录或命令兼容。
3. OpenAI 官方 Chat Completions 与 streaming 文档用于核对 chunk、delta、Tool Calling、Usage 和 `[DONE]`；正文链接只指向实际阅读过的页面。

参考项目是否实现某项能力，不等于本书已经实现；全屏 TUI、扩展 UI 和运行中队列只作为后续对照，不进入本章代码。

## 15. 书籍结构

新增第 17 章正文，沿用既有结构：

1. 目标：为什么“最终答案正确”仍不足以支撑日常使用。
2. 故障：长响应等待、一次性进程、黑盒工具状态与重复输出风险。
3. 原理：SSE、临时事件与完整消息、Run／Turn／Step、REPL 状态机。
4. 实现：流式适配器、Tool Calling 累积、Agent 接入、Renderer、五个命令。
5. 测试：任意分帧、取消、重试、持久化、多轮和会话切换。
6. 实验：去掉最终完整响应校验、错误重试已显示文本、重复打印 final answer、跨会话复用命令证据。
7. 练习：增加显示主题或新命令前先分析依赖和后续章节边界。
8. 源码阅读：当前真实模块与固定参考项目。
9. 检查点：只记录实际执行结果与未验证范围。

两张原创 SVG：

- `stream-assembly-boundary.svg`：SSE 文本／工具增量、完整响应、临时事件与持久消息边界。
- `repl-state-machine.svg`：无会话、空闲、模型、审批、工具、成功／失败／取消与会话切换。

同步更新 README、AGENTS、路线页、章节路线规格和导航，但不提前创建第 18 章空页面。

## 16. 验收标准

第 17 章完成必须同时满足：

- 真实 SSE 文本与 Tool Calling 能组装成同一 `ModelResponse`，完整响应前不执行工具。
- 已显示输出后的流失败不自动重试，取消不保存半截消息。
- `Model.complete()` 与现有 Fake Model 继续可用，单次 CLI 行为不变。
- delta 只存在于内存事件，JSONL 格式版本保持 1，恢复和会话树不被破坏。
- REPL 可连续多轮，五个命令均有真实行为，切换会话不泄漏旧验证证据。
- 流式、回退与 finish 最终答案不重复显示；工具和审批摘要清晰且有界。
- 不可信控制字符不作为 ANSI／OSC 指令原样进入终端。
- 离线测试、Ruff、双平台 CI 和书籍构建必须有实际通过记录；真实流式测试与人工终端检查在凭据和操作条件具备时执行，并分别记录实际结果。
- 正文、README、AGENTS 和路线规格与最终实现一致。
- 未执行的真实模型或真实终端项目明确标为未验证，不以离线结果冒充；本章完成不自动代表 M3 或 M4 验收。
