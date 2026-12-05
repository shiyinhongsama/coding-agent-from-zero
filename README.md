# 从 0 构建编码智能体

一本中文开源书籍，以及与其同步演进的 Python 编码 Agent 实现。

项目采用**渐进式内核路线**：先运行一个无框架的最小 Agent，再逐步加入模型边界、动作协议、Shell 执行、Observation、运行限制和命令行入口。书籍与日常使用的 Agent 共用同一套主线实现，开篇最小脚本仅用于建立直觉，不维护彼此分叉的“教程版”和“产品版”。

## 当前状态

项目处于 **M1 已验收，M2 核心离线综合场景已验收，M3 进行中（第 1–14 章已发布）**。当前包括：

- 版本化 JSONL 会话：首行格式版本、唯一事件 ID、UTC 时间戳；旧线性 parent 链无需迁移
- 同一 JSONL 内由 `SessionTree` 构建内容树，维护活动节点、内容叶、活动路径和消息投影，旁支不进入模型上下文
- `branch_selected` 只追加 fork／switch 导航事实，不成为内容节点或模型消息；支持 `--fork EVENT_ID` 与 `--switch EVENT_ID`
- 从 Run 中间分叉后以新 Run／Turn 继续；普通 `--resume` 仍拒绝失败、取消和未完成活动路径，分支不回滚文件或 Git、不重放工具
- `SessionSink` 分离持久消息与九类运行事件，完整保留 Usage、ToolCall、ToolResult、PermissionChecked 和空响应内部反馈
- UTF-8 单行 JSON 只追加写入，`flush()`／`fsync()` 成功后才推进内存树与原始记录；同一会话以相邻锁文件拒绝第二个 Writer
- Windows／macOS／Linux 用户数据目录及 `CODING_AGENT_DATA_DIR` 覆盖；默认新会话，`--resume` 只恢复当前工作区最近正常完成的会话
- 类型化内存运行事件、独立 Run／Turn ID、严格递增序号和 Step 关联
- 同步多消费者 EventDispatcher，支持幂等退订、快照广播和失败／取消互斥终态
- 无框架、可连接真实 OpenAI-compatible 服务的最小开篇示例
- 基于 `httpx.AsyncClient` 的 OpenAI-compatible 模型适配器、统一消息、错误分类和可取消的有限重试
- 原生 Tool Calling、供应商无关的 ToolCall 和 tool 结果消息
- 异步 ToolRegistry，兼容同步与异步 handler，保留 JSON Schema 执行前校验、参数错误反馈和顺序多调用
- 七个内置工具始终注册并显式声明 READ／WRITE／SHELL；所有有效调用在 JSON Schema 后、handler 前经过同一 Approval Service
- 统一权限规则按 `deny > ask > allow` 决策，与规则顺序无关；`PermissionChecked` 同时进入运行事件和会话树，不进入模型消息
- 默认 `supervised`：读取默认允许，写入和 Shell 默认逐次审批；无交互审批界面时失败关闭，不默认批准
- `read-only` 硬拒绝写入和 Shell；`autonomous` 要求本次 `--trust-workspace`，Shell 仅接受完整 command 字符串的精确 allow
- 受信任项目才可读取有界、严格校验的 `.coding-agent/permissions.toml`；信任仅覆盖本次 resolved cwd，不持久化或跨进程传播
- 旧 `--allow-write` 与 `--allow-shell` 保留为独立的显式 allow 规则，不再控制工具是否注册
- Workspace 相对路径边界、真实路径与符号链接逃逸检查
- `list_files`、`read_file`、`search_text` 三个结构化只读工具
- `write_file`、`edit_file` 两个受统一权限控制的结构化写工具
- 已有文件修改前的完整读取授权、原始字节 SHA-256 变化检测和成功后重读要求
- 重叠感知的唯一精确匹配、BOM／CRLF 保留、256 KiB 文件预算和同目录原子替换
- `.git`、`.env` 及变体、常见私钥文件的写入保护，`.env.example` 为明确例外
- 严格 UTF-8、确定性遍历、文件大小、扫描数量和输出截断预算
- 前序章节使用过的最小 Bash 动作协议与解析器（当前主循环不再使用）
- 原生异步 ShellExecutor、环境白名单、输出截断，以及超时／主动取消共用的受管进程树清理
- POSIX 进程组 SIGTERM／SIGKILL 与 Windows `taskkill /T /F` 两条清理路径；普通进程树清理不等于安全沙箱
- 带步数、总时间和连续错误限制的异步 Agent 循环；取消不进入连续错误或额外模型重试
- CLI 使用一次 `asyncio.run()` 管理资源生命周期，Ctrl+C 契约映射为退出码 130
- 通用 `ToolResult.final_answer` 终止通道，终止后不再多调用一次模型
- `CommandJournal` 保存原始命令与真实执行结果；取消不伪造命令证据，`FinishTool` 只接受同命令最近一次成功且未超时的证据
- `GitDiffProvider` 通过固定 argv 收集真实 tracked diff，并提供超时、错误和截断元数据
- Fake Model 驱动真实文件编辑、pytest 和 Git 的临时仓库 Bug 修复综合场景
- 基于 Fake Model、MockTransport 和 Stub Executor 的离线确定性测试，包括真实父子进程清理
- 默认跳过的真实模型 `live` 测试
- Ubuntu／Windows CI，包含两个 CLI 入口、静态检查、离线测试和书籍构建

第 14 章验证与发布记录：默认全量为 **358 项通过、7 项跳过**；离线筛选为 **358 项通过、5 项跳过、2 项取消选择**，共收集 365 项。5 项 Workspace 跳过均因 Windows 当前用户缺少创建符号链接的权限（`WinError 1314`），默认全量另外跳过 2 项真实模型测试。权限事件／会话／Agent 目标回归 86 项通过，项目配置与事件编解码 43 项通过，CLI／Registry／Agent 目标回归 100 项通过，七类综合权限场景 7 项通过；拒绝写入的故障注入已确认能令测试失败，随后恢复并通过。`ruff format .`、`ruff check .`、`ruff format --check .` 和模块入口 `python -m coding_agent --help` 均通过，帮助包含三种权限模式、本次信任、旧 allow 参数和三个互斥会话参数。书籍构建报告 `No issues found`，第 14 章 HTML 已生成，源目录与 `site/` 中两张 SVG 均通过 XML 解析。实现提交 `0d85003` 的 CI 运行 `47482938673` 已在 Ubuntu 和 Windows 全部通过，包括 console 与 module 入口；Publish book 运行 `47482938714` 的构建与 Pages 部署均成功，线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。本机 console 入口仍因既有 `.pth` GBK 解码错误退出，未验证；真实模型和真实终端人工输入未验证。

第 13 章验证记录：默认全量为 **290 项通过、7 项跳过**；离线筛选为 **290 项通过、5 项跳过、2 项取消选择**。5 项 Workspace 跳过均因 Windows 符号链接权限，默认全量另外跳过 2 项真实模型测试。会话树目标测试 21 项通过，会话树与存储目标测试 40 项通过，编解码与既有 Agent 回归 56 项通过，Agent／CLI 完整目标测试 71 项通过；两进程普通恢复与三进程创建／分叉／切换场景共 2 项通过，验证原始字节前缀、活动消息隔离、单 JSONL 和无遗留锁。`ruff check .`、`ruff format --check .` 和模块入口 `python -m coding_agent --help` 均通过，帮助包含互斥的 `--resume`、`--fork`、`--switch`；书籍构建报告无问题，第 13 章 HTML 和两张 SVG 均存在且 SVG 通过 XML 解析。实现提交 `48e5193` 的 CI 运行 `47407801666` 已在 Ubuntu 和 Windows 全部通过，包括 console 与 module 入口；Publish book 运行 `47407801554` 的构建与 Pages 部署均成功，线上正文和两张 SVG 已核对。本机 console 入口仍受既有 `.pth` GBK 解码问题阻断，未验证；真实模型未验证。

第 12 章验证记录：默认全量为 **250 项通过、7 项跳过**；离线筛选为 **250 项通过、5 项跳过、2 项取消选择**。5 项 Workspace 跳过均因 Windows 符号链接权限，默认全量另外跳过 2 项真实模型测试。编解码目标测试 18 项通过，记录与存储目标测试 29 项通过，Agent／事件／存储目标回归 53 项通过，完整 CLI 与跨进程场景 24 项通过。两个独立 Python 进程已验证第一进程正常完成后，第二进程能恢复当前工作区消息并以新 Run 回答，目录中只有一个 JSONL 且没有遗留锁。`ruff check .`、`ruff format --check .` 和模块入口 `python -m coding_agent --help` 均通过，帮助包含 `--resume`；书籍构建报告无问题，第 12 章 HTML 和两张 SVG 均存在且 SVG 通过 XML 解析。实现提交 `1f6d008` 的 CI 运行 `47345357447` 已在 Ubuntu 和 Windows 全部通过，包括 console 与 module 入口、Ruff、离线测试和书籍构建；Publish book 运行 `47345357467` 的构建与 Pages 部署均成功，线上正文和两张 SVG 已核对。本机 console 入口仍受既有 `.pth` GBK 解码问题阻断，未验证；本章真实模型未验证。

第 11 章验证记录：本地离线筛选为 **212 项通过、5 项跳过、2 项取消选择**；默认全量为 **212 项通过、7 项跳过**。5 项 Workspace 跳过均因 Windows 符号链接权限，默认全量另外跳过 2 项真实模型测试。Agent 与事件测试合计 39 项通过，覆盖多消费者、finish、模型／工具取消和订阅者异常边界。`ruff check .`、`ruff format --check .` 和 `python -m coding_agent --help` 均已通过；书籍构建报告无问题，第 11 章 HTML 和两张 SVG 均存在且 SVG 通过 XML 解析。实现提交 `f403229` 的 CI 运行 `47155149207`：Ubuntu 第 1 次尝试通过；Windows 第 1 次在既有 `test_command_timeout_is_structured` 的 `taskkill` 后等待中失败，定位后本机连续 10 次复测通过，仅重跑该失败作业，第 2 次尝试通过。Publish book 运行 `47155149058` 成功，线上第 11 章正文、固定源码链接和两张 SVG 均已核对，线上 SVG 均通过 XML 解析。本机 console 入口仍受既有 `.pth` GBK 解码问题阻断，未验证；本章真实模型未验证。

第 10 章验证记录：本地离线筛选运行结果为 **195 项通过、5 项跳过、2 项取消选择**；默认全量为 **195 项通过、7 项跳过**。5 项 Workspace 跳过均因当前 Windows 用户缺少创建符号链接的权限（`WinError 1314`），默认全量另外跳过 2 项真实模型测试。Windows 本机真实 Shell → Python 父进程 → Python 孙进程测试已验证超时和主动取消均无父子进程遗留。`ruff check .`、`ruff format --check .` 和 `python -m coding_agent --help` 均已通过；`zensical build --clean` 报告无问题，第 10 章 HTML 和两张 SVG 已进入 `site/`，两张 SVG 均通过 XML 解析。实现提交 `6cbe5cf` 的 CI 运行 `47144026851` 已在 Ubuntu 和 Windows 全部步骤通过，包括 console 与 module 入口；Publish book 运行 `47144026774` 的构建和 Pages 部署均成功，线上第 10 章正文和两张 SVG 均已核对。POSIX 分支已有 Ubuntu CI 验证，但 POSIX 本机验证未执行；本机 console 入口仍受既有 `.pth` GBK 解码问题阻断，未验证。第 10 章真实模型与真实终端 Ctrl+C 仍未验证。

第 9 章历史验证记录：本地离线筛选运行结果为 **185 项通过、5 项跳过、2 项取消选择**；默认全量为 **185 项通过、7 项跳过**。5 项 Workspace 跳过均因当前 Windows 用户缺少创建符号链接的权限（`WinError 1314`），其中 2 项涉及写入符号链接；默认全量另外跳过 2 项真实模型测试。`ruff check .` 和 `ruff format --check .` 均已通过，`python -m coding_agent --help` 已验证两个授权参数独立。`zensical build --clean` 构建成功且无 Broken link，第 9 章 HTML 和两张 SVG 均已进入 `site/`，两张 SVG 均通过 XML 解析。已安装脚本入口在这台开发机仍被既有 `.pth` GBK 解码问题阻断，本机 console 入口未验证。实现提交 `edb92dc` 的 CI 运行 `46927685235` 已在 Ubuntu 和 Windows 全部步骤通过，包括 console 与 module 入口；Publish book 运行 `46927685320` 的构建和 Pages 部署均成功，线上第 9 章正文、路线页和两张 SVG 均已核对。本章真实模型测试与真实模型完整 Bug 修复场景尚未运行。

第 8 章历史验证记录：2026-12-02 曾使用 DeepSeek `deepseek-flash` 显式运行并通过当时 2 项 `live` 测试；另在临时工作区使用真实 `Agent` 和 `ToolRegistry` 完成 `read_file → edit_file → read_file`，共 4 步，未注册 Shell，重读与最终字节均确认修改成功，临时工作区已清理。该章提交 `01f5754` 的 CI 运行 `46911274275` 已在 Ubuntu 和 Windows 全部步骤通过；Publish book 运行 `46911274063` 的构建与 Pages 部署均成功，线上主页的作者清单、创作缘起、第 8 章导航、本章正文和两张 SVG 均已核对。这些记录不是第 9 章验证。

第 7 章历史验证记录：2026-12-02 曾使用 DeepSeek `deepseek-flash` 显式运行并通过当时 2 项 `live` 测试，并通过 `python -m coding_agent` 在不传 `--allow-shell` 的情况下完成 `list_files`、`read_file`、`search_text` 三工具默认只读闭环，未注册 Shell、未修改文件。第 7 章提交 `aca0bee` 的 CI 运行 `46890514259` 已在 Ubuntu 和 Windows 通过；Publish book 运行 `46890514249` 的构建与 Pages 部署均成功，线上第 7 章正文、导航和两张 SVG 已核对。这些记录不是后续章节验证。

保留第 6 章历史验证记录：2026-12-01 曾使用 DeepSeek `deepseek-flash` 显式运行并通过当时 2 项 `live` 测试，分别覆盖文本响应和不执行命令的原生工具调用；另通过 `python -m coding_agent` 包入口完成一次只读当前目录查询的完整闭环。第 6 章提交 `bf1ab95` 的 CI 运行 `46667307819` 已在 Ubuntu 和 Windows 通过锁文件安装、两个 CLI 入口、静态检查、离线测试和书籍构建；Publish book 运行 `46667307707` 的构建与 Pages 部署均已成功，线上章节已核对。这些记录不构成后续章节的真实模型或发布验证。

## 在线阅读

书籍通过 GitHub Actions 自动构建并发布到 GitHub Pages：

**[从 0 构建编码智能体](https://shiyinhongsama.github.io/coding-agent-from-zero/)**

## 书籍章节

1. [开发环境与第一次模型调用](book/foundations/01-first-model-call.md)
2. [让模型采取行动](book/foundations/02-actions-and-observations.md)
3. [最小 Agent 闭环与运行限制](book/foundations/03-agent-loop-and-limits.md)
4. [命令行入口与本机执行边界](book/foundations/04-cli-and-execution-boundary.md)
5. [测试隔离、跨平台 CI 与 M1 验收](book/foundations/05-test-isolation-and-m1-acceptance.md)
6. [从文本动作到原生 Tool Calling](book/foundations/06-native-tool-calling.md)
7. [Workspace 与仓库阅读工具](book/foundations/07-workspace-and-read-tools.md)
8. [安全写入与精确编辑](book/foundations/08-safe-write-and-edit.md)
9. [复现失败测试，完成第一次 Bug 修复](book/foundations/09-bug-fix-workflow.md)
10. [异步化、取消与进程清理](book/foundations/10-async-cancellation.md)
11. [事件协议：分离运行事实与模型消息](book/foundations/11-event-protocol.md)
12. [JSONL 会话与断点恢复](book/core/12-jsonl-session-resume.md)
13. [会话树、分叉与分支切换](book/core/13-session-tree-branching.md)
14. [统一权限、审批与工作区信任](book/core/14-permissions-and-trust.md)

第 14 章已实现并发布统一权限、逐次审批、持久审计和本次工作区信任；第 15 章隔离执行与第 16 章崩溃恢复仍未实现，M3 未验收。

## 本地阅读

要求 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync
uv run zensical serve
```

构建静态书籍：

```bash
uv run zensical build --clean
```

构建结果位于 `site/`，该目录不纳入版本控制。

## 运行最小 CLI

配置 `OPENAI_API_KEY`、`OPENAI_MODEL` 和可选的 `OPENAI_BASE_URL` 后即可运行。七个内置工具始终对模型可见，但是否执行由统一权限决定；默认 `supervised` 允许读取，写入和 Shell 逐次询问：

```bash
uv run coding-agent --prompt "阅读 src 并说明 Agent 的结构"
```

明确限制为只读：

```bash
uv run coding-agent --prompt "只读审查仓库" --permission-mode read-only
```

旧参数保留为本次显式 allow 规则，不再控制工具注册。`--allow-write` 只自动允许 `write_file` 和 `edit_file`，Shell 仍需审批；`--allow-shell` 只自动允许 Shell，写入仍需审批：

```bash
uv run coding-agent --prompt "把配置中的超时改为 30 秒" --allow-write
uv run coding-agent --prompt "读取代码并运行相关测试" --allow-shell
uv run coding-agent --prompt "修改代码并运行相关测试" --allow-write --allow-shell
```

`read-only` 与任一旧 allow 参数同用会返回配置错误 2。`autonomous` 必须显式信任本次 resolved cwd；它默认允许读写，但 Shell 仍默认拒绝：

```bash
uv run coding-agent --prompt "按项目规则处理任务" --permission-mode autonomous --trust-workspace
```

autonomous 只接受 `.coding-agent/permissions.toml` 中完整 command 字符串精确相等的 Shell allow；`--allow-shell` 或工具级通配 allow 不能隐式放开 Shell，危险标记仍继续拒绝。项目规则示例：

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

未传 `--trust-workspace` 时不会解析或读取该项目文件；信任不持久化，也不跨进程、恢复、fork 或 switch 传播。所有匹配规则按 `deny > ask > allow` 决策，与书写顺序无关。只有 stdin 和 stderr 都是 TTY 时才安装终端审批；非交互 ask 返回 `approval_unavailable`，不会默认批准。审批提示只写 stderr，成功 stdout 仍只有最终回答。

每次调用默认创建新会话。`--resume`、`--fork` 与 `--switch` 互斥：

```bash
# 恢复当前工作区最近修改且正常完成的活动路径。
uv run coding-agent --prompt "继续上一个任务" --resume

# 从任意历史内容节点分叉。
uv run coding-agent --prompt "从历史节点尝试另一种方案" --fork EVENT_ID

# 切换到已有内容叶继续。
uv run coding-agent --prompt "回到另一个分支继续" --switch EVENT_ID
```

也可以使用同一个入口函数：

```bash
uv run python -m coding_agent --help
```

EVENT_ID 目前来自会话 JSONL 记录，本章没有交互式节点浏览器。三个恢复参数都只加载活动路径消息并创建新 Run／Turn，不会自动续跑失败、取消或中断的工具；fork／switch 不回滚工作区文件或 Git，也不重放旧工具。普通 `--resume` 仍要求活动路径最后正常完成。会话默认位于平台用户数据目录，可用 `CODING_AGENT_DATA_DIR` 覆盖；其中可能包含提示词、代码、工具参数、命令输出和绝对路径，且未脱敏，不要直接公开或提交真实会话文件。

`--allow-write` 与 `--allow-shell` 继续互不隐含；它们和统一权限都不是沙箱。请只在临时目录或可信仓库中使用。

## 运行测试

```bash
uv run pytest
uv run pytest -m "not live"
uv run ruff check .
uv run ruff format --check .
```

普通测试不需要真实模型、网络或 API Key。执行器测试会在临时目录启动受控的本机 Python 子进程；无 Shell 文件工具测试不会创建 Executor 或启动子进程。真实模型测试同时受 `live` marker 和 `CODING_AGENT_RUN_LIVE_TESTS=1` 环境开关保护，默认跳过。

## 项目结构

```text
book/                 中文书籍与原创 SVG 技术图
src/coding_agent/     模型、协议、执行器、Workspace、工具、Agent 核心与 CLI
tests/unit/           离线单元和控制流测试
tests/scenarios/      使用真实文件、命令与 Git 的离线综合场景
tests/e2e/            默认隔离的真实模型测试
docs/                 架构设计与里程碑实施计划
.github/workflows/    跨平台 CI 与书籍发布
pyproject.toml        Python 与工具链配置
zensical.toml         书籍站点配置
```

## 安全边界

所有有效工具调用都经过统一权限入口，拒绝、无界面和审批取消均不会执行 handler；PermissionChecked 提供审计事实，但不等于隔离。所有文件工具只接受 Workspace 相对路径，并检查解析后的真实路径；这不是操作系统级沙箱。写工具额外要求已有文件的完整当前读取，用摘要拒绝读后变化，并保护 `.git`、常见 env 和私钥路径；这些清单不限制其他进程。ShellExecutor 一旦获授权，会以当前操作系统用户权限执行命令，`cwd=workspace` 只设置子进程工作目录，且可以绕过文件工具的敏感路径清单。`--allow-write` 和 `--allow-shell` 是本次 allow 规则；工作区信任只控制本次项目规则加载，不持久化，autonomous 也不提供无人值守保证。危险标记、超时、步数和输出预算都不能替代权限或沙箱。请只在临时目录或可信仓库中实验，不要向实验环境注入不必要的凭据。

## 许可证

- `src/`、`tests/` 及配套代码采用 [MIT License](LICENSE)。
- `book/` 中的文字与原创技术图采用 [Creative Commons Attribution 4.0 International](LICENSE-BOOK)。

引用或改编书籍时，请注明原项目与作者，并标明所作修改。
