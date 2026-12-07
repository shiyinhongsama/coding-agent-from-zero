# 从 0 构建编码智能体

一本中文开源书籍，以及与其同步演进的 Python 编码 Agent 实现。

项目采用**渐进式内核路线**：先运行一个无框架的最小 Agent，再逐步加入模型边界、动作协议、Shell 执行、Observation、运行限制和命令行入口。书籍与日常使用的 Agent 共用同一套主线实现，开篇最小脚本仅用于建立直觉，不维护彼此分叉的“教程版”和“产品版”。

## 当前状态

项目处于 **M1 已验收，M2 核心离线综合场景已验收，M3 进行中；第 1–18 章已发布，M4 尚未验收**。当前新增可选 `ContextBudget`、完整请求本地估算、Usage 前缀校准、只追加 `compaction` 事实、派生 `ModelView`、单轮结构化摘要和有限上下文溢出恢复。压缩不删除原始消息；普通 HTTP 400 不触发压缩；未显式设置窗口时自动压缩关闭。

第 18 章已随实现提交 `36a364a` 发布。本机默认全量收集 544 项，**532 项通过、12 项跳过**；离线全量 **532 项通过、5 项跳过、7 项取消选择**。全仓 Ruff、92 个文件格式检查、本地书籍构建、章节 HTML、M4 导航和四份 SVG 解析通过；两个普通 uv 入口仍受既有 `.pth` GBK 解码错误阻断，隔离模块入口帮助成功。CI 运行 `47869761042` 的 Ubuntu 与 Windows 作业全部通过，包括两个 CLI 入口、Ruff、离线测试和书籍构建；Ubuntu 真实 Docker 集成测试成功。Publish book 运行 `47869761239` 的构建与 Pages 部署成功，线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。真实模型、supervised dogfooding 和真实服务商上下文溢出仍未验证。

第 17 章已随提交 `b99b33e` 发布。其本机默认全量收集 505 项，**494 项通过、11 项跳过**；离线全量 **494 项通过、5 项跳过、6 项取消选择**。Ruff、85 个文件格式检查、模块入口、本地书籍构建、M4 导航和四份 SVG 解析通过；本机 console 入口仍受既有 `.pth` GBK 解码错误阻断。CI 运行 `47653483080` 已在 Ubuntu 和 Windows 全部通过，Ubuntu 真实 Docker 集成测试成功；Publish book 运行 `47653483148` 的构建与 Pages 部署成功，线上正文、路线页和两张 SVG 已核对。真实流式模型和真实 REPL 人工 dogfooding 未验证，M3／M4 均未因此自动验收。

此前能力与历史验证包括：

- 版本化 JSONL 会话：首行格式版本、唯一事件 ID、UTC 时间戳；旧线性 parent 链无需迁移
- 同一 JSONL 内由 `SessionTree` 构建内容树，维护活动节点、内容叶、活动路径和消息投影，旁支不进入模型上下文
- `branch_selected` 只追加 fork／switch 导航事实，不成为内容节点或模型消息；支持 `--fork EVENT_ID` 与 `--switch EVENT_ID`
- 从 Run 中间分叉后以新 Run／Turn 继续；普通 `--resume` 仍拒绝失败、取消和未完成活动路径，分支不回滚文件或 Git、不重放工具
- `SessionSink` 分离持久消息与十一类运行事件，完整保留 Usage、ToolCall、ToolResult、PermissionChecked、中断事实和空响应内部反馈
- UTF-8 单行 JSON 只追加写入，`flush()`／`fsync()` 成功后才推进内存树与原始记录；Windows／POSIX OS 锁拒绝第二个 Writer，崩溃后由操作系统释放
- Windows／macOS／Linux 用户数据目录及 `CODING_AGENT_DATA_DIR` 覆盖；默认新会话，`--resume` 只恢复当前工作区最近正常完成的会话
- 显式 `--recover` 只分析活动 Run，追加中断标记与 tool 诊断后以新 Run／Turn 继续；旧工具不重放，Workspace 不回滚，损坏 JSONL 不自动修复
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
- 已有 Executor Protocol 接入 build_tools 与 CLI；`--executor local|docker` 选择 ShellExecutor 或 DockerExecutor，默认 local
- Docker 后端每次命令使用唯一命名的临时 Linux 容器，固定无网络、只读根、能力收缩、资源限制和显式镜像策略
- 仅当前 resolved Workspace 可写挂载到容器 `/workspace`；POSIX 使用当前 UID/GID，容器与 Docker CLI 均不隐式继承 API Key
- 正常退出由 `--rm` 清理，超时／取消按容器名执行 `docker rm --force`；清理失败不伪装成功，取消重新抛出
- 非交互 autonomous＋local 在创建会话前失败关闭；更换执行器不改变权限、事件、会话、CommandJournal 或 finish 证据
- 带步数、总时间和连续错误限制的异步 Agent 循环；取消不进入连续错误或额外模型重试
- CLI 使用一次 `asyncio.run()` 管理资源生命周期，Ctrl+C 契约映射为退出码 130
- 通用 `ToolResult.final_answer` 终止通道，终止后不再多调用一次模型
- `CommandJournal` 保存原始命令与真实执行结果；取消不伪造命令证据，`FinishTool` 只接受同命令最近一次成功且未超时的证据
- `GitDiffProvider` 通过固定 argv 收集真实 tracked diff，并提供超时、错误和截断元数据
- Fake Model 驱动真实文件编辑、pytest 和 Git 的临时仓库 Bug 修复综合场景
- 基于 Fake Model、MockTransport 和 Stub Executor 的离线确定性测试，包括真实父子进程清理
- 默认跳过的真实模型 `live` 测试
- Ubuntu／Windows CI，包含两个 CLI 入口、静态检查、离线测试和书籍构建

第 16 章验证与发布记录：原始实现默认全量收集 421 项，**412 项通过、9 项跳过**；离线筛选为 **412 项通过、5 项跳过、4 项取消选择**。默认跳过包括 5 项 Windows 符号链接权限、2 项真实模型和 2 项真实 Docker；离线取消选择为 2 项 live 与 2 项 docker。真实 `os._exit(17)` 跨进程场景通过，确认副作用 marker 不重放、恢复诊断进入新请求、新 Run ID 不同和普通恢复字节不变。原始实现的 Ruff、模块入口、本地书籍构建与四份 SVG 解析均通过。实现提交 `1117071` 已推送；CI 运行 `47625768260` 的 Ubuntu 作业全部通过，Windows 在既有 `test_command_timeout_is_structured` 的重复进程等待中失败，其余 416 项通过、4 项取消选择。Publish book 运行 `47625768256` 的构建与部署均成功，线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。排障确认 `communicate()` 已拥有进程完成等待，Windows 清理不再创建第二个 `process.wait()`；新增回归测试在旧实现上失败、修复后通过，Python 3.12.10 下执行器 9 项通过。修复后默认全量为 **413 项通过、9 项跳过**，离线全量为 **413 项通过、5 项跳过、4 项取消选择**，Ruff 和 75 个文件格式检查通过。修复提交 `c7db88c` 已推送；CI 运行 `47629890850` 的 Ubuntu 与 Windows 作业全部通过，Ubuntu 真实 Docker 步骤成功；Publish book 运行 `47629890700` 的构建与 Pages 部署成功，线上第 10 章、第 16 章和路线页已核对。；真实 dogfooding 未验证，M3 未验收。

第 15 章验证与发布记录：默认全量收集 379 项，**370 项通过、9 项跳过**；离线筛选为 **370 项通过、5 项跳过、4 项取消选择**。默认跳过包括 5 项 Windows 符号链接权限、2 项真实模型和 2 项真实 Docker；离线取消选择为 2 项 live 与 2 项 docker。DockerExecutor 单元测试 7 项通过，与 ShellExecutor 回归合计 15 项通过；CLI／权限综合回归 51 项通过，跨后端综合场景 1 项通过。`ruff format .` 格式化 1 个文件后，`ruff check .`、`ruff format --check .` 均通过；模块入口帮助包含两个后端参数。非交互 autonomous＋local 最小配置退出 2，未创建会话目录，未调用模型或 Docker。书籍构建报告 `No issues found`，本章 HTML 已生成，源目录与 `site/` 中两张 SVG 共四份文件均通过 XML 解析。本机 console 入口仍受既有 `.pth` GBK 解码错误阻断；`docker version` 返回 command not found，本机真实 Docker 未验证。实现提交 `8538c42` 的 CI 运行 `47498222561` 已在 Ubuntu 和 Windows 全部通过，包括两个 CLI 入口、Ruff、离线测试和书籍构建；Ubuntu 的镜像拉取与真实 Docker 集成测试步骤成功。Publish book 运行 `47498222560` 的构建与 Pages 部署均成功，线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。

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
15. [Executor 抽象与 Docker 隔离](book/core/15-executor-docker-isolation.md)
16. [崩溃恢复与副作用不重放](book/core/16-crash-recovery.md)
17. [流式交互终端](book/reliability/17-streaming-terminal.md)
18. [Token 预算与上下文压缩](book/reliability/18-token-budget-context-compaction.md)

第 14 章已实现并发布统一权限、逐次审批、持久审计和本次工作区信任；第 15 章已实现并发布 Executor 多后端与 Docker 隔离。第 16 章已随提交 `1117071` 发布；发布后发现的 Windows 重复进程等待已由修复提交 `c7db88c` 解决，CI 运行 `47629890850` 的 Ubuntu 与 Windows 作业全部通过，Publish book 运行 `47629890700` 的构建与部署成功。真实 dogfooding 未验证，M3 未验收。第 17 章已随提交 `b99b33e` 发布，CI 运行 `47653483080` 和 Publish book 运行 `47653483148` 均已成功，线上正文、路线页和两张 SVG 已核对；真实流式模型和真实 REPL 人工 dogfooding 未验证。第 18 章已随提交 `36a364a` 发布，CI 运行 `47869761042` 和 Publish book 运行 `47869761239` 均已成功，Ubuntu 真实 Docker 集成测试通过，线上正文、路线页和两张 SVG 已核对；真实模型、supervised dogfooding 和真实服务商上下文溢出仍未验证。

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

长任务可按当前模型显式设置上下文窗口，启用自动预算与单轮压缩：

```bash
uv run coding-agent --prompt "继续当前任务" --context-window-tokens 128000
```

未传该参数时自动压缩关闭，不会猜测模型窗口。本地 Token 估算是工程启发式，不是精确 tokenizer；压缩只追加 `compaction` 并改变模型视图，不删除原始会话。普通 HTTP 400 不触发压缩，本章没有 `/compact` 或 Token `/status`。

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

Shell 默认使用 local 后端。选择 Docker 前，需要安装并启动支持 Linux 容器的 Docker，显式拉取教学镜像；执行器使用 `--pull never`，不会隐式下载：

```bash
docker pull python:3.12-alpine
uv run coding-agent --prompt "运行相关测试" --allow-shell --executor docker
```

可用 `--docker-image IMAGE` 选择另一个已准备的 Linux 镜像。容器使用 `/bin/sh`，不是 Windows PowerShell；每次命令都会创建新容器，不保留上一次容器中的临时文件或后台进程。Workspace 会可写挂载到 `/workspace`，因此文件修改会保留在宿主机。

`read-only` 与任一旧 allow 参数同用会返回配置错误 2。`autonomous` 必须显式信任本次 resolved cwd；它默认允许读写，但 Shell 仍默认拒绝：

```bash
uv run coding-agent --prompt "按项目规则处理任务" --permission-mode autonomous --trust-workspace
uv run coding-agent --prompt "按项目规则处理任务" --permission-mode autonomous --trust-workspace --executor docker
```

非交互 autonomous＋local 会在创建会话前返回配置错误 2；使用 Docker 仍不放宽以下权限规则。autonomous 只接受 `.coding-agent/permissions.toml` 中完整 command 字符串精确相等的 Shell allow；`--allow-shell` 或工具级通配 allow 不能隐式放开 Shell，危险标记仍继续拒绝。项目规则示例：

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

## 运行交互终端

不传 `--prompt` 时进入流式行式 REPL。该模式要求 **stdin、stdout、stderr 全部为 TTY**；脚本、管道与自动化任务继续显式使用 `--prompt`，不会意外等待人工输入：

```bash
uv run coding-agent
```

REPL 提供五个命令：

- `/help`：显示命令帮助。
- `/status`：显示模型、权限、执行器、Workspace、会话 ID 和状态。
- `/new`：关闭当前会话并创建新会话。
- `/resume`：关闭当前会话并恢复当前 Workspace 最近正常完成的会话。
- `/exit`：退出并关闭活动会话；Ctrl+D 也可退出。

默认 `supervised` 下，写入和 Shell 仍逐次审批；在审批提示输入 `y` 或 `yes` 批准，其他输入拒绝。`/new` 与 `/resume` 会重建 Workspace、Executor、ToolRegistry、ApprovalService、CommandJournal 和 FinishTool，旧会话的读取授权与验证证据不能复用。切换失败进入无会话状态，可重新切换或退出。

REPL stdout 是包含提示词、流式文本、工具摘要和运行状态的人类界面，**不是 `stream-json`**。单次 `--prompt` 仍走 `complete()`，其成功 stdout 只有最终回答，单次审批与恢复诊断写 stderr。

每次调用默认创建新会话。`--resume`、`--fork`、`--switch` 与 `--recover` 互斥，既可作为 REPL 初始入口，也可用于单次模式：

```bash
# 恢复当前工作区最近修改且正常完成的活动路径。
uv run coding-agent --prompt "继续上一个任务" --resume

# 从任意历史内容节点分叉。
uv run coding-agent --prompt "从历史节点尝试另一种方案" --fork EVENT_ID

# 切换到已有内容叶继续。
uv run coding-agent --prompt "回到另一个分支继续" --switch EVENT_ID

# 显式恢复异常会话：只追加诊断，不自动重放旧工具。
uv run coding-agent --prompt "恢复异常会话并继续" --recover
```

也可以使用同一个入口函数：

```bash
uv run python -m coding_agent --help
```

EVENT_ID 目前来自会话 JSONL 记录，本章没有交互式节点浏览器。四个会话参数都只加载活动路径消息并创建新 Run／Turn，不会自动续跑失败、取消或中断的工具；`--recover` 会先为异常活动 Run 追加必要的中断标记和诊断，其他入口不写这些恢复记录。resume／recover／fork／switch 都不回滚工作区文件或 Git，也不重放旧工具；损坏 JSONL 会带路径和行号失败关闭，不被自动修复。普通 `--resume` 仍要求活动路径最后正常完成。会话默认位于平台用户数据目录，可用 `CODING_AGENT_DATA_DIR` 覆盖；其中可能包含提示词、代码、工具参数、命令输出和绝对路径，且未脱敏，不要直接公开或提交真实会话文件。

`--allow-write` 与 `--allow-shell` 继续互不隐含；它们和统一权限都不是沙箱。请只在临时目录或可信仓库中使用。

## 运行测试

```bash
uv run pytest
uv run pytest -m "not live and not docker"
uv run ruff check .
uv run ruff format --check .
```

普通测试不需要真实模型、网络、Docker 或 API Key。本地执行器测试会在临时目录启动受控的本机 Python 子进程；Docker 单元测试使用进程替身，不需要 daemon。真实模型测试同时受 `live` marker 和 `CODING_AGENT_RUN_LIVE_TESTS=1` 环境开关保护，默认跳过。

真实 Docker 测试同时受 `docker` marker、`CODING_AGENT_RUN_DOCKER_TESTS=1` 和 Docker CLI 可用性保护。显式运行：

```bash
docker pull python:3.12-alpine
CODING_AGENT_RUN_DOCKER_TESTS=1 uv run pytest -m docker -q
```

Windows PowerShell 可先执行 `$env:CODING_AGENT_RUN_DOCKER_TESTS = "1"`，结束后执行 `Remove-Item Env:CODING_AGENT_RUN_DOCKER_TESTS`。CI 仅 Ubuntu 显式拉取镜像并运行这组测试；只有实际运行成功后才能记录为通过。

## 项目结构

```text
book/                 中文书籍与原创 SVG 技术图
src/coding_agent/     模型、协议、执行器、Workspace、工具、Agent 核心与 CLI
tests/unit/           离线单元和控制流测试
tests/scenarios/      使用真实文件、命令与 Git 的离线综合场景
tests/e2e/            默认隔离的真实模型与真实 Docker 测试
docs/                 架构设计与里程碑实施计划
.github/workflows/    跨平台 CI 与书籍发布
pyproject.toml        Python 与工具链配置
zensical.toml         书籍站点配置
```

## 安全边界

所有有效工具调用都经过统一权限入口，拒绝、无界面和审批取消均不会执行 handler；PermissionChecked 提供审计事实，但不等于隔离。所有文件工具只接受 Workspace 相对路径，并检查解析后的真实路径；这不是操作系统级沙箱。写工具额外要求已有文件的完整当前读取，用摘要拒绝读后变化，并保护 `.git`、常见 env 和私钥路径；这些清单不限制其他进程。

ShellExecutor 一旦获授权，会以当前操作系统用户权限执行命令，`cwd=workspace` 只设置子进程工作目录，且可以绕过文件工具的敏感路径清单。DockerExecutor 将命令放入临时 Linux 容器，无网络、只读根并限制能力与资源，但 resolved Workspace 仍以可写方式挂载，容器内命令可修改该目录和 `.git`。Docker daemon、宿主机内核、镜像供应链与挂载目录仍是信任边界；不要挂载 Docker socket。删除容器不会回滚已经发生的修改。第 16 章的 `--recover` 也只追加会话诊断，不自动重放旧工具、不回滚文件或 Git，也不自动修复损坏 JSONL。

`--allow-write` 和 `--allow-shell` 是本次 allow 规则；工作区信任只控制本次项目规则加载，不持久化。非交互 autonomous 必须选择 Docker 或等价外部沙箱，但这只是失败关闭配置，不是无人值守安全证明。危险标记、超时、步数、输出预算和容器参数都不能替代权限审查与完整威胁建模。请只在临时目录或可信仓库中实验，不要向实验环境注入不必要的凭据。

## 许可证

- `src/`、`tests/` 及配套代码采用 [MIT License](LICENSE)。
- `book/` 中的文字与原创技术图采用 [Creative Commons Attribution 4.0 International](LICENSE-BOOK)。

引用或改编书籍时，请注明原项目与作者，并标明所作修改。
