# 第 17 章：流式交互终端

> **本章主线**：此前的 Agent 已能修改代码、保存会话、审批工具并从崩溃中恢复，但使用方式仍是一问一退：模型没有答完，界面就没有文本；工具正在运行，用户只能盯着静止的终端。本章接入真实 SSE 流式响应，并增加轻量行式 REPL。关键不是“让字出现得更快”，而是让临时显示、持久事实和工具副作用继续各守边界。

本章只把第 1–16 章的内核接到一个更适合日常使用的界面，不另建一套 Agent Loop，不提前实现全屏 TUI、上下文压缩、运行中 steer 或后台任务。

!!! note "本章地图"
    **SSE bytes → data 事件 → 文本／工具增量 → 完整 ModelResponse → assistant Message → 工具执行 Gate → 事件渲染 → 多轮 REPL**

**本章关键词**：SSE、增量 UTF-8、`ModelStreamText`、`ModelStreamDone`、`ModelTextDelta`、工具执行 Gate、首输出后不重试、行式 REPL、会话隔离、安全渲染。

## 一、目标与前置知识

完成本章后，你将能够：

1. 区分网络 chunk、SSE data 事件、ChatCompletionChunk、模型层流事件和 Agent 运行事件。
2. 在任意字节分帧下正确拼接文本与多个 ToolCall，并在完整响应前拒绝执行工具。
3. 解释为什么临时 delta 只进内存，而完整 assistant Message 和 `ModelResponseReceived` 必须先持久化。
4. 说明空流何时可重试、首输出后为何不能自动重试，以及取消为何不能保存半截 assistant。
5. 用 `/help`、`/status`、`/new`、`/resume`、`/exit` 管理连续会话，并理解切换后的状态隔离。
6. 对流式文本、完整响应和 FinishTool 最终回答去重，对不可信控制字符做终端安全化。
7. 保持单次 CLI、旧 Fake Model、权限、会话树和崩溃恢复行为不变。

阅读前需要掌握第 10 章的异步取消、第 11 章的事件协议、第 12–13 章的 JSONL 会话，以及第 14 章的统一审批。本章继续使用 `httpx.AsyncClient` 和标准库，不引入 Agent 框架或 TUI 框架。

## 二、故障演示：答案正确，工具却不好用

完整响应接口本身没有错误。下面这条链路能够可靠完成 Bug 修复：

```text
等待完整 HTTP 响应 → 保存 assistant → 执行工具 → 再等待完整响应 → 打印答案
```

但它有三种日常使用中非常明显的摩擦：

- **首文本等待**：长解释在模型生成期间完全不可见，用户无法区分“正在生成”和“连接卡住”。
- **一次性进程**：每次任务都重新启动 CLI；连续追问必须依赖外部命令重新恢复会话。
- **黑盒工具状态**：如果界面只在进程结束时打印最终答案，用户看不到当前工具、审批与失败位置。

最省事的“流式”做法是把 `complete()` 的完整结果按字符切片再打印。这只能制造动画，不能缩短首文本等待，也没有覆盖真实网络分帧、Tool Calling 累积和中途断线。因此本章使用真实 `stream: true` 和 SSE。

另一个看似简单的做法是：每收到一段工具参数就尝试执行。它会把尚未完整的 JSON 当成指令。本章把“可以显示文本”和“可以产生副作用”分成两道门。

## 三、原理：流式协议分层与持久化边界

### 3.1 一个字节 chunk 不是一个文本 delta

一次 `aiter_bytes()` 可能只给出半个 UTF-8 汉字、半行 SSE，也可能包含多个事件。各层职责如下：

| 层 | 看到的内容 | 本章组件 |
| --- | --- | --- |
| HTTP 字节流 | 任意边界的 `bytes` | `httpx.AsyncClient.stream()` |
| SSE 帧 | 一行或多行 `data:`，空行 dispatch | `SSEDecoder` |
| 供应端 JSON | `choices[].delta`、工具 index、finish_reason、Usage | `StreamAssembler` |
| 模型公共流契约 | `ModelStreamText`、`ModelStreamDone` | `OpenAICompatibleModel.stream()` |
| Agent 运行事实 | 临时 `ModelTextDelta` 与持久事件 | `Agent`、`EventDispatcher` |
| 人的界面 | 文本、工具摘要、审批和状态 | `TerminalRenderer`、`Terminal` |

`SSEDecoder` 使用增量 UTF-8 解码器，处理 CRLF、跨 chunk 行、多行 `data`、冒号注释和空行分发。`finish()` 会完成最后的 UTF-8 校验；如果还有未由空行终止的 data，则失败关闭。非法 UTF-8 和重复结束都不是可以悄悄忽略的普通文本。

SSE 的 data 仍不是最终业务对象。`StreamAssembler.accept()` 解析 JSON，检查 chunk、choice、delta 和 Usage 字段，只把真正的非空文本增量交给上层；`[DONE]` 只关闭接收状态，不等于已经构造出可执行工具。

![流式组装与工具执行边界](../assets/images/chapter-17/stream-assembly-boundary.svg)

*图 17-1　文本可以在完整响应前临时显示；工具只有在完整响应、`[DONE]` 和截断检查全部通过，并完成持久化后才能执行。*

### 3.2 工具参数按 index 累积，不按到达顺序猜

一个流可能交错返回多个工具调用。每个 `delta.tool_calls[]` 用非负整数 `index` 指定所属调用，参数字符串按该 index 的到达顺序追加。最终按 index 排序构造 `ToolCall`。

以下输入全部拒绝：

- 非整数或负数 index；
- 同一调用的 ID 或 name 前后冲突；
- 非 `function` 类型；
- 缺少最终 ID 或 name；
- 不同 index 出现重复调用 ID；
- `[DONE]` 后继续出现模型数据；
- 缺少 `[DONE]` 的终止流。

工具参数可以先累积，但不能先 dispatch。直到 `StreamAssembler.finish()` 产出完整 `ModelResponse`，并且 Agent 保存 assistant 消息、发布 `ModelResponseReceived`，才进入既有 Registry、Schema、权限和 handler 链路。若 `finish_reason == "length"` 且存在工具调用，参数可能已被输出上限截断，整次响应失败关闭。

### 3.3 临时 delta 与完整事实使用同一序号域，不共用存储

模型层新增两个不可变事件：

```python
@dataclass(frozen=True, slots=True)
class ModelStreamText:
    text: str


@dataclass(frozen=True, slots=True)
class ModelStreamDone:
    response: ModelResponse
```

`Agent.run(task, stream=True)` 把 `ModelStreamText` 转为 `ModelTextDelta`，交给 `publish_temporary()`；它只调用内存 `EventDispatcher.emit()`。与之相对，`publish()` 还会经 `SessionSink` 写入 JSONL。

所以一个 Step 的持久序号可能是 `1, 4, 5`，中间的 `2, 3` 已用于临时 delta。序号在事件发布域内仍严格递增，磁盘允许间隙，不能要求持久事件连号。`FORMAT_VERSION` 保持 `1`，会话记录类型没有新增 delta。

收到 `ModelStreamDone` 后，Agent 做最后一致性检查：

```python
if "".join(fragments) != response.content:
    raise ModelResponseError("流式文本与最终响应不一致")
```

检查通过才追加完整 assistant Message，再发布完整响应事件。失败或取消时已显示的文本无法从人的眼睛里撤回，但它不会作为“模型已完整说过这句话”的助手消息写入会话。

## 四、实现：从真实 HTTP 流到 Agent Loop

### 4.1 complete 与 stream 共用请求编码，不互相伪装

`OpenAICompatibleModel._payload(request, stream=...)` 是两条路径的共同编码入口。模型、消息、max_tokens 和 tools 完全一致，流式只增加：

```python
if stream:
    payload["stream"] = True
```

`stream()` 使用 `async with client.stream("POST", "chat/completions", ...)`，逐段喂给 `SSEDecoder` 与 `StreamAssembler`，最后只发一个携带完整响应的 `ModelStreamDone`。

本章没有自动发送 `stream_options`。Usage 在供应端提供时解析，不提供时保持 `None`。这也让不同 OpenAI-compatible 服务不必被强行要求支持同一个可选参数。

`Model.complete()` 与旧 `Model` Protocol 保留。`Agent.run()` 默认 `stream=False`；即使调用者要求流式，而注入模型不实现 `StreamingModel`，也走原来的 `complete()`。单次 CLI 继续调用默认路径，因此原有 Fake Model 不需要增加假流式接口。

### 4.2 重试预算不能覆盖已经公开的输出

流式请求和普通请求共享有限重试与退避策略，但多了一条边界：

| 失败位置 | 行为 |
| --- | --- |
| 可重试 HTTP 状态，尚未开始响应组装 | 在预算内重试 |
| 网络失败，尚未出现文本或工具片段 | 在预算内重试 |
| 完整 `[DONE]` 后确认空流 | 用专用 `EmptyStreamError` 在预算内重试 |
| 已出现文本或工具片段后网络失败 | 不重试，抛出 `ModelError` |
| JSON、字段、[DONE] 等协议错误 | 失败关闭，不按空流重试 |
| 非重试 HTTP 状态 | 按既有鉴权／请求错误分类 |

一旦文本已经显示，自动重试可能产生两份开头；一旦工具片段已经出现，重新请求也无法证明旧响应没有语义影响。流式适配器用 `retry_safe` 记录这个门槛，不尝试把两段响应拼接成“看起来像一次”的回答。

### 4.3 取消不是提交一条半截消息

异步迭代退出时，`async with client.stream(...)` 关闭响应上下文，取消继续向 Agent 传播。Agent 的既有异常边界发布 `RunCancelled` 并保存该终态；不完整 assistant Message、`ModelResponseReceived` 和工具调用都不会补写。

如果取消发生在工具内，第 10 章的进程清理和第 16 章的副作用未知原则仍然有效：流式界面没有改变权限、回滚或恢复语义。

## 五、实现：多轮终端与安全渲染

### 5.1 五个命令，而不是一套全屏 UI

不传 `--prompt` 时，入口要求 **stdin、stdout、stderr 全部为 TTY**，然后启动行式 REPL。脚本、管道和自动化继续使用显式 `--prompt`，避免意外进入等待人工输入的模式。

```bash
uv run coding-agent
```

| 命令 | 真实行为 |
| --- | --- |
| `/help` | 显示五个命令及用途 |
| `/status` | 显示模型、权限、执行器、Workspace、会话 ID 和当前状态 |
| `/new` | 关闭当前 Writer，创建新会话并重建会话相关组件 |
| `/resume` | 关闭当前 Writer，恢复当前 Workspace 最近正常完成的会话 |
| `/exit` | 退出循环，并在 `finally` 中关闭活动会话 |

`/new` 与 `/resume` 都先关闭旧 Writer，释放旧会话 OS 锁；打开或激活失败时进入 `no_session`，提示词变为 `coding-agent(no-session)>`。此时可以再次切换或退出，不能拿一个已经失效的旧 Agent 继续运行。

默认 `supervised` 下，写入和 Shell 的逐次审批仍走第 14 章策略。REPL 在审批前闭合正在输出的文本行，只显示有界摘要；输入 `y` 或 `yes` 批准，其他输入拒绝。

![行式 REPL 状态与切换](../assets/images/chapter-17/repl-state-machine.svg)

*图 17-2　普通任务在模型、审批、工具和终态之间流转；切换会话是另一条生命周期，失败不会保留半初始化状态。*

### 5.2 为什么切换会话必须重建工具与 Workspace

`CommandJournal` 记录“哪条命令刚刚真实成功”，`Workspace` 记录“哪些旧文件已被当前实例完整读取”。这两项都是会话内执行证据，不是可以全局复用的能力缓存。

因此每次 `_activate()` 创建新的 `EventDispatcher` 和 Renderer，CLI 的 factory 再创建新的 Agent、Workspace、Executor、ToolRegistry、ApprovalService、CommandJournal 与 FinishTool。模型对象和 HTTP client 可以跨会话复用，因为它们不保存文件读取授权或测试证据。

综合场景专门检查：第一会话已经成功执行验证命令，`/new` 后直接 finish 仍得到 `verification_required`；未在新 Workspace 中读取旧文件，覆盖也会被拒绝。

### 5.3 Renderer 只负责显示，不改变 Core 事实

`TerminalRenderer` 处理三类可能重复的最终文本：

1. 流式 Step 已显示 delta，`ModelResponseReceived` 不再重复完整 content；
2. 非流式 Step 在完整响应事件中显示一次；
3. FinishTool 的 `RunCompleted.answer` 与最后模型 content 不同时才补显示。

工具开始只摘要工具名以及 Shell 的 `command` 或文件工具的 `path`；工具成功只显示工具名，失败提取结构化错误消息。write/edit 的正文和完整 `ToolResult.content` 不进入摘要，避免大段代码或命令输出淹没交互界面。重复调用、未知或重复结果会给出内部显示诊断，而不是伪造第二次执行事实。

所有来自模型、工具或异常的终端文本先经过 `safe_text()`：换行与制表符保留，ESC 显示为 `␛`， carriage return 显示为 `␍`，其他 C0 控制字符替换为 `�`。这防止不可信文本直接形成 ANSI／OSC 转义指令。`single_line()` 再把摘要折叠为一行并施加字符预算。

!!! warning "两种 stdout 契约不要混淆"
    REPL stdout 是包含提示词、增量文本和状态的人机界面，不是 `stream-json`。单次 `--prompt` 模式的成功 stdout 仍只有最终回答，单次审批和恢复诊断仍写 stderr；它不能被当成与 REPL 相同的输出流解析。

## 六、测试：每个边界都要有可重复证据

本章先写失败测试，再逐层实现。下列专项命令均在本机隔离 Python 入口运行；不同集合存在重叠，不能相加为“总测试数”。

| 专项范围 | 实际结果 |
| --- | --- |
| SSE 任意分帧与旧模型路径 | 21 项通过 |
| 纯流式文本、工具、Usage 与协议组装 | 20 项通过 |
| 网络流、重试、取消与旧模型回归 | 33 项通过 |
| Agent、事件、会话和恢复 | 129 项通过 |
| Renderer 与流式 Agent | 20 项通过 |
| REPL、会话锁与恢复 | 42 项通过 |
| CLI 与 Terminal | 68 项通过 |
| 流式综合、Bug Fix、权限与崩溃恢复 | 13 项通过 |
| 真实模型测试默认运行 | 4 项跳过，未访问网络 |

重点反事实包括：

- 任意切割 UTF-8 和 CRLF，输出必须与一次性输入一致；
- 已输出文本后断线，重试 sleeper 不得再被调用；
- 协议错误不能伪装成可重试空流；
- delta 拼接与 Done.content 不一致时，不写 assistant；
- 流失败或取消时，不写半截 assistant，不执行工具；
- complete 与 stream 的归一化 JSONL 事实、最终消息和 Workspace 文件一致；
- `/new` 后旧验证命令证据与旧文件读取授权均不能复用；
- ESC、回车和其他控制字符不能原样进入终端；
- 默认 live 测试仍全部跳过。

## 七、对照实验、练习与常见错误

### 7.1 对照实验

1. **去掉最终 content 一致性检查**：让 StreamingFake 的 Done.content 少一个字符，观察旧测试如何从通过变为失败，并确认 assistant 未保存。
2. **允许首输出后重试**：第一段响应显示“你好”后断线，第二段再次从“你好”开始。记录终端重复文本与持久历史的不确定性，再恢复失败关闭。
3. **提前执行工具片段**：把参数切成 `{"command":"printf` 与 ` safe"}` 两段，证明第一段不是合法完整指令；再测试 `length` 截断时即使 JSON 看似可修复也不能执行。
4. **重复打印 final answer**：移除 Renderer 的 `_streamed_steps` 或 `_last_model_content` 去重，分别观察普通流式回答和 FinishTool 回答重复。
5. **把 CommandJournal 移到 factory 外**：运行跨会话综合场景，确认新会话错误接受旧 finish 证据，再恢复会话内生命周期。
6. **直接写不可信 ESC**：绕过 `safe_text()` 仅观察测试替身中的字节，不要在真实终端播放未知控制序列。

### 7.2 常见错误

1. 把网络 chunk 当成一行 SSE，或把 SSE data 当成完整 ChatCompletionChunk。
2. 在 `[DONE]` 前执行工具，或忽略 `length + tool` 的截断风险。
3. 把临时 delta 写进 JSONL，使半截生成看起来像已确认历史。
4. 首文本已显示后自动重试，造成重复展示与事实来源混乱。
5. 为了让持久序号连续而重排事件，破坏临时事件与持久事件的发布顺序。
6. 给所有 Fake Model 强行增加流式接口，破坏 `complete()` 的独立价值。
7. `/new` 只换 Writer，却复用旧 Workspace、CommandJournal 或订阅者。
8. 把 REPL stdout 当结构化协议，或把单次 stdout 改成带状态信息的人类输出。
9. 把控制字符过滤当成完整终端安全模型；它只解决本章明确的转义注入面。
10. 把五命令 REPL 宣称为全屏 TUI，或把后续压缩、steer 和后台任务提前算作完成。

### 7.3 练习

1. **设计新的只读命令**：为 `/workspace` 写行为规格，说明它为何只需要读取 `TerminalStatus`，不应触碰 Core。
2. **比较 Usage 策略**：调查目标供应端的流式 Usage 支持，设计可选字段测试，不默认发送对方不支持的参数。
3. **扩展协议严格性**：讨论多 choice 流应拒绝还是支持，在实现前列出消息、ToolCall 与持久化影响。
4. **画取消时间线**：分别标出等待首字节、文本生成、审批、工具和持久化期间取消后的合法记录。
5. **规划 TUI，而不实现它**：列出全屏重绘、滚动、输入队列与取消的新需求，说明为什么它们不应混入本次行式 REPL 补丁。

## 八、源码阅读：对照参考，不复制边界

先沿本仓库真实调用链阅读：

1. `src/coding_agent/streaming.py`：从字节分帧到完整 ModelResponse。
2. `src/coding_agent/model.py`：对照 `complete()` 与 `stream()` 的公共 payload、重试和响应生命周期。
3. `src/coding_agent/agent.py`：核对 `publish_temporary()` 与 `publish()`，以及 assistant 落盘在工具 dispatch 之前。
4. `src/coding_agent/events.py` 与 `session_records.py`：确认 `ModelTextDelta` 属于运行事件联合类型，但没有 JSONL 编解码器。
5. `src/coding_agent/terminal_render.py`：沿文本去重、工具关联和 `safe_text()` 阅读。
6. `src/coding_agent/terminal.py` 与 `cli.py`：核对无会话状态、五命令、组件 factory 和完整 TTY 检查。
7. `tests/scenarios/test_streaming_terminal.py`：从归一化持久事实和跨会话证据断言反推设计。

外部参考固定到具体版本：

- [Pi `agent-loop.ts`，提交 `71474f5d`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/agent/src/agent-loop.ts)：`streamAssistantResponse()` 维护 partial message，在文本和工具增量时发出更新，最终用完整消息替换 partial，并对 `length` 中的工具调用失败关闭。本书借鉴“临时增量与完整终态分离”，没有复制其并行工具、hooks、steering 或事件类型。
- [Kimi Code 会话指南，提交 `8bf8ba3c`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/docs/en/guides/sessions.md)：文档描述了按工作目录继续会话以及 TUI 内的 `/new`、`/resume` 对照。本书仍使用自己的 JSONL Store、锁和正常完成约束，不宣称目录、命令兼容，也不以该文档断言其流式内部实现。
- [OpenAI Streaming responses 指南](https://platform.openai.com/docs/guides/streaming-responses)：用于核对“完整响应生成前即可处理开头”的流式动机与 SSE 概念；该页同时介绍 Responses API，本章实际实现仍是 Chat Completions，不把两种 API 事件模型混用。
- [OpenAI Chat Completions 参考](https://platform.openai.com/docs/api-reference/chat/create)：用于核对 `ChatCompletionChunk`、function 工具、`[DONE]` 与可选流式 Usage。示例若针对其他语言或 SDK，仍需回到本仓库的真实 HTTP 适配器验证。

参考项目有某项能力，不代表本项目已有；后续第 18 章上下文压缩、第 19 章运行时模型切换、第 25 章后台任务和第 26 章 steer 仍是独立工作。

## 九、本章小结与检查点

### 9.1 已实现边界

- [x] 真实 Chat Completions SSE，不是完整响应切片伪装流式。
- [x] 增量 UTF-8、CRLF、多行 data、严格结束与 Tool Calling 累积。
- [x] 文本可临时显示，完整响应与截断检查前不执行工具。
- [x] delta 仅在内存，完整 assistant 与响应事件先持久化，磁盘 sequence 可有空隙。
- [x] 首输出后不重试；失败与取消不保存半截 assistant。
- [x] 旧 complete、Fake Model 和单次 CLI 路径保留，FORMAT_VERSION 仍为 1。
- [x] 五命令行式 REPL、多轮会话、无会话失败状态与切换后证据隔离。
- [x] 文本去重、行边界、有界工具摘要和控制字符安全化。
- [x] 默认隔离 live 测试；离线综合场景覆盖 complete／stream 一致性。

### 9.2 实际检查点

本章实现、专项测试、本机全量回归与发布验证已完成；实现提交 `b99b33e` 已推送并发布。

- 分帧与旧模型：21 项通过；纯组装：20 项通过；网络流与旧模型：33 项通过。
- Agent、事件、会话与恢复：129 项通过；Renderer 与流式 Agent：20 项通过。
- REPL、会话锁与恢复：42 项通过；CLI 与 Terminal：68 项通过；补充帮助入口后 CLI 56 项通过。
- 综合 Bug Fix、权限和崩溃恢复：13 项通过。对照测试只归一化 pytest 自身 nondeterministic 的运行耗时，消息正文、工具调用、权限、Run 终态和文件内容仍逐项比较。
- 默认全量：收集 505 项，**494 项通过、11 项跳过**；离线全量：**494 项通过、5 项跳过、6 项取消选择**。默认跳过为 5 项 Windows 符号链接权限、4 项 live 和 2 项 Docker；离线取消选择为 4 项 live 与 2 项 Docker。
- 全仓 Ruff、85 个文件格式检查和模块入口帮助通过；帮助包含完整 TTY 条件及 `/help` 命令入口。本机 console 入口仍被既有 `.pth` GBK 解码错误阻断，未验证。
- 本机书籍构建、章节 HTML、M4 导航与四份 SVG 解析通过；第 18 章没有空页面。
- CI 运行 `47653483080` 的 Ubuntu 与 Windows 作业全部通过，包括两个 CLI 入口、Ruff、离线测试和书籍构建；Ubuntu 真实 Docker 集成测试成功。
- Publish book 运行 `47653483148` 的构建与 Pages 部署成功；线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。
- 真实模型测试默认 4 项跳过；本章真实流式模型请求尚未运行，Usage 的真实可选行为未验证。
- 真实 REPL 人工 dogfooding 未验证，不能用 Fake Model、脚本输入或单次 live 请求替代。
- 本章完成与发布不自动代表 M3 或 M4 验收。

下一章处理 Token 预算与上下文压缩。届时可以压缩“发给模型的视图”，但不能改写本章建立的原始完整事实，也不能把临时 delta 当成可恢复历史。
