# 从 0 构建编码智能体

一本中文开源书籍，以及与其同步演进的 Python 编码 Agent 实现。

项目采用**渐进式内核路线**：先运行一个无框架的最小 Agent，再逐步加入模型边界、动作协议、Shell 执行、Observation、运行限制和命令行入口。书籍与日常使用的 Agent 共用同一套主线实现，开篇最小脚本仅用于建立直觉，不维护彼此分叉的“教程版”和“产品版”。

## 当前状态

项目处于 **M1 已验收，M2 进行中（第 6 章完成）**。当前包括：

- 无框架、可连接真实 OpenAI-compatible 服务的最小开篇示例
- OpenAI-compatible 模型适配器、统一消息、错误分类和有限重试
- 原生 Tool Calling、供应商无关的 ToolCall 和 tool 结果消息
- ToolRegistry、JSON Schema 执行前校验、参数错误反馈和顺序多调用
- 前序章节使用过的最小 Bash 动作协议与解析器（当前主循环不再使用）
- 跨平台 ShellExecutor、超时、环境白名单和输出截断
- 带步数、总时间和连续错误限制的 Agent 循环
- 显式 `--allow-shell`、预算参数、输出流和退出码契约的 CLI
- 基于 Fake Model、MockTransport 和 Stub Executor 的离线确定性测试
- 默认跳过的真实模型 `live` 测试
- Ubuntu／Windows CI，包含两个 CLI 入口、静态检查、离线测试和书籍构建

当前本地基线为 **74 项离线测试通过，2 项真实模型测试默认跳过**。2026-12-01 已使用 DeepSeek `deepseek-flash` 显式运行并通过这 2 项 `live` 测试，分别覆盖文本响应和不执行命令的原生工具调用；另通过 `python -m coding_agent` 包入口完成一次只读当前目录查询的完整闭环。第 6 章提交 `bf1ab95` 的 CI 运行 `46667307819` 已在 Ubuntu 和 Windows 通过锁文件安装、两个 CLI 入口、静态检查、离线测试和书籍构建；Publish book 运行 `46667307707` 的构建与 Pages 部署均已成功，线上章节已核对。模块帮助入口和本机包入口已通过；已安装脚本入口仍受本机虚拟环境权限和路径编码影响，未在这台开发机验证。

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

第 7 章将加入 Workspace 与仓库阅读工具，该阶段尚未开始。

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

配置 `OPENAI_API_KEY`、`OPENAI_MODEL` 和可选的 `OPENAI_BASE_URL` 后：

```bash
uv run coding-agent --prompt "查看当前目录并说明结构" --allow-shell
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

普通测试不需要真实模型、网络或 API Key。执行器测试会在临时目录启动受控的本机 Python 子进程。真实模型测试同时受 `live` marker 和 `CODING_AGENT_RUN_LIVE_TESTS=1` 环境开关保护，默认跳过。

## 项目结构

```text
book/                 中文书籍与原创 SVG 技术图
src/coding_agent/     模型、协议、执行器、Agent 核心与 CLI
tests/unit/           离线单元和控制流测试
tests/e2e/            默认隔离的真实模型测试
docs/                 架构设计与里程碑实施计划
.github/workflows/    跨平台 CI 与书籍发布
pyproject.toml        Python 与工具链配置
zensical.toml         书籍站点配置
```

## 安全边界

当前 ShellExecutor 会以当前操作系统用户权限执行命令。`cwd=workspace` 只设置子进程工作目录，**不是安全沙箱**；`--allow-shell` 是一次显式风险确认，不是逐命令审批；超时和步数限制也不是权限控制。请只在临时目录或可信仓库中实验，不要向实验环境注入不必要的凭据。

## 许可证

- `src/`、`tests/` 及配套代码采用 [MIT License](LICENSE)。
- `book/` 中的文字与原创技术图采用 [Creative Commons Attribution 4.0 International](LICENSE-BOOK)。

引用或改编书籍时，请注明原项目与作者，并标明所作修改。
