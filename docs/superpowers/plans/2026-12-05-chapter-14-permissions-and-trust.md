# 第 14 章：统一权限、审批与工作区信任 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans in the current session to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Do not use subagents for this repository task.

**Goal:** 把所有内置工具纳入同一个执行前权限入口，提供 `read-only`／`supervised`／`autonomous` 三种模式、`deny > ask > allow` 规则优先级、可注入的异步 Approval Service、可持久化权限审计事件，以及只在本次运行生效的显式工作区信任；交付离线场景测试、第 14 章中文正文和两张原创 SVG。

**Architecture:** 新增 `permissions.py` 作为纯策略与审批协调边界，`ToolRegistry.dispatch()` 在 JSON 解析和 JSON Schema 校验之后、handler 调用之前统一请求授权。权限结果通过 `ToolContext` 的只读审计回调交给 `Agent`，由 `Agent` 发布并持久化 `PermissionChecked`，Core 不读取键盘或打印终端。CLI 负责把权限模式、旧授权参数和受信任项目的 `.coding-agent/permissions.toml` 组装成规则，并用 stderr／stdin 实现单次审批；项目信任只覆盖当前进程，不建立持久信任库。

**Tech Stack:** Python 3.12+、uv、asyncio、dataclasses、enum.StrEnum、typing.Protocol、tomllib、json、pathlib、pytest、Ruff、Zensical、原创 SVG；不新增运行依赖、Agent 框架、配置库或测试插件。

## Global Constraints

- 只完成第 14 章“统一权限、审批与工作区信任”。不提前实现第 15 章 Executor 多后端／Docker／环境白名单，第 16 章崩溃恢复与副作用不重放，也不实现扩展、MCP、子 Agent、ACP、SSH、流式终端、后台任务或完整配置层级。
- 权限判断必须发生在每个工具 handler 执行之前，不能仅依靠系统提示词、工具是否碰巧注册或模型自律。未知工具、无效 JSON、非对象参数和 Schema 错误继续在生产者 handler 与审批服务之前返回。
- 规则优先级固定为 `deny > ask > allow`。所有匹配规则共同决策，而不是“后写覆盖先写”；没有匹配规则时才使用模式默认值。
- `read-only` 是硬上限：读取类默认允许，写入与 Shell 默认拒绝，任何项目或 CLI allow 规则都不能在该模式下提升写权限。
- `supervised` 是 CLI 默认模式：读取类默认允许，写入和 Shell 默认 `ask`；有明确 allow 规则时可自动允许，有 deny 规则时必须拒绝。
- `autonomous` 只对本次显式 `--trust-workspace` 的 resolved 当前工作区开放。读取和写入默认允许；Shell 默认拒绝，只有“精确 command 字符串的 allow 规则”且未命中保守危险标记时才可自动允许。工具级 Shell 通配 allow 在 autonomous 下属于配置错误。
- 本章不提供无人值守 autonomous。非交互 stdin／stderr 遇到 `ask` 必须返回 `approval_unavailable`，不得等待输入或默认批准；无人值守运行必须等第 15 章具备 Docker 或等价外部沙箱后另行设计和验证。
- 危险标记只是 exact-command 自动允许之前的保守补充，不是完整 Shell 解析器或安全沙箱。无法精确匹配的命令在 autonomous 下失败关闭；不要把危险标记清单描述成能识别全部危险命令。
- `--trust-workspace` 只信任本次进程中 `Path.cwd().resolve()` 指向的目录，不写信任数据库、不记住选择、不信任父目录或子目录。恢复、fork、switch 不会继承另一进程或另一工作区的信任。
- 项目高风险配置仅限 `.coding-agent/permissions.toml` 中的 `[[rules]]`。不受信任时必须完全不读取该文件；受信任时对无效 TOML、未知字段、错误类型、符号链接、超过 65,536 字节的文件失败关闭并给出 `ConfigurationError`。
- 项目文件不能设置权限模式、信任状态、模型、API Key、Executor、hooks、扩展或 MCP。完整用户／项目／环境／CLI 配置合并留到第 20 章。
- 旧 `--allow-write` 和 `--allow-shell` 保留为本次运行的显式 allow 规则，二者继续独立。它们不再控制工具是否注册；所有内置工具始终出现在模型 Schema 中，由统一权限路径决定能否执行。
- 权限拒绝、用户拒绝和无可用审批界面均转换为结构化错误 `ToolResult`，让模型能够调整方案；不得调用 handler、ShellExecutor、Workspace 写入或 FinishTool。审批服务异常与取消不得被吞掉，取消继续传播到 `RunCancelled`。
- 新增 `PermissionChecked` 审计事件，顺序为 `ToolCallStarted → PermissionChecked → ToolResultReceived`；审批等待中取消时为 `ToolCallStarted → PermissionChecked(cancelled) → RunCancelled`，不伪造工具结果。审计事件不复制完整工具参数或文件内容。
- 会话 `FORMAT_VERSION = 1` 不变。旧 JSONL 没有 `permission_checked` 仍可读取；新事件使用现有版本化信封、只追加 Writer、活动路径和事件编解码，不改写历史。
- `AgentResult`、成功 stdout、Run／Turn／Step ID、事件订阅顺序、finish 证据、异步取消、进程清理、会话树和锁契约保持兼容。审批交互只写 stderr，成功 stdout 仍只有最终回答。
- Workspace 路径边界、敏感文件保护和显式授权 Shell 都不是沙箱。本章不宣称能阻止已获授权 Shell 绕过文件工具规则，也不宣称权限系统替代操作系统或容器隔离。
- 默认测试使用 Fake Model、Stub Executor、临时目录和内存审批替身，不需要网络、真实模型或真实用户目录。真实模型、真实终端、CI、Pages 只有实际执行并核对后才能记录为通过。
- 本机既有 `.pth` GBK 解码问题只使用既定 `python -S -m ...` 与显式 `PYTHONPATH` 替代命令绕过，不在本章修复无关环境。
- 第 6–11 章仍保留在 `book/foundations/`；第 14 章新建 `book/core/14-permissions-and-trust.md`，不迁移旧章节，不创建第 15 章或后续章节空页面。
- 书籍按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织。代码来自最终实现，检查点只记录真实执行结果。
- 未经用户另行明确要求，不执行项目仓库的 commit、push 或其他 Git 写操作。下文提交检查点均不构成本计划自带的提交授权。

---

## Current State and File Map

计划写入前已确认工作区干净，当前基线为 `c9ef96a`，第 1–13 章已发布，M3 尚未验收。第 13 章本地默认全量 290 项通过、7 项跳过，CI 与 Pages 已核对；真实模型和本机 console 入口仍未验证。这些历史结果不属于第 14 章的新验证。

当前 `ToolRegistry.dispatch()` 只做 JSON 与 Schema 校验，随后直接调用 handler。`register_file_tools(..., allow_write=False)` 通过不注册写工具实现隔离，CLI 也只有 `allow_shell=True` 时才注册 shell 与 finish；这条路径无法表达统一规则、逐次审批或审计。项目当前没有权限模式、Approval Service、项目权限文件或工作区信任机制。

| 文件 | 改动与职责 |
| --- | --- |
| `src/coding_agent/permissions.py` | 新建：权限模式、工具访问类别、规则、纯策略、审批请求／响应、Approval Service、授权结果与审计值 |
| `src/coding_agent/project_permissions.py` | 新建：受信任项目的有界 TOML 读取、严格字段校验和规则转换 |
| `src/coding_agent/tools.py` | 修改：ToolDefinition 显式访问元数据；dispatch 统一授权；ToolContext 审计回调 |
| `src/coding_agent/file_tools.py` | 修改：五个文件工具始终注册并声明 read／write 类别，删除注册层 allow_write 开关 |
| `src/coding_agent/completion.py` | 修改：finish 声明 read 类别；它仍只执行固定 Git diff 并验证既有命令证据 |
| `src/coding_agent/cli.py` | 修改：模式、本次信任、旧参数到规则的映射、终端审批、所有内置工具注册和错误分类 |
| `src/coding_agent/events.py` | 修改：新增 PermissionChecked，保持现有八类事件语义不变 |
| `src/coding_agent/agent.py` | 修改：把 Registry 审计值转换为带 Run／Turn／Step 的事件，不改变主循环终态逻辑 |
| `src/coding_agent/session_records.py` | 修改：PermissionChecked 显式编解码；旧会话读取兼容 |
| `src/coding_agent/errors.py`、`sessions.py` | 不改：复用 ConfigurationError 与既有持久化机制 |
| `src/coding_agent/session_tree.py` | 修改：`_CONTENT_KINDS` 注册 `permission_checked`；否则新审计事件无法作为内容节点追加 |
| `tests/unit/test_permissions.py` | 新建：模式默认值、规则优先级、autonomous exact-command、审批结果与敏感摘要边界 |
| `tests/unit/test_project_permissions.py` | 新建：信任门、TOML 严格校验、符号链接、大小限制和规则解析 |
| `tests/unit/test_tools.py` | 修改：统一执行前授权、结构化拒绝、审批取消、handler 不执行和审计顺序 |
| `tests/unit/test_agent.py`、`test_cli.py`、`test_model.py`、`test_file_tools.py`、`test_completion.py` | 修改：显式访问元数据、测试授权替身、新 CLI 契约和既有行为回归 |
| `tests/unit/test_events.py`、`test_session_records.py`、`test_sessions.py` | 修改：新事件校验、旧记录兼容、只追加与活动路径恢复 |
| `tests/scenarios/test_permission_scenarios.py` | 新建：真实 Agent＋临时 Workspace＋Fake Model 的批准、拒绝、非交互和信任场景 |
| `book/core/14-permissions-and-trust.md` | 新建第 14 章正文 |
| `book/assets/images/chapter-14/permission-decision-flow.svg` | 新建：参数校验、规则决策、审批、审计与 handler 的顺序 |
| `book/assets/images/chapter-14/workspace-trust-boundary.svg` | 新建：本次信任、项目规则加载与 autonomous 边界 |
| `book/index.md`、`book/roadmap.md`、`zensical.toml` | 更新第 14 章链接、M3 实际进度和第三部分导航 |
| `README.md`、`AGENTS.md` | 更新统一权限能力、命令示例、限制和仅实际完成的验证记录 |
| `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md` | 更新第 14 章实际进度，保留第 15–16 章和 M3 验收边界 |
| `docs/superpowers/plans/2026-12-05-chapter-14-permissions-and-trust.md` | 本计划；实施时逐项勾选并记录真实偏差与验证结果 |
| `pyproject.toml`、`uv.lock`、`.github/workflows/*.yml` | 不改；沿用现有依赖和 Ubuntu／Windows CI 矩阵 |

### 实施偏差与修复记录

- CLI 集成测试发现，只在事件编解码中支持 `permission_checked` 还不够：`SessionTree._CONTENT_KINDS` 也必须注册新 kind，才能把它作为内容节点追加和恢复。因此 `session_tree.py` 从“不改”调整为局部修改。
- 综合场景最初命名为 `tests/scenarios/test_permissions.py`，与既有 `tests/unit/test_permissions.py` 在非 package 测试收集下发生 `import file mismatch`。最终重命名为 `tests/scenarios/test_permission_scenarios.py`，随后全量收集正常。
- 最终 Ruff 检查发现 `Agent` 的权限审计回调触发 B023：闭包直接引用循环变量 `steps`。回调改为以默认关键字参数 `step=steps` 固定当前步骤，随后重跑格式检查、默认全量和离线全量。
- 本机既有 `.pth` GBK 问题仍未修复；测试、Ruff、模块入口和书籍构建均使用显式 `PYTHONPATH` 与 `python -S`。console 入口实测仍因该错误退出，未把模块入口结果冒充为 console 结果。

## Fixed Public Contracts

### 权限值与规则

```python
class PermissionMode(StrEnum):
    READ_ONLY = "read-only"
    SUPERVISED = "supervised"
    AUTONOMOUS = "autonomous"


class ToolAccess(StrEnum):
    READ = "read"
    WRITE = "write"
    SHELL = "shell"


class Decision(StrEnum):
    DENY = "deny"
    ASK = "ask"
    ALLOW = "allow"


@dataclass(frozen=True, slots=True)
class PermissionRule:
    tool: str
    effect: Decision
    command: str | None = None


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    call_id: str
    tool_name: str
    access: ToolAccess
    arguments: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    decision: Decision
    reason: str
```

`PermissionRule.tool` 是非空工具名或 `*`。`command` 只允许用于 `tool="shell"`，匹配时使用原始 `arguments["command"]` 的完整字符串相等，不做 trim、大小写折叠、Shell 分词或正则解释。无 `command` 的规则匹配该工具的全部调用；同时匹配工具级和精确命令规则时仍按 `deny > ask > allow` 汇总。

没有匹配规则时的默认表：

| 模式 | READ | WRITE | SHELL |
| --- | --- | --- | --- |
| read-only | allow | deny | deny |
| supervised | allow | ask | ask |
| autonomous | allow | allow | deny |

`read-only` 的 WRITE／SHELL deny 是最终硬上限。`autonomous` 构造时必须已有 `trusted=True`，并拒绝任何不带 `command` 的 Shell allow 规则；自动允许 Shell 还必须存在匹配的精确 allow，并通过本章保守危险标记检查。

### Approval Service 与授权结果

```python
@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    call_id: str
    tool_name: str
    summary: str


@dataclass(frozen=True, slots=True)
class ApprovalResponse:
    approved: bool
    feedback: str = ""


class ApprovalHandler(Protocol):
    async def request(self, request: ApprovalRequest) -> ApprovalResponse: ...


class PermissionOutcome(StrEnum):
    ALLOWED = "allowed"
    APPROVED = "approved"
    DENIED = "denied"
    REJECTED = "rejected"
    UNAVAILABLE = "approval_unavailable"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Authorization:
    outcome: PermissionOutcome
    reason: str

    @property
    def allowed(self) -> bool:
        return self.outcome in {PermissionOutcome.ALLOWED, PermissionOutcome.APPROVED}


@dataclass(frozen=True, slots=True)
class PermissionAudit:
    call_id: str
    outcome: PermissionOutcome
    reason: str


class ApprovalService:
    def __init__(
        self,
        policy: PermissionPolicy,
        handler: ApprovalHandler | None = None,
    ) -> None: ...

    async def authorize(self, request: PermissionRequest) -> Authorization: ...


class PermissionPolicy:
    def __init__(
        self,
        mode: PermissionMode = PermissionMode.SUPERVISED,
        *,
        rules: Iterable[PermissionRule] = (),
        trusted: bool = False,
    ) -> None: ...

    def evaluate(self, request: PermissionRequest) -> PolicyDecision: ...
```

`ApprovalService` 只对 `ask` 调用 handler。无 handler 时返回 `approval_unavailable`；用户拒绝返回 `rejected`，反馈写入内存授权原因供模型调整；批准返回 `approved`。allow／deny 不调用 handler。审批摘要只包含工具名，以及 Shell 的 command 或文件工具的 path；写入内容、old_text、new_text 和其他参数不进入摘要。

### Registry、审计与事件

```python
@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    parameters: Mapping[str, Any]
    access: ToolAccess


@dataclass(frozen=True, slots=True)
class ToolContext:
    timeout: float
    permission_observer: Callable[[PermissionAudit], None] | None = None


class ToolRegistry:
    def __init__(self, *, approvals: ApprovalService | None = None) -> None: ...

    async def dispatch(self, call: ToolCall, *, context: ToolContext) -> ToolResult: ...


@dataclass(frozen=True, slots=True)
class PermissionChecked(StepEvent):
    call_id: str
    outcome: PermissionOutcome
    reason: str
```

`ToolRegistry` 未注入 approvals 时使用无交互 handler 的 `read-only` 策略，默认失败关闭。所有 ToolDefinition 必须显式声明 access，不给未来扩展提供“忘记标注就自动允许”的默认值。

`dispatch()` 固定执行顺序：

1. 查工具、解析 JSON、检查对象顶层、执行 JSON Schema。
2. 构造 PermissionRequest 并等待 ApprovalService。
3. 审批等待被取消时先审计 `cancelled`，再重新抛出 `asyncio.CancelledError`。
4. 调用 `permission_observer`；observer 失败时不执行 handler。
5. deny／reject／unavailable 分别返回 `permission_denied`／`approval_rejected`／`approval_unavailable` 错误 ToolResult。
6. 只有 allowed／approved 才调用同步或异步 handler，并保持现有 await 与类型检查。

`Agent` 把 PermissionAudit 转为 PermissionChecked，补齐当前 run_id、turn_id、step 和严格递增 sequence。事件编解码新增 `kind="permission_checked"`，payload 仅含 `sequence`、`step`、`call_id`、`outcome`、`reason`。旧文件没有该 kind 时按现有逻辑正常加载。

### 项目规则与 CLI

```python
def load_project_permission_rules(
    workspace: Workspace,
    *,
    trusted: bool,
) -> tuple[PermissionRule, ...]: ...
```

项目文件示例：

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

根对象只允许 `rules`；每条规则只允许 `tool`、`effect`、`command`。`effect` 必须是 `deny`、`ask`、`allow`。文件必须是有界、非符号链接的 UTF-8 普通文件。未受信任时，函数在调用 `Workspace.resolve()` 或读取文件系统之前直接返回 `()`。

CLI 契约：

```text
--permission-mode {read-only,supervised,autonomous}   默认 supervised
--trust-workspace                                  只信任本次 resolved cwd
--allow-write                                      allow write_file + edit_file
--allow-shell                                      allow shell；autonomous 下因不是精确命令而报配置错误
```

`read-only` 与任一旧 allow 参数同时出现时返回配置错误 2，避免给出“参数生效”的错觉。autonomous 未带 `--trust-workspace` 时同样在创建会话和调用模型前返回 2。CLI 仅在 stdin 与 stderr 都是 TTY 时安装 TerminalApprovalHandler；否则 handler 为 None。终端提示和命令／路径摘要只写 stderr，输入 `y` 或 `yes`（忽略大小写与首尾空白）才批准，其余输入、EOF 均为拒绝。

---

## Task 1: 实现纯权限策略与规则优先级

**Files:**
- Create: `src/coding_agent/permissions.py`
- Create: `tests/unit/test_permissions.py`

**Interfaces:**
- Consumes: 现有 `ConfigurationError`，标准库 `enum`、`dataclasses`、`collections.abc`。
- Produces: PermissionMode、ToolAccess、Decision、PermissionRule、PermissionRequest、PolicyDecision、PermissionPolicy；后续任务只通过这些值决策，不读取 CLI Namespace。

- [x] **Step 1: 写模式默认值与规则优先级失败测试**

```python
import pytest

from coding_agent.errors import ConfigurationError
from coding_agent.permissions import (
    Decision,
    PermissionMode,
    PermissionPolicy,
    PermissionRequest,
    PermissionRule,
    ToolAccess,
)


def request(
    access: ToolAccess,
    *,
    tool: str = "write_file",
    command: str | None = None,
) -> PermissionRequest:
    arguments = (
        {"command": command}
        if command is not None
        else {"path": "demo.py"}
    )
    return PermissionRequest(
        call_id="call-1", tool_name=tool, access=access, arguments=arguments
    )


@pytest.mark.parametrize(
    ("mode", "access", "expected"),
    [
        (PermissionMode.READ_ONLY, ToolAccess.READ, Decision.ALLOW),
        (PermissionMode.READ_ONLY, ToolAccess.WRITE, Decision.DENY),
        (PermissionMode.SUPERVISED, ToolAccess.WRITE, Decision.ASK),
        (PermissionMode.SUPERVISED, ToolAccess.SHELL, Decision.ASK),
        (PermissionMode.AUTONOMOUS, ToolAccess.WRITE, Decision.ALLOW),
        (PermissionMode.AUTONOMOUS, ToolAccess.SHELL, Decision.DENY),
    ],
)
def test_mode_defaults(mode, access, expected) -> None:
    policy = PermissionPolicy(
        mode, trusted=mode is PermissionMode.AUTONOMOUS
    )
    assert policy.evaluate(request(access, tool="shell" if access is ToolAccess.SHELL else "write_file")).decision is expected


def test_deny_outranks_ask_and_allow_regardless_of_rule_order() -> None:
    policy = PermissionPolicy(
        rules=(
            PermissionRule(tool="write_file", effect=Decision.ALLOW),
            PermissionRule(tool="*", effect=Decision.DENY),
            PermissionRule(tool="write_file", effect=Decision.ASK),
        )
    )
    result = policy.evaluate(request(ToolAccess.WRITE))
    assert result.decision is Decision.DENY
    assert result.reason == "rule:deny"


def test_read_only_cannot_be_elevated_by_allow_rule() -> None:
    policy = PermissionPolicy(
        PermissionMode.READ_ONLY,
        rules=(PermissionRule(tool="write_file", effect=Decision.ALLOW),),
    )
    assert policy.evaluate(request(ToolAccess.WRITE)).decision is Decision.DENY
```

- [ ] **Step 2: 运行测试并确认 RED**

Run: `uv run pytest tests/unit/test_permissions.py -q`
Expected: 收集或导入失败，因为 `coding_agent.permissions` 尚不存在；不得通过跳过测试消除失败。

- [x] **Step 3: 实现值对象、校验和默认策略**

```python
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from coding_agent.errors import ConfigurationError


class PermissionMode(StrEnum):
    READ_ONLY = "read-only"
    SUPERVISED = "supervised"
    AUTONOMOUS = "autonomous"


class ToolAccess(StrEnum):
    READ = "read"
    WRITE = "write"
    SHELL = "shell"


class Decision(StrEnum):
    DENY = "deny"
    ASK = "ask"
    ALLOW = "allow"


@dataclass(frozen=True, slots=True)
class PermissionRule:
    tool: str
    effect: Decision
    command: str | None = None

    def __post_init__(self) -> None:
        if not self.tool.strip():
            raise ValueError("权限规则 tool 不能为空")
        if self.command is not None:
            if self.tool != "shell":
                raise ValueError("command 只允许用于 shell 规则")
            if not self.command.strip():
                raise ValueError("shell 规则 command 不能为空")

    def matches(self, request: PermissionRequest) -> bool:
        if self.tool not in {"*", request.tool_name}:
            return False
        return self.command is None or request.arguments.get("command") == self.command


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    call_id: str
    tool_name: str
    access: ToolAccess
    arguments: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    decision: Decision
    reason: str


class PermissionPolicy:
    def __init__(
        self,
        mode: PermissionMode = PermissionMode.SUPERVISED,
        *,
        rules: Iterable[PermissionRule] = (),
        trusted: bool = False,
    ) -> None:
        self._mode = PermissionMode(mode)
        self._rules = tuple(rules)
        if self._mode is PermissionMode.AUTONOMOUS:
            if not trusted:
                raise ConfigurationError("autonomous 需要显式信任当前工作区")
            if any(
                rule.effect is Decision.ALLOW
                and rule.tool in {"*", "shell"}
                and rule.command is None
                for rule in self._rules
            ):
                raise ConfigurationError(
                    "autonomous 的 Shell allow 必须限定精确 command；tool='*' 不允许隐式放开 Shell"
                )

    def evaluate(self, request: PermissionRequest) -> PolicyDecision:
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
        if self._mode is PermissionMode.READ_ONLY and request.access is not ToolAccess.READ:
            return PolicyDecision(Decision.DENY, "mode:read-only")
        if (
            self._mode is PermissionMode.AUTONOMOUS
            and request.access is ToolAccess.SHELL
            and decision is Decision.ALLOW
        ):
            exact_allow = any(
                rule.effect is Decision.ALLOW and rule.command is not None
                for rule in matching
            )
            if not exact_allow or _has_dangerous_marker(str(request.arguments["command"])):
                return PolicyDecision(Decision.DENY, "autonomous:shell-not-explicitly-safe")
        return PolicyDecision(decision, reason)

    def _default(self, access: ToolAccess) -> Decision:
        if self._mode is PermissionMode.READ_ONLY:
            return Decision.ALLOW if access is ToolAccess.READ else Decision.DENY
        if self._mode is PermissionMode.SUPERVISED:
            return Decision.ALLOW if access is ToolAccess.READ else Decision.ASK
        if access is ToolAccess.SHELL:
            return Decision.DENY
        return Decision.ALLOW
```

- [x] **Step 4: 实现保守危险标记并补测试**

实现只负责拒绝明显危险形式，不承担 Shell 安全解析：

```python
_DANGEROUS_MARKERS = (
    "rm -rf",
    "sudo ",
    "remove-item",
    "git reset --hard",
    "git clean",
    "mkfs",
    "shutdown",
    "reboot",
    "format ",
)


def _has_dangerous_marker(command: str) -> bool:
    normalized = " ".join(command.casefold().split())
    return any(marker in normalized for marker in _DANGEROUS_MARKERS)
```

新增测试：精确 `python -m pytest -q` 可 allow；大小写或空白不同的命令因不相等而 deny；`git reset --hard` 即使有精确 allow 也 deny；无 command 的 `tool="shell"` allow 与 `tool="*"` allow 都在 autonomous 构造时抛 ConfigurationError；未信任 autonomous 抛 ConfigurationError；非 Shell 规则携带 command 时抛 ValueError。

- [x] **Step 5: 运行策略测试**

Run: `uv run pytest tests/unit/test_permissions.py -q`
Expected: 全部通过，无网络、真实模型或文件写入。

- [ ] **Step 6: 可选提交检查点**

只有用户另行明确授权 commit 后才执行：

```bash
git add src/coding_agent/permissions.py tests/unit/test_permissions.py
git commit -m "Add permission policy decisions"
```

---

## Task 2: 实现 Approval Service 与无界面失败关闭

**Files:**
- Modify: `src/coding_agent/permissions.py`
- Modify: `tests/unit/test_permissions.py`

**Interfaces:**
- Consumes: Task 1 的 PermissionPolicy.evaluate 与 PermissionRequest。
- Produces: ApprovalRequest、ApprovalResponse、ApprovalHandler、PermissionOutcome、Authorization、PermissionAudit、ApprovalService.authorize。

- [x] **Step 1: 写审批调用、拒绝和无界面测试**

```python
import asyncio

from coding_agent.permissions import (
    ApprovalResponse,
    ApprovalService,
    PermissionOutcome,
)


class RecordingHandler:
    def __init__(self, approved: bool) -> None:
        self.approved = approved
        self.requests = []

    async def request(self, request):
        self.requests.append(request)
        return ApprovalResponse(approved=self.approved, feedback="请换一种方案")


def test_only_ask_calls_handler_and_rejection_is_structured() -> None:
    async def scenario() -> None:
        handler = RecordingHandler(approved=False)
        service = ApprovalService(
            PermissionPolicy(
                rules=(PermissionRule(tool="write_file", effect=Decision.ALLOW),)
            ),
            handler,
        )
        allowed = await service.authorize(request(ToolAccess.WRITE))
        assert allowed.outcome is PermissionOutcome.ALLOWED
        assert handler.requests == []

        asking = ApprovalService(PermissionPolicy(), handler)
        rejected = await asking.authorize(request(ToolAccess.WRITE))
        assert rejected.outcome is PermissionOutcome.REJECTED
        assert rejected.allowed is False
        assert rejected.reason == "请换一种方案"
        assert handler.requests[0].summary == "write_file: demo.py"

    asyncio.run(scenario())


def test_ask_without_handler_fails_closed() -> None:
    async def scenario() -> None:
        service = ApprovalService(PermissionPolicy())
        result = await service.authorize(request(ToolAccess.WRITE))
        assert result.outcome is PermissionOutcome.UNAVAILABLE
        assert result.allowed is False

    asyncio.run(scenario())
```

- [ ] **Step 2: 运行测试并确认 RED**

Run: `uv run pytest tests/unit/test_permissions.py -q`
Expected: 因 ApprovalService、PermissionOutcome 等尚不存在而失败。

- [x] **Step 3: 实现审批协议与协调服务**

```python
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    call_id: str
    tool_name: str
    summary: str


@dataclass(frozen=True, slots=True)
class ApprovalResponse:
    approved: bool
    feedback: str = ""


class ApprovalHandler(Protocol):
    async def request(self, request: ApprovalRequest) -> ApprovalResponse: ...


class PermissionOutcome(StrEnum):
    ALLOWED = "allowed"
    APPROVED = "approved"
    DENIED = "denied"
    REJECTED = "rejected"
    UNAVAILABLE = "approval_unavailable"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Authorization:
    outcome: PermissionOutcome
    reason: str

    @property
    def allowed(self) -> bool:
        return self.outcome in {PermissionOutcome.ALLOWED, PermissionOutcome.APPROVED}


@dataclass(frozen=True, slots=True)
class PermissionAudit:
    call_id: str
    outcome: PermissionOutcome
    reason: str


def _summary(request: PermissionRequest) -> str:
    if request.access is ToolAccess.SHELL:
        return f"{request.tool_name}: {request.arguments['command']}"
    path = request.arguments.get("path")
    return request.tool_name if path is None else f"{request.tool_name}: {path}"


class ApprovalService:
    def __init__(
        self,
        policy: PermissionPolicy,
        handler: ApprovalHandler | None = None,
    ) -> None:
        self._policy = policy
        self._handler = handler

    async def authorize(self, request: PermissionRequest) -> Authorization:
        selected = self._policy.evaluate(request)
        if selected.decision is Decision.ALLOW:
            return Authorization(PermissionOutcome.ALLOWED, selected.reason)
        if selected.decision is Decision.DENY:
            return Authorization(PermissionOutcome.DENIED, selected.reason)
        if self._handler is None:
            return Authorization(
                PermissionOutcome.UNAVAILABLE, "当前没有可用审批界面"
            )
        response = await self._handler.request(
            ApprovalRequest(
                call_id=request.call_id,
                tool_name=request.tool_name,
                summary=_summary(request),
            )
        )
        if response.approved:
            return Authorization(PermissionOutcome.APPROVED, "用户批准本次调用")
        return Authorization(
            PermissionOutcome.REJECTED,
            response.feedback.strip() or "用户拒绝本次调用",
        )
```

- [x] **Step 4: 验证摘要边界与审批通过**

新增测试断言：write_file 的 content、edit_file 的 old_text／new_text 不出现在 ApprovalRequest.summary；Shell 摘要包含完整 command；批准时 outcome 为 APPROVED 且 allowed=True。不得把完整参数 Mapping 放进 ApprovalRequest。

Run: `uv run pytest tests/unit/test_permissions.py -q`
Expected: 全部通过。

- [ ] **Step 5: 可选提交检查点**

只有用户另行明确授权 commit 后才执行：

```bash
git add src/coding_agent/permissions.py tests/unit/test_permissions.py
git commit -m "Add injectable approval service"
```

---

## Task 3: 把统一授权接入 ToolRegistry

**Files:**
- Modify: `src/coding_agent/tools.py`
- Modify: `src/coding_agent/file_tools.py`
- Modify: `src/coding_agent/completion.py`
- Modify: `src/coding_agent/cli.py`
- Modify: `tests/unit/test_tools.py`
- Modify: `tests/unit/test_file_tools.py`
- Modify: `tests/unit/test_completion.py`
- Modify: `tests/unit/test_model.py`
- Modify: `tests/unit/test_agent.py`

**Interfaces:**
- Consumes: ApprovalService.authorize、PermissionAudit、ToolAccess。
- Produces: 带 access 的 ToolDefinition、带 permission_observer 的 ToolContext、统一授权后的 dispatch；Agent 后续只消费 observer。

- [x] **Step 1: 写拒绝先于 handler 的失败测试**

```python
def test_permission_denial_never_runs_handler() -> None:
    registry = ToolRegistry()
    calls = []
    audits = []
    registry.register(
        ToolDefinition(
            name="shell",
            description="Run a command",
            access=ToolAccess.SHELL,
            parameters={
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
                "additionalProperties": False,
            },
        ),
        lambda arguments, context: calls.append(arguments) or ToolResult("unexpected"),
    )

    result = asyncio.run(
        registry.dispatch(
            ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
            context=ToolContext(timeout=5.0, permission_observer=audits.append),
        )
    )

    assert result.is_error is True
    assert json.loads(result.content)["error"]["type"] == "permission_denied"
    assert calls == []
    assert [audit.outcome for audit in audits] == [PermissionOutcome.DENIED]
```

另写参数无效时既不调用审批也不调用 handler 的回归测试，确保权限检查没有抢在 JSON Schema 前面。

- [ ] **Step 2: 运行目标测试并确认 RED**

Run: `uv run pytest tests/unit/test_tools.py -q`
Expected: 新测试因 access／observer 或默认授权行为缺失而失败；旧测试可因签名迁移同时失败，记录真实原因。

- [x] **Step 3: 修改 Registry 调度顺序**

```python
import asyncio
from collections.abc import Callable

from coding_agent.permissions import (
    ApprovalService,
    PermissionAudit,
    PermissionMode,
    PermissionOutcome,
    PermissionPolicy,
    PermissionRequest,
    ToolAccess,
)


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    parameters: Mapping[str, Any]
    access: ToolAccess


@dataclass(frozen=True, slots=True)
class ToolContext:
    timeout: float
    permission_observer: Callable[[PermissionAudit], None] | None = None

    def __post_init__(self) -> None:
        if self.timeout <= 0:
            raise ValueError("工具 timeout 必须大于 0")


class ToolRegistry:
    def __init__(self, *, approvals: ApprovalService | None = None) -> None:
        self._definitions = {}
        self._handlers = {}
        self._validators = {}
        self._approvals = approvals or ApprovalService(
            PermissionPolicy(mode=PermissionMode.READ_ONLY)
        )

    async def dispatch(self, call: ToolCall, *, context: ToolContext) -> ToolResult:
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

        try:
            authorization = await self._approvals.authorize(
                PermissionRequest(
                    call_id=call.id,
                    tool_name=call.name,
                    access=definition.access,
                    arguments=arguments,
                )
            )
        except asyncio.CancelledError:
            if context.permission_observer is not None:
                context.permission_observer(
                    PermissionAudit(
                        call_id=call.id,
                        outcome=PermissionOutcome.CANCELLED,
                        reason="审批等待已取消",
                    )
                )
            raise
        if context.permission_observer is not None:
            context.permission_observer(
                PermissionAudit(
                    call_id=call.id,
                    outcome=authorization.outcome,
                    reason=authorization.reason,
                )
            )
        if not authorization.allowed:
            error_type = {
                PermissionOutcome.DENIED: "permission_denied",
                PermissionOutcome.REJECTED: "approval_rejected",
                PermissionOutcome.UNAVAILABLE: "approval_unavailable",
            }[authorization.outcome]
            return self._error(error_type, authorization.reason)

        result = self._handlers[call.name](arguments, context)
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, ToolResult):
            raise TypeError("工具 handler 必须返回 ToolResult 或 awaitable ToolResult")
        return result
```

- [x] **Step 4: 给所有内置工具声明访问类别并始终注册文件工具**

- `list_files`、`read_file`、`search_text`、`finish`：`ToolAccess.READ`。
- `write_file`、`edit_file`：`ToolAccess.WRITE`。
- `shell`：`ToolAccess.SHELL`。
- 删除 `register_file_tools()` 的 `allow_write` 参数和提前 return，五个文件工具始终注册。
- `cli.build_tools()` 改为接收 `approvals: ApprovalService`，创建 `ToolRegistry(approvals=approvals)`，始终注册 shell 与 finish；具体 CLI 组装在 Task 6 完成。

测试中的自定义 ToolDefinition 全部显式补 access。需要执行 WRITE／SHELL 替身的单元测试使用：

```python
def allow_tool(tool: str) -> ApprovalService:
    return ApprovalService(
        PermissionPolicy(
            rules=(PermissionRule(tool=tool, effect=Decision.ALLOW),)
        )
    )
```

不得通过在测试里删除权限断言或把生产默认值改成 allow-all 来恢复旧结果。

- [x] **Step 5: 验证批准、拒绝、无界面和取消**

增加异步审批 handler 阻塞测试：启动 dispatch，等待 handler 被调用，取消 task，断言唯一审计为 CANCELLED、工具 handler 未开始、CancelledError 向上传播。另验证 REJECTED 与 UNAVAILABLE 的错误类型，以及 observer 抛错时工具 handler 不执行。

Run: `uv run pytest tests/unit/test_tools.py tests/unit/test_file_tools.py tests/unit/test_completion.py tests/unit/test_model.py tests/unit/test_agent.py -q`
Expected: 目标测试全部通过；若 Agent 的 CLI 组装测试因 Task 6 尚未完成而失败，只在该步骤运行不含 CLI 的测试，并在 Task 6 后补跑完整集合。

- [ ] **Step 6: 可选提交检查点**

只有用户另行明确授权 commit 后才执行：

```bash
git add src/coding_agent/tools.py src/coding_agent/file_tools.py src/coding_agent/completion.py src/coding_agent/cli.py tests/unit/test_tools.py tests/unit/test_file_tools.py tests/unit/test_completion.py tests/unit/test_model.py tests/unit/test_agent.py
git commit -m "Authorize every tool before execution"
```

---

## Task 4: 持久化 PermissionChecked 并接入 Agent

**Files:**
- Modify: `src/coding_agent/events.py`
- Modify: `src/coding_agent/agent.py`
- Modify: `src/coding_agent/session_records.py`
- Modify: `tests/unit/test_events.py`
- Modify: `tests/unit/test_session_records.py`
- Modify: `tests/unit/test_sessions.py`
- Modify: `tests/unit/test_agent.py`

**Interfaces:**
- Consumes: ToolContext.permission_observer、PermissionAudit。
- Produces: PermissionChecked 事件、`permission_checked` JSONL kind、Agent 内带 Run／Turn／Step 的审计发布。

- [x] **Step 1: 写事件顺序和旧会话兼容测试**

```python
def test_permission_checked_round_trip() -> None:
    event = PermissionChecked(
        run_id="run-1",
        turn_id="turn-1",
        sequence=3,
        step=1,
        call_id="call-1",
        outcome=PermissionOutcome.REJECTED,
        reason="用户拒绝本次调用",
    )
    kind, payload = event_to_payload(event)
    assert kind == "permission_checked"
    assert payload == {
        "sequence": 3,
        "step": 1,
        "call_id": "call-1",
        "outcome": "rejected",
        "reason": "用户拒绝本次调用",
    }
    assert event_from_record(make_record(kind=kind, payload=payload)) == event
```

使用现有 `make_record` 测试辅助函数；若该辅助函数要求 run／turn，沿用其固定值。新增 Agent 测试：Fake Model 首次请求写文件、内存审批拒绝、下一次返回最终文本；断言顺序为 ToolCallStarted、PermissionChecked(REJECTED)、ToolResultReceived，且写入 handler 未调用。审批中取消时断言 PermissionChecked(CANCELLED) 在 RunCancelled 前，不存在 ToolResultReceived。

- [ ] **Step 2: 运行测试并确认 RED**

Run: `uv run pytest tests/unit/test_events.py tests/unit/test_session_records.py tests/unit/test_sessions.py tests/unit/test_agent.py -q`
Expected: PermissionChecked 或 `permission_checked` 尚未支持而失败。

- [x] **Step 3: 实现事件、编解码和 Agent 审计桥**

```python
@dataclass(frozen=True, slots=True)
class PermissionChecked(StepEvent):
    call_id: str
    outcome: PermissionOutcome
    reason: str

    def __post_init__(self) -> None:
        StepEvent.__post_init__(self)
        if not self.call_id.strip():
            raise ValueError("权限事件 call_id 不能为空")
        if not self.reason.strip():
            raise ValueError("权限事件 reason 不能为空")
```

把 PermissionChecked 加入 AgentEvent。`event_to_payload()` 写入固定字段，`event_from_record()` 通过 `PermissionOutcome(payload["outcome"])` 严格恢复；未知 outcome、缺失 call_id、空 reason 和非法 step 继续转成 SessionFormatError。把 `permission_checked` 加入已知事件集合，FORMAT_VERSION 不变。

在 `Agent.run()` 的工具循环中创建：

```python
def observe_permission(audit: PermissionAudit) -> None:
    publish(
        PermissionChecked(
            run_id=run_id,
            turn_id=turn_id,
            sequence=next_sequence(),
            step=steps,
            call_id=audit.call_id,
            outcome=audit.outcome,
            reason=audit.reason,
        )
    )
```

将该函数传给当前 ToolContext。不要修改 finish、step_failed、consecutive_errors 或最终返回逻辑；权限错误仍通过现有 ToolResult.is_error 参与恢复与连续错误限制。

- [x] **Step 4: 验证恢复与事件回归**

Run: `uv run pytest tests/unit/test_events.py tests/unit/test_session_records.py tests/unit/test_sessions.py tests/unit/test_agent.py tests/scenarios/test_session_resume.py -q`
Expected: 全部通过；旧第 12–13 章记录、活动路径、fork／switch 和进程恢复不回归。

- [ ] **Step 5: 可选提交检查点**

只有用户另行明确授权 commit 后才执行：

```bash
git add src/coding_agent/events.py src/coding_agent/agent.py src/coding_agent/session_records.py tests/unit/test_events.py tests/unit/test_session_records.py tests/unit/test_sessions.py tests/unit/test_agent.py tests/scenarios/test_session_resume.py
git commit -m "Persist permission audit events"
```

---

## Task 5: 实现仅受信任时读取的项目权限文件

**Files:**
- Create: `src/coding_agent/project_permissions.py`
- Create: `tests/unit/test_project_permissions.py`

**Interfaces:**
- Consumes: Workspace.resolve、PermissionRule、Decision、ConfigurationError。
- Produces: `load_project_permission_rules(workspace: Workspace, *, trusted: bool) -> tuple[PermissionRule, ...]`。

- [x] **Step 1: 写未信任不读取与受信任解析测试**

```python
import pytest

from coding_agent.errors import ConfigurationError
from coding_agent.project_permissions import load_project_permission_rules
from coding_agent.workspace import Workspace


def test_untrusted_project_file_is_not_resolved_or_read(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace(tmp_path)

    def forbidden_resolve(path: str):
        raise AssertionError("不受信任项目不得解析权限文件")

    monkeypatch.setattr(workspace, "resolve", forbidden_resolve)
    assert load_project_permission_rules(workspace, trusted=False) == ()


def test_trusted_project_loads_exact_rules(tmp_path) -> None:
    config = tmp_path / ".coding-agent" / "permissions.toml"
    config.parent.mkdir()
    config.write_text(
        """
[[rules]]
tool = "shell"
effect = "allow"
command = "python -m pytest -q"

[[rules]]
tool = "write_file"
effect = "ask"
""".strip(),
        encoding="utf-8",
    )
    rules = load_project_permission_rules(Workspace(tmp_path), trusted=True)
    assert [(rule.tool, rule.effect.value, rule.command) for rule in rules] == [
        ("shell", "allow", "python -m pytest -q"),
        ("write_file", "ask", None),
    ]


def test_invalid_trusted_config_fails_closed(tmp_path) -> None:
    config = tmp_path / ".coding-agent" / "permissions.toml"
    config.parent.mkdir()
    config.write_text('[[rules]]\ntool = "shell"\neffect = "yes"\n', encoding="utf-8")
    with pytest.raises(ConfigurationError, match="permissions.toml"):
        load_project_permission_rules(Workspace(tmp_path), trusted=True)
```

- [ ] **Step 2: 运行测试并确认 RED**

Run: `uv run pytest tests/unit/test_project_permissions.py -q`
Expected: 模块不存在而失败。

- [x] **Step 3: 实现严格、有界的 TOML 加载器**

```python
import tomllib

from coding_agent.errors import ConfigurationError
from coding_agent.permissions import Decision, PermissionRule
from coding_agent.workspace import Workspace, WorkspaceError

_PROJECT_FILE = ".coding-agent/permissions.toml"
_MAX_CONFIG_BYTES = 64 * 1024


def load_project_permission_rules(
    workspace: Workspace,
    *,
    trusted: bool,
) -> tuple[PermissionRule, ...]:
    if not trusted:
        return ()
    try:
        root = workspace.resolve(".")
        candidate = root / ".coding-agent" / "permissions.toml"
        path = workspace.resolve(_PROJECT_FILE)
    except WorkspaceError as exc:
        raise ConfigurationError(f"无法解析项目权限文件: {_PROJECT_FILE}") from exc
    try:
        # resolve() 会跟随最终符号链接，因此必须先检查未解析的候选路径。
        if candidate.is_symlink():
            raise ConfigurationError("项目权限文件不能是符号链接")
        if not path.exists():
            return ()
        if not path.is_file():
            raise ConfigurationError("项目权限路径不是普通文件")
        with path.open("rb") as stream:
            data = stream.read(_MAX_CONFIG_BYTES + 1)
    except OSError as exc:
        raise ConfigurationError(f"无法读取项目权限文件: {_PROJECT_FILE}") from exc
    if len(data) > _MAX_CONFIG_BYTES:
        raise ConfigurationError("项目权限文件超过 65536 字节")
    try:
        raw = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigurationError(f"项目权限文件无效: {_PROJECT_FILE}") from exc
    if set(raw) != {"rules"} or not isinstance(raw["rules"], list):
        raise ConfigurationError("项目权限文件只能包含 rules 数组")
    rules = []
    for item in raw["rules"]:
        if not isinstance(item, dict) or not {"tool", "effect"} <= set(item):
            raise ConfigurationError("项目权限规则必须包含 tool 和 effect")
        if set(item) - {"tool", "effect", "command"}:
            raise ConfigurationError("项目权限规则包含未知字段")
        if not isinstance(item["tool"], str) or not isinstance(item["effect"], str):
            raise ConfigurationError("项目权限规则 tool 和 effect 必须是字符串")
        if "command" in item and not isinstance(item["command"], str):
            raise ConfigurationError("Shell 规则 command 必须是字符串")
        try:
            rules.append(
                PermissionRule(
                    tool=item["tool"],
                    effect=Decision(item["effect"]),
                    command=item.get("command"),
                )
            )
        except ValueError as exc:
            raise ConfigurationError(f"项目权限规则无效: {exc}") from exc
    return tuple(rules)
```

错误信息只包含固定项目文件名和失败类别，不回显文件内容、API Key 或完整规则值。`candidate.is_symlink()` 必须在最终路径解析前检查；随后仍须通过 `Workspace.resolve()` 验证真实路径没有逃逸工作区。

- [x] **Step 4: 覆盖边界并运行**

新增测试：缺失文件返回空元组；未知根字段、未知规则字段、非列表 rules、非字符串字段、非 Shell command、空 command、无效 UTF-8、超过 65,536 字节均抛 ConfigurationError。符号链接测试沿用仓库现有权限 skip 规则，不支持创建链接时记录实际跳过；用 monkeypatch 模拟 `is_symlink()` 的单元路径仍必须验证拒绝逻辑。

Run: `uv run pytest tests/unit/test_project_permissions.py -q`
Expected: 全部通过或仅发生既有 Windows 符号链接权限跳过；记录实际数量。

- [ ] **Step 5: 可选提交检查点**

只有用户另行明确授权 commit 后才执行：

```bash
git add src/coding_agent/project_permissions.py tests/unit/test_project_permissions.py
git commit -m "Gate project permission files on trust"
```

---

## Task 6: 接入 CLI 模式、旧参数与终端审批

**Files:**
- Modify: `src/coding_agent/cli.py`
- Modify: `tests/unit/test_cli.py`

**Interfaces:**
- Consumes: PermissionPolicy、ApprovalService、load_project_permission_rules、始终注册内置工具的 build_tools。
- Produces: 四种新／旧参数的明确组合规则、TerminalApprovalHandler、非交互失败关闭和不变的 stdout。

- [x] **Step 1: 写 CLI 参数和工具可见性失败测试**

```python
def test_all_builtin_tools_are_visible_under_read_only(tmp_path) -> None:
    approvals = ApprovalService(PermissionPolicy(PermissionMode.READ_ONLY))
    registry = cli.build_tools(
        executor=ShellExecutor(workspace=tmp_path),
        workspace=Workspace(tmp_path),
        approvals=approvals,
    )
    assert [tool.name for tool in registry.definitions] == [
        "list_files",
        "read_file",
        "search_text",
        "write_file",
        "edit_file",
        "shell",
        "finish",
    ]


def test_autonomous_requires_current_invocation_trust(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    set_model_environment(monkeypatch)
    exit_code = cli.main(["--prompt", "修改代码", "--permission-mode", "autonomous"])
    assert exit_code == 2
    assert "信任" in capsys.readouterr().err


def test_read_only_rejects_conflicting_legacy_allow_flags(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    set_model_environment(monkeypatch)
    exit_code = cli.main(
        ["--prompt", "修改代码", "--permission-mode", "read-only", "--allow-write"]
    )
    assert exit_code == 2
    assert "read-only" in capsys.readouterr().err
```

- [ ] **Step 2: 运行 CLI 测试并确认 RED**

Run: `uv run pytest tests/unit/test_cli.py -q`
Expected: 新参数和始终注册契约尚未实现而失败；记录旧工具可见性测试的迁移原因，不删除安全断言。

- [x] **Step 3: 实现终端审批与参数组装**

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

该 handler 在 async 方法中直接执行一次终端 input，不使用会遗留后台线程的 `asyncio.to_thread()`。它只服务当前单次 CLI；并发 REPL 的输入队列留到第 17 章。Core 和 permissions.py 不导入 input、print、sys.stdin 或 sys.stderr。

在 `_run()` 中按以下顺序组装：

```python
root = Path.cwd().resolve()
workspace = Workspace(root)
trusted = bool(args.trust_workspace)
rules = list(load_project_permission_rules(workspace, trusted=trusted))
if args.allow_write:
    rules.extend(
        PermissionRule(tool=name, effect=Decision.ALLOW)
        for name in ("write_file", "edit_file")
    )
if args.allow_shell:
    rules.append(PermissionRule(tool="shell", effect=Decision.ALLOW))
if args.permission_mode == PermissionMode.READ_ONLY and (
    args.allow_write or args.allow_shell
):
    raise ConfigurationError("read-only 不能与 --allow-write 或 --allow-shell 同用")
policy = PermissionPolicy(
    PermissionMode(args.permission_mode),
    rules=tuple(rules),
    trusted=trusted,
)
handler = (
    TerminalApprovalHandler()
    if sys.stdin.isatty() and sys.stderr.isatty()
    else None
)
approvals = ApprovalService(policy, handler)
executor = ShellExecutor(workspace=root)
tools = build_tools(executor=executor, workspace=workspace, approvals=approvals)
```

策略和项目配置必须在创建 SessionWriter 与调用模型之前完成校验。后续会话创建、HTTP Client、Agent 和 `with session` 生命周期沿用现有代码。

- [x] **Step 4: 验证终端输出与旧授权参数**

用 monkeypatch 替换 TerminalApprovalHandler 或审批 handler，不依赖真实键盘。覆盖：

- 默认模式为 supervised，旧 `--allow-write` 只给两个写工具 allow，不给 shell allow。
- 旧 `--allow-shell` 只给 shell allow；finish 仍为 read，命令证据规则不变。
- autonomous 与 `--allow-shell` 组合在 PermissionPolicy 构造时返回配置错误 2。
- 非 TTY 的 ask 返回 approval_unavailable，不调用 input，不执行工具。
- 终端批准和拒绝提示只出现在 stderr；最终成功 stdout 仍只有 answer。
- `--resume`／`--fork`／`--switch` 与权限参数可独立组合，信任仍只按当前 cwd 计算。

Run: `uv run pytest tests/unit/test_cli.py tests/unit/test_tools.py tests/unit/test_agent.py -q`
Expected: 全部通过。

- [ ] **Step 5: 可选提交检查点**

只有用户另行明确授权 commit 后才执行：

```bash
git add src/coding_agent/cli.py tests/unit/test_cli.py
git commit -m "Add permission modes and terminal approval"
```

---

## Task 7: 完成离线综合权限场景

**Files:**
- Create: `tests/scenarios/test_permission_scenarios.py`
- Modify: `tests/unit/test_agent.py`（仅在综合场景需要补充 Fake Model 辅助时）

**Interfaces:**
- Consumes: 真实 Agent、ToolRegistry、Workspace、Fake Model、异步 ApprovalHandler、临时 CODING_AGENT_DATA_DIR。
- Produces: 可重复执行的批准、拒绝、非交互、autonomous exact-command 和不受信任项目场景证据。

- [x] **Step 1: 写用户拒绝后文件不变的综合场景**

```python
def test_supervised_rejection_preserves_workspace_and_recovers(tmp_path) -> None:
    async def scenario() -> None:
        target = tmp_path / "note.txt"
        model = ScriptedModel(
            [
                ModelResponse(
                    content="",
                    model="fake",
                    tool_calls=(
                        ToolCall(
                            id="write-1",
                            name="write_file",
                            arguments=json.dumps(
                                {"path": "note.txt", "content": "不应写入"}
                            ),
                        ),
                    ),
                ),
                ModelResponse(content="用户拒绝后停止修改", model="fake"),
            ]
        )
        handler = StaticApprovalHandler(approved=False)
        approvals = ApprovalService(PermissionPolicy(), handler)
        registry = ToolRegistry(approvals=approvals)
        register_file_tools(registry, Workspace(tmp_path))
        events = EventDispatcher()
        observed = []
        events.subscribe(observed.append)
        result = await Agent(
            model=model,
            tools=registry,
            environment="test",
            config=AgentConfig(model="fake"),
            events=events,
        ).run("创建 note.txt")

        assert result.answer == "用户拒绝后停止修改"
        assert not target.exists()
        assert [type(event) for event in observed].count(PermissionChecked) == 1
        assert observed[-1].answer == result.answer

    asyncio.run(scenario())
```

`ScriptedModel` 与 `StaticApprovalHandler` 必须在该测试文件中完整定义：前者按顺序弹出响应并记录 ModelRequest，后者记录 ApprovalRequest 并返回固定 ApprovalResponse；不要引用不存在的测试辅助模块。

- [x] **Step 2: 运行场景并确认其能区分真实行为**

Run: `uv run pytest tests/scenarios/test_permission_scenarios.py -q`
Expected: 若实现正确则通过；为确认测试不是空断言，临时把 StaticApprovalHandler 的默认响应改为批准时，应观察到目标文件被创建或测试因预期不变而失败。随后立即恢复测试代码，不保留故障注入。

- [x] **Step 3: 补齐其余综合场景**

在同文件完整实现并运行：

1. **supervised 批准**：完整读取已有文件后批准 edit_file，文件发生精确变化；第二次相同任务若再次 ask，必须再次调用 handler，证明本章没有隐式 session allow 缓存。
2. **非交互失败关闭**：ApprovalService 不安装 handler，write_file 与 shell 均返回 approval_unavailable，Stub Executor 的 execute 计数为 0，工作区字节不变。
3. **autonomous 精确命令**：临时项目权限文件只允许 `python -m pytest -q`；Fake Model 调用该完全相等命令时 Stub Executor 执行一次，改写为 `python -m pytest` 时拒绝且计数不增加。
4. **autonomous 危险命令**：即使项目精确 allow `git reset --hard`，仍返回 permission_denied，Executor 计数为 0。
5. **不受信任项目**：权限文件包含语法错误时，read-only 或 supervised 仍能执行 read_file；用 Workspace.resolve 的 monkeypatch 证明项目配置路径没有被读取。
6. **会话审计恢复**：带临时 JsonlSessionStore 的批准／拒绝场景关闭 Writer 后重新加载，PermissionChecked 位于对应 ToolCallStarted 之后；旧线性会话和第 13 章分支场景保持兼容。

- [x] **Step 4: 运行完整离线回归**

Run: `uv run pytest -m "not live"`
Expected: 全部离线测试通过，真实模型测试被取消选择；记录实际通过、跳过和取消选择数量，不预先写死新增后的总数。

- [ ] **Step 5: 可选提交检查点**

只有用户另行明确授权 commit 后才执行：

```bash
git add tests/scenarios/test_permission_scenarios.py tests/unit/test_agent.py
git commit -m "Verify permission and trust scenarios"
```

---

## Task 8: 编写第 14 章正文、配图与导航

**Files:**
- Create: `book/core/14-permissions-and-trust.md`
- Create: `book/assets/images/chapter-14/permission-decision-flow.svg`
- Create: `book/assets/images/chapter-14/workspace-trust-boundary.svg`
- Modify: `book/index.md`
- Modify: `book/roadmap.md`
- Modify: `zensical.toml`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/plans/2026-12-05-chapter-14-permissions-and-trust.md`

**Interfaces:**
- Consumes: Task 1–7 的最终源码和真实测试输出。
- Produces: 与实现一致的第 14 章、两张原创 SVG、导航和项目状态记录。

- [x] **Step 1: 按技术书籍结构写正文**

正文至少包含：

1. **学习目标**：统一执行前权限、规则优先级、三种模式、Approval Service、审计事件和本次工作区信任。
2. **故障演示**：旧实现只因工具未注册而“安全”；直接获得 Registry 后没有统一授权点，无法表达逐次审批和 deny 优先。
3. **原理一：能力可见不等于允许执行**：模型可以看见 write/shell Schema，但 dispatch 必须在 handler 前拒绝。
4. **原理二：`deny > ask > allow`**：用同一 Shell 命令同时匹配 allow、ask、deny 的例子计算结果；说明模式默认值只在没有匹配规则时使用。
5. **原理三：信任是配置加载边界**：不受信任项目连权限文件都不读取；`--trust-workspace` 不持久化、不传递给其他 cwd。
6. **实现**：权限值、ApprovalService、Registry 顺序、PermissionChecked、TOML 读取、CLI 组装和 TerminalApprovalHandler，代码从最终文件复制。
7. **测试与对照实验**：批准／拒绝、非交互、精确命令、危险命令、未信任配置、审计恢复；只写实际执行结果。
8. **常见错误**：把工具隐藏当权限、allow 覆盖 deny、把 Workspace 当沙箱、把危险标记当 Shell 解析器、把信任写入全局、审批提示污染 stdout。
9. **练习**：为自定义 read 工具设计 access；写一条 deny 优先实验；讨论为什么“批准一次”不应自动变成“永久批准”。
10. **源码阅读与检查点**：区分参考事实和本书决策；真实模型、真实终端、CI、Pages 未执行时明确写未验证。

正文至少使用 `!!! tip`、`!!! warning`、`!!! note` 各一次，分别说明工具可见性、autonomous 非沙箱、旧会话兼容。不得展示持久信任库、无人值守 autonomous、Docker、MCP 或扩展 API 为已实现能力。

- [x] **Step 2: 绘制两张原创 SVG**

- `permission-decision-flow.svg`：ToolCall → JSON／Schema → Policy → allow／deny／ask → ApprovalHandler → PermissionChecked → handler／ToolResult；标注取消路径和“拒绝时 handler 不执行”。
- `workspace-trust-boundary.svg`：resolved cwd、显式本次信任、`.coding-agent/permissions.toml`、规则合并、autonomous；明确非持久信任、Workspace 非沙箱和第 15 章隔离边界。

SVG 使用 UTF-8、中文可读的文本、合理 viewBox 与足够对比度，不嵌入远程资源或脚本。保存后用 XML 解析器验证，不凭文件名宣称有效。

- [x] **Step 3: 使用固定提交写开源源码阅读**

正文使用以下已核对的固定来源：

- [旧版 Kimi CLI approval.py](https://github.com/MoonshotAI/kimi-cli/blob/9ab1286b8fe4e6bcd116949a27ce5e0ac3389c82/src/kimi_cli/soul/approval.py)：工具侧审批 facade、批准／拒绝反馈和 session 级动作缓存。
- [旧版 Kimi CLI approval_runtime/runtime.py](https://github.com/MoonshotAI/kimi-cli/blob/9ab1286b8fe4e6bcd116949a27ce5e0ac3389c82/src/kimi_cli/approval_runtime/runtime.py)：pending 请求、异步等待、响应与取消。
- [Pi permission-gate.ts](https://github.com/earendil-works/pi/blob/f27aaf66c0a27a26b8bab02b81ab3b7768484725/packages/coding-agent/examples/extensions/permission-gate.ts)：扩展示例在无 UI 时阻止危险命令。
- [Pi project-trust.ts](https://github.com/earendil-works/pi/blob/f27aaf66c0a27a26b8bab02b81ab3b7768484725/packages/coding-agent/examples/extensions/project-trust.ts)：区分本次信任与记住信任。

明确说明：Pi 示例是扩展机制，不应当描述成 Pi 内置完整权限系统；本书不复制 Kimi CLI 的全局运行时、Wire 或 session 缓存，只保留当前章节需要的异步审批与失败关闭。

- [x] **Step 4: 更新导航和项目文档**

`zensical.toml` 在第 13 章后加入第 14 章；`book/index.md` 将第 14 章从“尚未开始”改为正文链接；只有本地实现与测试完成后才写“已完成”，只有 commit、push、CI 和 Pages 实际核对后才写“已发布”。

README 增加三种模式、本次信任、项目规则示例和旧 allow 参数迁移说明。AGENTS.md 与路线设计记录真实能力和边界；第 15–16 章保持未完成，M3 保持未验收。实施计划逐项勾选实际完成步骤，RED 没有独立输出时不得倒填勾选。

- [x] **Step 5: 构建并核对书籍产物**

Run: `uv run zensical build --clean`
Expected: 构建成功且无 Broken link；检查 `site/core/14-permissions-and-trust/index.html` 与两张 SVG 存在，并对两张 SVG 执行 XML 解析。若本机 uv 仍被既有 `.pth` 问题阻断，使用既定替代命令并如实记录。

---

## Task 9: 全量验证与发布边界

**Files:**
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `book/core/14-permissions-and-trust.md`
- Modify: `book/roadmap.md`
- Modify: `docs/superpowers/specs/2026-11-29-book-chapter-roadmap-design.md`
- Modify: `docs/superpowers/plans/2026-12-05-chapter-14-permissions-and-trust.md`

**Interfaces:**
- Consumes: 全部最终实现与测试。
- Produces: 可复核的本机、CI、Pages 和未验证范围记录。

- [x] **Step 1: 运行默认与离线测试**

```bash
uv run pytest
uv run pytest -m "not live"
```

Expected: 默认全量通过，live 测试按现有保护默认跳过；离线全量通过且 live 被取消选择。记录实际数量，不用上一章 290 项代替本章结果。

- [x] **Step 2: 运行静态检查、格式与两个 CLI 入口**

```bash
uv run ruff check .
uv run ruff format --check .
uv run coding-agent --help
uv run python -m coding_agent --help
```

Expected: 全部通过，帮助包含 permission-mode、trust-workspace、allow-write、allow-shell 和三个互斥会话参数。若本机 console 仍被 `.pth` GBK 问题阻断，记录原始错误与“本机 console 未验证”，使用模块入口完成本机检查；不得把 CI 成功写成本机结果。

- [x] **Step 3: 运行安全回归和敏感信息检查**

- 重跑 `tests/scenarios/test_permission_scenarios.py`、`test_session_resume.py`、`test_bug_fix.py`。
- 断言拒绝、取消、无效配置和无界面路径没有创建目标文件、没有调用 Executor、没有遗留会话锁。
- 扫描拟提交差异中的 `sk-` 长密钥、真实用户 API Key 和临时会话内容；测试只使用 `test-key` 等明显假值。
- 执行 `git diff --check`，确认没有空白错误；LF／CRLF 提示与空白错误分开记录。

- [x] **Step 4: 构建书籍并检查最终差异范围**

```bash
uv run zensical build --clean
git status --short
git diff --stat
```

Expected: 书籍无问题；差异只包含本计划文件映射中的第 14 章实现、测试、正文、配图和状态文档，不混入第 15–16 章骨架、虚拟环境、缓存、真实用户目录或密钥。

- [x] **Step 5: 明确未验证与发布状态**

真实模型、真实终端人工输入、CI、Pages 未实际执行时全部标为未验证。没有用户明确授权时不 commit、不 push、不宣称发布；获得授权后使用实际提交 SHA 和运行 ID 记录结果，不预先编造。第 15 章 Executor／Docker、第 16 章崩溃恢复和 M3 验收不得因第 14 章完成而提前勾选。

### 最终验证记录

- 默认全量：365 项收集，358 项通过、7 项跳过；其中 2 项为默认隔离的真实模型测试，5 项为 Windows 符号链接权限跳过。
- 离线筛选：365 项收集、2 项取消选择、363 项选择，358 项通过、5 项跳过。七类综合权限场景、会话恢复和 Bug 修复场景均包含在两次全量中并通过。
- 权限事件／会话／Agent 目标回归 86 项通过，项目配置与事件编解码 43 项通过，CLI／Registry／Agent 目标回归 100 项通过，综合权限场景 7 项通过。拒绝场景的故障注入已确认有效并恢复。
- `ruff format .` 首次格式化 7 个文件；修复 B023 后再次运行，63 个文件无需变化。`ruff check .` 与 `ruff format --check .` 最终均通过。
- 模块入口 `python -m coding_agent --help` 通过，包含 `--permission-mode`、`--trust-workspace`、`--allow-write`、`--allow-shell`、`--resume`、`--fork` 和 `--switch`。
- 本机 `.venv/Scripts/coding-agent.exe --help` 实测仍因既有 `.pth` 的 GBK `UnicodeDecodeError` 退出，console 入口未验证；没有维修无关环境。
- `zensical build --clean` 报告 `No issues found`；`site/core/14-permissions-and-trust/index.html` 存在且含本章标题，源目录与 `site/` 中两张 SVG 均通过 XML 解析。
- 密钥模式扫描无匹配；`git diff --check` 无空白错误，仅报告工作副本 LF 后续会转换为 CRLF 的提示。`git status --short` 与 `git diff --stat` 已核对，差异范围属于第 14 章。
- 实现提交 `0d85003` 已推送到 `main`。CI 运行 `47482938673` 已在 Ubuntu 和 Windows 全部通过，包括 console 与 module 入口、Ruff、离线测试和书籍构建；Publish book 运行 `47482938714` 的构建和 Pages 部署均成功。线上第 14 章、路线页和两张 SVG 均返回 HTTP 200，正文标题已核对，线上 SVG 均通过 XML 解析。
- 真实模型和真实终端人工输入仍未验证；本机 console 仍受 `.pth` GBK 问题阻断。第 15–16 章未开始，M3 未验收。
- 早期 RED 步骤若没有单独保留命令输出，对应复选框不倒填；完成状态以最终目标测试和全量结果为准。

---

## Final Acceptance Checklist

1. 所有内置工具都有显式 ToolAccess，且每个有效调用都在 JSON Schema 后、handler 前通过同一 ApprovalService。
2. `deny > ask > allow` 有顺序置换测试；read-only 无法被 allow 提升，supervised 默认 ask，autonomous 未信任时拒绝启动。
3. autonomous Shell 只接受精确 command allow，危险标记与任何无法精确匹配的命令失败关闭；不接受工具级 Shell 通配 allow。
4. 用户拒绝、无 TTY 和策略 deny 都不执行 handler，并返回三种可区分的结构化 ToolResult。
5. 审批等待可取消；取消不执行工具、不伪造 ToolResult，RunCancelled 契约不变。
6. PermissionChecked 的顺序、Run／Turn／Step、sequence、JSONL 编解码和恢复均有测试，旧会话无需迁移。
7. 不受信任项目不解析或读取权限文件；受信任项目的无效、超大、符号链接和未知字段配置失败关闭。
8. 信任只在本次进程和 resolved cwd 生效；旧 allow 参数独立，审批输出不污染 stdout，会话恢复参数不回归。
9. 默认测试、离线筛选、Ruff、两个 CLI 入口、综合场景和书籍构建按实际环境验证；真实模型和真实终端只记录真实执行结果。
10. 第 15–16 章及后续能力没有提前落地；Workspace、权限策略和危险标记均未被描述为沙箱，M3 未提前验收。
