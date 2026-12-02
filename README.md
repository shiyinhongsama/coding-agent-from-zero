# 从 0 构建编码智能体

一本中文开源书籍，以及与其同步演进的 Python 编码 Agent 实现。

项目采用**渐进式内核路线**：先运行一个无框架的最小 Agent，再逐步加入模型边界、动作协议、Shell 执行、Observation、运行限制和命令行入口。书籍与日常使用的 Agent 共用同一套主线实现，开篇最小脚本仅用于建立直觉，不维护彼此分叉的“教程版”和“产品版”。

## 当前状态

项目处于 **M1 已验收，M2 进行中（第 7 章完成）**。当前包括：

- 无框架、可连接真实 OpenAI-compatible 服务的最小开篇示例
- OpenAI-compatible 模型适配器、统一消息、错误分类和有限重试
- 原生 Tool Calling、供应商无关的 ToolCall 和 tool 结果消息
- ToolRegistry、JSON Schema 执行前校验、参数错误反馈和顺序多调用
- Workspace 相对路径边界、真实路径与符号链接逃逸检查
- `list_files`、`read_file`、`search_text` 三个结构化只读工具
- 严格 UTF-8、确定性遍历、文件大小、扫描数量和输出截断预算
- 默认只读 CLI；`--allow-shell` 仅额外注册 Shell 工具
- 前序章节使用过的最小 Bash 动作协议与解析器（当前主循环不再使用）
- 跨平台 ShellExecutor、超时、环境白名单和输出截断
- 带步数、总时间和连续错误限制的 Agent 循环
- 基于 Fake Model、MockTransport 和 Stub Executor 的离线确定性测试
- 默认跳过的真实模型 `live` 测试
- Ubuntu／Windows CI，包含两个 CLI 入口、静态检查、离线测试和书籍构建

第 7 章当前本地基线为 **111 项测试通过，5 项默认跳过**：其中 2 项是真实模型隔离，3 项因当前 Windows 用户缺少创建符号链接的权限而跳过。离线筛选运行结果为 **111 项通过、3 项跳过、2 项取消选择**。2026-12-02 已使用 DeepSeek `deepseek-flash` 显式运行并通过 2 项 `live` 测试，并通过 `python -m coding_agent` 在不传 `--allow-shell` 的情况下完成 `list_files`、`read_file`、`search_text` 三工具默认只读闭环，未注册 Shell、未修改文件。

第 7 章提交 `aca0bee` 的 CI 运行 `46890514259` 已在 Ubuntu 和 Windows 通过锁文件安装、两个 CLI 入口、静态检查、格式检查、离线测试和书籍构建；Publish book 运行 `46890514249` 的构建与 Pages 部署均成功，线上第 7 章正文、导航和两张 SVG 已核对。

保留第 6 章历史验证记录：2026-12-01 曾使用 DeepSeek `deepseek-flash` 显式运行并通过当时 2 项 `live` 测试，分别覆盖文本响应和不执行命令的原生工具调用；另通过 `python -m coding_agent` 包入口完成一次只读当前目录查询的完整闭环。第 6 章提交 `bf1ab95` 的 CI 运行 `46667307819` 已在 Ubuntu 和 Windows 通过锁文件安装、两个 CLI 入口、静态检查、离线测试和书籍构建；Publish book 运行 `46667307707` 的构建与 Pages 部署均已成功，线上章节已核对。这些记录不构成本章的真实模型或发布验证。已安装脚本入口仍受本机虚拟环境权限和路径编码影响，未在这台开发机验证。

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

第 8 章将加入安全写入与精确编辑，该阶段尚未开始；M2 综合验收仍留到第 9 章。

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

配置 `OPENAI_API_KEY`、`OPENAI_MODEL` 和可选的 `OPENAI_BASE_URL` 后，默认只有三个只读文件工具：

```bash
uv run coding-agent --prompt "阅读 src 并说明 Agent 的结构"
```

需要模型运行测试或其他本机命令时，才显式增加 Shell：

```bash
uv run coding-agent --prompt "读取代码并运行相关测试" --allow-shell
```

也可以使用同一个入口函数：

```bash
uv run python -m coding_agent --help
```

`--allow-shell` 允许模型生成的命令以当前操作系统用户权限运行，不是沙箱或完整审批机制。请只在临时目录或可信仓库中使用。

## 运行测试

```bash
uv run pytest
uv run pytest -m "not live"
uv run ruff check .
uv run ruff format --check .
```

普通测试不需要真实模型、网络或 API Key。执行器测试会在临时目录启动受控的本机 Python 子进程；无 Shell 仓库阅读测试不会创建 Executor 或启动子进程。真实模型测试同时受 `live` marker 和 `CODING_AGENT_RUN_LIVE_TESTS=1` 环境开关保护，默认跳过。

## 项目结构

```text
book/                 中文书籍与原创 SVG 技术图
src/coding_agent/     模型、协议、执行器、Workspace、工具、Agent 核心与 CLI
tests/unit/           离线单元和控制流测试
tests/e2e/            默认隔离的真实模型测试
docs/                 架构设计与里程碑实施计划
.github/workflows/    跨平台 CI 与书籍发布
pyproject.toml        Python 与工具链配置
zensical.toml         书籍站点配置
```

## 安全边界

三个文件工具只接受 Workspace 相对路径，并检查解析后的真实路径；这不是操作系统级沙箱。ShellExecutor 一旦获授权，会以当前操作系统用户权限执行命令，`cwd=workspace` 只设置子进程工作目录。`--allow-shell` 是一次显式风险确认，不是逐命令审批；超时、步数和输出预算也不是权限控制。请只在临时目录或可信仓库中实验，不要向实验环境注入不必要的凭据。

## 许可证

- `src/`、`tests/` 及配套代码采用 [MIT License](LICENSE)。
- `book/` 中的文字与原创技术图采用 [Creative Commons Attribution 4.0 International](LICENSE-BOOK)。

引用或改编书籍时，请注明原项目与作者，并标明所作修改。
