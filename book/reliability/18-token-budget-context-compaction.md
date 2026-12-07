# 第 18 章：Token 预算与上下文压缩

> **本章主线**：此前的 Agent 可以流式回答、执行工具、保存会话并从崩溃中恢复，但每次请求仍把活动路径上的完整历史交给模型。历史越长，输入越贵，最终还会撞上服务商上下文窗口。本章在每次模型调用前估算完整请求，用真实 Usage 校准仍可复用的前缀，并在需要时生成一次结构化摘要。压缩只改变模型看到的视图，绝不删除原始会话。

本章交付一个有明确停止条件的单轮压缩内核，不实现无限历史、层级摘要、模型能力目录或手动压缩命令。

!!! note "本章地图"
    **显式窗口 → 完整输入预算 → Usage 前缀校准 → 安全切点 → 内部摘要 → 只追加 compaction → 派生 ModelView → 一次溢出恢复**

**本章关键词**：`ContextBudget`、`ModelView`、`UsageBaseline`、`Compactor`、`CompactionRecorded`、当前用户锚点、完整工具交换、单调压缩、`ContextOverflowError`、首输出后不重试。

## 一、目标与前置知识

完成本章后，你将能够：

1. 解释为什么长任务要在请求前做 Token 预算，以及字符数为什么不等于 Token 数。
2. 计算包含输出预留和安全余量的输入预算，并把 system、工具 Schema、ToolCall 和工具结果都计入输入。
3. 使用真实 Usage 校准未改变的请求前缀，在压缩、分支或请求指纹变化后立即失效旧基线。
4. 区分原始 JSONL、原始 messages、派生 `ModelView` 与 synthetic 摘要，保证原始事实只追加。
5. 在不切断 ToolCall／tool result、不丢失当前用户任务的前提下选择压缩切点。
6. 拒绝空摘要、截断摘要、带工具调用的摘要、收益不足的压缩和无法安全持久化的视图。
7. 区分普通 HTTP 400 与真正的上下文溢出，并把每次模型调用的恢复限制为最多一次压缩和一次重试。
8. 保持写盘、取消、崩溃恢复、流式显示和完整响应后的工具执行 Gate 不变。

阅读前需要掌握第 11 章的事件与消息分离、第 12–13 章的 JSONL 会话树、第 16 章的崩溃恢复，以及第 17 章的流式 Gate。本章继续使用标准库和已有 Model 契约，不引入 tokenizer、Agent 框架或摘要服务依赖。

## 二、故障演示：不是删掉旧消息就算压缩

一个能完成短任务的 Agent，在长任务中通常会先遇到以下请求：

```text
system prompt
+ 很早以前的目标与决策
+ 多轮 assistant／user
+ 数十次 ToolCall 与工具结果
+ 当前用户任务
+ 全部工具名称、描述和 JSON Schema
```

即使当前问题只有一句话，这些输入仍会一起发送。继续无限追加有三个直接后果：

- **预算失控**：输入成本和延迟持续增长，最终由服务商拒绝请求。
- **恢复过晚**：等收到 HTTP 400 才处理，普通参数错误和真正上下文溢出很容易被混为一谈。
- **历史破坏**：最省事的“只保留最后 N 条”会删掉最初目标，也可能让一条 tool 结果失去对应 ToolCall。

下面这种滑动窗口尤其危险：

```text
assistant: ToolCall A + ToolCall B
tool: A 的结果
tool: B 的结果       ← 窗口从这里开始
user: 当前任务
```

保留下来的第一条消息引用了模型已经看不见的 ToolCall B。再向历史前面补一条“B 的结果未知”，又会把没有观察到的结果伪装成事实。本章选择另一条路：拒绝不安全切点，用摘要承载旧上下文，同时保留完整、可验证的原始后缀。

另一个故障是无限恢复：

```text
请求超限 → 压缩 → 仍超限 → 再压缩 → 再重试 → ……
```

如果没有收益门槛和调用级上限，压缩机制本身就会成为无法终止的循环。

## 三、原理：完整预算、Usage 基线与模型视图

### 3.1 字符数不是 Token 数

不同模型和 tokenizer 对英文单词、中文、代码、空白与 emoji 的切分不同。相同字符数既可能对应很不同的 Token 数，服务商还可能计入消息包装和工具协议开销。因此本章不把 `len(text)` 当成精确 Token，也不声称本地估算等于计费数字。

`context_budget.py` 使用确定性的保守启发式：

```text
estimate_text(text) = ceil(ASCII 字符数 / 4) + 非 ASCII 字符数
```

它只用于本地工程 Gate。其优点是无需联网、无新依赖、相同输入必得相同结果；其限制是不知道具体模型 tokenizer。安全余量用于吸收一部分误差，但不能把错误窗口配置变成正确配置。

### 3.2 输入预算必须给输出和误差留位置

`AgentConfig` 新增可选的 `context_budget`。未配置时仍走原来的直接请求路径，不猜测模型窗口；配置后，每次任务模型调用前计算：

```text
input_budget =
    context_window_tokens
    - AgentConfig.max_tokens
    - safety_margin_tokens
```

![上下文输入预算与 Usage 增量估算](../assets/images/chapter-18/token-budget-and-usage.svg)

*图 18-1　窗口先扣除任务输出预留与安全余量。Usage 只能校准仍保持相同指纹和消息前缀的请求。*

`ContextBudget` 的字段分工如下：

| 字段 | 含义 |
| --- | --- |
| `context_window_tokens` | 用户明确提供的模型总上下文窗口 |
| `safety_margin_tokens` | 本地估算与协议开销的安全余量 |
| `keep_recent_tokens` | 选择原始保留后缀的目标，不是服务商硬限制 |
| `summary_max_tokens` | 内部摘要请求独立的输出预留 |
| `minimum_savings_tokens` | 压缩生效前必须达到的最低收益 |

`validate_for_output()` 检查正常输出预算和保留目标；摘要请求还要单独满足“摘要输入＋摘要输出＋安全余量不超过窗口”。布尔值不会被当作整数 Token 接受。

### 3.3 完整请求不只是聊天正文

`estimate_request()` 包含：

- 固定请求开销 `REQUEST_OVERHEAD_TOKENS = 16`；
- system prompt；
- 每条消息的固定开销、role、content 和 `tool_call_id`；
- 每个 ToolCall 的 ID、名称与参数；
- 每个工具的名称、描述和 JSON Schema。

结构化字段先经过规范 JSON 序列化：`ensure_ascii=False`、排序 key、紧凑分隔符并禁止 NaN。这样估算不依赖 Python 字典的显示形式，也不会因字典插入顺序产生无意义波动。

工具 Schema 也属于输入。一个只统计 messages 的预算器，会在工具很多时系统性低估请求。

### 3.4 Usage 是测量基线，不是永久真相

真实响应的 `usage.prompt_tokens` 比字符启发式更接近服务商测量结果。`UsageBaseline` 在内存中保存三项信息：

```text
system／tools 指纹 + 本次 ModelView.origins + measured prompt_tokens
```

后续请求只有在指纹一致，并且当前 origins 仍以基线 origins 为前缀时，才使用：

```text
estimated_prompt_tokens =
    measured_prompt_tokens
    + estimate_messages(当前新增后缀)
```

基线已经包含 system、工具和固定请求开销，所以新增后缀不能再次加入这些成本。响应没有 Usage 时不制造测量值；旧基线也只在原有前缀条件仍成立时使用。

压缩、fork、switch、resume、recover 或 system／tools 变化后，不能证明旧基线属于当前视图，于是退回完整本地估算。摘要请求的 Usage 只进入压缩事实，绝不作为正常任务请求的基线；`completion_tokens` 也不计入输入 Token。

## 四、实现：只追加压缩事实与安全投影

### 4.1 原始历史与模型视图双轨并行

本章没有改变 `SessionTree.messages` 的含义：它仍返回活动路径上的全部原始 `message`。新增的 `model_view()` 返回：

```python
@dataclass(frozen=True, slots=True)
class ModelView:
    messages: tuple[Message, ...] = ()
    origins: tuple[str, ...] = ()
    compaction_event_id: str | None = None
```

`origins` 与 messages 等长，但不发送给模型。原始消息的 origin 是其 JSONL `event_id`；synthetic 摘要的 origin 是 `compaction:<event_id>`。这些来源标识让 Usage 前缀比较和多次压缩校验有稳定依据。

Agent 内部保留两份数据：

- 原始 `messages`：system＋全部原始消息，继续用于 `AgentResult.messages`；
- `ModelView`：真正用于构造任务模型请求的消息序列。

没有压缩时，两者除 system 外内容一致。发生压缩后，原始 messages 继续追加，模型视图则由最新压缩记录重新投影。

![只追加压缩事实与派生模型视图](../assets/images/chapter-18/compaction-model-view.svg)

*图 18-2　压缩记录进入原始 JSONL；synthetic 摘要只存在于派生视图。再次压缩消费当前视图，分支沿各自活动路径重新投影。*

### 4.2 `CompactionRecorded` 是事实，不是普通聊天消息

新增 Step 事件 `CompactionRecorded`，持久 kind 为 `compaction`，包含：

- 非空 `summary`；
- `first_kept_message_event_id`；
- `reason = "threshold" | "overflow"`；
- `estimated_before` 与更小的 `estimated_after`；
- 可选的 `summary_usage`。

它沿用当前 Run／Turn／Step 和正常 sequence，但不额外创建 `StepStarted`，也不是 Run 终态。`FORMAT_VERSION` 仍为 1，新 kind 在 SessionTree 和编解码器中显式注册；旧读取器不应把未知记录静默当成普通消息。

压缩记录先由 SessionTree 校验，再经 Writer 写盘、flush／fsync，成功后才 commit 内存树并广播。摘要响应本身不写成 assistant Message，不发布 `ModelResponseReceived` 或 `ModelTextDelta`，也不执行工具。

### 4.3 synthetic 摘要不能冒充用户新需求

有压缩时，视图由两部分组成：

```text
synthetic summary user message
+
从 first_kept_message_event_id 开始的原始消息后缀
```

synthetic 消息带固定前缀，明确说明它来自系统压缩、不是新的用户请求，不要重做已完成工作或重跑已通过的检查，未验证事项必须重新核对，后续原始消息用于理解当前任务。

摘要正文保存在 compaction payload 中，synthetic 消息本身不另写一条原始 `message`。因此审计者既能看到模型后来使用了什么摘要，也能回看摘要之前的全部原始对话和工具结果。

### 4.4 当前用户锚点与完整工具交换

每次 `Agent.run()` 追加当前用户消息后，记录其原始 event ID。`select_cut()` 只考虑不晚于这个锚点的切点，所以当前任务及其后续消息一定原样保留，不能被摘要代替或静默截断。

`validate_complete_tool_exchanges()` 对保留后缀检查：

- 第一条消息不能是孤立 tool；
- 每条 tool 必须引用此前 assistant 的未闭合 ToolCall；
- 同一调用的结果不能重复；
- 多工具 assistant 的所有调用必须全部闭合；
- 进入下一条 assistant 或其他非 tool 消息前，当前交换必须完成。

候选从旧到新确定性地检查，并选择第一个满足 `keep_recent_tokens` 的安全切点，以保留尽可能多的最近原文。如果当前任务及其后续完整交换本身已无法放进目标，就抛出 `CompactionError`，不截断用户输入来制造成功。

多次压缩消费的是当前 `ModelView`，不是重新装入全部原始历史。新切点必须落在上一视图的原始保留后缀中，不能指回早已被摘要覆盖的旧消息。旧 compaction 仍用于审计，但只有最新记录决定当前视图。fork／switch／resume／recover 都沿所选活动路径重新执行同一投影，不借用其他分支摘要。

## 五、实现：单轮摘要、有限恢复与终端接入

### 5.1 摘要请求也有预算和拒绝条件

`Compactor` 使用同一个模型对象的 `complete()` 生成摘要，即使任务正在流式运行，也不把内部摘要显示到终端。摘要请求具有独立 system prompt，`tools=()`，`max_tokens=summary_max_tokens`，输入是当前视图中切点之前的消息。

摘要输入被序列化为一份结构清晰的 JSON。超长 tool content 仅在这份临时摘要输入中做确定性头尾省略：头部最多 1000 字符、尾部最多 1000 字符，中间标明省略字符数。原始工具结果和当前用户提示都不被修改。

在发起网络请求前先检查摘要请求自身窗口。响应返回后，以下情况全部拒绝：

- 空文本或只有空白；
- `stop_reason == "length"`；
- 包含任何 ToolCall；
- 请求失败、响应结构错误或被取消；
- 压缩后仍超过输入预算；
- `estimated_before - estimated_after < minimum_savings_tokens`；
- 切点、工具交换、记录或持久化校验失败。

`estimated_before` 和 `estimated_after` 都使用相同 task system、task tools 和完整本地估算算法，不是只比较摘要字符数。被拒绝的摘要不会成为消息、有效视图或持久事实，也不会递归触发“摘要的摘要”。

### 5.2 每个 Step 都做事前预算

`prepare_request()` 在首个 Step 和工具结果后的每个后续 Step 执行同一检查：

```text
读取当前 ModelView
→ Usage 有效时按基线＋新增后缀估算，否则完整本地估算
→ 未超过 input_budget：直接请求
→ 超过：以 reason="threshold" 压缩一次
→ 重新读取已持久化视图并复核估算
→ 构造任务请求
```

`compact_once()` 在写盘后重新从 SessionWriter 获取视图，并确认实际投影与压缩计划的 `estimated_after` 一致。写盘失败时不会拿未持久化摘要继续请求；取消继续按既有 Run 边界传播。

REPL 只在压缩事实已经持久化后显示：

```text
上下文已压缩（估算 N → M tokens）
```

通知不包含完整摘要或切点 ID。单次模式成功 stdout 仍只有最终回答。

### 5.3 普通 400 不是压缩信号

`OpenAICompatibleModel` 新增 `ContextOverflowError`，它是 `ModelRequestError` 的专用子类。当前只在 HTTP 400／413 中识别两种签名：

1. `error.code == "context_length_exceeded"`；
2. `error.message` 包含 `maximum context length`，比较时使用 `casefold()`。

普通参数错误、鉴权失败、JSON Schema 错误、未知错误码和其他 4xx 保持原分类，不触发压缩。对外异常只含状态与通用诊断，不复制供应商错误正文。

本地估算未触发、但服务商返回已识别溢出时，`complete_with_budget()` 或 `stream_with_budget()` 可以：

```text
以 reason="overflow" 压缩一次 → 重新构造请求 → 原任务请求重试一次
```

如果事前已经压缩，之后的溢出不再进行第二次恢复。每次任务模型调用最多压缩一次、因溢出重试一次；摘要请求自身永远不递归压缩。

流式路径为每次 attempt 使用独立 fragments、done 和 response。只有尚未发布任何文本时才允许溢出恢复；一旦 `publish_delta()` 已公开文本，之后绝不重试。完整流仍须通过文本一致性、`length + ToolCall` 和最终响应检查，再依次保存 assistant Message、发布 `ModelResponseReceived`，最后才允许执行工具。

### 5.4 CLI 只接受显式窗口

单次与 REPL 共用同一个可选参数：

```bash
uv run coding-agent --prompt "继续当前任务" --context-window-tokens 128000
```

窗口必须按当前模型显式设置。本章没有模型能力目录，不知道用户切换到了哪个模型，也不自动猜测窗口；未传参数时自动压缩关闭。`/compact`、Token `/status`、层级摘要与递归压缩均不在本章范围内，第 19 章再讨论模型能力和运行时切换。

## 六、测试：证明能继续，也证明会停止

本章先写失败测试，再逐层实现。以下专项结果来自本机隔离 Python 入口；集合之间存在重叠，不能相加为全量总数。

| 专项范围 | 实际结果 |
| --- | --- |
| 显式预算、完整估算与 Usage 基线 | 47 项通过 |
| compaction 事件与 JSONL 编解码 | 54 项通过 |
| SessionTree 模型视图、分支与 Writer 投影 | 66 项通过 |
| 安全切点、摘要校验与收益检查 | 45 项通过 |
| complete／stream 溢出分类 | 36 项通过 |
| Agent 阈值、Usage 与 complete 恢复 | 74 项通过 |
| 流式溢出恢复与完整响应 Gate | 36 项通过 |
| Renderer 与 CLI | 69 项通过 |
| 综合修复、恢复与默认 live 隔离 | 3 项通过、5 项跳过 |

综合场景使用临时 Git 仓库、真实 Workspace、ShellExecutor、工具 Registry 和 JSONL，完成：

```text
压缩 → read_file ×2 → pytest 失败 → edit_file → pytest 成功 → finish
```

它断言恰好一次压缩、摘要请求不带工具、原始长历史仍在、当前用户消息原文保留，并真实执行先失败后成功的两次 pytest。跨进程场景在 compaction 落盘后用 `os._exit(91)` 退出，恢复不会重新摘要、重放工具或重复写入中断事实；第二次 recover 也保持幂等。

重点反事实包括：

- system、ToolCall 参数或工具 Schema 改变时，完整估算必须变化；
- 压缩或分支重投影后，旧 Usage 基线不得继续套用；
- 不完整工具交换、非单调切点和跨分支引用必须失败；
- 空、`length`、带 ToolCall 或超预算的摘要不能落盘；
- 写盘失败与摘要取消后，不得继续调用任务模型；
- 普通 400 不得触发摘要；
- 已发布流式文本后不得重试；
- 默认运行时 5 项 live 测试全部跳过，未访问网络。

## 七、对照实验、练习与常见错误

### 7.1 对照实验

1. **只统计正文**：从 `estimate_request()` 移除 tools，观察长工具列表下预算如何被低估，再恢复完整估算。
2. **复用压缩前 Usage**：去掉 `token_baseline.invalidate()`，让压缩后的新 origins 继续使用旧测量，检查前缀条件为何必须阻止这种复用。
3. **允许孤立 tool 开头**：绕过后缀校验，从 tool result 中间切割，观察模型收到无法关联的工具消息；不要补写“未知结果”掩盖问题。
4. **把所有 400 当溢出**：用一个普通非法参数响应测试，确认它会错误触发摘要；恢复保守签名识别后，普通 400 应直接失败。
5. **删除收益门槛**：让摘要几乎和原文一样长，确认无收益压缩仍会写盘；恢复 `minimum_savings_tokens` 后必须失败关闭。
6. **允许无限恢复**：移除 `compacted` 检查并构造连续溢出，观察“压缩—重试”循环，再恢复每次调用一次上限。
7. **篡改原始历史**：尝试用摘要替换 JSONL 中的旧消息，比较审计信息与崩溃恢复语义为何被破坏，再恢复只追加 compaction。

### 7.2 常见错误

1. 把字符数、本地启发式或一次 Usage 当成所有模型通用的精确 tokenizer。
2. 只统计用户正文，遗漏 system、ToolCall、工具结果和工具 Schema。
3. 用旧 Usage 校准已经压缩、切分支或换工具的新请求。
4. 把 synthetic 摘要写成普通用户消息，使用户意图与系统派生事实无法区分。
5. 为填满上下文补写不存在的工具结果，或保留半个工具交换。
6. 把当前用户任务也送进摘要，只在视图中留下二手转述。
7. 让摘要携带工具调用、被 `length` 截断或没有实际节省仍强行生效。
8. 摘要写盘失败后继续请求，使内存视图先于持久事实变化。
9. 首文本已经显示后自动重试，或压缩后绕过完整响应 Gate 执行工具。
10. 宣称本章已有 `/compact`、Token 状态页、自动模型窗口、层级摘要或无限历史。

### 7.3 练习

1. **比较两种估算**：选一个固定中英文混合请求，记录本地估算与真实 Usage，分析误差来源，不用单次样本拟合“万能比例”。
2. **设计基线失效表**：为追加 assistant、追加 tool、压缩、fork、换 system、换 tools 分别写出预期路径和测试。
3. **构造多工具切点**：创建一个 assistant 同时调用两个工具，列举所有候选切点并说明为何只有完整交换边界合法。
4. **规划 `/compact`，不要实现**：列出手动命令的并发、取消、终端状态、持久化和收益提示需求，说明为何不能只是一条调用 `Compactor` 的捷径。
5. **规划模型目录**：写出第 19 章需要维护的窗口、输出与流式能力字段，以及用户显式覆盖的优先级。

## 八、源码阅读：对照参考，不复制边界

先沿本仓库真实调用链阅读：

1. `src/coding_agent/context_budget.py`：预算校验、完整估算、Usage 基线、工具交换与 `ModelView`。
2. `src/coding_agent/compaction.py`：确定性切点、摘要输入省略、摘要请求预算、响应拒绝和收益检查。
3. `src/coding_agent/events.py` 与 `session_records.py`：`CompactionRecorded` 和 `compaction` 的显式编解码。
4. `src/coding_agent/session_tree.py` 与 `sessions.py`：写盘前校验、活动路径重投影和原始 messages／模型视图双轨。
5. `src/coding_agent/agent.py`：事前预算、一次恢复、Usage 校准、流式首输出限制和完整响应 Gate。
6. `src/coding_agent/model.py`：400／413 的保守溢出分类，以及普通错误分类保持不变。
7. `src/coding_agent/terminal_render.py` 与 `cli.py`：有界通知和单次／REPL 共用的显式窗口。
8. `tests/scenarios/test_context_compaction.py` 与 `test_crash_recovery.py`：从真实修复、原始字节和崩溃窗口反推设计。

外部参考固定到具体提交：

- [Pi `compaction.ts`，提交 `71474f5d`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/compaction/compaction.ts) 与 [`utils.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/coding-agent/src/core/compaction/utils.ts)：重点阅读 Usage 基线加增量估算、reserve／keepRecent 分离、安全切点和结构化摘要。本书借鉴这些问题划分，不复制 branch summary、context edit、文件操作清单或默认数值。
- Kimi Code 提交 `8bf8ba3c` 的 [`compactionHandoff.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/contextMemory/compactionHandoff.ts)、[`compaction-summary-prefix.md`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/contextMemory/compaction-summary-prefix.md)、[`tokens.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/session/tokenCounting/tokens.ts)、[`sessionTokenCountingService.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/session/tokenCounting/sessionTokenCountingService.ts) 与 [`openToolExchange.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/agent/contextMemory/openToolExchange.ts)：用于对照 continuation 提醒、完整请求本地估算和未决工具交换处理。本书选择拒绝不完整切点，**不复制为继承快照补写未知工具结果的策略**。

参考项目具备某项能力，不表示本仓库已经具备。本书的实际行为以当前源码和测试为准。

## 九、本章小结与检查点

### 9.1 已实现边界

- [x] 可选显式窗口；默认不猜测模型能力，也不启用自动压缩。
- [x] system、消息、ToolCall、工具结果与工具 Schema 的完整本地估算。
- [x] 真实 Usage 的指纹与 origins 前缀校准；压缩和分支重投影后失效。
- [x] 原始 JSONL 与 messages 保留，synthetic 摘要只进入派生 `ModelView`。
- [x] 当前用户锚点、完整工具交换、确定性安全切点和多次压缩单调性。
- [x] 摘要自身预算、空／`length`／ToolCall 拒绝、收益门槛与有界工具结果省略。
- [x] `compaction` 只追加持久化，FORMAT_VERSION 保持 1。
- [x] 普通 400 不触发压缩；每次调用最多一次压缩和一次溢出重试。
- [x] 写盘、取消、崩溃恢复、流式首输出与完整响应后的工具执行 Gate 保持明确边界。
- [x] REPL 有界通知和单次／REPL 共用 `--context-window-tokens`；没有新增 `/compact`。

### 9.2 实际检查点

本章实现、专项测试、本机全量回归、书籍构建与线上发布已完成，实现提交为 `36a364a`；真实模型和 supervised dogfooding 仍不记为通过。

- 默认全量收集 544 项，**532 项通过、12 项跳过**；离线全量为 **532 项通过、5 项跳过、7 项取消选择**。默认跳过包括 5 项 Windows 符号链接权限、5 项 live 和 2 项 Docker；离线取消选择为 5 项 live 与 2 项 Docker。
- 综合 Bug 修复与恢复场景 3 项通过；真实模型文件默认 5 项全部跳过。专项集合存在重叠，不相加为全量总数。
- 全仓 Ruff 检查通过；格式化变更 1 个文件后，92 个文件格式检查通过。
- `uv run coding-agent --help` 与 `uv run python -m coding_agent --help` 均被本机既有 `.pth` GBK 解码错误阻断。隔离模块入口帮助成功，包含 `--context-window-tokens`，不包含 `/compact` 或 Token `/status` 承诺；本机 console 入口仍未验证。
- 隔离书籍入口构建报告 `No issues found`。第 18 章 HTML、M4 导航和第 19 章无空链接已核对，源目录与 `site/` 中两张 SVG 共四份均通过 XML 解析。
- CI 运行 `47869761042` 的 Ubuntu 与 Windows 作业全部通过，包括两个 CLI 入口、Ruff、离线测试和书籍构建；Ubuntu 真实 Docker 集成测试成功。Publish book 运行 `47869761239` 的构建与 Pages 部署成功。
- 线上第 18 章正文、路线页章节链接和两张 SVG 已核对，第 19 章没有空链接，线上 SVG 均通过 XML 解析。
- 当前进程和用户级环境均未配置受控模型凭据，真实模型阈值压缩与低风险 supervised dogfooding 未运行；真实服务商上下文溢出也未验证，普通 400 不作为溢出证据。
- 本章完成不自动代表 M4 验收，第 19 章模型目录、运行时切换和后续手动压缩 UI 仍是独立工作。

下一章处理模型能力、运行时切换与适配器边界。届时可以让模型目录提供窗口等能力元数据，但仍不能把供应商字段扩散进 Core，也不能绕过本章的原始事实与恢复约束。
