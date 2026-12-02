# 从 0 构建编码智能体

这不是一本只展示最终架构的书。我们将从一次模型调用开始，逐章制造故障、补充测试，再引入解决故障的抽象。书籍与日常使用的 Agent 共用同一套实现。

## 阅读方式

每章都包含学习目标、故障演示、原理、实现、测试、对照实验、练习、源码阅读和检查点。建议先运行本章代码，再修改参数完成实验，不要只复制最终答案。

## 当前章节

- [第 1 章：开发环境与第一次模型调用](foundations/01-first-model-call.md)
- [第 2 章：让模型采取行动](foundations/02-actions-and-observations.md)
- [第 3 章：最小 Agent 闭环与运行限制](foundations/03-agent-loop-and-limits.md)
- [第 4 章：命令行入口与本机执行边界](foundations/04-cli-and-execution-boundary.md)
- [第 5 章：测试隔离、跨平台 CI 与 M1 验收](foundations/05-test-isolation-and-m1-acceptance.md)
- [第 6 章：从文本动作到原生 Tool Calling](foundations/06-native-tool-calling.md)
- [第 7 章：Workspace 与仓库阅读工具](foundations/07-workspace-and-read-tools.md)

## 后续章节

- 第 8 章：安全写入与精确编辑（M2，尚未开始）。

## 本地阅读

```bash
uv sync
uv run zensical serve
```

构建静态站点：

```bash
uv run zensical build
```

## 安全提示

当前 CLI 默认只提供 Workspace 内的只读文件工具；`--allow-shell` 会额外允许模型生成的 Shell 命令以当前操作系统用户权限执行。Workspace 和命令工作目录都不是安全沙箱，显式确认也不是完整权限系统。请只在临时目录或可信仓库中实验，不要向实验环境注入不必要的凭据。
