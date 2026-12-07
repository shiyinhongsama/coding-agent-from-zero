# AGENTS.md

本文件约束本仓库中的代码、测试、文档与自动化工作。详细架构和里程碑以 [编码智能体开源书籍与实现设计](docs/superpowers/specs/2026-11-29-coding-agent-book-design.md) 为准；变更已确认的设计前，先说明原因和影响。

## 项目目标

- 在同一仓库中交付中文开源书籍与一个供作者长期使用的编码 Agent。
- 书籍和 Agent 共用同一套实现，不维护“教程版”和“产品版”两份代码。
- 采用方案 C：渐进式内核路线。从可运行的最小闭环开始，按真实需求逐步增加能力。
- 使用 Python 3.12+ 和 uv；核心循环、工具调度、上下文及会话机制自行实现，不引入现成 Agent 框架替代核心设计。
- 工作名暂用 `coding-agent`，导入包暂用 `coding_agent`，正式品牌名另行确定。

## 当前阶段：M1 已验收，M2 核心离线综合场景已验收，M3 进行中（第 1–18 章已发布，M4 尚未验收）

M1 已实现模型 API、统一消息、最小 Shell Agent、运行限制、CLI、默认离线测试、真实模型测试隔离、Ubuntu／Windows CI 和第 1–5 章书籍内容。第 6 章已将主循环迁移到原生 Tool Calling，新增供应商无关的 ToolCall、tool 结果消息、ToolRegistry、JSON Schema 执行前校验和顺序多调用；主 Agent 不再使用文本 `parse_action()`，`protocol.py` 仅为前序章节保留。

第 7 章已新增 `Workspace` 与 `list_files`、`read_file`、`search_text` 三个只读工具。文件工具只接受 Workspace 相对路径，通过 `resolve()` 和 `relative_to()` 检查真实路径；列表与目录搜索跳过符号链接，读取允许解析后仍在根内的链接目标。单文件默认最多 256 KiB，`content` 默认最多 12,000 字符，列表／读取／搜索默认返回 200 项，并有相应的行数、匹配数和候选文件扫描上限。

第 8 章已新增 `write_file`、`edit_file` 和独立 `--allow-write`。已有文件必须在同一 `Workspace` 实例中完整读取，修改前以原始字节 SHA-256 检测外部变化，成功修改后旧授权失效；截断读取、搜索、列表和跨实例读取不授权。编辑只接受唯一精确匹配并识别重叠匹配，保留 BOM 和未修改区域的换行；写入与编辑结果均受 256 KiB 预算约束，通过同目录临时文件、`flush()`／`fsync()` 和一次 `os.replace()` 完成。`.git`、`.env` 及变体和常见私钥文件受写入保护，`.env.example` 是明确例外。默认 CLI 仍只读，`--allow-write` 与 `--allow-shell` 互不隐含；Workspace 和敏感路径清单都不是沙箱，获授权的 Shell 可绕过文件工具规则。

第 9 章已新增通用 `ToolResult.final_answer`、`CommandJournal`、`GitDiffProvider` 和 `FinishTool`。Agent 不特判 `finish` 工具名；单个终止工具先追加 tool 消息再直接返回，不多调模型，多工具响应中的终止结果转为可恢复 `invalid_finish`。Shell handler 记录原始命令与真实 `CommandResult`；finish 只接受同一原始命令最近一次成功且未超时的证据，不自行重跑测试。Git diff 使用固定 argv、真实 Workspace cwd、超时和字符预算，范围是工作树相对索引的 tracked 文件差异，可能包含用户已有修改且不包含 untracked 文件，不得称为 Agent 专属变更或检查点。只有 `allow_shell=True` 才注册 finish，写与 Shell 授权继续独立。

第 10 章已将 `Model.complete()`、`ToolRegistry.dispatch()`、`Executor.execute()` 和 `Agent.run()` 统一迁移为异步契约。模型使用 `httpx.AsyncClient` 和可注入异步 sleep，请求与退避取消自然传播；Registry 只对 awaitable 结果 await，文件工具与 FinishTool 仍为同步 handler。ShellExecutor 使用原生 asyncio 子进程和持久 communicate Task，超时在清理后返回 `exit_code=None, timed_out=True`，主动取消在清理后重新抛出 CancelledError。POSIX 使用独立进程组与 SIGTERM／SIGKILL，Windows 使用 CREATE_NEW_PROCESS_GROUP 和固定 argv 的 `taskkill /PID <pid> /T /F`。清理只覆盖普通受管派生进程，不是沙箱；取消不是回滚，同步 handler 只能在 await 边界前后取消。CLI 保留同步 main，以一次 `asyncio.run()` 管理 AsyncClient 和 Agent，Ctrl+C 契约返回 130；取消中的 Shell 不写 CommandJournal，不计连续错误，不发起额外模型请求。

第 11 章已新增 `events.py` 与八类不可变内存事件，使用独立 `run_id`、`turn_id`、严格递增 `sequence` 和 Step 编号关联事实。`EventDispatcher` 同步按订阅顺序广播，使用监听器快照并支持幂等退订；订阅者异常原样传播，不转成运行失败或取消。`Model.complete()` 仍是完整响应契约，不新增流式 delta。工具按 `call_id` 关联开始与结果，finish 先结果后完成，普通失败与取消分别发布 `RunFailed` 和 `RunCancelled`，取消工具没有伪造结果。`AgentResult`、CLI 输出与参数不变。事件可能含敏感内容，不得视为已脱敏或可持久化日志。实施计划为 `docs/superpowers/plans/2026-12-04-chapter-11-event-protocol.md`。本机离线筛选 212 项通过、5 项跳过、2 项取消选择；默认全量 212 项通过、7 项跳过；全仓 Ruff、模块入口、书籍构建、本章 HTML 与两张 SVG 解析均通过。实现提交 `f403229` 的 CI 运行 `47155149207` 第 2 次尝试通过，Publish book 运行 `47155149058` 成功，线上正文和两张 SVG 已核对；首次 Windows 失败及重跑原因保留在 README 和实施记录中。本机 console 入口仍受 `.pth` GBK 问题阻断；真实模型未验证。

第 12 章已新增 `session_records.py`、`sessions.py` 和可选 `SessionSink`。每个 JSONL 首行是 `format_version = 1` 的版本头，所有记录有唯一 `event_id`，`parent_id` 当前只构成线性追加链；消息与八类运行事件显式编码，完整响应、Usage、ToolCall、ToolResult 和空响应反馈均可恢复。Writer 以 UTF-8 单行 JSON 只追加，`flush()`／`fsync()` 成功后才推进内存父链；相邻 `.jsonl.lock` 通过独占创建拒绝第二 Writer，不自动清遗留锁。会话位于平台用户数据目录并支持 `CODING_AGENT_DATA_DIR`，测试统一隔离临时目录。CLI 默认新会话，`--resume` 只选择当前 resolved workspace 最近修改且最后正常完成的会话，加载 message 后生成新 Run／Turn；失败、取消和未完成 Run 不自动恢复或重放工具。实施计划为 `docs/superpowers/plans/2026-12-04-chapter-12-jsonl-session-resume.md`。本机默认全量 250 项通过、7 项跳过，离线筛选 250 项通过、5 项跳过、2 项取消选择；两个独立进程恢复场景、全仓 Ruff、模块入口帮助、书籍构建、本章 HTML 和两张 SVG 解析均通过。实现提交 `1f6d008` 的 CI 运行 `47345357447` 已在 Ubuntu 和 Windows 全部通过，包括 console 与 module 入口；Publish book 运行 `47345357467` 的构建与 Pages 部署均成功，线上正文和两张 SVG 已核对。本机 console 仍受 `.pth` GBK 问题阻断；真实模型未验证。

第 13 章已新增 `session_tree.py`，把单个 JSONL 扩展为只追加会话树。版本头仍是唯一根锚点，普通消息与八类运行事件构成内容节点；`branch_selected` 只记录 parent、target_event_id 和 fork／switch reason，run_id／turn_id 必须为 null，不进入内容树、活动路径或模型消息。fork 允许任意内容节点，switch 只允许内容叶；普通内容必须连接当前活动节点，选择后的新内容连接 target。Writer 在写盘前由 SessionTree 校验，flush／fsync 成功后才 commit 并追加 records。普通 resume 只校验活动路径并仍拒绝失败、取消和未完成 Run；从旧 Run 中间选择后，`run_reset_index` 只允许选择位置后的第一个新 RunStarted 替换旧未完成边界，普通嵌套 Run 仍拒绝。显式选择可以离开异常活动分支，但不重放工具、不回滚工作区或 Git。CLI 的 `--resume`、`--fork EVENT_ID`、`--switch EVENT_ID` 互斥，成功 stdout 仍只有最终回答；EVENT_ID 目前从会话记录获取，没有交互式节点浏览器。Agent 源码与 SessionSink 契约不变。实施计划为 `docs/superpowers/plans/2026-12-05-chapter-13-session-tree-branching.md`。本机默认全量 290 项通过、7 项跳过，离线筛选 290 项通过、5 项跳过、2 项取消选择；两进程普通恢复与三进程分支场景均通过。全仓 Ruff、模块入口、书籍构建、本章 HTML 和两张 SVG 解析均通过；本机 console 仍受 `.pth` GBK 问题阻断。实现提交 `48e5193` 的 CI 运行 `47407801666` 已在 Ubuntu 和 Windows 全部通过，包括 console 与 module 入口；Publish book 运行 `47407801554` 的构建与 Pages 部署均成功，线上正文和两张 SVG 已核对。真实模型未验证。

第 14 章已新增 `permissions.py`、`project_permissions.py` 和统一权限入口，并已发布。七个内置工具始终注册并显式声明 READ／WRITE／SHELL；有效调用按“JSON／Schema → Approval Service → PermissionChecked 审计 → handler”执行。规则优先级固定为 `deny > ask > allow`，与书写顺序无关；read-only 硬拒绝写入和 Shell，supervised 默认逐次询问写入和 Shell，非交互环境失败关闭。autonomous 必须显式使用本次 `--trust-workspace`，写入默认允许，Shell 只接受完整 command 字符串的精确 allow，危险标记继续拒绝；旧 `--allow-shell` 在 autonomous 下属于配置错误。项目规则仅在信任后读取 `.coding-agent/permissions.toml`，严格校验 UTF-8、TOML、字段、类型、65,536 字节上限、普通文件与最终符号链接；信任不持久化，也不跨恢复、fork、switch 或进程传播。PermissionChecked 是第九类运行事件和会话树内容节点，不进入模型消息；FORMAT_VERSION 仍为 1，并已在 `session_tree.py` 的 `_CONTENT_KINDS` 注册新 kind。审批摘要不含完整写入或编辑参数，每次 ask 重新审批，取消审计后重新抛出 CancelledError，不伪造工具结果。统一权限、Workspace、危险标记和信任均不是沙箱，本章不提供无人值守 autonomous。实施计划为 `docs/superpowers/plans/2026-12-05-chapter-14-permissions-and-trust.md`。七类综合权限场景通过；默认全量 358 项通过、7 项跳过，离线筛选 358 项通过、5 项跳过、2 项取消选择，5 项符号链接跳过均因 Windows 权限。全仓 Ruff、模块入口和书籍构建通过，本章 HTML 及源目录和 `site/` 中两张 SVG 均通过解析。实现提交 `0d85003` 的 CI 运行 `47482938673` 已在 Ubuntu 和 Windows 全部通过，包括 console 与 module 入口；Publish book 运行 `47482938714` 的构建与 Pages 部署均成功，线上正文、路线页和两张 SVG 已核对。本机 console 仍因既有 `.pth` GBK 解码错误退出，未验证；真实模型和真实终端人工输入未验证。

第 15 章已复用既有 Executor Protocol，并新增 `docker_executor.py`。`build_tools()` 与 CLI 后端工厂现在消费 Executor；默认 local，Docker 使用 `python:3.12-alpine` 和 `--pull never`，每次命令创建唯一命名的临时 Linux 容器。固定无网络、只读根、cap-drop、no-new-privileges、PIDs／内存／CPU 限制、init 和 64 MiB tmpfs `/tmp`；仅 resolved Workspace 可写挂载到 `/workspace`，POSIX 使用当前 UID/GID。Docker CLI 与容器均不隐式继承 API Key。正常退出由 `--rm` 清理，超时和取消按名称 `docker rm --force`；超时清理后返回结构化结果，取消清理后重新抛出，清理失败不伪装成功。非交互 autonomous＋local 在创建会话前退出 2，交互 local autonomous 保持兼容。权限、事件、会话树、CommandJournal 和 finish 路径不变。真实 Docker 测试使用 `docker` marker 与 `CODING_AGENT_RUN_DOCKER_TESTS=1`，默认跳过；CI 仅 Ubuntu 显式拉取镜像并运行。默认全量 370 项通过、9 项跳过，离线全量 370 项通过、5 项跳过、4 项取消选择。全仓 Ruff、模块入口、非交互失败关闭、书籍构建、本章 HTML 和源目录／`site/` 两张 SVG 解析均通过；本机 console 仍受 `.pth` GBK 问题阻断。本机没有 Docker CLI，本机真实 Docker 未验证。实现提交 `8538c42` 的 CI 运行 `47498222561` 已在 Ubuntu 和 Windows 全部通过，包括两个 CLI 入口、Ruff、离线测试和书籍构建；Ubuntu 的镜像拉取与真实 Docker 集成测试步骤成功。Publish book 运行 `47498222560` 的构建与 Pages 部署均成功，线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。

第 10 章实施计划位于 `docs/superpowers/plans/2026-12-03-chapter-10-async-cancellation.md`。当前本地基线为离线筛选 195 项通过、5 项跳过、2 项取消选择；默认全量 195 项通过、7 项跳过。Windows 本机真实父子进程树超时与取消清理测试已通过。静态检查、格式检查和模块入口帮助通过；`zensical build --clean` 报告无问题，第 10 章 HTML 和两张 SVG 已进入 `site/`，两张 SVG 均通过 XML 解析。实现提交 `6cbe5cf` 的 CI 运行 `47144026851` 已在 Ubuntu 和 Windows 全部步骤通过，包括 console 与 module 入口；Publish book 运行 `47144026774` 的构建和 Pages 部署均成功，线上第 10 章正文和两张 SVG 均已核对。POSIX 分支已有 Ubuntu CI 验证，但 POSIX 本机验证未执行；本机 console 入口仍受既有 `.pth` GBK 解码问题阻断，未验证。第 10 章真实模型与真实终端 Ctrl+C 仍未验证；不得把历史章节或其他环境的发布结果写成本机结果。

第 9 章实施计划位于 `docs/superpowers/plans/2026-12-03-chapter-09-bug-fix-workflow.md`。Fake Model 已在临时 Python Git 仓库中驱动真实 Workspace 编辑、ShellExecutor、pytest 和 Git 完成“读取源码与测试 → 失败测试 → 精确编辑 → 同命令成功测试 → finish”六步闭环；另有模糊编辑恢复和无命令证据拒绝完成场景。当前本地基线为离线筛选 185 项通过、5 项跳过、2 项取消选择；默认全量 185 项通过、7 项跳过。5 项 Workspace 跳过均因当前 Windows 用户缺少符号链接权限，其中 2 项涉及写入符号链接；默认全量另外跳过 2 项真实模型测试。静态检查与格式检查通过，模块入口帮助已验证；`zensical build --clean` 构建成功且无 Broken link，第 9 章 HTML 和两张 SVG 均已进入 `site/`，两张 SVG 均通过 XML 解析。已安装脚本入口仍被本机既有 `.pth` GBK 解码问题阻断，本机 console 入口未验证。实现提交 `edb92dc` 的 CI 运行 `46927685235` 已在 Ubuntu 和 Windows 全部步骤通过，包括 console 与 module 入口；Publish book 运行 `46927685320` 的构建和 Pages 部署均成功，线上第 9 章正文、路线页和两张 SVG 均已核对。本章真实模型测试与真实模型完整 Bug 修复场景尚未运行。

第 8 章历史记录继续保留：实施计划为 `docs/superpowers/plans/2026-12-02-chapter-08-safe-write-and-edit.md`。2026-12-02 使用 DeepSeek `deepseek-flash` 显式运行并通过当时 2 项 live 测试；另在临时工作区以真实 Agent 完成 `read_file → edit_file → read_file`，共 4 步，未注册 Shell，重读和最终字节确认修改成功，临时工作区已清理。该章提交 `01f5754` 的 CI 运行 `46911274275` 已在 Ubuntu 和 Windows 全部步骤通过；Publish book 运行 `46911274063` 的构建与 Pages 部署均成功，线上主页、正文和两张 SVG 均已核对。

第 7 章历史记录继续保留：实施计划为 `docs/superpowers/plans/2026-12-01-chapter-07-workspace-and-read-tools.md`。2026-12-02 使用 DeepSeek `deepseek-flash` 显式运行并通过当时 2 项 live 测试，另完成三工具默认只读 CLI 闭环；提交 `aca0bee` 的 CI 运行 `46890514259` 和 Publish book 运行 `46890514249` 均已成功，线上正文、导航和两张 SVG 已核对。

第 6 章历史记录继续保留：2026-12-01 使用 DeepSeek `deepseek-flash` 显式运行并通过当时 2 项 live 测试及一次只读命令 CLI 闭环；提交 `bf1ab95` 的 CI 运行 `46667307819` 和 Publish book 运行 `46667307707` 均已成功。这些历史结果不代表第 9 章已经完成同类验证。

第 14 章和第 15 章均已发布。第 15 章“Executor 抽象与 Docker 隔离”的实施计划为 `docs/superpowers/plans/2026-12-05-chapter-15-executor-docker-isolation.md`。第 16 章“崩溃恢复与副作用不重放”已实现并随提交 `1117071` 发布，实施计划为 `docs/superpowers/plans/2026-12-06-chapter-16-crash-recovery.md`，设计规格为 `docs/superpowers/specs/2026-12-05-chapter-16-crash-recovery-design.md`。新增 OS 会话锁、严格 JSONL 行级诊断、活动 Run 分析、两类中断事件与显式 `--recover`；恢复只追加诊断，不自动重放、不回滚 Workspace、不修复损坏记录。原始实现默认全量 412 项通过、9 项跳过，离线全量 412 项通过、5 项跳过、4 项取消选择；Ruff、模块入口、真实跨进程崩溃、本地书籍构建与四份 SVG 解析通过。Publish book 运行 `47625768256` 成功，线上正文、路线页与两张 SVG 已核对，线上 SVG 均通过 XML 解析。CI 运行 `47625768260` 的 Ubuntu 作业通过，Windows 在既有 Shell 超时用例的第二次进程等待中失败；已新增回归测试并移除重复 `process.wait()`，完成等待统一由既有 `communicate()` 任务拥有。修复后默认全量 413 项通过、9 项跳过，离线全量 413 项通过、5 项跳过、4 项取消选择，执行器 9 项、Ruff 和格式检查通过；修复提交 `c7db88c` 已推送；CI 运行 `47629890850` 的 Ubuntu 与 Windows 作业全部通过，Ubuntu 真实 Docker 步骤成功；Publish book 运行 `47629890700` 的构建与 Pages 部署成功，线上第 10 章、第 16 章和路线页已核对。真实 dogfooding 因受控环境未配置凭据而未验证，M3 保持未验收。第 13 章的会话树只改变模型历史，第 14 章的统一权限不等于工作区回滚或工具副作用撤销，第 15 章的 Docker 隔离也不等于自动崩溃恢复或绝对安全边界。不要提前实现或搭建后续章节的空目录与骨架，包括扩展系统、MCP、子 Agent、ACP、SSH 或完整目标架构；不要用一次大型实现代替渐进交付。

第 17 章“流式交互终端”已随提交 `b99b33e` 发布；实施计划为 `docs/superpowers/plans/2026-12-06-chapter-17-streaming-terminal.md`，设计规格为 `docs/superpowers/specs/2026-12-06-chapter-17-streaming-terminal-design.md`。`streaming.py` 只负责 SSE 字节分帧和完整流式响应组装，`model.py` 负责 HTTP SSE、重试和公共 `ModelStreamEvent`，Core 的 `agent.py` 区分临时 `ModelTextDelta` 与持久完整事实，`terminal_render.py` 只做安全有界显示，`terminal.py` 管理五命令行式 REPL 和会话生命周期，`cli.py` 负责完整 TTY 入口与会话内组件 factory。模型与 HTTP client 可复用，Workspace、Executor、ToolRegistry、ApprovalService、CommandJournal、FinishTool、Dispatcher 与 Renderer 必须随会话重建。第 17 章书籍位于 `book/reliability/`。默认全量收集 505 项，494 项通过、11 项跳过；离线全量 494 项通过、5 项跳过、6 项取消选择。Ruff、85 个文件格式检查、模块入口、本地书籍构建、M4 导航和四份 SVG 解析通过；本机 console 入口仍受既有 `.pth` GBK 问题阻断。CI 运行 `47653483080` 的 Ubuntu 与 Windows 作业全部通过，包括两个 CLI 入口、Ruff、离线测试和书籍构建，Ubuntu 真实 Docker 集成测试成功；Publish book 运行 `47653483148` 的构建与 Pages 部署成功，线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。真实流式模型和真实 REPL 人工 dogfooding 未验证，M3／M4 均未自动验收。

第 18 章“Token 预算与上下文压缩”已随实现提交 `36a364a` 发布；设计规格为 `docs/superpowers/specs/2026-12-06-chapter-18-token-budget-context-compaction-design.md`，实施计划为 `docs/superpowers/plans/2026-12-07-chapter-18-token-budget-context-compaction.md`。新增 `context_budget.py` 负责显式预算、完整请求估算、Usage 前缀基线、模型视图与工具交换校验，`compaction.py` 负责安全切点、单轮结构化摘要、摘要输入省略和收益检查。`compaction` 是只追加持久事实，FORMAT_VERSION 仍为 1；原始 messages 不被改写，Agent 通过 `ModelView` 发送 synthetic 摘要与原始保留后缀。每次调用最多压缩一次、溢出重试一次，普通 400 不触发压缩；CLI 仅增加 `--context-window-tokens`，没有 `/compact` 或 Token `/status`。本机因既有 `.pth` GBK 问题，测试使用 `PYTHONPATH='<workspace>/src;<workspace>/.venv/Lib/site-packages' .venv/Scripts/python.exe -S -m pytest`，Ruff 使用同一入口 `-S -m ruff`；书籍构建使用 `-S -m zensical build --clean`。专项集合分别取得 47、54、66、45、36、74、36、69 项通过，综合修复／恢复与默认 live 隔离为 3 项通过、5 项跳过；这些集合重叠，不得相加为全量。默认全量收集 544 项，532 项通过、12 项跳过；离线全量 532 项通过、5 项跳过、7 项取消选择。全仓 Ruff、92 个文件格式检查、书籍构建、本章 HTML、M4 导航和四份 SVG 解析通过；两个普通 uv 入口仍被 `.pth` GBK 问题阻断，隔离模块入口帮助成功。CI 运行 `47869761042` 的 Ubuntu 与 Windows 作业全部通过，包括两个 CLI 入口、Ruff、离线测试和书籍构建；Ubuntu 真实 Docker 集成测试成功。Publish book 运行 `47869761239` 的构建与 Pages 部署成功，线上正文、路线页和两张 SVG 已核对，线上 SVG 均通过 XML 解析。真实模型、supervised dogfooding 和真实服务商上下文溢出仍未验证；本章完成不自动代表 M4 验收。

## 核心原则

1. **渐进复杂**：每个阶段保持可运行、可测试、可讲解，只添加当前问题需要的抽象。
2. **核心与界面分离**：Core 不依赖终端输入输出；终端、其他界面和模型适配器通过明确边界接入。
3. **事件与消息分离**：运行事件用于界面和观测，模型消息用于模型上下文，不将二者混为一种数据结构。
4. **安全由机制保证**：权限、路径边界和副作用控制不能依赖提示词或模型自律。
5. **历史可追溯**：原始会话历史只追加；压缩和上下文编辑只改变模型视图，不改写原始记录。
6. **默认离线**：普通开发和测试不依赖真实模型、网络或付费 API。
7. **保持简单**：优先清晰的数据流和小接口；没有当前调用者或测试支撑的通用抽象不予添加。

## uv 与依赖

- 使用 uv 管理项目和虚拟环境，不在项目内混用手工 `pip install` 环境。
- 添加运行依赖使用 `uv add <package>`，添加开发依赖使用 `uv add --dev <package>`。
- 新依赖必须有明确必要性；优先使用标准库和小而稳定的库，并说明它解决的问题。
- 提交 `pyproject.toml` 与 `uv.lock`，不要提交 `.venv`、缓存、密钥或本地环境文件。
- 使用 `uv sync` 同步环境，通过 `uv run ...` 执行项目命令。

项目配置落地后，常用命令约定为：

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format .
```

书籍工具链配置落地后，再使用：

```bash
uv run zensical serve
uv run zensical build
```

命令只有实际运行成功后才能报告为通过；配置文件尚不存在时，不声称其已可用。

## 代码约定

- 采用 `src` 布局；测试放在 `tests/`，书籍源文件放在书籍配置约定的目录中。
- 只为当前里程碑创建需要的模块，避免一次性生成完整目录树。
- 公共接口和核心数据结构使用明确类型标注；跨层传递优先使用不可变或语义清晰的数据对象。
- 路径处理使用 `pathlib`，不要用字符串拼接模拟路径语义。
- 错误按可处理的原因分类，保留异常上下文；避免宽泛捕获后静默忽略，也不把编程错误包装成正常结果。
- 模型、进程、文件系统和终端之间保持明确依赖方向，不让 Core 反向依赖具体界面。
- 同时考虑 Windows 与 Linux 的路径、换行、Shell、编码和子进程差异；不要假设存在 POSIX Shell。
- 外部进程必须设置明确的参数、工作目录、超时和输出处理策略；不得用不受控的字符串拼接构造 Shell 命令。
- 改动保持局部，不顺手重构无关模块。

## 测试要求

- 行为变化必须配有相应测试；缺陷修复先覆盖可复现行为，再实施修复。
- 核心循环和工具调度默认使用 Fake Model 做离线、确定性测试，不依赖模型碰巧返回预期文本。
- 真实模型或网络测试单独标记并默认隔离，不得成为普通贡献者运行测试的必要条件。
- 测试应验证可观察行为和边界条件，而不是复制实现细节。
- 不得通过删除测试、弱化断言、扩大豁免或反复重试来掩盖失败。
- 修复失败前先定位原因；无法复现或无法运行时，记录事实，不猜测结论。
- 回复中只列出实际执行过的检查及结果；未执行的检查明确标注“未验证”。

## 安全与副作用

- API Key、Token 等秘密只能来自受控环境或安全配置，不写入仓库、示例、日志、测试夹具或会话内容。
- 文件工具必须限制在授权工作区内，并处理符号链接、路径穿越和绝对路径等逃逸方式。
- 有副作用的工具调用不得仅因超时、重连或进程重试而自动重放。
- 项目级配置、 hooks 和扩展属于可执行信任边界，加载前需要明确的信任规则。
- 本地 Workspace 只是工作目录边界，不等于安全沙箱；文档和输出不得混淆二者。
- 默认最小权限；新增危险能力时，同时设计拒绝路径、审计信息和测试。

## 书籍与文档

- 代码行为发生变化时，同步更新对应章节、示例和检查点，避免书籍与实现漂移。
- 章节按“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”组织。
- 示例必须来自当前真实实现；命令、输出和测试结果不得虚构。
- 参考其他项目时，区分事实、源码观察和本项目设计决策，不把参考实现直接描述成本仓库已有能力。
- 代码采用 MIT 许可证，书籍采用 CC BY 4.0；新增第三方内容时保留其原始许可和来源。

## Git 与改动范围

- 未经用户明确要求，不初始化仓库，不执行 commit、push、reset、rebase 或其他 Git 写操作。
- 不覆盖、回滚或删除用户已有改动；发现无关修改时保留并说明。
- 每次改动只服务当前任务，避免混入格式化、重命名或目录调整等无关变化。
- 不将生成物、虚拟环境、密钥和临时文件提交到仓库。

## 完成标准

任务完成前确认：

- 改动仍在当前里程碑和请求范围内。
- 相关测试与 lint 已实际运行，并如实记录结果；无法运行时说明原因和未验证范围。
- 安全边界、失败路径和跨平台影响已按改动需要检查。
- 对应书籍和文档已与代码行为同步。
- 交付说明只陈述已经发生且可验证的结果，不提前宣称后续能力已完成。
