# 第 6 章：从文本动作到原生 Tool Calling

> **本章主线**：把“模型写一段 Bash 代码块，我们再解析”替换为供应商原生 Tool Calling。与此同时，建立供应商无关的 `ToolCall`、统一工具结果消息、工具注册表和执行前 Schema 校验，让非法参数在执行任何副作用之前变成可反馈的错误。

前五章完成了最小闭环、CLI 和跨平台验收。我们也修过只有 Windows 才容易暴露的问题：旧控制台 stdout 编码、PowerShell 与 `/bin/sh` 的差异、子进程 UTF-8 输出。第 5 章的 CI 让这些行为有了重复验证的出口。

本章修改的不是 Shell 执行器，而是**动作如何抵达执行器**。主循环不再解析 Bash fenced block，也不再保留文本协议 fallback；`protocol.py` 留在仓库中，供前序章节解释演进过程，但当前 `Agent` 不会调用它。

!!! warning "结构化调用不等于安全调用"
    Tool Calling 只让动作结构更清楚。模型仍可能选择危险命令，`--allow-shell` 仍只是启动时的风险确认，工作目录仍不是安全沙箱。本章没有逐命令审批、权限矩阵或文件访问边界。

!!! note "本章地图"
    **Tool Schema → ToolCall／tool 消息 → OpenAI 编解码 → ToolRegistry → 参数错误反馈 → 顺序多调用 → 保留运行预算**

**本章关键词**：Tool Calling、Function Calling、Tool Schema、JSON Schema、`tool_calls`、`tool_call_id`、Tool Registry、供应商适配器、零副作用拒绝。

## 学习目标

完成本章后，你将能够：

1. 解释文本动作协议与原生 Tool Calling 的控制流差异。
2. 使用 `id`、`name` 和 JSON 字符串 `arguments` 表示供应商无关的工具调用。
3. 用 assistant `tool_calls` 与 tool `tool_call_id` 关联一次动作及其结果。
4. 把 OpenAI-compatible 字典限制在模型适配器中，不让它渗入 Core。
5. 用注册表统一处理未知工具、非法 JSON、非对象参数和 Schema 错误。
6. 证明非法参数不会调用 handler，更不会执行 Shell。
7. 按模型返回顺序执行多个调用，同时保留步数、总时间和连续错误限制。
8. 对照 OpenAI、Pi 和 Kimi Code 的真实资料，说明本书作出的简化与取舍。

## 前置知识

你需要已经完成第 1–5 章，并能读懂：

- `Message`、`ModelRequest` 和 `ModelResponse`。
- `Agent.run()` 中的线性消息历史与运行预算。
- `ShellExecutor`、`CommandResult` 和 `format_observation()`。
- Fake Model、`httpx.MockTransport` 和 Stub Executor。
- CLI 组合根与 `--allow-shell` 的安全边界。

本章新增一个小而明确的运行依赖 [`jsonschema`](https://pypi.org/project/jsonschema/)。它负责成熟的 JSON Schema 校验，避免我们自写一个看似可用、实则语义不完整的验证器。核心循环和工具调度仍由本项目实现，没有引入 Agent 框架。

## 故障或需求演示：文本协议到底在防守什么

第 2 章的模型动作看起来很简单：

````text
```bash
pwd
```
````

但解析器必须持续回答一组与“执行命令”无关的问题：

- fenced block 没有闭合怎么办？
- 一次出现两个 block，执行第一个、最后一个，还是拒绝？
- 最终回答里附带一个示例命令，是回答还是动作？
- block 内为空或只有换行，是否执行？
- 工具结果为什么伪装成一条新的 `user` 消息？

即使解析完全正确，参数仍然只是一个字符串。我们无法在协议层表达“`command` 必须是非空字符串，且不能出现额外字段”。原生 Tool Calling 把这些信息变成明确结构：

```json
{
  "id": "call-1",
  "type": "function",
  "function": {
    "name": "shell",
    "arguments": "{\"command\":\"pwd\"}"
  }
}
```

!!! abstract "工程视角｜结构化把解析问题变成边界问题"
    我们仍然要检查不可信输入，但检查位置变得明确：适配器检查供应商结构，注册表检查工具名称和参数，执行器只接收已经通过契约的命令。

![文本动作协议与原生 Tool Calling 的链路对比](../assets/images/chapter-06/text-vs-native-tools.svg)

*图 6-1　两种动作表示。上方需要解析 assistant 文本；下方让调用、参数校验和结果角色成为显式结构。*

## 原理一：一次 Tool Calling 是一段往返，不是一次执行

OpenAI 的 [Function calling 指南](https://developers.openai.com/api/docs/guides/function-calling) 把流程描述为：请求携带工具、接收调用、在应用侧执行、把结果发回模型、再接收最终回答或后续调用。工具由模型选择，但**函数由我们的应用执行**，不是 API 云端自动执行本地 Python 函数。

本书继续使用 Chat Completions 的 OpenAI-compatible 端点。当前请求中的工具定义采用：

```json
{
  "type": "function",
  "function": {
    "name": "shell",
    "description": "在当前工作目录执行一条 Shell 命令",
    "parameters": {
      "type": "object",
      "properties": {
        "command": {"type": "string", "minLength": 1}
      },
      "required": ["command"],
      "additionalProperties": false
    }
  }
}
```

这里有三层信息：

| 信息 | 作用 | 本书所在层 |
| --- | --- | --- |
| `name` | 模型选择哪个注册能力 | `ToolDefinition` |
| `description` | 告诉模型何时、如何使用 | `ToolDefinition` |
| `parameters` | 描述参数形状和约束 | JSON Schema |

模型返回调用后，我们还要保留原 assistant 消息，再追加：

```json
{
  "role": "tool",
  "tool_call_id": "call-1",
  "content": "<observation>…</observation>"
}
```

`tool_call_id` 不是装饰字段。一个响应可以包含多个调用，结果必须准确关联到各自调用；不能把结果按位置拼成一条新的用户提示。

!!! tip "OpenAI 文档应该读哪几部分"
    先读 [Function calling 指南](https://developers.openai.com/api/docs/guides/function-calling) 的 “The tool calling flow”“Defining functions”“Handling function calls”，再查 [Chat Completions API Reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create/) 的 `messages`、`tools`、`tool_choice` 和返回结构。Responses API 的消息形状不同，不要把两套字段混抄到当前适配器中。

## 原理二：Core 使用通用结构，适配器使用供应商字典

如果 `Agent` 直接写下：

```python
name = raw_call["function"]["name"]
arguments = json.loads(raw_call["function"]["arguments"])
```

它就开始依赖 OpenAI 的字典形状。以后接入其他供应商时，主循环会布满条件分支；非法 JSON 还可能在适配器或主循环中提前崩溃，无法作为工具错误反馈给模型。

本章把职责拆成四层：

1. `messages.py`：通用调用、消息、请求和响应。
2. `model.py`：OpenAI-compatible 编解码，唯一认识 `function.arguments` 等字段的地方。
3. `tools.py`：工具注册、JSON 解析、Schema 校验和调度。
4. `agent.py`：步骤、顺序、结果消息和运行限制。

![工具调用经过四道校验后才执行，并以 tool_call_id 关联结果](../assets/images/chapter-06/tool-call-flow.svg)

*图 6-2　完整调用链。所有拒绝路径都在 handler 之前结束，并生成结构化错误结果。*

## 实现一：扩展统一消息表示

### `ToolCall` 保留原始 JSON 字符串

`arguments` 在 OpenAI Chat Completions 中是 JSON 编码字符串，而且 [API Reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create/) 明确提醒模型不总会生成有效 JSON。因此通用 `ToolCall` 不急于把它变成字典：

```python
@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("工具调用 id 不能为空")
        if not self.name.strip():
            raise ValueError("工具调用 name 不能为空")
        if not isinstance(self.arguments, str):
            raise TypeError("工具调用 arguments 必须保留为 JSON 字符串")
```

这个决定让 `"not-json"` 也能穿过模型适配器，抵达 `ToolRegistry`，随后变成模型可理解的错误结果。结构残缺和参数内容无效是两类问题：前者是供应商响应错误，后者是可以反馈的工具错误。

### assistant 携带调用，tool 消息携带关联 ID

`Message` 新增两个字段：

```python
@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
```

不变量比字段更重要：

```python
if self.tool_calls and self.role != "assistant":
    raise ValueError("只有 assistant 消息可以携带 tool_calls")
if self.role == "tool" and not self.tool_call_id:
    raise ValueError("tool 消息必须包含 tool_call_id")
if self.role != "tool" and self.tool_call_id is not None:
    raise ValueError("只有 tool 消息可以包含 tool_call_id")
```

`ModelRequest` 增加 `tools`，`ModelResponse` 增加 `tool_calls`。当响应带工具调用时，供应商可能令 `content=null`；适配器把它归一化为 `""`。只有“无调用且内容为空”才沿用 M1 的有限空响应重试。

## 实现二：定义工具与执行上下文

`ToolDefinition` 是模型可见契约，`ToolResult` 是 Core 可见结果，`ToolContext` 携带本次执行的剩余预算：

```python
@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolResult:
    content: str
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class ToolContext:
    timeout: float
```

注册时，名称不能重复，Schema 本身也必须有效：

```python
if definition.name in self._definitions:
    raise ValueError(f"工具名称重复: {definition.name}")
try:
    Draft202012Validator.check_schema(dict(definition.parameters))
except SchemaError as exc:
    raise ValueError(f"工具 JSON Schema 无效: {definition.name}") from exc
```

无效 Schema 是开发者的配置错误，应在启动时尽快失败，而不是等模型调用后才暴露。

## 实现三：所有参数拒绝都发生在 handler 之前

`ToolRegistry.dispatch()` 的顺序不能随意调整：

```python
def dispatch(self, call: ToolCall, *, context: ToolContext) -> ToolResult:
    definition = self._definitions.get(call.name)
    if definition is None:
        return self._error("unknown_tool", f"未知工具: {call.name}")
    try:
        arguments = json.loads(call.arguments)
    except json.JSONDecodeError as exc:
        return self._error("invalid_json", f"工具参数不是有效 JSON: {exc.msg}")
    if not isinstance(arguments, dict):
        return self._error("invalid_arguments", "工具参数顶层必须是 JSON 对象")
    try:
        self._validators[call.name].validate(arguments)
    except ValidationError as exc:
        return self._error("invalid_arguments", exc.message)
    return self._handlers[call.name](arguments, context)
```

只有最后一行会执行真实 handler。错误统一编码为 JSON 字符串：

```json
{
  "error": {
    "type": "invalid_arguments",
    "message": "'command' is a required property"
  }
}
```

!!! warning "不要静默吞掉 handler 的编程错误"
    本章只把“模型可以修正的调用错误”转换为 `ToolResult`。handler 内部的异常没有被宽泛捕获后伪装成正常结果；后续章节若引入工具异常分类，应先用测试定义边界，而不是加一个吞掉所有 `Exception` 的 `except`。

## 实现四：在模型适配器中双向转换

### 请求编码

`model.py` 把通用工具定义编码为 OpenAI-compatible 结构：

```python
if request.tools:
    payload["tools"] = [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": dict(tool.parameters),
            },
        }
        for tool in request.tools
    ]
```

消息编码同样集中在这里：

```python
if message.tool_calls:
    encoded["tool_calls"] = [
        {
            "id": call.id,
            "type": "function",
            "function": {
                "name": call.name,
                "arguments": call.arguments,
            },
        }
        for call in message.tool_calls
    ]
if message.tool_call_id is not None:
    encoded["tool_call_id"] = message.tool_call_id
```

`agent.py` 中没有这些字典字面量。它只看到 `ToolDefinition`、`ToolCall` 和 `Message`。

### 响应解码

适配器检查调用字段类型，并拒绝重复 ID：

```python
call = ToolCall(id=call_id, name=name, arguments=arguments)
if call.id in ids:
    raise ModelResponseError("模型响应包含重复的工具调用 id")
ids.add(call.id)
decoded.append(call)
```

这类结构错误不重试，因为原样重发通常不会修复残缺的响应结构，还可能增加费用。空内容规则则是：

```python
if content is None:
    content = ""
if not isinstance(content, str):
    raise ModelResponseError("模型响应 content 必须是字符串或 null")
if not tool_calls and not content.strip():
    raise _EmptyResponseError("empty model response")
```

!!! note "为什么本章没有打开 `strict`"
    OpenAI 官方文档支持用严格模式加强 Schema 遵循，但本书面向 OpenAI-compatible 服务，不能把某个供应商的能力和 Schema 子集当作普遍保证。无论供应商是否提供严格模式，本地执行前校验都不能省略。模型能力与运行时切换留到后续章节。

## 实现五：主循环只处理通用调用

`Agent` 的构造参数由具体 Executor 改为注册表和环境描述：

```python
def __init__(
    self,
    *,
    model: Model,
    tools: ToolRegistry,
    environment: str,
    config: AgentConfig,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    self._model = model
    self._tools = tools
    self._environment = environment
    self._config = config
    self._clock = clock
```

每次模型请求都携带当前工具定义：

```python
response = self._model.complete(
    ModelRequest(
        messages=tuple(messages),
        model=self._config.model,
        max_tokens=self._config.max_tokens,
        tools=self._tools.definitions,
    )
)
```

有调用时，先把它们保存在 assistant 消息中，再逐个执行：

```python
messages.append(
    Message(
        role="assistant",
        content=response.content,
        tool_calls=response.tool_calls,
    )
)

step_failed = False
for call in response.tool_calls:
    remaining = self._remaining(started)
    if remaining <= 0:
        raise TimeLimitExceeded("Agent 在工具执行前达到时间限制")
    result = self._tools.dispatch(
        call,
        context=ToolContext(timeout=min(self._config.command_timeout, remaining)),
    )
    messages.append(
        Message(
            role="tool",
            content=result.content,
            tool_call_id=call.id,
        )
    )
    step_failed = step_failed or result.is_error
```

这里有意选择**顺序执行**。模型可能在同一响应中返回多个调用，但本章没有分析依赖、冲突、取消或并发副作用，因此不能把它们直接改成并行任务。

只要任一个结果失败，本步骤就计为一次连续错误；全部成功才清零：

```python
if step_failed:
    consecutive_errors += 1
    if consecutive_errors >= self._config.max_consecutive_errors:
        raise ConsecutiveErrorLimitExceeded("工具或响应达到连续错误限制")
else:
    consecutive_errors = 0
```

无调用且内容非空，才是最终回答。无调用且内容为空会收到一次可恢复反馈，并继续受连续错误限制约束。

## 实现六：CLI 注册唯一 Shell 工具

组合根仍然认识具体 Executor。它把 Executor 包装进 handler，再把通用注册表交给 Agent：

```python
def build_tools(executor: ShellExecutor) -> ToolRegistry:
    registry = ToolRegistry()

    def shell(arguments: dict[str, object], context: ToolContext) -> ToolResult:
        result = executor.execute(str(arguments["command"]), timeout=context.timeout)
        return ToolResult(
            content=format_observation(result),
            is_error=result.timed_out or result.exit_code != 0,
        )

    registry.register(
        ToolDefinition(
            name="shell",
            description=(
                "在当前工作目录执行一条 Shell 命令；"
                "Windows 使用 PowerShell，其他系统使用 /bin/sh。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "minLength": 1,
                        "description": "要执行的完整命令",
                    }
                },
                "required": ["command"],
                "additionalProperties": False,
            },
        ),
        shell,
    )
    return registry
```

组装关系变成：

```python
agent = Agent(
    model=model,
    tools=build_tools(executor),
    environment=executor.description,
    config=config,
)
```

命令行参数、stdout／stderr、退出码和 `--allow-shell` 都没有改变。Windows 与 POSIX 的 Shell 选择仍由 `ShellExecutor` 负责，没有复制到工具注册表中。

## 测试：把“不会执行”写成可观察断言

本章的测试重点不是模型是否聪明，而是代码面对固定响应时是否守住契约。

### 参数拒绝的零副作用测试

测试给 handler 绑定一个 `calls` 列表，然后参数化六类非法输入：

```python
@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        ("missing", "{}", "未知工具"),
        ("shell", "not-json", "JSON"),
        ("shell", "[]", "对象"),
        ("shell", "{}", "command"),
        ("shell", '{"command":1}', "string"),
        ("shell", '{"command":"pwd","extra":true}', "extra"),
    ],
)
```

每种情况都同时断言：

```python
assert result.is_error is True
assert message in result.content
assert calls == []
```

只断言“返回错误”还不够。真正实现必须证明 handler 没有运行；Agent 层还进一步断言 `executor.commands == []`。

### 多调用验证顺序和关联 ID

Fake Model 返回 `first/id=a` 和 `second/id=b`：

```python
assert executor.commands == ["first", "second"]
tool_messages = result.messages[3:5]
assert [message.tool_call_id for message in tool_messages] == ["a", "b"]
```

另一个场景让连续两步都包含“一次成功＋一次失败”。第二步结束后应触发连续错误限制，证明失败计数按步骤聚合，而不是被同一步的成功结果错误清零。

### 适配器与预算回归

`MockTransport` 固定检查：

- 工具定义、assistant 调用和 tool 关联 ID 的请求 JSON。
- `content=null` 与工具调用可以共存。
- 缺字段、错误参数类型和重复 ID 不重试。
- 无调用空响应仍使用有限重试。

Agent 场景继续覆盖：模型调用前超时、工具执行前剩余时间、命令超时取剩余预算、最大步数、连续错误恢复和模型异常透传。

本机默认全量结果为 **74 项离线测试通过，2 项真实模型测试默认跳过**。默认测试仍然不访问网络；真实模型结果必须与离线协议测试分开记录。

### DeepSeek 真实模型验证

2026-12-01，本章使用 DeepSeek `deepseek-flash`，通过 `https://api.deepseek.com` 的 OpenAI-compatible Chat Completions 端点进行了显式验证。配置依据是 DeepSeek 官方的 [首次 API 调用](https://api-docs.deepseek.com/) 和 [Tool Calls](https://api-docs.deepseek.com/guides/tool_calls/) 文档。

两项 `live` 测试实际运行结果为 **2 项通过**：

1. 文本测试收到非空、已归一化的响应内容和模型名称。
2. 工具测试收到一个带非空 ID 的 `shell` 调用，`arguments` 可解析为只含非空 `command` 的 JSON 对象。该测试没有创建 Executor，也没有执行模型给出的命令。

随后通过 `python -m coding_agent` 包入口完成一次完整 CLI 闭环：模型调用 Shell 查询当前工作目录，工具执行只读命令，最终回答包含本机工作目录。这里使用的是包入口，不是只定义 `main()`、但不会自行调用它的 `python -m coding_agent.cli`。

这些结果只证明上述请求在本机、当日和该模型配置下成功，不覆盖流式调用、多工具并行、供应商异常、所有模型版本或未来的服务兼容性，也不能替代离线确定性测试。

如需重复验证，先在本机受控环境中配置自己的密钥，再显式打开 `live` 开关。PowerShell：

```powershell
$env:DEEPSEEK_API_KEY = "<your-api-key>"
$env:OPENAI_BASE_URL = "https://api.deepseek.com"
$env:OPENAI_MODEL = "deepseek-flash"
$env:CODING_AGENT_RUN_LIVE_TESTS = "1"
uv run pytest tests/e2e/test_live_model.py -q
```

macOS／Linux：

```bash
export DEEPSEEK_API_KEY="<your-api-key>"
export OPENAI_BASE_URL="https://api.deepseek.com"
export OPENAI_MODEL="deepseek-flash"
export CODING_AGENT_RUN_LIVE_TESTS=1
uv run pytest tests/e2e/test_live_model.py -q
```

!!! warning "真实调用会产生费用，密钥不得进入仓库"
    未设置 `CODING_AGENT_RUN_LIVE_TESTS=1` 时，这两项测试默认跳过。不要把密钥写入源码、测试、文档、Git 历史或命令输出；完整 CLI 仍需要 `--allow-shell`，真实工具验证应优先选择只读命令。

## 对照实验

### 实验 1：非法参数能否绕过 Schema

运行聚焦测试：

```bash
uv run pytest tests/unit/test_tools.py -q
```

然后把 `additionalProperties: False` 暂时从测试 Schema 中删除，观察额外字段用例的变化。恢复代码后，再思考：如果 handler 直接读取 `arguments["command"]`，为什么缺少字段的拒绝必须早于 handler？

### 实验 2：同一响应中的两个调用

在 `test_multiple_calls_run_in_order_and_keep_result_ids` 中交换两个 `ToolCall` 的顺序，同时交换 Stub Executor 的预期命令。测试应该仍然能够证明“执行顺序跟随模型返回顺序”，而不是按名称排序。

进一步尝试重复两个调用 ID：模型适配器测试会拒绝这种响应，因为结果将无法唯一关联。

### 实验 3：空文本不一定是空响应

对照两个 fixture：

```json
{"message": {"content": null, "tool_calls": []}}
```

```json
{"message": {"content": null, "tool_calls": [{"id": "call-1", "function": {"name": "shell", "arguments": "{}"}}]}}
```

前者进入空响应处理；后者是合法工具调用，即使 `command` 参数随后被 Schema 拒绝，也不能被误判为“模型没有响应”。

!!! tip "实验时区分三层错误"
    供应商结构残缺 → `ModelResponseError`；工具参数无效 → `ToolResult(is_error=True)`；命令已经执行但退出码非零 → Shell 工具的错误 `ToolResult`。三者的重试和恢复语义不同。

## 练习

### 练习 1：增加无副作用的 `echo` 工具

定义一个只接受 `text: string` 的工具，handler 原样返回 `ToolResult(content=text)`。至少测试：

1. 合法文本被返回。
2. 缺少 `text` 时 handler 未执行。
3. `text` 为数字时 handler 未执行。
4. 注册表定义同时包含 `shell` 和 `echo`。

**答案提示**：复用 `ToolDefinition` 和 `ToolRegistry.register()`，不要在 `Agent` 中增加 `if call.name == "echo"`。

### 练习 2：限制命令参数

为 `command` 增加 `maxLength`，写一个超过限制的零副作用测试。再讨论：长度限制能减少哪类风险，为什么不能替代命令审批？

**答案提示**：它限制输入大小，不理解命令语义；一条很短的命令也可能很危险。

### 练习 3：寻找供应商字段泄漏

搜索 `src/coding_agent/agent.py` 和 `src/coding_agent/tools.py` 中是否出现 `function.arguments` 或 OpenAI 的原始 `tool_calls` 字典。解释为什么这些字段应留在 `model.py`。

**答案提示**：Core 的 `tool_calls` 是类型化元组，不是供应商字典；适配器负责两种表示之间的转换。

## 源码阅读：OpenAI、Pi 与 Kimi Code

本节区分**外部源码观察**与**本书设计决策**。阅读外部项目不意味着本书已经具备它们的全部能力。

### OpenAI：调用与结果是应用责任

官方指南强调应用执行函数并把结果关联回 `call_id`，也建议按零个、一个或多个调用处理响应。本书因此不假设一次响应只有一个工具调用，但选择先顺序执行。官方 API Reference 对 `arguments` 的提醒则直接支持“保留字符串、在执行前解析”的边界设计。

### Pi：规范化调用、参数校验和错误结果

本章阅读时，`badlogic/pi-mono` 的源码入口跳转到了 `earendil-works/pi`。以下链接固定到实际阅读的提交，避免未来主分支变化让观察失据：

- [`packages/ai/src/types.ts`](https://github.com/earendil-works/pi/blob/a68fa7bf9e371b34c50ae062dd404f56311f0cb9/packages/ai/src/types.ts)：`ToolCall` 具有 `id`、`name` 和对象参数；`argumentsError` 用于保留参数文本无法解析为对象的问题。`ToolResultMessage` 使用 `toolCallId` 和 `isError`。
- [`packages/ai/src/utils/validation.ts`](https://github.com/earendil-works/pi/blob/a68fa7bf9e371b34c50ae062dd404f56311f0cb9/packages/ai/src/utils/validation.ts)：先检查 `argumentsError`，再用编译后的 Schema 校验参数；当前实现还包含类型 coercion。
- [`packages/agent/src/agent-loop.ts`](https://github.com/earendil-works/pi/blob/a68fa7bf9e371b34c50ae062dd404f56311f0cb9/packages/agent/src/agent-loop.ts)：未知工具和校验错误会形成错误结果，校验发生在工具执行前；执行器支持顺序与并行路径。

本书采用了相同的“调用有身份、错误可反馈、校验先于执行”原则，但当前保留原始 JSON 字符串到 Registry，不做类型 coercion，也只实现顺序路径。Pi 的截断恢复、hooks、并行执行和丰富消息类型不是本章能力。

### Kimi Code：供应商解码与通用循环分离

以下 Kimi Code 链接固定到本章实际检索到的源码版本：

- [`packages/core/src/llm/builtin/protocol/openai/decode.ts`](https://github.com/MoonshotAI/kimi-code/blob/d9284c04e219b06c94dd627815940672811c23c7/packages/core/src/llm/builtin/protocol/openai/decode.ts)：OpenAI 原始调用、流式参数增量、usage 和 finish reason 在协议模块中转换；流式参数按调用 index 聚合。
- [`packages/core/src/loop/request.ts`](https://github.com/MoonshotAI/kimi-code/blob/d9284c04e219b06c94dd627815940672811c23c7/packages/core/src/loop/request.ts)：`requestProfileOf()` 从通用 profile 取工具；`pairedRequestMessages()` 检查 assistant 调用与后续 tool 结果的关联，处理悬空调用。
- [`packages/core/src/loop/state.ts`](https://github.com/MoonshotAI/kimi-code/blob/d9284c04e219b06c94dd627815940672811c23c7/packages/core/src/loop/state.ts)：`trailingCalls()` 通过 `toolCallId` 找出尚未得到结果的调用。

本书目前只有非流式响应，所以不需要聚合参数增量；会话持久化和悬空调用恢复也属于后续里程碑。本章只借鉴“协议转换不要污染通用循环”和“调用结果必须可配对”两个边界。

## 本章检查点

完成后，当前主线应满足：

- [x] 主 Agent 不再调用文本 `parse_action()`，也没有运行时文本 fallback。
- [x] `ToolCall` 使用通用 `id`、`name` 和原始 JSON 字符串 `arguments`。
- [x] assistant 调用与 tool 结果通过 `tool_call_id` 一一关联。
- [x] Core 不直接依赖 OpenAI 原始字典。
- [x] 工具名称、JSON、对象类型和 Schema 全部先于 handler 校验。
- [x] 未知工具和非法参数不会执行 Shell。
- [x] 同一响应的多个调用按顺序执行。
- [x] 步数、总时间、连续错误和命令剩余预算仍然有效。
- [x] CLI 保留 `--allow-shell`、跨平台 Shell 和原有输出契约。
- [x] 第 6 章与当前实现同步，未提前加入第 7 章文件工具。

常用验证命令：

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
uv run pytest -m "not live" -q
uv run zensical build --clean
```

本机开发环境使用 `PYTHONPATH=src uv run --no-sync ...` 绕过已知的 editable install 权限／路径问题；模块帮助入口和本机包入口已验证，已安装 `coding-agent` 脚本入口仍未在这台机器验证。第 6 章提交 `bf1ab95` 的 CI 运行 `46667307819` 已在 Ubuntu 和 Windows 通过锁文件安装、两个 CLI 入口、静态检查、离线测试和书籍构建；Publish book 运行 `46667307707` 的构建与 Pages 部署均已成功，线上章节已核对。

**M1 已验收；M2 进行中，第 6 章完成。** 下一章才会加入 Workspace 与仓库阅读工具，并用路径规范化、符号链接检查和输出限制减少对任意 Shell 的依赖。
