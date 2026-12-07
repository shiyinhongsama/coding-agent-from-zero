# 从 0 构建编码智能体

这不是一本只展示最终架构的书。我们将从一次模型调用开始，逐章制造故障、补充测试，再引入解决故障的抽象。书籍与日常使用的 Agent 共用同一套实现。

## 作者清单

- **ShiYinhong**：作者、产品经理、测试员、踩坑人，以及最终拍板“就这么干”的人。
- **大模型老师们**：Kimi、DeepSeek，以及其他参与过思路碰撞、代码讨论和问题排查的模型。它们提供建议与不同视角；所有示例和结论仍由作者验证并负责。

## 创作缘起

我试过市面上各种各样的编码智能体。它们有的聪明，有的快，有的特别会把终端输出说得天花乱坠；也各有让人挠头的时候：上下文一多就忘事，工具一多就显得过于自信，偶尔还会把“我觉得能跑”当成“已经验证通过”。

某天蹲在马桶上，周围既没有 IDE，也没有报错日志，一个念头反而异常清晰：与其永远适应别人的工具，不如自己做一个。以后用自己手搓的智能体写代码、干活，让它按照自己的习惯一点点长大——这件事光是想想就很酷。

于是有了这本书。这里没有一上来就铺满架构图的“终极 Agent”，只有一个能跑的最小程序，以及一次次真实的加能力、踩坑、写测试和重构。我会把每个机制为什么出现、怎么实现、哪里可能出问题都讲清楚。目标也不复杂：做出一个我愿意长期用、出了问题拆得开、想改哪里找得到的编码智能体。

有些项目诞生于车库，有些诞生于深夜的书桌。这个项目诞生于马桶——至少它证明了，那几分钟也不一定要用来刷短视频。

## 阅读方式

每章都包含学习目标、故障演示、原理、实现、测试、对照实验、练习、源码阅读和检查点。建议先运行本章代码，再修改参数完成实验，不要只复制最终答案。

查看[全书路线](roadmap.md)，了解七个部分、35 章正文、附录和里程碑之间的关系。

## 当前章节

### 第一部分：最小闭环（M1）

- [第 1 章：开发环境与第一次模型调用](foundations/01-first-model-call.md)
- [第 2 章：让模型采取行动](foundations/02-actions-and-observations.md)
- [第 3 章：最小 Agent 闭环与运行限制](foundations/03-agent-loop-and-limits.md)
- [第 4 章：命令行入口与本机执行边界](foundations/04-cli-and-execution-boundary.md)
- [第 5 章：测试隔离、跨平台 CI 与 M1 验收](foundations/05-test-isolation-and-m1-acceptance.md)

### 第二部分：可靠修改代码（M2）

- [第 6 章：从文本动作到原生 Tool Calling](foundations/06-native-tool-calling.md)
- [第 7 章：Workspace 与仓库阅读工具](foundations/07-workspace-and-read-tools.md)
- [第 8 章：安全写入与精确编辑](foundations/08-safe-write-and-edit.md)
- [第 9 章：复现失败测试，完成第一次 Bug 修复](foundations/09-bug-fix-workflow.md)

### 第三部分：可恢复的持久内核（M3）

- [第 10 章：异步化、取消与进程清理](foundations/10-async-cancellation.md)
- [第 11 章：事件协议——分离运行事实与模型消息](foundations/11-event-protocol.md)
- [第 12 章：JSONL 会话与断点恢复](core/12-jsonl-session-resume.md)
- [第 13 章：会话树、分叉与分支切换](core/13-session-tree-branching.md)
- [第 14 章：统一权限、审批与工作区信任](core/14-permissions-and-trust.md)
- [第 15 章：Executor 抽象与 Docker 隔离](core/15-executor-docker-isolation.md)
- [第 16 章：崩溃恢复与副作用不重放](core/16-crash-recovery.md)

### 第四部分：成为日常工具（M4）

- [第 17 章：流式交互终端](reliability/17-streaming-terminal.md)
- [第 18 章：Token 预算与上下文压缩](reliability/18-token-budget-context-compaction.md)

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

当前 CLI 默认使用 `supervised`：读取默认允许，写入和 Shell 默认逐次审批；非交互环境没有审批界面时失败关闭。`read-only` 硬拒绝写入和 Shell；`autonomous` 必须配合本次 `--trust-workspace`，Shell 仍需完整命令的精确 allow。旧 `--allow-write` 与 `--allow-shell` 是彼此独立的显式 allow 规则，不再控制工具是否注册。`--executor docker` 可以把命令放入无网络、只读根文件系统的临时 Linux 容器，但 Workspace 挂载仍可写，Docker daemon、宿主机内核、镜像与挂载目录仍是信任边界；删除容器不会回滚文件。统一权限、Workspace、敏感路径清单、工作区信任、危险标记和容器参数都不能被表述为绝对安全保证。请只在临时目录或可信仓库中实验，不要向实验环境注入不必要的凭据。
