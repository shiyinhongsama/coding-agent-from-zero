# 第 18 章：Token 预算与上下文压缩设计

- 日期：2026-12-06
- 状态：已实现并随提交 `36a364a` 发布；双平台 CI、Ubuntu Docker 集成与 Pages 已验证；真实模型、supervised dogfooding 和真实服务商上下文溢出未验证
- 基线：`3bd78c0`，第 1–17 章已发布，第 17 章双平台 CI 与 Pages 已验证
- 适用范围：M4 第二章；为现有 Agent Loop 增加显式 Token 预算、单轮结构化压缩和有限溢出恢复

## 1. 目标

让编码 Agent 在长任务接近模型上下文上限时，能够继续处理当前目标，同时保持原始历史、工具协议、取消和崩溃恢复边界：

1. 在启用预算后，每次任务模型调用前估算完整输入，包括 system、消息、ToolCall 和工具 Schema。
2. 区分上下文窗口、输入预算、正常输出预留和估算安全余量。
3. 使用真实 Usage 校准仍有效的请求基线，但不把旧 Usage 错套到压缩后的新视图。
4. 超过输入预算时，以结构化摘要压缩旧视图，并保留最近完整消息和当前用户任务。
5. 只对已识别的上下文溢出进行有限恢复，不把所有 HTTP 400 都当成压缩信号。
6. 将会话压缩记录只追加到 JSONL；压缩只改变发给模型的视图，不删除或改写原始消息。
7. 让 resume、fork、switch、显式 recover 和多次压缩共用同一模型视图投影。
8. 对摘要超限、无安全切点、压缩无收益、取消和写盘失败设置明确停止条件。
9. 用默认离线的确定性测试证明任务可继续、原始事实保留且不会无限“压缩—重试”。

本章交付的是**有显式边界的单轮压缩内核**，不是无限历史、层级摘要或完整 Token 管理界面。

## 2. 已确认方案与取舍

采用“完整请求估算＋安全切点＋单轮结构化摘要＋只追加模型视图”的方案。

### 2.1 不采用纯滑动窗口

直接丢弃旧消息实现简单，但会丢失目标、路径、用户决策和验证状态，也可能把 assistant ToolCall 与 tool 结果切成两半。本章只把滑动窗口思想用于选择最近保留后缀，不把它作为完整压缩方案。

### 2.2 不在本章实现层级压缩

分块摘要、多轮归并和复杂手动压缩 UI 能覆盖更长历史，但会显著扩大恢复、配置和终端状态范围。本章使用一次摘要请求；摘要请求自身无法放入窗口时明确失败，不递归创建另一套压缩流程。

### 2.3 摘要不伪装成原始用户输入

摘要是一项由系统产生的压缩事实。它在模型视图中以带明确标识的 synthetic user message 出现，但不写成普通 `message` 记录，不冒充用户又提出了一次要求。

## 3. 当前事实与必须保持的不变量

### 3.1 当前限制

- `AgentConfig` 只有模型、输出和运行限制，没有上下文窗口或压缩配置。
- `Agent.run()` 当前把 system 与 `session.messages` 的完整原始消息直接交给模型，没有事前输入预算。
- `Usage` 只有 `prompt_tokens` 和 `completion_tokens`，且响应可以不携带 Usage。
- OpenAI-compatible 普通 4xx 当前统一成为 `ModelRequestError`，没有可靠的上下文溢出分类。
- `SessionTree.messages` 只投影活动路径上的原始 `message` 记录；其他运行事件不进入模型消息。
- `SessionWriter` 先校验、写盘、flush／fsync，再 commit 内存树和追加 records。
- 第 17 章的临时 `ModelTextDelta` 不落盘；完整 assistant 和 `ModelResponseReceived` 先持久化，再允许工具执行。

### 3.2 不变量

本章不得破坏以下契约：

1. 原始 JSONL 只追加；已有消息、工具结果、权限和运行事件不被重写。
2. system 消息仍不持久化。
3. 流式 delta 仍不持久化；完整任务模型响应仍先落盘，再执行工具。
4. 压缩不执行工具、不申请权限、不调用 FinishTool，也不自动重放历史副作用。
5. 取消继续传播；取消不是压缩成功，也不生成伪造摘要或工具结果。
6. 权限、Workspace、Executor、CommandJournal 和 FinishTool 证据语义不变。
7. `FORMAT_VERSION` 保持 1；新 kind 必须显式注册，旧读取器遇到它时允许明确报未知类型。
8. 单次模式成功 stdout 仍只有最终回答；本章不引入机器可解析事件流。

## 4. 范围

### 4.1 本章包含

- 显式上下文预算配置和输入预算校验。
- system、消息、ToolCall、tool 消息和工具 Schema 的本地 Token 估算。
- 真实 Usage 的请求基线校准与失效规则。
- 阈值触发的一次压缩，以及服务端上下文溢出后的有限恢复。
- 安全切点、当前任务保留、完整工具交换校验和压缩收益检查。
- 固定结构的模型摘要、摘要响应校验和摘要输入中的有界工具结果省略。
- 新的持久 `compaction` 事实和统一 `ModelView` 投影。
- resume、fork、switch、recover、多次压缩和崩溃窗口测试。
- REPL 中一条有界压缩完成通知；不显示完整摘要。
- 第 18 章正文、两张原创 SVG、路线与仓库文档同步。
- 凭据可用时的真实模型补充验证；结果单独记录，不替代离线测试。

### 4.2 本章不包含

- `/compact` 或 `/status` 的 Token 展示。
- 分块、多轮、层级摘要或摘要的再次递归压缩。
- 模型能力目录、自动识别上下文窗口、`/model` 或运行时模型切换；这些属于第 19 章。
- 分层配置、Skills、Git 检查点、后台任务、steer 或 follow-up。
- 自动截断当前用户提示以强行适应预算。
- 修改原始工具结果、删除原始消息或重写 JSONL。
- 为后续手动压缩和 Token UI 提前注册无行为命令。
- 因本章完成而自动验收整个 M4。

## 5. 配置与预算契约

### 5.1 配置结构

新增不可变配置对象，并把它作为 `AgentConfig` 的可选字段：

```python
@dataclass(frozen=True, slots=True)
class ContextBudget:
    context_window_tokens: int
    safety_margin_tokens: int = 1024
    keep_recent_tokens: int = 8192
    summary_max_tokens: int = 1024
    minimum_savings_tokens: int = 256


@dataclass(frozen=True, slots=True)
class AgentConfig:
    # 既有字段保持不变
    context_budget: ContextBudget | None = None
```

`context_budget=None` 表示本章自动预算和压缩关闭，保留现有调用方式。默认关闭不是声称所有模型都有无限上下文，而是避免在没有模型能力信息时猜测窗口。

CLI 只新增一个可选参数：

```text
--context-window-tokens N
```

提供该参数时，用上述默认值构造 `ContextBudget`；其他预算字段通过 Core 配置和测试注入，不在本章增加一排 CLI 参数。第 19 章再决定模型目录如何自动提供窗口。

### 5.2 输入预算

```text
input_budget =
    context_window_tokens
    - AgentConfig.max_tokens
    - safety_margin_tokens
```

配置必须满足：

- 所有 Token 字段都是大于 0 的整数，布尔值不作为整数接受。
- `context_window_tokens > max_tokens + safety_margin_tokens`。
- `0 < keep_recent_tokens < input_budget`。
- `summary_max_tokens + safety_margin_tokens < context_window_tokens`。
- `minimum_savings_tokens` 只作为收益门槛，不参与窗口公式。

无效配置在创建 Agent 或解析组合根时失败，不能等压缩到一半才发现预算恒为负数。

### 5.3 输出预留与摘要输出分离

- 正常任务请求继续使用 `AgentConfig.max_tokens`。
- 内部摘要请求使用 `summary_max_tokens`。
- `keep_recent_tokens` 是选择原始保留后缀的目标，不是服务商硬限制。
- `safety_margin_tokens` 用于估算误差和协议开销，不能再被别处重复扣减。

## 6. 本地估算与 Usage 校准

### 6.1 文本估算

采用确定性、无新依赖的字符启发式：

```text
estimate_text(text) = ceil(ASCII 字符数 / 4) + 非 ASCII 字符数
```

它是保守的工程估算，不是服务商 tokenizer，也不用于承诺精确计费。正文必须明确这一限制。

### 6.2 完整请求估算

请求估算至少包含：

- 固定请求开销 `REQUEST_OVERHEAD_TOKENS = 16`；
- system prompt；
- 每条消息的固定开销 `MESSAGE_OVERHEAD_TOKENS = 4`；
- role、content、tool_call_id；
- 每个 ToolCall 的 ID、名称和参数；
- 每个工具的名称、描述和 JSON Schema。

结构化字段使用 `ensure_ascii=False`、排序 key、紧凑分隔符且禁止 NaN 的规范 JSON 序列化后估算，避免依赖 Python 对象字符串格式。图像、音频、视频和供应商私有扩展不属于本章消息契约，不为其发明估算规则。

```text
estimate_request(system, view.messages, tools) =
    REQUEST_OVERHEAD_TOKENS
    + estimate_text(system)
    + sum(estimate_message(message) for message in view.messages)
    + sum(estimate_tool(tool) for tool in tools)
```

### 6.3 模型视图与来源标识

新增只读 `ModelView`，至少包含：

```python
@dataclass(frozen=True, slots=True)
class ModelView:
    messages: tuple[Message, ...]
    origins: tuple[str, ...]
    compaction_event_id: str | None
```

- `messages` 是实际发送给模型的顺序消息。
- `origins` 与 `messages` 等长，用于标识来源，不发送给模型。
- 原始消息的 origin 是其 JSONL `event_id`。
- 压缩摘要的 origin 是 `compaction:<event_id>`。
- 没有压缩时 `compaction_event_id=None`；否则指向当前视图使用的最新压缩记录。

`SessionTree.messages` 继续返回原始消息；新增 `model_view()`，不改变原属性含义。`SessionSink` 以最小只读契约暴露模型视图，Agent 不再直接用原始 `messages` 组装任务请求。

### 6.4 有效 Usage 基线

一次任务模型响应带有合法 Usage 时，Core 可在内存中记录：

- 该次完整请求的 system／tools 指纹；
- 该次请求的 `ModelView.origins`；
- `usage.prompt_tokens`。

后续估算只有在以下条件全部满足时才使用基线：

1. system 和工具集合完全一致；
2. 当前 origins 以基线 origins 为严格前缀或相同前缀；
3. 中间没有压缩、分支选择或视图重投影。

满足时：

```text
estimated_prompt_tokens =
    measured_prompt_tokens
    + estimate_messages(当前新增后缀)
```

基线已经包含固定请求、system 和工具开销，新增后缀不重复计算这些开销。

以下情况退回完整本地估算：

- 响应没有 Usage：不生成新基线，旧基线仅在仍满足前缀条件时可用；
- 压缩改变视图；
- system／tools 改变；
- fork／switch／resume／recover 后无法证明基线属于当前视图；
- origins 不是基线的追加扩展。

摘要请求的 Usage 只写入压缩事实，绝不作为正常任务请求基线。`completion_tokens` 保留在既有模型响应事实中，不计入输入 Token。

## 7. 压缩记录与模型视图投影

### 7.1 新持久事实

新增不可变 `CompactionRecorded` Step 事件，持久 kind 为 `compaction`。它使用当前 Run／Turn／Step 和正常递增 sequence，但不新增 `StepStarted`。

payload 至少包含：

```text
sequence
step
summary
first_kept_message_event_id
reason = "threshold" | "overflow"
estimated_before
estimated_after
summary_usage = Usage | None
```

约束：

- `summary` 是非空字符串，只保存摘要正文，不保存 synthetic 前缀。
- `first_kept_message_event_id` 必须引用同一活动路径上的原始 `message`。
- `estimated_before` 和 `estimated_after` 是完整任务请求的本地估算，必须为正整数且 `estimated_after < estimated_before`。
- 加载时验证记录自身一致性，但不拿当前配置重新判定旧记录是否“值得压缩”。
- `summary_usage` 使用既有 Usage 编解码，可为空。
- 该事件不是 Run 终态，不影响工具中断分类，也不代表任务模型已经产生 assistant 响应。

压缩记录是当前 Step 的持久事实：先由 SessionTree 校验，再写盘、flush／fsync、commit，最后由 EventDispatcher 广播。摘要模型响应本身不写成普通 assistant `message`，也不发送 `ModelResponseReceived` 或 `ModelTextDelta`。

### 7.2 无压缩投影

活动路径没有 `compaction` 时：

```text
ModelView.messages = 活动路径上的全部原始 message
ModelView.origins = 这些 message 的 event_id
compaction_event_id = None
```

其他内容事件仍不进入模型消息。

### 7.3 有压缩投影

活动路径有压缩时，只使用最新一条有效压缩记录：

```text
synthetic summary user message
+
从 first_kept_message_event_id 开始的活动路径原始消息后缀
```

synthetic 内容由固定前缀和记录中的摘要组成，至少说明：

- 以下内容来自系统压缩，不是新的用户请求；
- 不要重做摘要中已完成的工作；
- 不要重跑摘要中已明确通过的检查；
- 未验证事项必须重新核对；
- 后续原始消息优先用于理解当前进行中的任务。

压缩事件自身及更早压缩事件不再次作为消息进入视图。

### 7.4 多次压缩必须单调缩小

第二次及以后压缩消费的是**当前模型视图**，不是重新把全部原始历史塞给摘要模型。

新压缩的 `first_kept_message_event_id` 必须属于上一视图中的原始保留后缀，不能指向早已被上一压缩摘要覆盖的消息。这样可以防止损坏或伪造记录借多次压缩“复活”旧消息、扩大视图。

旧压缩记录始终保留用于审计，但只有最新记录决定当前模型视图。

### 7.5 分支与恢复

- fork／switch 重新沿目标活动路径投影；目标路径没有后续压缩时，不使用其他分支的摘要。
- 普通 resume 和显式 recover 使用同一投影，不各自实现摘要拼接。
- 在压缩落盘后、任务模型重试前崩溃，恢复后的视图包含该压缩；不重新生成摘要，不重放工具。
- 在压缩落盘前崩溃，没有视图变化；已取消或未完成的摘要响应不恢复为事实。
- 损坏引用、非消息目标、跨分支目标、非单调切点或不完整工具交换均明确报会话格式错误，不静默修复。

## 8. 安全切点与保留后缀

### 8.1 当前任务锚点

Agent 在追加本次用户消息后记录其原始 event ID，作为本次 Run 的 `current_user_event_id`。后续每个 Step 的压缩都必须让保留后缀包含该消息及其后的原始消息。

当前用户任务不能被摘要替代，也不能因超限被静默截断。

### 8.2 工具交换完整性

对压缩后的保留后缀验证：

- 第一条消息不能是孤立 tool 消息。
- 每条 tool 消息必须引用保留后缀中先前 assistant 的 ToolCall。
- 一个 assistant 的每个 ToolCall 必须恰好有一个匹配 tool 消息。
- 在进入下一条非 tool 消息前，当前 assistant 的所有工具调用必须全部闭合。
- 不允许重复、冲突或跨 assistant 的 call ID 匹配。

本章不生成“结果未知”的假工具消息来满足切割。第 16 章恢复产生的诊断 tool 消息仍是原始事实，只要它们构成完整交换，就可以像其他消息一样保留或进入摘要来源。

### 8.3 切点选择算法

1. 从当前 `ModelView` 中选择候选 cut index；cut 之前进入摘要来源，cut 及之后原样保留。
2. cut 必须大于 0，且 cut 对应原始消息，不能是上一压缩的 synthetic 摘要。
3. cut 不得晚于 `current_user_event_id` 所在位置。
4. 候选起点可以是 user 或 assistant；不得直接以 tool 消息开始。
5. 按从旧到新顺序寻找第一个满足“保留后缀估算不超过 `keep_recent_tokens`”的安全切点，以保留尽可能多的最近原文。
6. 若没有候选满足目标，但当前任务及其后续完整交换本身仍超过目标，则不强行截断，返回明确压缩失败。
7. 生成摘要后，用真实 synthetic 内容和完整 system／tools 重新估算，不以保留后缀目标代替最终预算判定。

切点算法是确定性的；相同视图、任务锚点和预算必须得到相同候选。

## 9. 摘要生成与校验

### 9.1 摘要请求

摘要使用同一个模型对象的 `complete()`，即使任务 Run 正在使用流式接口也不向终端流式显示摘要。

请求特征：

- 使用独立摘要 system prompt，不复用任务 Agent 的工具列表。
- `tools=None`，不允许 Tool Calling。
- `max_tokens=summary_max_tokens`。
- 输入是当前视图中 cut 之前的消息，而不是全部原始 JSONL。
- 摘要属于当前 Step 和 Run 的墙钟 deadline／取消范围，但不额外消耗一个 `max_steps` Step。
- 模型内部既有网络重试可照常发生；上下文溢出不触发递归压缩。

摘要请求也必须满足：

```text
estimate_request(summary_system, summary_messages, tools=())
+ summary_max_tokens
+ safety_margin_tokens
<= context_window_tokens
```

不满足时，在发起网络请求前失败，且不写入压缩记录。

### 9.2 摘要内容结构

要求摘要依次覆盖：

1. 当前目标；
2. 约束与用户决策；
3. 已完成工作；
4. 关键文件、函数和命令；
5. 验证结果与未验证事项；
6. 下一步；
7. 关键错误和其他不可丢失上下文。

摘要必须保留精确路径、符号名、关键命令和错误，不接受“修改了一些文件”“测试可能通过”一类无依据泛化。摘要只能整理输入中已有事实，不能补写未观察到的成功结果。

### 9.3 超大工具结果的省略

只对摘要输入中的超长 tool content 使用确定性头尾省略：

- 头部最多 1000 字符；
- 尾部最多 1000 字符；
- 中间插入明确标记和省略字符数。

该处理只发生在摘要请求的临时序列化中，不修改原始 tool 消息，也不用于当前用户提示。省略后的摘要请求仍须通过完整窗口检查。

### 9.4 拒绝条件

出现以下任一情况，不保存摘要：

- 空文本或只有空白；
- `stop_reason == "length"`；
- 响应包含任何 ToolCall；
- 模型响应结构错误、请求失败或上下文溢出；
- 摘要请求被取消；
- 压缩后估算仍超过输入预算；
- `estimated_before - estimated_after < minimum_savings_tokens`；
- 切点、保留后缀或压缩记录校验失败；
- 会话写盘、flush／fsync 失败。

“被拒绝的摘要响应”不进入原始消息，也不成为内存中的有效视图。

## 10. Agent 调用流程与溢出恢复

### 10.1 启用预算后，每次任务模型调用前

启用 `context_budget` 时，无论本次使用 `complete()` 还是 `stream()`，都先执行同一预算准备；未配置时保持既有直接请求路径：

```text
读取当前 ModelView
→ 估算完整任务请求
→ 未超过 input_budget：调用模型
→ 超过 input_budget：以 reason="threshold" 压缩一次
→ 重新读取已持久化 ModelView 并估算
→ 符合预算且收益足够：调用模型
```

预算检查覆盖首个 Step 和工具结果后的后续 Step。

### 10.2 已识别服务端溢出

模型适配器新增 `ContextOverflowError`，它是 `ModelRequestError` 的专用子类。初始识别只接受：

- HTTP 400 或 413 中结构化错误码 `context_length_exceeded`；
- 已核对的 OpenAI-compatible “maximum context length” 错误签名。

其他供应商签名只有在测试固定到真实响应结构后才能加入。普通 HTTP 400、鉴权错误、JSON Schema 错误、未知错误码和笼统“请求无效”均保持原错误，不触发压缩。

如果本地估算未触发阈值，但服务商在尚未产生任何文本或工具片段前返回已识别溢出：

1. 以 `reason="overflow"` 压缩一次；
2. 原任务请求最多重试一次；
3. 重试仍溢出或失败则终止当前 Run。

### 10.3 流式输出后的限制

一旦流式 attempt 已产生文本或工具片段，沿用第 17 章“不自动重试”的规则。此后再发生错误不能被包装成可恢复溢出并重新生成回答。

### 10.4 每次模型调用的停止条件

一次任务模型调用最多：

- 压缩一次；
- 因服务端溢出重试一次。

如果事前已经压缩，随后的溢出不再进行第二次压缩。摘要请求自身永远不递归压缩。任何失败都结束当前 Run 或传播取消，不由 Agent 自动再开新 Run 反复尝试。

## 11. 模块与依赖方向

本章预计只增加两个聚焦模块，并对现有模块做局部修改：

### 11.1 新 `context_budget.py`

负责：

- `ContextBudget` 与预算校验；
- `ModelView` 数据类型；
- 文本、消息、工具和完整请求估算；
- Usage 基线及前缀有效性判断。

它不得 import 终端、HTTP 或具体模型适配器。

### 11.2 新 `compaction.py`

负责：

- 切点候选和工具交换校验；
- 摘要来源序列化及头尾省略；
- 摘要请求预算、响应校验和压缩计划；
- 计算 estimated_before／after 和收益。

它通过 `Model` 与 `SessionSink` 等 Core 契约协作，不直接处理 JSONL 字节或终端输入输出。

### 11.3 现有模块

- `events.py`：加入 `CompactionRecorded`。
- `session_records.py`：显式编码／解码 `compaction` 和可选 Usage。
- `session_tree.py`：注册内容 kind、校验压缩引用并投影 `ModelView`。
- `sessions.py`：扩展最小只读 SessionSink；写盘顺序不变。
- `errors.py`：加入上下文溢出和压缩失败的专用分类。
- `model.py`：保守识别溢出；普通请求错误分类不变。
- `agent.py`：统一 complete／stream 的预算准备、压缩和有限重试。
- `terminal_render.py`：压缩事实落盘后只显示一行有界通知，包含“估算”字样和前后数值，不倾倒摘要。
- `cli.py`：为单次和 REPL 组合同一个可选预算配置。
- 书籍、导航、README、AGENTS 和路线规格：与最终实现同步。

不引入新的第三方依赖，不让 Core import 终端，也不把供应商错误字段扩散到通用控制流。

## 12. 失败、取消与持久化顺序

### 12.1 成功顺序

```text
StepStarted                         既有持久事实
预算估算／切点／内部摘要 complete()
CompactionRecorded                 新持久事实，仅在全部校验通过后
临时 ModelTextDelta × N            仅任务模型流式路径
完整 assistant Message             既有持久事实
ModelResponseReceived              既有持久事实
工具调用与结果                      既有顺序不变
```

### 12.2 写盘与广播

- 写盘前由 SessionTree 验证压缩目标、单调性和保留后缀。
- flush／fsync 失败时不 commit 内存树，不使用未持久化摘要调用任务模型。
- 写盘成功后才更新视图并广播 `CompactionRecorded`。
- 广播失败按既有持久事件错误处理；磁盘事实不能被伪装成不存在。
- REPL 的压缩通知只来自已持久事实，单次模式不因此增加 stdout 内容。

### 12.3 取消

- 取消穿过摘要 HTTP、退避和任务模型调用。
- 取消摘要时不写 `compaction`，不保存半截摘要。
- 压缩已经落盘后收到取消，保留该有效事实，再按现有路径写 RunCancelled。
- 取消不生成伪造 tool Message／ToolResult，也不自动重试旧工具。

## 13. 测试设计

### 13.1 配置与估算单元测试

1. 默认 `context_budget=None` 保持旧行为；无效窗口、余量、保留目标和摘要输出被拒绝。
2. ASCII、中文、emoji、空字符串和混合文本的确定性估算。
3. system、role、content、tool_call_id、ToolCall ID／名称／参数和工具 Schema 均影响估算。
4. 规范 JSON 不受字典插入顺序影响；NaN 等非法结构明确失败。
5. 完整请求包含固定开销；Usage 增量估算不重复加入 system／tools 开销。
6. 有／无 Usage、追加消息、压缩、system／tools 改变和分支重投影后的基线有效或失效。

### 13.2 视图与记录

1. 无压缩视图与原始消息一致，origins 与 event ID 一一对应。
2. 压缩后视图为 synthetic 摘要＋指定原始后缀，原始 `messages` 不变。
3. 摘要没有写成普通 user／assistant `message`，没有 ModelResponseReceived 或 delta。
4. JSONL 压缩前后已有记录逐字节保持原内容，只新增记录。
5. 多次压缩只使用最新视图，且不能选择已被覆盖的旧消息重新扩大视图。
6. resume、fork、switch、recover 的活动路径投影正确；其他分支压缩不串入当前视图。
7. 非消息引用、跨分支引用、非单调切点、空摘要和非法 Usage 明确失败。
8. `FORMAT_VERSION` 仍为 1；压缩事件不参与 Run 终态或工具中断分类。

### 13.3 切点与工具交换

1. 单工具和多工具完整交换可保留；assistant／tool 之间不得切断。
2. 孤立 tool、部分结果、重复 call ID 和跨 assistant 匹配被拒绝。
3. cut 不得落在 synthetic 摘要或当前用户任务之后。
4. 当前用户任务及其后续消息始终保留。
5. 候选按确定性顺序选择，保留后缀目标与最终输入预算分别验证。
6. 单个超大 tool 结果可整体进入摘要来源，摘要输入只保留有界头尾和省略标记。
7. 当前用户提示自身超过预算、无安全切点或保留后缀无法缩到目标时失败关闭。

### 13.4 摘要与收益

1. 摘要请求无 tools、使用 summary_max_tokens、消费当前视图而非全部原始历史。
2. 流式任务中的内部摘要仍走 complete，不产生界面 delta，不新增 StepStarted。
3. 空摘要、length、ToolCall、模型异常、摘要请求自身超限均不保存。
4. 摘要请求在超限时不发起网络调用，不递归压缩。
5. 压缩后仍超预算或收益低于 minimum_savings_tokens 时不写记录。
6. 摘要取消和写盘失败不改变内存视图；写盘失败后不调用任务模型。
7. estimated_before／after 使用相同 system／tools 和完整请求算法，而不是只比较摘要字符数。

### 13.5 Agent 触发与溢出恢复

1. 首个 Step 和工具后的后续 Step 都在模型调用前检查预算。
2. 未超预算不调用摘要；超预算压缩一次后继续当前任务。
3. 本地估算未触发但服务商溢出时，允许一次压缩和一次重试。
4. 事前已压缩后仍溢出，不再二次压缩；请求次数有明确断言。
5. 普通 400、鉴权错误、Schema 错误和未知错误码不触发压缩。
6. 已产生流式文本或工具片段后不重试，不保存半截 assistant。
7. 压缩落盘后、任务重试前崩溃，恢复不重新摘要、不重放工具。
8. 第 17 章完整响应先持久化、再执行工具的 Gate 不变。
9. 第 10–17 章取消、权限、会话树、Docker、恢复和 REPL 回归继续通过。

### 13.6 综合场景与书籍

- 用 Fake Model 驱动长上下文“读取 → 修改 → 测试 → finish”任务，在中小预算下触发至少一次压缩，证明当前目标、精确路径、最近工具结果和 finish 证据链仍可用。
- 构造第二次压缩，证明它消费前一视图、保留当前用户任务并单调缩小。
- REPL 只显示一条有界压缩通知；单次模式 stdout 契约不变。
- 运行默认全量和 `-m "not live and not docker"` 离线全量。
- 运行 Ruff check／format、console／module 入口、CLI 参数和书籍构建。
- 检查第 18 章 HTML、导航以及源目录和 `site/` 中两张 SVG 的 XML 解析。
- Ubuntu／Windows CI 必须通过；本机不可用能力明确标为未验证。

### 13.7 真实模型补充验证

- live 测试继续默认跳过，密钥只从受控环境读取。
- 用真实 OpenAI-compatible 模型验证一次由小型本地配置触发的阈值压缩，不能把本地小预算冒充服务商实际上下文窗口。
- 若供应商能提供受控的真实上下文溢出响应，核对错误分类和一次恢复；无法安全复现时明确标为未验证，不用普通 400 冒充。
- 做一次低风险 supervised 长上下文 dogfooding，检查压缩后是否保留目标、路径和下一步。
- 真实模型结果不替代离线确定性测试，也不自动完成 M4 验收。

## 14. 参考源码阅读

正文固定到具体提交，并区分源码观察与本书决策：

1. Pi `earendil-works/pi` 提交 `71474f5dd97855eb6a53e397514f72259a97754c`：
   - `packages/coding-agent/src/core/compaction/compaction.ts`；
   - `packages/coding-agent/src/core/compaction/utils.ts`。
   重点阅读 Usage 基线加增量估算、reserve／keepRecent 分离、安全切点和结构化摘要。本书不复制 branch summary、context edit 或文件操作清单体系，也不照搬其默认数值。
2. Kimi Code `MoonshotAI/kimi-code` 提交 `8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d`：
   - `packages/agent-core-v2/src/agent/contextMemory/compactionHandoff.ts`；
   - `compaction-summary-prefix.md`；
   - `packages/agent-core-v2/src/session/tokenCounting/tokens.ts`；
   - `sessionTokenCountingService.ts`；
   - `packages/agent-core-v2/src/agent/contextMemory/openToolExchange.ts`。
   重点阅读 continuation 提醒、完整请求本地估算和未决工具交换处理。本书选择“拒绝不完整切点”，不采用为继承快照补写未知工具结果的策略。

参考项目的实现不等于本书已经具备该能力；所有正文示例只来自本仓库最终实现和实际运行结果。

## 15. 书籍结构

新增第 18 章正文，沿用既有结构：

1. 目标：为什么长任务需要预算，而不是等服务商报错。
2. 故障：完整历史超限、滑动窗口丢失目标、工具交换截断和无限重试。
3. 原理：输入预算、Usage 基线、模型视图、压缩记录和安全切点。
4. 实现：估算器、压缩器、摘要校验、SessionTree 投影和溢出恢复。
5. 测试：无安全切点、无收益、取消、写盘失败、多次压缩和分支恢复。
6. 实验：删除工具交换校验、把所有 400 当溢出、复用旧 Usage、改写原始历史，观察失败。
7. 练习：设计 `/compact` 或分层摘要前，先分析本章未覆盖的生命周期和预算问题。
8. 源码阅读：当前真实模块与固定参考项目。
9. 检查点：只记录实际执行结果与未验证范围。

两张原创 SVG：

- `token-budget-and-usage.svg`：上下文窗口、输出预留、安全余量、本地估算和 Usage 基线。
- `compaction-model-view.svg`：原始只追加会话、摘要记录、安全切点和派生模型视图。

同步更新 README、AGENTS、路线页、章节路线规格和导航，但不提前创建第 19 章空页面。

## 16. 验收标准

第 18 章完成必须同时满足：

- 启用预算后，每次任务模型调用前都有完整输入估算；未配置预算时不猜测模型窗口。
- Usage 只在请求前缀和 system／tools 仍一致时校准，压缩后旧基线失效。
- 压缩后能够沿当前目标继续任务，保留当前用户请求、精确路径、关键决策和最近完整工具交换。
- 原始 JSONL 消息不被删除或改写；压缩只通过只追加记录改变模型视图。
- resume／fork／switch／recover 使用同一投影，多次压缩不能重新扩大旧视图。
- 摘要不伪装成原始用户消息；空、截断、带工具调用或无法持久化的摘要不会生效。
- 普通 HTTP 400 不触发压缩；每次模型调用最多压缩一次、溢出重试一次。
- 摘要超限、无安全切点、收益不足、单条当前用户消息过大、取消和写盘失败均有明确停止行为。
- 流式显示不改变完整响应持久化顺序，完整 assistant 落盘前不执行工具。
- 离线测试、Ruff、双平台 CI 和书籍构建必须有实际通过记录；真实模型和 dogfooding 单独记录实际结果。
- 正文、README、AGENTS 和路线规格与最终实现一致。
- 未执行的验证明确标为未验证；本章完成不自动代表 M4 验收。
