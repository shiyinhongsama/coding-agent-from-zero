# 第 9 章：复现失败测试，完成第一次 Bug 修复

> **本章主线**：把前八章的能力连接成一个可验证的 Bug 修复闭环。Agent 先阅读代码与测试，真实运行失败测试，精确编辑后用**同一条命令**重跑；`finish` 只接受该命令最近一次成功且未超时的记录，并由程序直接收集真实 Git diff。最终回答不是模型的一句“已完成”，而是一份包含摘要、验证结果和 diff 的报告。

第 8 章结束时，Agent 已经能读文件、改文件和执行命令，但仍有一个明显缺口：它可以修改代码后直接宣布“测试通过”，而我们没有机制区分事实与自述。即使模型完全诚实，也可能忘记重跑、跑错命令，或把较早的一次成功误认为当前版本的成功。

本章不为模型增加更多“自觉”，而是增加两道程序门槛：**验证命令必须有真实执行记录，完成报告必须带真实 Git diff**。这两个门槛都很小，却足以让 Agent 第一次完成可信的代码修改任务。

!!! warning "本章 diff 不是检查点系统"
    `git diff -- .` 展示当前工作树相对 Git 索引的 tracked 文件差异。它可能包含用户已有修改，也不包含 untracked 文件。本章没有记录修改前基线，不能区分“Agent 改的”和“用户原先就改的”，更不会自动 `git add`、`commit`、`reset` 或 `clean`。

!!! note "本章地图"
    **读取代码与测试 → 运行测试并观察失败 → 精确编辑 → 同命令重跑 → 核验最近命令记录 → 收集真实 Git diff → finish 返回最终报告**

**本章关键词**：失败复现、回归测试、`final_answer`、`CommandJournal`、最近一次证据、固定 argv、Git diff、`finish`、临时仓库、综合场景。

## 学习目标

完成本章后，你将能够：

1. 解释为什么“模型说测试通过”不能替代真实命令结果。
2. 用通用 `ToolResult.final_answer` 让工具结束 Agent，而不在内核硬编码工具名。
3. 记录 Shell 原始命令与 `CommandResult`，并只接受同一命令最近一次成功证据。
4. 用固定 argv 直接启动 Git，收集有超时和输出预算的真实 diff。
5. 实现无文件副作用的 `finish` 工具及可恢复错误反馈。
6. 保持 `--allow-shell` 与 `--allow-write` 独立授权。
7. 用 Fake Model 驱动决策，同时让编辑、pytest 和 Git 在临时仓库中真实执行。
8. 验证模糊编辑失败后可恢复，且不会留下额外修改。

## 前置知识

你需要已经完成第 1–8 章，并能读懂：

- assistant `tool_calls`、tool 消息和 Agent 的顺序多轮循环。
- `ToolDefinition`、JSON Schema、`ToolRegistry.dispatch()` 和 `ToolResult`。
- `ShellExecutor`、`CommandResult`、退出码、超时和 Observation。
- 完整读取授权、SHA-256 变化检测、唯一精确匹配和原子替换。
- pytest 的 `tmp_path`，以及 `subprocess.run()` 的基本参数。

本章继续保持同步、线性历史和小内核，不引入异步、事件、会话、统一权限、检查点或 Executor 抽象。

## 故障或需求演示：一句“已完成”缺了什么

### 一个足够小的 Bug

在临时目录创建 `calculator.py`：

```python
def divide(a: float, b: float) -> float:
    return a // b
```

再创建 `test_calculator.py`：

```python
from calculator import divide


def test_divide_returns_fraction() -> None:
    assert divide(5, 2) == 2.5
```

`//` 是整数除法，`divide(5, 2)` 返回 `2.0`；测试期待浮点除法结果 `2.5`。修复只需把 `//` 改成 `/`，但完整工程闭环不能只展示最后这一行变化。

在项目根目录运行：

```bash
python -m pytest -q
```

Windows 与 macOS／Linux 的 Python 启动命令可能不同；在本书虚拟环境中使用 `uv run python -m pytest -q` 即可。关键是**修复前后使用完全相同的原始命令字符串**。

### 三种看似完成、实际不可信的结果

1. 模型修改了代码，但没有重跑测试，直接回答“全部通过”。
2. 模型在修改前跑过一次成功测试，修改后失败，却仍引用较早的成功。
3. 模型运行了 `pytest test_calculator.py`，完成时却拿 `pytest -q` 充当验证命令；两者覆盖面不同。

这些问题的共同点不是模型“不够聪明”，而是完成条件没有绑定到可检查的程序状态。

### 还有一个独立问题：最终回答从哪来

前几章只有两种结束方式：模型给出普通文本，或者达到运行限制。本章希望 `finish` 在验证成功后直接返回报告，并且**不再多调用一次模型**。否则模型可能在第二轮改写、遗漏甚至伪造刚才的工具事实。

因此需要让工具结果携带一种明确的终止信号，同时保持 Agent 内核通用。

## 原理一：完成是一组可验证条件，不是一句自然语言

本章把成功完成定义为以下条件的交集：

```text
模型给出非空摘要
AND 验证命令有执行记录
AND 该命令最近一次 exit_code == 0
AND 最近一次 timed_out == false
AND 程序成功收集 Git diff
AND diff 非空
```

只有全部满足，`finish` 才返回 `final_answer`。任何失败都变成结构化工具反馈，让模型继续处理，而不是直接结束。

![从失败复现到可信完成的 Bug 修复闭环](../assets/images/chapter-09/bug-fix-loop.svg)

*图 9-1　Bug 修复闭环。失败测试和编辑错误都是可观察反馈；最终完成必须经过同命令重跑与证据检查。*

!!! tip "失败测试是预期观察，不是整个任务失败"
    第一次运行测试的目的就是复现 Bug，所以退出码非零恰好证明我们找到了问题。Agent 的单步错误预算会记录这次失败，后续成功编辑会清零连续错误计数。不要为了让第一步“变绿”而跳过失败复现。

### 为什么取最近一次，而不是“曾经有过成功”

假设同一命令依次得到：

```text
10:00  exit_code=0  # 修改前或旧版本
10:01  exit_code=1  # 当前版本回归失败
```

只要允许旧成功覆盖新失败，验证机制就失去意义。`CommandJournal.latest(command)` 因此反向查找，只返回该原始命令最后一条记录。

这里故意不做 Shell 解析或命令等价归一化：`pytest -q` 与 `python -m pytest -q` 即使某些场景结果相近，也仍是两条不同证据。精确字符串匹配简单、可解释，也鼓励模型重跑同一条命令。

## 原理二：终止信号属于通用工具结果

`Agent` 不应该知道什么是 `finish`。否则以后增加“提交报告”“确认取消”等工具，都要修改内核分支。

本章给 `ToolResult` 增加：

```python
final_answer: str | None = None
```

其语义为：

- `None`：普通工具观察，继续 Agent Loop。
- 非空字符串：工具已经提供最终回答，追加 tool 消息后直接返回。
- 空白字符串：无效。
- `is_error=True` 与 `final_answer` 同时出现：无效。

普通模型文本回答保持不变。两种结束方式共享 `AgentResult`，调用方无需区分。

### 为什么 finish 必须独占一次模型响应

假设同一 assistant 响应包含：

```text
shell(...) + finish(...)
```

即使两个调用被顺序执行，`finish` 也会让“继续观察其他结果”和“立即结束”发生竞争。本章选择简单规则：**任何会返回最终回答的工具都必须独占一次模型响应**。

混合响应中的普通工具仍按顺序执行；终止结果被替换为 `invalid_finish`，模型下一轮可以再单独调用。这个判断依据是通用的 `final_answer`，不是 `call.name == "finish"`。

## 实现一：扩展 ToolResult，并让 Agent 直接结束

`src/coding_agent/tools.py` 中的结果对象增加不变量：

```python
@dataclass(frozen=True, slots=True)
class ToolResult:
    content: str
    is_error: bool = False
    final_answer: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.content, str):
            raise TypeError("工具结果 content 必须是字符串")
        # 终止回答必须能作为非空最终文本返回。
        if self.final_answer is not None and not self.final_answer.strip():
            raise ValueError("final_answer 不能为空")
        # 错误观察与成功终止是两种互斥语义。
        if self.is_error and self.final_answer is not None:
            raise ValueError("错误工具结果不能同时结束 Agent")
```

`content` 仍是给模型看的工具观察，`final_answer` 是给调用方的最终回答。`finish` 成功时二者使用同一份报告，避免两份内容漂移。

`src/coding_agent/agent.py` 在 dispatch 后处理单个终止结果：

```python
result = self._tools.dispatch(
    call,
    context=ToolContext(timeout=min(self._config.command_timeout, remaining)),
)
if result.final_answer is not None:
    if len(response.tool_calls) == 1:
        # 先补齐线性历史，再返回，不额外请求模型。
        messages.append(
            Message(
                role="tool",
                content=result.content,
                tool_call_id=call.id,
            )
        )
        return AgentResult(
            answer=result.final_answer,
            steps=steps,
            messages=tuple(messages),
        )
```

多调用分支把终止结果替换为：

```json
{
  "error": {
    "type": "invalid_finish",
    "message": "完成工具必须独占一次模型响应；请先处理其他工具结果，再单独调用完成工具。"
  }
}
```

!!! note "通用性体现在哪里"
    上面的判断只读取 `result.final_answer` 和本轮工具调用数量。内核没有导入 `FinishTool`，也没有比较工具名称；文件、Shell 和未来其他工具都可以复用同一终止通道。

## 原理三：命令日志保存执行事实

`CommandJournal` 不记录模型说了什么，只记录 Shell handler 实际收到的原始命令和执行器返回的 `CommandResult`：

```python
@dataclass(frozen=True, slots=True)
class CommandRecord:
    command: str
    result: CommandResult
```

每次正常获得 `CommandResult` 都写入，包括失败和超时。进程完全无法启动、没有产生结果时，不伪造记录。

`latest()` 的实现刻意很短：

```python
class CommandJournal:
    def __init__(self) -> None:
        self._records: list[CommandRecord] = []

    def record(self, command: str, result: CommandResult) -> None:
        self._records.append(CommandRecord(command=command, result=result))

    def latest(self, command: str) -> CommandRecord | None:
        # 反向查找保证最近一次失败不会被旧成功覆盖。
        for record in reversed(self._records):
            if record.command == command:
                return record
        return None
```

每个 `build_tools()` 调用创建独立 journal，避免不同 Registry 或不同运行共享证据。

## 原理四：Git diff 必须由程序收集

`finish` 的参数里没有 `diff`。模型不能自己提交一段看起来像补丁的文本充当证据。

`GitDiffProvider` 固定执行：

```python
completed = subprocess.run(
    ["git", "diff", "--no-ext-diff", "--no-color", "--", "."],
    cwd=self._workspace.resolve("."),
    shell=False,
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
    timeout=self._timeout,
    check=False,
)
```

各参数承担不同职责：

- argv 列表与 `shell=False`：不经过 PowerShell、`cmd` 或 `/bin/sh`。
- `--no-ext-diff`：禁止外部 diff 驱动改变输出或引入额外进程行为。
- `--no-color`：报告不携带终端颜色转义序列。
- `-- .`：把路径范围固定在当前 Workspace。
- `cwd`：通过 Workspace 的真实根目录启动。
- `timeout`：防止 Git 子进程无限等待。
- `errors="replace"`：异常字节不会让整个报告因解码失败而消失。
- `check=False`：由我们把非零返回码转成明确的 `GitDiffError`。

![命令日志与 Git diff 共同守住最终回答](../assets/images/chapter-09/verified-completion.svg)

*图 9-2　finish 的两个事实来源。Shell 观察与命令日志来自同一结果；Git diff 由独立收集器生成。*

### 截断要保留元数据

收集器返回：

```python
@dataclass(frozen=True, slots=True)
class GitDiffResult:
    content: str  # 最多 max_chars 个字符的 diff 前缀
    truncated: bool
    total_chars: int  # 截断前完整 stdout 的字符数
```

默认预算为 20,000 字符。截断说明不能伪装成 Git 原始输出，因此放在最终报告的独立字段 `diff_note` 中，同时记录 `diff_omitted_chars`。

!!! tip "为什么不使用 ShellExecutor 运行 git diff"
    ShellExecutor 接受完整命令字符串，适合模型请求的本机命令；本章 Git diff 是程序内部固定动作，参数不应经过 Shell 解析。直接 argv 还能避免不同操作系统的 quoting 差异。两种进程用途不同，不必强行统一。

## 实现二：FinishTool 核验证据并生成报告

`src/coding_agent/completion.py` 定义 `FinishTool`，构造器只依赖命令日志和 diff provider：

```python
class FinishTool:
    def __init__(
        self,
        *,
        journal: CommandJournal,
        diff_provider: DiffProvider,
    ) -> None:
        self._journal = journal
        self._diff_provider = diff_provider
```

工具 Schema 只有两个必填字符串：

```json
{
  "type": "object",
  "properties": {
    "summary": {"type": "string", "minLength": 1},
    "verification_command": {"type": "string", "minLength": 1}
  },
  "required": ["summary", "verification_command"],
  "additionalProperties": false
}
```

核心检查顺序如下：

```python
record = self._journal.latest(command)
if record is None:
    return self._error(
        "verification_required",
        "找不到该验证命令的执行记录；请先运行测试并观察结果。",
    )

result = record.result
# 只承认同一原始命令最近一次成功且未超时的结果。
if result.exit_code != 0 or result.timed_out:
    return self._error(
        "verification_failed",
        "同一验证命令最近一次执行未成功："
        f"exit_code={result.exit_code}, timed_out={result.timed_out}。",
    )

try:
    diff = self._diff_provider.collect()
except GitDiffError as exc:
    # 预期领域错误可以反馈给模型；未知编程异常不在此吞掉。
    return self._error("git_diff_failed", str(exc))

if not diff.content:
    return self._error(
        "empty_diff",
        "验证虽已成功，但 Git diff 为空；不能宣称 Bug 修复完成。",
    )
```

成功报告使用 `json.dumps(..., ensure_ascii=False, indent=2)` 生成，结构为：

```json
{
  "summary": "修复浮点除法并通过回归测试",
  "verification": {
    "command": "python -m pytest -q",
    "exit_code": 0,
    "timed_out": false
  },
  "diff": "diff --git a/calculator.py b/calculator.py\n...",
  "diff_truncated": false,
  "diff_total_chars": 240,
  "diff_omitted_chars": 0,
  "diff_note": "完整 Git diff"
}
```

实际 `diff_total_chars` 由每次真实输出计算，上面的数字只说明字段含义。最后：

```python
return ToolResult(content=content, final_answer=content)
```

因此 Agent 追加的工具观察和调用方收到的回答都是同一份报告。

## 实现三：CLI 负责组合，不改变权限语义

`src/coding_agent/cli.py` 中，只有 `allow_shell=True` 才创建日志并注册 `finish`：

```python
if allow_shell:
    journal = CommandJournal()

    def shell(
        arguments: dict[str, object],
        context: ToolContext,
    ) -> ToolResult:
        command = str(arguments["command"])
        result = executor.execute(command, timeout=context.timeout)
        # 成功、非零退出和超时都记录真实 CommandResult。
        journal.record(command, result)
        return ToolResult(
            content=format_observation(result),
            is_error=result.timed_out or result.exit_code != 0,
        )
```

Shell 注册之后：

```python
finish = FinishTool(
    journal=journal,
    diff_provider=GitDiffProvider(workspace),
)
registry.register(finish.definition, finish)
```

四种授权组合为：

| `--allow-write` | `--allow-shell` | 工具组合 |
| --- | --- | --- |
| 否 | 否 | 三个只读文件工具 |
| 是 | 否 | 只读工具＋`write_file`＋`edit_file` |
| 否 | 是 | 只读工具＋`shell`＋`finish` |
| 是 | 是 | 只读工具＋写工具＋`shell`＋`finish` |

为什么没有 Shell 时不注册 `finish`？因为本章的完成定义要求真实验证命令记录。只有写工具而无法运行测试时，Agent 仍可用普通文本回答，但不能伪造本章的“已验证 Bug 修复”。

运行完整修复任务时，需要分别显式授权：

```bash
uv run coding-agent \
  --prompt "阅读代码，复现失败测试，精确修复后用同一命令重跑，再调用 finish" \
  --allow-write \
  --allow-shell
```

Windows PowerShell 可以写成一行，或使用反引号续行；不要为了跨平台复制而把反引号带到 Bash。

## 测试：Fake Model 只替代决策，不替代事实

本章新增三层测试。

### 单元测试：分别守住机制边界

- `test_agent.py`：终止后模型请求数为 1；tool 消息已追加；混合调用返回 `invalid_finish`。
- `test_review.py`：临时 Git 仓库中的 tracked diff、untracked 排除、空 diff、非仓库、固定 argv、超时和截断。
- `test_completion.py`：无记录、最近失败、超时、旧成功新失败、不同命令、空 diff、Git 异常和 Schema 错误。
- `test_cli.py`：四种授权组合、Shell 结果入日志以及 finish 接线。

### 综合场景：完整 Bug 修复

`tests/scenarios/test_bug_fix.py` 在 pytest 临时目录执行 `git init/config/add/commit`。这些 Git 写操作只用于搭建测试夹具，不接触本书项目仓库。

Fake Model 依次返回六个响应：

```text
read_file(calculator.py)
→ read_file(test_calculator.py)
→ shell(验证命令)       # 真实失败
→ edit_file(// 改 /)
→ shell(同一验证命令)   # 真实通过
→ finish(摘要, 同一命令)
```

测试不仅检查最终文件，还从线性历史提取两次 Shell Observation：

```python
assert "exit_code: 1" in observations["test-fails"]
assert "assert divide(5, 2) == 2.5" in observations["test-fails"]
assert "exit_code: 0" in observations["test-passes"]
assert "1 passed" in observations["test-passes"]
```

最终报告则检查：

```python
assert report["verification"]["exit_code"] == 0
assert report["verification"]["timed_out"] is False
assert "-    return a // b" in report["diff"]
assert "+    return a / b" in report["diff"]
```

这就同时证明了失败复现、真实修复、同命令成功和真实 diff。

### 恢复场景：模糊编辑不能留下残余修改

第二个场景故意先执行：

```python
{
    "path": "calculator.py",
    "old_text": " ",
    "new_text": "  ",
}
```

源文件中有多个空格，第 8 章工具返回 `match_not_unique`。模型随后用完整的 `return a // b` 精确匹配并成功恢复。

由于失败测试和模糊编辑是连续两次错误，这个测试显式设置 `max_consecutive_errors=3`。这不是放宽生产默认值，而是让恢复场景有机会执行到第三次行动。

!!! experiment "把恢复预算改回 2"
    只修改测试配置，把 `max_consecutive_errors=3` 改回 `2`。Agent 会在模糊编辑后触发连续错误上限，无法执行精确编辑。这个实验说明运行限制会影响恢复深度，但文件工具仍保证失败时字节不变。

## 对照实验与常见错误

### 实验 1：不运行测试直接 finish

临时仓库即使有未提交修改，没有命令记录也只能得到：

```json
{"error":{"type":"verification_required","message":"..."}}
```

Agent 不终止。测试随后让模型用普通文本说明“尚未运行验证命令”。

### 实验 2：先成功后失败

向 journal 依次写入同一命令的成功与失败，再调用 finish。结果必须是 `verification_failed`，provider 不应被调用。删掉最近一次失败记录，结果才会改变。

### 实验 3：空 diff

在干净 Git 仓库中，即使测试命令成功，`finish` 也返回 `empty_diff`。它防止“没有修改却宣布 Bug 修复完成”。注意：如果修改只存在于 untracked 文件，本章同样得到空 diff，这是已声明的范围限制。

### 常见错误清单

1. **在 Agent 中特判 `call.name == "finish"`**：短期能跑，长期让每个终止工具都侵入内核。
2. **finish 自己重跑测试**：会让“收集证据”变成有副作用工具，也让模型提供的命令脱离先前观察。
3. **任何一次成功就算验证通过**：旧成功会掩盖当前失败。
4. **把模型传入的 diff 当事实**：这只是另一段自然语言。
5. **finish 与其他工具同响应**：应返回 `invalid_finish`，不能悄悄丢掉其他观察。
6. **把 git diff 称为 Agent 专属变更**：当前实现没有基线和归属信息。
7. **自动 stage 或提交来“让 diff 更完整”**：会改变用户 Git 状态，超出本章授权。
8. **吞掉所有异常**：只有 `GitDiffError` 等预期领域错误转成工具反馈，编程错误必须暴露。

## 练习

### 练习 1：验证后文件再次变化

当前机制只检查“命令最近成功”和“当前 diff 非空”。如果测试成功后另一个进程又修改文件，报告仍可能基于过期验证。

设计一个实验：测试成功后、finish 前改变 `calculator.py`，观察当前行为。再思考需要增加什么证据，例如验证命令记录时同时保存 tracked 文件摘要，并在 finish 重新比较。不要只检查 mtime。

### 练习 2：覆盖 untracked 新文件

本章刻意不包含 untracked 文件。请设计一种不自动 stage 的方案，用 `git ls-files --others --exclude-standard` 枚举后，以 `git diff --no-index -- /dev/null <path>` 收集新文件差异。讨论 Windows 上 `/dev/null` 的替代和空仓库行为。

### 练习 3：更严格的命令身份

精确字符串匹配简单但保守。尝试定义包含可执行文件、参数列表和 cwd 的结构化命令身份。不要对任意 Shell 字符串做不安全解析；比较两种设计的收益和复杂度。

## 开源源码阅读

以下观察固定到具体提交，链接避免默认分支变化造成语义漂移。

### Pi：工具结果可以终止批次

在 `earendil-works/pi` 的固定提交 `71474f5dd97855eb6a53e397514f72259a97754c` 中，阅读 [`packages/agent/src/agent-loop.ts`](https://github.com/earendil-works/pi/blob/71474f5dd97855eb6a53e397514f72259a97754c/packages/agent/src/agent-loop.ts)：

- `AgentToolResult` 可以携带 `terminate`。
- `shouldTerminateToolBatch()` 在一批已 finalize 的调用**全部**设置 `terminate === true` 时终止。
- 主循环把工具结果追加到消息历史，并用 `hasMoreToolCalls = !executedToolBatch.terminate` 决定是否继续。

本书同样把终止能力放在通用工具结果中，但字段叫 `final_answer`，并要求它独占一次模型响应。Pi 的“全部 terminate”批次语义和本书的“单个 finish”是不同设计，不能混为一谈。

### Kimi Code：Git diff 有独立服务与预算

在 `MoonshotAI/kimi-code` 的固定提交 `8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d` 中，阅读 [`packages/agent-core-v2/src/app/git/gitService.ts`](https://github.com/MoonshotAI/kimi-code/blob/8bf8ba3c8d50e4736dcdb9c0242a0d0546c0e50d/packages/agent-core-v2/src/app/git/gitService.ts)：

- Git 命令通过参数数组与工作目录交给进程层，不拼接一条 Shell 命令。
- 常量定义了 diff 大小和 Git 进程超时。
- tracked 文件使用 `git diff --no-color HEAD -- <path>`；untracked 或无 HEAD 时走 `--no-index` 分支。
- 返回值显式包含 `diff` 和 `truncated`。

本书的范围更小：一次收集整个 Workspace 相对索引的 tracked diff，不处理 untracked，并以空 diff 拒绝完成。Kimi Code 的独立服务说明“Git 事实由程序获取”是常见边界，但具体 diff 基线和文件范围必须按项目需求说明。

## 本章小结

本章没有引入大型框架，只增加了四个小机制：

1. `ToolResult.final_answer`：通用终止通道。
2. `CommandJournal`：保存原始命令与真实执行结果。
3. `GitDiffProvider`：用固定 argv 获取有界真实 diff。
4. `FinishTool`：核验最近证据，生成报告并直接结束 Agent。

真正的进展不是工具数量增加，而是完成条件从“模型认为做完了”变成“程序能指出哪条命令、哪次结果和哪份 diff 支撑完成”。

## 本章检查点

截至本章实现与发布：

- [x] Agent 能由通用工具结果终止，终止后不多调模型。
- [x] 多工具响应中的终止调用返回 `invalid_finish`，普通工具仍顺序执行。
- [x] Shell 成功、失败和超时结果写入独立命令日志。
- [x] finish 只接受同一原始命令最近一次成功且未超时的记录。
- [x] Git diff 使用固定 argv、超时、UTF-8 替换解码和字符预算。
- [x] 非仓库、空 diff、未跟踪文件、截断和 Git 错误都有明确测试。
- [x] `--allow-shell` 与 `--allow-write` 继续独立；只有 Shell 组合注册 finish。
- [x] Fake Model 在临时 Python Git 仓库中完成真实失败复现、精确编辑和同命令重跑。
- [x] 最终报告包含摘要、验证命令、`exit_code: 0`、`timed_out: false` 和真实 diff。
- [x] 模糊编辑失败可恢复，最终文件没有额外空格或其他残留修改。
- [x] 本地离线回归为 **185 项通过、5 项跳过、2 项取消选择**；默认全量为 **185 项通过、7 项跳过**。5 项 Workspace 跳过均为既有 Windows 符号链接权限限制，默认全量另外跳过 2 项真实模型测试。
- [x] `ruff check .` 与 `ruff format --check .` 均通过。
- [x] `python -m coding_agent --help` 已验证；`--allow-shell` 与 `--allow-write` 仍分别展示和授权。
- [x] `zensical build --clean` 构建成功且无 Broken link；第 9 章 HTML 与两张 SVG 已进入 `site/`，两张 SVG 均通过 XML 解析。
- [ ] 本机已安装 console 入口：仍被既有 `.pth` GBK 解码问题阻断，未验证；不能用模块入口成功替代。
- [ ] 本章真实模型验证：当前环境没有可用密钥环境变量，尚未运行。
- [x] 实现提交 `edb92dc` 的 CI 运行 `46927685235` 已在 Ubuntu 和 Windows 全部步骤通过，包括 console 与 module 入口。
- [x] Publish book 运行 `46927685320` 的构建和 Pages 部署均成功；线上第 9 章正文、路线页和两张 SVG 均已核对。

M2 的核心离线综合场景已经通过，CI 与线上发布也已验证；真实模型验证仍需单独运行，不能由 Fake Model、CI 或历史章节结果代替。

## 下一章

第 10 章将处理同步阻塞带来的取消与进程清理问题：当模型请求或命令执行仍在进行时，怎样停止任务，并确保不遗留受管子进程。
