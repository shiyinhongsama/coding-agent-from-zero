# 全书路线

本书采用渐进式内核路线：每章解决一个明确问题，每个里程碑用一个综合场景把此前能力连接起来。书籍与长期使用的 Agent 共用同一套 Python 实现。

> **当前进度**：第 1–16 章已完成并发布；第 16 章的 Windows CI 回归修复已发布并完成双平台验证。M1 已验收，M2 核心离线综合场景已验收，M3 仍在进行。第 16 章新增跨平台 OS 会话锁、严格 JSONL 行级诊断、活动 Run 恢复分析、`ToolCallInterrupted`、`RunInterrupted` 和显式 `--recover`；恢复只追加必要标记与诊断，不自动重放旧工具、不回滚 Workspace，也不自动修复损坏记录。提交 `1117071` 的 Publish book 运行 `47625768256` 成功，线上正文和两张 SVG 已核对；CI 运行 `47625768260` 的 Ubuntu 作业通过，Windows 作业暴露既有执行器的重复进程等待问题。回归测试与局部修复已完成，修复后默认全量 413 项通过、9 项跳过，离线全量 413 项通过、5 项跳过、4 项取消选择；Ruff 和格式检查通过。修复提交 `c7db88c` 已推送；CI 运行 `47629890850` 的 Ubuntu 与 Windows 作业全部通过，Ubuntu 真实 Docker 步骤成功；Publish book 运行 `47629890700` 的构建与 Pages 部署成功，线上第 10 章、第 16 章和路线页已核对。真实模型 dogfooding 未验证，M3 未验收。

正文共 35 章。第 1–31 章覆盖 M1–M6，完成后支撑 v1.0 发布；第 32–35 章属于 M7 进阶内容，不阻塞 v1.0。

## 第一部分：最小闭环｜M1

**阶段成果**：从命令行运行一个具有明确限制与本机执行风险边界的最小 Shell Agent。

1. [开发环境与第一次模型调用](foundations/01-first-model-call.md)
2. [让模型采取行动](foundations/02-actions-and-observations.md)
3. [最小 Agent 闭环与运行限制](foundations/03-agent-loop-and-limits.md)
4. [命令行入口与本机执行边界](foundations/04-cli-and-execution-boundary.md)
5. [测试隔离、跨平台 CI 与 M1 验收](foundations/05-test-isolation-and-m1-acceptance.md)

## 第二部分：可靠修改代码｜M2

**阶段成果**：Agent 能阅读仓库、精确修改文件、运行测试并展示 Git diff，完成一个小型 Bug 修复闭环。

6. [从文本动作到原生 Tool Calling](foundations/06-native-tool-calling.md)
7. [Workspace 与仓库阅读工具](foundations/07-workspace-and-read-tools.md)
8. [安全写入与精确编辑](foundations/08-safe-write-and-edit.md)
9. [复现失败测试，完成第一次 Bug 修复](foundations/09-bug-fix-workflow.md)

## 第三部分：可恢复的持久内核｜M3

**阶段成果**：支持取消、事件、持久会话、统一权限和隔离执行，可以开始处理低风险真实任务。

10. [异步化、取消与进程清理](foundations/10-async-cancellation.md)
11. [事件协议：分离运行事实与模型消息](foundations/11-event-protocol.md)
12. [JSONL 会话与断点恢复](core/12-jsonl-session-resume.md)
13. [会话树、分叉与分支切换](core/13-session-tree-branching.md)
14. [统一权限、审批与工作区信任](core/14-permissions-and-trust.md)
15. [Executor 抽象与 Docker 隔离](core/15-executor-docker-isolation.md)
16. [崩溃恢复与副作用不重放](core/16-crash-recovery.md)

## 第四部分：成为日常工具｜M4

**阶段成果**：形成适合日常使用的版本，达到 Daily Driver 验收标准。

17. 流式交互终端
18. Token 预算与上下文压缩
19. 模型能力、运行时切换与适配器边界
20. 分层配置与 AGENTS.md
21. Skills：可复用的提示词与资源包
22. Git 检查点与变更审查

## 第五部分：接入个人工作流｜M5

**阶段成果**：CLI、结构化输出和 Python API 共用同一内核，可接入个人脚本与自动化流程。

23. 单次模式与 stream-json
24. Python API 与可嵌入运行时
25. 后台命令与任务管理
26. Steer、Follow-up 与运行中队列
27. 诊断、脱敏与任务评测

## 第六部分：稳定的个人扩展体系｜M6

**阶段成果**：完成扩展体系、MCP、兼容迁移和跨平台验收，发布 v1.0。

28. 扩展生命周期与 Hooks
29. Python 扩展：自定义工具与命令
30. 接入 MCP，但不绕过权限
31. 兼容、迁移与 v1.0 发布

## 第七部分：进阶能力｜M7

这些章节根据真实使用需求分别立项，可以调整先后顺序，不阻塞 v1.0。

32. 带人工评审的 Plan Mode
33. 子 Agent 与隔离上下文
34. ACP：连接编辑器的 Agent 协议
35. SSH 与自定义远程 Executor

## 附录

| 附录 | 标题 |
| --- | --- |
| A | OpenAI-compatible 接口与错误分类速查 |
| B | Windows／Linux／macOS 的 Shell、路径与编码差异 |
| C | 会话事件格式与版本迁移 |
| D | 权限模型与威胁建模清单 |
| E | Fake Model、场景测试与评测方法 |
| F | 参考项目的源码阅读地图 |

## 阅读约定

每章按照“学习目标 → 故障或需求 → 原理 → 实现 → 测试 → 对照实验 → 练习 → 源码阅读 → 检查点”展开。已发布章节提供可运行代码和实际验证结果；未发布章节只展示路线，不提前创建空页面。

后续范围可以根据真实实现和 dogfooding 反馈调整，但不会绕过安全、测试、持久化与恢复等基本依赖。
