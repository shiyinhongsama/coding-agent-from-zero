# 从 0 构建编码智能体

一本中文开源书籍，以及与其同步演进的 Python 编码 Agent 实现。

项目采用**渐进式内核路线**：先运行一个无框架的最小 Agent，再逐步加入模型边界、动作协议、Shell 执行、Observation 和运行限制。书籍与日常使用的 Agent 共用同一套主线实现，开篇最小脚本仅用于建立直觉，不维护彼此分叉的“教程版”和“产品版”。

## 当前状态

项目处于 **M1：最小闭环** 阶段，已完成：

- 无框架、可连接真实 OpenAI-compatible 服务的最小开篇示例
- OpenAI-compatible 模型适配器、统一消息和错误分类
- 最小 Bash 动作协议与解析器
- 跨平台 ShellExecutor、超时和输出截断
- Observation 格式化
- 带步数、总时间和连续错误限制的 Agent 循环
- 基于 Fake Model 的离线确定性测试

当前包含 **42 项离线测试**。CLI 和真实模型在线测试尚未完成；当前请以书籍、源码和离线测试为主。

## 在线阅读

书籍通过 GitHub Actions 自动构建并发布到 GitHub Pages：

**[从 0 构建编码智能体](https://shiyinhongsama.github.io/coding-agent-from-zero/)**

## 书籍章节

1. [开发环境与第一次模型调用](book/foundations/01-first-model-call.md)
2. [让模型采取行动](book/foundations/02-actions-and-observations.md)

后续章节将依次完成最小 Agent 闭环、CLI、本机执行边界和 M1 工程化检查点。

## 本地阅读

要求 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync
uv run zensical serve
```

构建静态书籍：

```bash
uv run zensical build
```

构建结果位于 `site/`，该目录不纳入版本控制。

## 运行测试

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

普通测试不需要真实模型、网络或 API Key。执行器测试会在临时目录启动受控的本机 Python 子进程。

## 项目结构

```text
book/                 中文书籍与原创 SVG 技术图
src/coding_agent/     模型、协议、执行器与 Agent 核心
tests/                离线单元测试
docs/                 架构设计与里程碑实施计划
pyproject.toml        Python 与工具链配置
zensical.toml         书籍站点配置
```

## 安全边界

当前 ShellExecutor 会以当前操作系统用户权限执行命令。`cwd=workspace` 只设置子进程工作目录，**不是安全沙箱**；超时也不是权限控制。请只在临时目录或可信仓库中实验，不要向实验环境注入不必要的凭据。

## 许可证

- `src/`、`tests/` 及配套代码采用 [MIT License](LICENSE)。
- `book/` 中的文字与原创技术图采用 [Creative Commons Attribution 4.0 International](LICENSE-BOOK)。

引用或改编书籍时，请注明原项目与作者，并标明所作修改。
