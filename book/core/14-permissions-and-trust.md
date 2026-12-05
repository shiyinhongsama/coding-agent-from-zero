# 第 14 章：统一权限、审批与工作区信任

> **本章主线**：前面的 Agent 已经会读写文件、执行命令、取消任务并保存会话，但“工具没有注册”仍然承担着一部分安全职责。本章把安全判断移动到所有工具共用的执行入口：模型可以看见能力，能否执行却由权限策略、逐次审批和本次工作区信任共同决定。

本章不会实现容器沙箱、持久信任库、无人值守自动执行或扩展系统。我们只解决一个问题：**每一个有效工具调用，都必须在 handler 运行前经过同一个可测试、可审计的授权边界。**

!!! note "本章地图"
    **工具隐藏失效 → 显式访问类别 → deny 优先规则 → 三种权限模式 → 异步 Approval Service → Registry 执行前授权 → PermissionChecked 审计 → 受信任项目规则 → CLI 终端审批**

**本章关键词**：`PermissionPolicy`、`ApprovalService`、`ToolAccess`、`deny > ask > allow`、`PermissionChecked`、`--permission-mode`、`--trust-workspace`、失败关闭。

## 学习目标

完成本章后，你将能够：

1. 解释“模型能看见工具 Schema”和“工具允许执行”为什么是两个独立事实。
2. 为每个工具声明 `read`、`write` 或 `shell` 访问类别，并让未知工具与参数错误保持原有行为。
3. 用 `deny > ask > allow` 计算多条匹配规则的最终结果，而不是依赖配置书写顺序。
4. 区分 `read-only`、`supervised` 和 `autonomous` 的默认值与硬边界。
5. 用可注入的异步 Approval Service 隔离 Core 与终端，让无界面运行失败关闭。
6. 在 `ToolRegistry.dispatch()` 中固定“参数校验 → 授权 → 审计 → 执行”的顺序。
7. 持久化 `PermissionChecked`，包括审批拒绝和审批等待取消，同时保持旧会话可读。
8. 只在本次显式信任后读取项目权限文件，并理解这种信任为什么不是沙箱。

## 前置知识

你需要已经完成第 6–13 章，并能读懂：

- `ToolDefinition`、`ToolCall`、`ToolResult` 与 `ToolRegistry.dispatch()`。
- `Workspace` 的真实路径边界，以及写工具自身的读取后修改检查。
- 异步取消如何从工具传播到 `RunCancelled`。
- `StepEvent`、事件序号、JSONL 只追加记录和会话树活动路径。

本章只使用 Python 标准库新增策略与 TOML 加载代码，不引入权限框架、配置框架或 Agent 框架。

## 故障演示：把工具藏起来，不等于建立了权限系统

第 8 章曾通过“不注册写工具”实现默认只读，第 9 章也只在 Shell 组合中注册 finish。这对最小版本很有效，但会逐渐暴露三个问题。

第一，工具是否可见开始替代权限判断。如果另一个入口直接拿到包含写工具的 Registry，旧路径没有统一位点可以询问用户。

第二，隐藏工具让模型无法知道能力存在。模型不能稳定地区分“当前没有写入工具”和“工具存在，但这次调用未获批准”，也就难以给出可理解的替代方案。

第三，无法表达更细的规则。例如：

```text
读取默认允许；
写入每次询问；
这个精确测试命令允许；
另一个命令明确拒绝；
所有 deny 都优先于 allow。
```

这些都不是布尔值 `allow_write=True` 能表达的。

!!! tip "能力可见不等于允许执行"
    本章让七个内置工具始终出现在模型 Schema 中。可见性帮助模型规划；`dispatch()` 的授权结果才决定副作用是否发生。拒绝后，模型收到结构化错误，可以调整方案，而不是看到一次真实写入。

## 原理一：先描述能力，再判断权限

每个工具必须显式声明访问类别，没有“忘记填写就自动允许”的默认值：

```python
class ToolAccess(StrEnum):
    READ = "read"
    WRITE = "write"
    SHELL = "shell"


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    parameters: Mapping[str, Any]
    access: ToolAccess
```

当前内置工具的类别如下：

| 工具 | 类别 | 原因 |
| --- | --- | --- |
| `list_files`、`read_file`、`search_text` | `READ` | 只读取 Workspace 信息 |
| `write_file`、`edit_file` | `WRITE` | 修改工作区字节 |
| `shell` | `SHELL` | 以当前操作系统用户权限执行命令 |
| `finish` | `READ` | 读取命令证据与 Git diff，不直接修改文件 |

`finish` 的 READ 类别不削弱第 9 章的证据要求。没有匹配的、成功的、未超时的原始命令记录，它仍返回 `verification_required`；把 finish 标成 READ 并不会伪造验证结果。

## 原理二：规则优先级是 deny > ask > allow

一条规则由工具名、效果和可选的完整 Shell 命令组成：

```python
@dataclass(frozen=True, slots=True)
class PermissionRule:
    tool: str
    effect: Decision
    command: str | None = None
```

`tool` 是具体工具名或 `*`。`command` 只能用于 `tool="shell"`，匹配时比较原始 `arguments["command"]` 的完整字符串，不去除空白、不折叠大小写，也不做 Shell 分词。

假设同一次 Shell 调用同时匹配：

```python
rules = (
    PermissionRule(tool="shell", effect=Decision.ALLOW, command="pytest -q"),
    PermissionRule(tool="shell", effect=Decision.ASK),
    PermissionRule(tool="*", effect=Decision.DENY),
)
```

最终结果是 DENY。即使交换三行顺序，结果也不变。实现先收集全部匹配规则，再按固定顺序寻找效果：

```python
matching = tuple(rule for rule in self._rules if rule.matches(request))
if matching:
    for decision in (Decision.DENY, Decision.ASK, Decision.ALLOW):
        if any(rule.effect is decision for rule in matching):
            selected = decision
            break
    decision = selected
    reason = f"rule:{decision.value}"
else:
    decision = self._default(request.access)
    reason = f"mode:{self._mode.value}"
```

**只有没有任何匹配规则时才使用模式默认值。** 这不是“后写覆盖先写”，也不是“精确规则必然覆盖通配规则”。精确 allow 与通配 deny 同时存在时，deny 仍获胜。

## 原理三：三种模式有不同的安全上限

| 模式 | READ | WRITE | SHELL |
| --- | --- | --- | --- |
| `read-only` | 默认允许 | 硬拒绝 | 硬拒绝 |
| `supervised` | 默认允许 | 默认询问 | 默认询问 |
| `autonomous` | 默认允许 | 默认允许 | 默认拒绝，仅精确 allow 可自动执行 |

### read-only 是硬上限

即使用户或项目写入工具添加 allow，read-only 最终仍拒绝 WRITE 与 SHELL。CLI 还会拒绝 `--permission-mode read-only` 与旧 `--allow-write`／`--allow-shell` 的矛盾组合，避免让用户误以为参数已经生效。

### supervised 是默认模式

读取不打扰用户；写入和 Shell 默认逐次询问。显式 allow 可以免去询问，deny 则直接拒绝。本章不缓存“批准一次，之后都允许”：下一次 ask 仍会再次调用审批界面。

### autonomous 不是 unrestricted

autonomous 必须与本次 `--trust-workspace` 同时使用。它自动放开读取和写入，却不接受工具级 Shell allow：

```text
--permission-mode autonomous --allow-shell
→ 配置错误：Shell allow 必须限定精确 command
```

只有完整 command 字符串精确相等的 allow 才可能自动执行。大小写或空白不同都会失败关闭。保守危险标记还会在精确 allow 之后拒绝 `git reset --hard`、`rm -rf` 等明显危险形式。

!!! warning "autonomous 仍然不是沙箱"
    权限策略、Workspace 和危险标记都不能替代操作系统或容器隔离。已获授权的 Shell 可以绕过文件工具规则，危险标记也不是完整 Shell 解析器。本章不提供无人值守 autonomous；第 15 章才会讨论 Executor 与外部隔离。

## 原理四：信任决定能否读取项目规则

项目规则固定位于：

```text
.coding-agent/permissions.toml
```

示例：

```toml
[[rules]]
tool = "shell"
effect = "allow"
command = "python -m pytest -q"

[[rules]]
tool = "write_file"
effect = "ask"

[[rules]]
tool = "shell"
effect = "deny"
command = "git reset --hard"
```

未受信任时，加载器立即返回空元组，甚至不调用 `Workspace.resolve()`：

```python
if not trusted:
    return ()
```

这一步很重要。项目配置本身来自可能被审查的仓库；如果为了判断“是否可信”先解析配置，就已经把不可信输入带进了控制流。

受信任后，加载器执行以下检查：

1. 检查未解析候选路径的最终符号链接。
2. 用 `Workspace.resolve()` 验证真实路径仍在工作区内。
3. 要求路径是普通文件。
4. 二进制流最多读取 65,537 字节，用多出的一个字节识别超限。
5. 严格按 UTF-8 和 TOML 解码。
6. 根对象只允许 `rules`，每条规则只允许 `tool`、`effect`、`command`。
7. 任何未知字段、错误类型或无效规则都抛出 `ConfigurationError`，不会跳过坏规则继续使用其余规则。

`--trust-workspace` 只覆盖本次进程中 `Path.cwd().resolve()` 指向的目录。它不写信任数据库，不记住选择，也不信任另一个 cwd。恢复、分叉或切换会话不会让信任跨进程传播。

![工作区信任与项目规则边界](../assets/images/chapter-14/workspace-trust-boundary.svg)

*图 14-1　信任首先约束“能否读取项目规则”；它只作用于本次 resolved cwd，不构成持久授权或执行隔离。*

## 实现一：Approval Service 只协调 ask

核心层通过 Protocol 接受审批界面，而不导入终端：

```python
class ApprovalHandler(Protocol):
    async def request(self, request: ApprovalRequest) -> ApprovalResponse: ...
```

审批请求只带调用 ID、工具名和有限摘要：

```python
@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    call_id: str
    tool_name: str
    summary: str
```

文件工具摘要只含 `path`，Shell 摘要含完整 `command`。写入的 `content`、编辑的 `old_text`／`new_text` 和完整 arguments 不进入审批请求。

Approval Service 的分支保持很小：

```python
selected = self._policy.evaluate(request)
if selected.decision is Decision.ALLOW:
    return Authorization(PermissionOutcome.ALLOWED, selected.reason)
if selected.decision is Decision.DENY:
    return Authorization(PermissionOutcome.DENIED, selected.reason)
if self._handler is None:
    return Authorization(PermissionOutcome.UNAVAILABLE, "当前没有可用审批界面")
response = await self._handler.request(
    ApprovalRequest(
        call_id=request.call_id,
        tool_name=request.tool_name,
        summary=_summary(request),
    )
)
```

批准得到 `approved`，用户拒绝得到 `rejected`，没有 handler 得到 `approval_unavailable`。这三种事实不能混成同一个布尔值，因为模型需要知道自己是被策略禁止、被用户拒绝，还是当前环境根本无法提问。

## 实现二：Registry 在 handler 前统一授权

`ToolRegistry` 接收 Approval Service。未注入时使用无交互 handler 的 read-only 策略，默认失败关闭。

每次调用的顺序固定为：

```python
arguments = json.loads(call.arguments)
self._validators[call.name].validate(arguments)
authorization = await self._approvals.authorize(
    PermissionRequest(
        call_id=call.id,
        tool_name=call.name,
        access=definition.access,
        arguments=arguments,
    )
)
# 省略取消与审计代码；只有 authorization.allowed 才继续。
result = self._handlers[call.name](arguments, context)
```

完整实现还保留未知工具、无效 JSON、非对象参数与 JSON Schema 的错误分类。参数无效时既不调用审批，也不调用 handler，避免让用户批准一个根本不可能执行的调用。

拒绝时返回结构化 `ToolResult`：

| 授权结果 | 工具错误类型 | handler 是否执行 |
| --- | --- | --- |
| 策略 deny | `permission_denied` | 否 |
| 用户拒绝 | `approval_rejected` | 否 |
| 无审批界面 | `approval_unavailable` | 否 |
| 允许或批准 | 无 | 是 |

![统一权限决策与执行顺序](../assets/images/chapter-14/permission-decision-flow.svg)

*图 14-2　权限检查位于 JSON Schema 之后、handler 之前；所有有效调用先写审计事实，拒绝路径只生成工具结果。*

审批等待被取消时，Registry 先审计 `cancelled`，再重新抛出 `asyncio.CancelledError`。它不会伪造工具结果，也不会继续执行 handler。审计 observer 自身失败同样阻止 handler，避免“安全事件写不下来，但副作用已经发生”。

## 实现三：PermissionChecked 连接运行事实与会话

新增事件只保存权限事实，不复制完整参数：

```python
@dataclass(frozen=True, slots=True)
class PermissionChecked(StepEvent):
    call_id: str
    outcome: PermissionOutcome
    reason: str
```

Agent 通过 `ToolContext.permission_observer` 接收 Registry 的内存审计值，再补齐当前 Run、Turn、Step 和 sequence：

```python
def observe_permission(audit: PermissionAudit, *, step: int = steps) -> None:
    publish(
        PermissionChecked(
            run_id=run_id,
            turn_id=turn_id,
            sequence=next_sequence(),
            step=step,
            call_id=audit.call_id,
            outcome=audit.outcome,
            reason=audit.reason,
        )
    )
```

普通调用的顺序为：

```text
ToolCallStarted → PermissionChecked → ToolResultReceived
```

审批等待中取消的顺序为：

```text
ToolCallStarted → PermissionChecked(cancelled) → RunCancelled
```

后一条序列没有 `ToolResultReceived`，因为工具从未产生结果。权限拒绝和用户拒绝则会产生结构化工具结果，让模型有机会恢复；它们仍按原有规则参与连续错误计数。

!!! note "旧会话不需要迁移"
    `FORMAT_VERSION = 1` 不变。旧 JSONL 没有 `permission_checked` 也能正常读取；新事件复用现有版本化信封、只追加 Writer、会话树内容节点和活动路径，不改写历史。

实施中还发现会话树的 `_CONTENT_KINDS` 需要显式加入新 kind。只修改事件编解码而不修改树校验，会让带审计事件的 CLI 运行在追加时失败；集成测试把这一遗漏直接暴露出来。

## 实现四：CLI 组装策略，终端只写 stderr

默认 supervised：

```bash
uv run coding-agent --prompt "阅读 src 并说明结构"
```

保留旧参数作为本次显式 allow 规则，而不是控制工具注册：

```bash
# write_file 与 edit_file 自动允许；Shell 仍需审批。
uv run coding-agent --prompt "修改超时配置" --allow-write

# shell 自动允许；写文件仍需审批。
uv run coding-agent --prompt "运行相关测试" --allow-shell
```

只读与 autonomous 示例：

```bash
uv run coding-agent --prompt "只读审查仓库" --permission-mode read-only

uv run coding-agent --prompt "按项目规则处理任务" \
  --permission-mode autonomous --trust-workspace
```

终端 handler 在 async 方法中执行一次同步 `input()`，只服务当前单次 CLI；本章不把它扩展成并发 REPL 输入队列：

```python
class TerminalApprovalHandler:
    async def request(self, request: ApprovalRequest) -> ApprovalResponse:
        print("需要批准工具调用：", file=sys.stderr)
        print(request.summary, file=sys.stderr)
        print("输入 y 或 yes 批准，其他输入拒绝。", file=sys.stderr)
        try:
            answer = input()
        except EOFError:
            return ApprovalResponse(approved=False, feedback="审批输入不可用")
        approved = answer.strip().casefold() in {"y", "yes"}
        return ApprovalResponse(
            approved=approved,
            feedback="" if approved else "用户拒绝本次调用",
        )
```

只有 stdin 与 stderr 都是 TTY 时才安装 handler。非交互运行遇到 ask 直接返回 `approval_unavailable`，不读取键盘、不默认批准。审批提示只写 stderr，成功 stdout 仍只有最终回答。

## 测试：验证副作用没有发生，而不只验证返回值

本章测试分为四层。

### 1. 纯策略与 Approval Service

`tests/unit/test_permissions.py` 覆盖三种模式、规则顺序置换、read-only 硬上限、精确命令、危险标记、审批摘要、批准、拒绝和无界面失败关闭。当前目标结果：**18 项通过**。

### 2. Registry、事件与项目配置

Registry 测试证明 JSON Schema 先于权限，拒绝与 observer 失败都不会执行 handler，审批取消会重新抛出。事件测试验证 Run／Turn／Step、sequence 和 JSONL round-trip，未知 outcome、缺失字段、空 reason 与非法 step 均被包装为 `SessionFormatError`。

项目配置测试覆盖未信任不解析、有效规则、缺失文件、无效 TOML／UTF-8、未知字段、错误类型、非 Shell command、65,536 字节上限、目录和符号链接。目标回归中，项目配置与事件编解码合计 **43 项通过**。

### 3. CLI 与既有 Agent 回归

CLI 测试覆盖默认 supervised、read-only 参数冲突、autonomous 信任要求、旧 allow-shell 在 autonomous 下报错、终端 y／yes、EOF 拒绝、非交互写入失败关闭，以及审批提示不污染 stdout。策略和项目配置都在创建 SessionWriter 与调用模型之前完成校验。

CLI、Registry 与 Agent 目标回归：**100 项通过**。

### 4. 离线综合场景

`tests/scenarios/test_permission_scenarios.py` 使用真实 Agent、真实文件工具和临时 Workspace，配合 Scripted Model 与 Stub Executor，当前 **7 项通过**：

1. 用户拒绝后目标文件不存在，模型能根据错误恢复。
2. 批准后精确编辑成功；第二次 ask 再次调用 handler，没有隐式会话缓存。
3. 非交互 write 与 shell 都失败关闭，Executor 计数为零。
4. autonomous 只执行完全相等的项目命令，改写后的命令被拒绝。
5. 危险的精确 allow 仍被拒绝。
6. 未信任项目的无效配置不阻止普通读取，也没有触发配置路径解析。
7. 关闭 Writer 后重新加载会话，PermissionChecked 的顺序、Step 和 outcome 完整恢复，且没有遗留锁。

为确认“拒绝后文件不变”不是空断言，测试中曾临时把审批响应改为批准；目标测试随即因文件被创建而失败。故障注入已撤销，最终测试恢复通过。

当前离线全量结果：**358 项通过、5 项跳过、2 项取消选择**。5 项跳过均为当前 Windows 用户缺少创建符号链接的权限，2 项取消选择为真实模型测试。

## 对照实验：让权限边界可被观察

### 实验一：交换规则顺序

为同一 `pytest -q` 调用分别添加 allow、ask 和通配 deny，然后随机交换三行顺序。每次都应得到 DENY，handler 不执行，审计 outcome 为 `denied`。

再移除 deny，只保留 allow 与 ask。结果应变成 ASK；这证明 ask 也优先于 allow，而不是“精确 allow 自动胜出”。

### 实验二：批准两次相同编辑

在 supervised 下连续执行两轮“完整读取 → 精确编辑”。每轮输入 `y`。预期 handler 被调用两次，审计中分别出现两个 `approved`，而不是第二轮复用第一次的批准。

### 实验三：修改一个空格

项目只允许：

```toml
[[rules]]
tool = "shell"
effect = "allow"
command = "python -m pytest -q"
```

在 autonomous＋本次信任下分别请求 `python -m pytest -q` 和 `python  -m pytest -q`。只有第一条精确相等；第二条应失败关闭，Executor 计数不增加。

### 实验四：不可信项目中的坏配置

在临时工作区放入无效 TOML，但不传 `--trust-workspace`。普通 `read_file` 仍可执行，因为项目配置完全没有进入加载流程。加上 `--trust-workspace` 后，同一配置应在创建会话和调用模型之前返回配置错误 2。

## 常见错误

1. **把工具隐藏当权限**：另一个入口一旦拿到 Registry，就失去统一防线。
2. **allow 覆盖 deny**：本书所有匹配规则共同决策，deny 永远优先。
3. **先审批再校验参数**：用户会看到一个无效调用，Schema 错误路径也会发生不必要交互。
4. **审批请求携带完整写入内容**：扩大敏感信息传播面；摘要只保留工具名与 path／command。
5. **无 TTY 时默认批准**：自动化环境必须失败关闭，不能猜测用户意图。
6. **批准一次就永久允许**：本章每次 ask 都重新审批，不建立隐式 session 缓存。
7. **把信任写入全局数据库**：当前信任只对本次 resolved cwd 生效，不跨进程传播。
8. **把 Workspace 当沙箱**：路径边界不限制已授权 Shell 的全部系统能力。
9. **把危险标记当 Shell 解析器**：标记清单只补充拒绝明显形式，不能证明命令安全。
10. **审批提示写 stdout**：会破坏“成功 stdout 只有最终回答”的脚本契约。
11. **取消时伪造工具结果**：工具没有返回就不能捏造结果；只记录 cancelled 与 RunCancelled。
12. **把权限事件当模型消息**：PermissionChecked 是运行事实，进入会话树，不进入 ModelRequest.messages。

## 练习

1. **新增自定义只读工具**：定义一个返回当前工作区文件数量的工具，显式声明 `ToolAccess.READ`，分别验证三种模式的默认行为。
2. **写一条 deny 优先实验**：让同一命令同时匹配精确 allow、工具 ask 和通配 deny；断言所有排列都得到相同结果。
3. **验证敏感摘要边界**：构造包含密码样式文本的 `content`、`old_text` 和 `new_text`，断言它们不出现在 ApprovalRequest.summary 中。
4. **设计非交互诊断**：让脚本识别 `approval_unavailable`，说明为什么它不应自动改成 approved。
5. **讨论批准作用域**：为什么“批准一次”不应自动变成“本会话永久允许”？如果未来需要缓存，应记录哪些目标、规则和失效条件？
6. **阅读恢复记录**：在一个含拒绝事件的会话中寻找 permission_checked，解释它为什么是内容节点，却不进入模型消息。

## 开源源码阅读

以下链接固定到具体提交。这里区分参考项目事实与本书决策，不宣称协议或格式兼容。

### Kimi CLI：审批 facade 与异步等待

- [旧版 Kimi CLI approval.py](https://github.com/MoonshotAI/kimi-cli/blob/9ab1286b8fe4e6bcd116949a27ce5e0ac3389c82/src/kimi_cli/soul/approval.py)
- [旧版 Kimi CLI approval_runtime/runtime.py](https://github.com/MoonshotAI/kimi-cli/blob/9ab1286b8fe4e6bcd116949a27ce5e0ac3389c82/src/kimi_cli/approval_runtime/runtime.py)

该版本包含工具侧审批 facade、批准／拒绝反馈、session 级动作缓存，以及 pending 请求、异步等待、响应与取消。

本书只保留当前章节需要的**可注入异步审批、有限摘要与失败关闭**。没有复制 Kimi CLI 的全局运行时、Wire 协议或 session 级动作缓存；因此本书的每次 ask 都会重新审批。

### Pi：权限门与项目信任扩展示例

- [Pi permission-gate.ts](https://github.com/earendil-works/pi/blob/f27aaf66c0a27a26b8bab02b81ab3b7768484725/packages/coding-agent/examples/extensions/permission-gate.ts)
- [Pi project-trust.ts](https://github.com/earendil-works/pi/blob/f27aaf66c0a27a26b8bab02b81ab3b7768484725/packages/coding-agent/examples/extensions/project-trust.ts)

permission-gate 示例展示了无 UI 时阻止危险命令；project-trust 示例区分本次信任与记住信任。它们是**扩展机制示例**，不应被描述成 Pi 内置的完整权限系统。

本书选择“不受信任就不读取项目规则”，并且只实现本次信任。持久信任库、完整配置层级和扩展权限留到对应章节，而不是提前添加无人使用的通用框架。

## 本章小结

现在，Agent 已具备以下能力：

- [x] 七个内置工具始终可见，并显式声明 READ／WRITE／SHELL。
- [x] 所有有效调用在 JSON Schema 后、handler 前经过同一 Approval Service。
- [x] `deny > ask > allow` 与规则顺序无关，read-only 不能被 allow 提升。
- [x] supervised 默认逐次审批写入和 Shell，无 TTY 时失败关闭。
- [x] autonomous 需要本次信任，Shell 只接受精确 command allow，危险标记继续拒绝。
- [x] 用户拒绝、策略拒绝和无审批界面具有不同结构化错误，均不执行 handler。
- [x] 审批等待可取消，不伪造工具结果，RunCancelled 契约保持不变。
- [x] PermissionChecked 具有 Run／Turn／Step／sequence，并可持久化恢复。
- [x] 旧 FORMAT_VERSION = 1 会话无需迁移，会话树支持新审计内容节点。
- [x] 未信任项目不解析权限文件；受信任项目的无效、超限和符号链接配置失败关闭。
- [x] 旧 allow 参数继续独立，审批提示不污染成功 stdout。

## 本章检查点

本章实现、正文和配图已提交、推送并发布。实现提交为 `0d85003`。

- 默认全量：358 项通过、7 项跳过；离线全量：358 项通过、5 项跳过、2 项取消选择。默认全量另外跳过 2 项真实模型测试，其余 5 项跳过均因 Windows 符号链接权限。
- 综合权限场景：7 项通过；拒绝场景的故障注入有效且已恢复。
- `ruff format .`、`ruff check .` 与 `ruff format --check .`：全部通过。格式检查发现并修正了权限审计回调的循环变量闭包绑定，随后重跑默认与离线全量。
- 模块入口 `python -m coding_agent --help`：通过；帮助包含三种权限模式、本次信任、旧 allow 参数和三个互斥会话参数。
- 书籍构建：报告 `No issues found`；第 14 章 HTML 已生成，源目录与 `site/` 中两张 SVG 均通过 XML 解析。
- 本机 console 入口：仍因既有 `.pth` GBK 解码错误退出，未验证。
- CI 运行 `47482938673`：Ubuntu 与 Windows 全部通过，包括 console 与 module 入口、Ruff、离线测试和书籍构建。
- Publish book 运行 `47482938714`：构建与 Pages 部署成功；线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。
- 真实模型与真实终端人工输入：未验证；终端行为由替身输入与输出捕获测试覆盖。
- 第 15 章 Executor／Docker 隔离、第 16 章崩溃恢复与副作用不重放：尚未实现，M3 未验收。

下一章将进入 Executor 抽象与 Docker 隔离。权限系统已经能决定“是否允许”，接下来需要把“获准执行”与更明确的操作系统隔离边界连接起来。
