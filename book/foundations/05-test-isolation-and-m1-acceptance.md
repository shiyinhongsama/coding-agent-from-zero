# 第 5 章：测试隔离、跨平台 CI 与 M1 验收

> **本章主线**：让普通贡献者始终可以离线运行测试，把真实模型调用放到显式边界之外，再用 Ubuntu／Windows CI 重复验证同一份提交。最后把能力清单与验证证据逐项对应，完成 M1 的验收框架。

前四章已经得到一条最小 Agent 命令，但“代码写完”与“可以持续演进”之间仍有一段距离。如果常规测试依赖真实模型，它们会受到网络、费用、配额和模型随机性的影响；如果只在一个操作系统验证，又容易漏掉路径、Shell、换行和子进程差异。

本章不会增加 Agent 的新能力，而是为已有能力建立可重复的验收方式：**默认离线、显式联网、跨平台执行、结果分开报告。**

!!! warning "真实模型测试不是日常测试的前提"
    普通开发、离线 CI 和本书练习都不需要 API Key。只有用户明确设置 `CODING_AGENT_RUN_LIVE_TESTS=1` 并提供自己的模型配置后，live 测试才会访问网络。

!!! note "本章地图"
    **Fake Model／MockTransport／Stub Executor → 默认离线测试 → live 显式隔离 → Ubuntu／Windows CI → M1 验收记录**

**本章关键词**：测试隔离、Fake Model、MockTransport、live marker、skip、deselect、CI matrix、跨平台、验收证据。

## 学习目标

完成本章后，你将能够：

1. 区分单元测试、控制流场景、真实模型测试和 CI 验证。
2. 解释为什么模型替身比真实模型更适合固定 Agent 控制流。
3. 使用 `pytest.mark.live` 与 `skipif` 隔离真实 API。
4. 区分默认全量运行中的 skipped 与 marker 过滤中的 deselected。
5. 建立 Ubuntu／Windows GitHub Actions 矩阵，运行相同的离线质量检查。
6. 解释 Action 固定提交、最小权限、锁文件、超时和 `fail-fast: false` 的作用。
7. 把 M1 能力逐项映射到测试、命令或人工检查。
8. 如实区分本地、远端 CI 和真实 API 各自的验证状态。

## 前置知识

你需要已经完成第 1–4 章，并能读懂：

- Fake Model 如何按脚本返回 `ModelResponse` 或异常。
- `httpx.MockTransport` 如何替代真实 HTTP。
- Stub Executor 如何记录命令与剩余预算。
- pytest 的测试发现、`tmp_path`、`monkeypatch` 和 `capsys`。
- GitHub Actions 的基本触发器、job、step 概念。

不要求你已经发布过开源项目，也不要求拥有真实模型配额。

## 故障或需求演示

假设把真实模型调用直接放进默认测试：

```python
def test_agent_works():
    result = real_agent.run("修复这个仓库")
    assert "修复完成" in result.answer
```

这条测试无法稳定回答“我的代码是否正确”：

- 没有网络时，它失败；但控制流可能完全正确。
- 模型回答变化时，它失败；但接口契约可能没有改变。
- 它可能产生费用，甚至执行不希望的命令。
- 新贡献者没有密钥，无法运行完整测试。
- 即使它成功一次，也没有覆盖超时、协议错误和预算耗尽。

另一个极端是只在作者电脑运行测试。Windows 的 PowerShell、路径和编码与 POSIX 不同；一个本机通过的子进程测试，仍可能在另一个平台暴露问题。

!!! abstract "工程视角｜把不确定性放到正确边界"
    模型行为天然有不确定性，控制流测试必须消除它；供应商协议和真实模型行为也有价值，但应放在单独、显式、可记录成本的边界中。

## 原理

### 不同替身固定不同边界

本书已经使用四种主要隔离方式：

| 替身或边界 | 固定什么 | 不验证什么 |
| --- | --- | --- |
| Fake Model | 模型响应顺序、异常和控制流 | 真实 HTTP 与模型质量 |
| MockTransport | HTTP 状态、JSON、重试和请求载荷 | 真实供应商可用性 |
| Stub Executor | 命令、timeout、结构化结果 | 真实 Shell 和进程行为 |
| 临时目录与受控子进程 | 工作区、输出、超时和环境白名单 | 操作系统级安全沙箱 |

它们不是互相替代，而是分层缩小每次测试的故障范围。

![Fake Model、MockTransport、Stub Executor 和临时目录包围 Agent 控制流，真实 API 位于默认测试边界之外](../assets/images/chapter-05/offline-test-boundary.svg)

*图 5-1　默认离线边界。核心控制流和基础设施契约可以分别验证，真实 API 只在显式开关后出现。*

### skipped 与 deselected 不是同一状态

本章提供两种常用命令：

```bash
uv run pytest -q
uv run pytest -m "not live" -q
```

第一条会发现 live 测试，但因为环境开关未启用而显示 **SKIPPED**。第二条在收集阶段按 marker 过滤，显示 **deselected**。

两者都不是失败，但含义不同：前者明确报告“这项测试存在且被跳过”，后者强调“本次运行主动排除这一组测试”。

### CI 矩阵重复相同契约

一份提交进入两个独立 job，每个 job 都安装 Python 3.12 和锁定依赖，验证两个 CLI 入口，再运行 Ruff、格式检查、离线测试和书籍构建。

![同一次 push 或 pull request 在 Ubuntu 和 Windows 两个独立 job 中执行相同检查](../assets/images/chapter-05/ci-matrix.svg)

*图 5-2　跨平台 CI 矩阵。两个入口帮助命令也进入 CI，用于复验本机受环境限制的脚本入口。*

矩阵不是把同一个结果复制两次。它让平台相关故障有独立证据。`fail-fast: false` 保证一个平台失败时，另一个平台仍然运行到结束。

### 验收必须区分四类事实

1. **实现存在**：源码和测试文件已经创建。
2. **本地检查通过**：某些命令在作者环境实际成功。
3. **远端检查通过**：指定 GitHub Actions job 实际成功。
4. **真实外部契约通过**：真实 API、Docker 或其他外部服务实际验证。

这些事实不能互相替代。本章会保留未验证项，而不是为了“完成”而把它们改成通过。

## 实现

### 1. 用双重条件隔离真实模型

`tests/e2e/test_live_model.py` 的文件级配置如下：

```python
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("CODING_AGENT_RUN_LIVE_TESTS") != "1",
        reason="设置 CODING_AGENT_RUN_LIVE_TESTS=1 后才访问真实模型",
    ),
]
```

这里有两层约束：

- `live` 让调用者可以通过 `-m "not live"` 整组排除。
- `skipif` 让默认全量运行也安全跳过，不因调用者忘记 marker 表达式而联网。

`pyproject.toml` 已声明 marker：

```toml
[tool.pytest.ini_options]
markers = [
  "live: requires a real model API and is skipped by default",
]
```

### 2. 真实模型只验证归一化契约

测试显式读取 `OPENAI_API_KEY`、`OPENAI_MODEL` 和可选的 `OPENAI_BASE_URL`，设置 60 秒 HTTP 超时，并发送一个最小请求：

```python
response = model.complete(
    ModelRequest(
        messages=(Message(role="user", content="Reply with OK."),),
        model=model_name,
        max_tokens=16,
    )
)

assert response.content.strip()
assert response.model
```

它不要求模型回答恰好等于某个长文本，也不执行 Shell。它的目标是验证真实服务能够返回本项目可消费的归一化响应，不是评测编码能力。

### 3. CI 使用固定 Action 与最小权限

`.github/workflows/ci.yml` 的触发器和权限为：

```yaml
on:
  push:
  pull_request:

permissions:
  contents: read
```

checkout 和 setup-uv 使用完整提交 SHA，并保留版本注释。checkout 还设置 `persist-credentials: false`，避免后续步骤无意使用持久凭据。

### 4. 两个平台执行相同步骤

```yaml
jobs:
  test:
    strategy:
      fail-fast: false
      matrix:
        os: [ubuntu-latest, windows-latest]
    runs-on: ${{ matrix.os }}
    timeout-minutes: 15
```

安装锁定依赖后，首先验证两个入口：

```yaml
- name: Verify console entry point
  run: uv run coding-agent --help

- name: Verify module entry point
  run: uv run python -m coding_agent --help
```

随后运行：

```yaml
- name: Check lint
  run: uv run ruff check .

- name: Check formatting
  run: uv run ruff format --check .

- name: Run offline tests
  run: uv run pytest -m "not live" -q

- name: Build book
  run: uv run zensical build --clean
```

CI 没有 `OPENAI_API_KEY`，也不启用 live 开关。真实模型不是合并和书籍构建的必要条件。

## 测试

### 1. 默认运行显示明确跳过

```bash
uv run pytest tests/e2e/test_live_model.py -q
```

本章实际结果：**1 项 SKIPPED**，原因是“设置 `CODING_AGENT_RUN_LIVE_TESTS=1` 后才访问真实模型”。

默认全量运行实际结果：

```text
51 passed, 1 skipped
```

### 2. marker 过滤显示取消选择

```bash
uv run pytest -m "not live" -q
```

实际结果：

```text
51 passed, 1 deselected
```

这两个结果都证明常规测试没有访问真实 API。它们并不证明真实 API 正常。

### 3. 本地复现 CI 的离线部分

常规环境使用：

```bash
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run pytest -m "not live" -q
uv run zensical build --clean
```

当前开发机因为 `.venv` 权限和路径编码问题，实际使用已有的 `--no-sync` 环境运行测试、Ruff 和构建。锁文件安装与两个 CLI 入口则由干净 CI 环境复验。

本章实际本地结果：

- Ruff：通过。
- 格式检查：通过。
- 离线测试：51 项通过，1 项 deselected。
- 默认全量测试：51 项通过，1 项 skipped。
- 书籍构建：通过。
- CI YAML：已实际解析，矩阵包含 Ubuntu 和 Windows。
- `python -m coding_agent --help`：本机通过。
- `coding-agent --help`：本机未验证，远端两个平台均已通过。
- 真实模型 API：未验证。

### 4. 远端 CI 的真实故障与修复记录

提交 `ca40154` 的首次 [CI 运行](https://github.com/shiyinhongsama/coding-agent-from-zero/actions/runs/46282767125) 中，Ubuntu 全部通过，Windows 在 `coding-agent --help` 步骤失败。日志显示 stdout 使用 `cp1252`，中文帮助触发了 `UnicodeEncodeError`。这不是“再跑一次”可以修复的随机故障，因此没有重试掩盖它。

第 4 章新增 legacy 控制台编码回归测试，并在 CLI 入口将 stdout／stderr 重配置为 UTF-8。修复提交 `f630182` 的第二次 [CI 运行](https://github.com/shiyinhongsama/coding-agent-from-zero/actions/runs/46283819423) 中，Ubuntu 和 Windows 两个 job 均实际通过，包括：

- `uv sync --frozen`。
- `coding-agent --help` 与 `python -m coding_agent --help`。
- Ruff 和格式检查。
- 排除 live 的离线测试。
- 书籍构建。

这次运行构成 M1 的跨平台验收证据。本机脚本入口仍单列为环境限制，真实模型 API 也仍是独立、未验证的外部契约。

## 对照实验

### 实验 1：观察 skipped 的原因

默认运行 live 文件，记录跳过原因。再确认当前 shell 没有 `CODING_AGENT_RUN_LIVE_TESTS=1`，避免误把“测试被跳过”理解为“真实模型通过”。

### 实验 2：比较 skipped 与 deselected

依次运行默认全量和 `-m "not live"`。比较测试发现、跳过摘要和最终统计，说明两种调用方式分别适合什么场景。

### 实验 3：Fake Model 没有剩余响应

给一个 Fake Model 准备少于实际 Step 数的响应。预期得到明确的 `AssertionError`，而不是自动访问真实模型或无限重试。恢复测试夹具后重新运行。

### 实验 4：跨平台环境变量

比较 POSIX 的 `export NAME=value` 与 PowerShell 的 `$env:NAME = "value"`。指出为什么书籍需要同时给出两种命令，而 Python 源码可以继续使用 `os.environ.get()`。

### 实验 5：矩阵中的一个平台失败

在纸上模拟 Ubuntu 通过、Windows 失败。解释 `fail-fast: false` 为什么保留 Ubuntu 结果，以及为什么不能把整套 CI 报为通过。本实验不故意推送失败提交。

## 常见错误

1. **把真实模型调用放进默认测试**：网络、费用和随机性破坏日常反馈。
2. **只加 live marker，不加默认跳过**：忘记 marker 过滤时仍可能联网。
3. **把 skipped 当通过**：外部契约实际上没有验证。
4. **本机通过就声称跨平台通过**：另一个操作系统尚未运行。
5. **CI 中注入不必要的密钥**：扩大泄漏面，却没有提高核心控制流覆盖率。
6. **使用浮动 Action 标签而不固定提交**：供应链变更可能悄然改变构建行为。
7. **用一次真实模型成功代替 Fake Model 场景**：错误恢复和限制仍没有确定性证据。
8. **为了绿灯删除平台或测试**：消除了信号，没有修复问题。
9. **在 CI 失败后反复重试到偶然通过**：掩盖不稳定原因。
10. **把 M2 路线图当作已实现能力**：目录计划不是代码检查点。

## 练习

### 练习 1：缺少模型名的诊断

为 live 测试缺少 `OPENAI_MODEL` 的情况设计独立配置测试。要求不访问网络，并说明为什么不应依赖真实服务返回模型错误。

### 练习 2：扩展 macOS 矩阵

写出一个加入 `macos-latest` 的矩阵草案，再说明当前最低 CI 为什么仍只要求 Ubuntu／Windows，以及新增平台会增加哪些维护成本。

### 练习 3：书籍链接检查

设计一个 CI 链接检查步骤草案，明确检查本地 Markdown 链接和外部链接的区别。本章不引入未经需要验证的新依赖。

### 练习 4：真实模型不能替代哪些场景

列出第 3 章的十个 Agent 场景，说明一次真实 API 成功无法确定性覆盖其中的哪些分支。

### 练习 5：映射验收证据

把 M1 的每项能力映射到测试文件、实际命令或人工检查。找出“本机执行不是沙箱”等只能由文档审查确认的条目。

## 开源源码阅读

### Pi

阅读 [Pi](https://github.com/badlogic/pi-mono) 时，关注可替换组件怎样让内核测试保持小巧。思考哪些测试应该验证核心语义，哪些需要真实外部集成。

### Kimi Code

阅读 [Kimi Code](https://github.com/MoonshotAI/kimi-code) 时，关注 Fake Model、跨界面场景和 Core／SDK 边界。比较它如何用同一场景防止不同入口行为漂移；本项目 M5 才会完整展开跨入口场景。

### mini-SWE-agent

阅读 [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) 时，观察最小循环、限制与测试如何配合。思考最小项目的工程基线应该包含什么，又不应为了“完整”引入哪些额外系统。

## M1 验收地图

![M1 能力清单、本地离线结果、本机脚本入口缺口、远端 CI 和真实 API 验证状态](../assets/images/chapter-05/m1-acceptance.svg)

*图 5-3　M1 验收地图。绿色表示本地或远端已有证据，橙色和红色保留未验证范围；M2 仍在边界之外。*

| 验收项 | 当前证据 |
| --- | --- |
| uv 项目与锁文件 | `uv sync --frozen` 已在 Ubuntu／Windows CI 通过；本机普通 sync 受权限限制 |
| 无 Agent 框架的最小循环 | 源码与第 3 章 10 项场景 |
| 有限模型重试与错误分类 | 模型适配器离线测试 |
| 三类运行限制 | Fake Model＋Stub Executor 场景 |
| 结构化 Observation 与输出截断 | 执行器真实子进程测试 |
| 子进程秘密隔离 | 环境白名单测试 |
| CLI 显式授权、预算和输出契约 | 第 4 章 9 项测试，包含 Windows 控制台编码回归 |
| 两个入口 | 模块入口本机通过；两个入口均在 Ubuntu／Windows CI 通过，脚本入口本机仍未验证 |
| 默认离线 | 51 项通过，1 项 skipped／deselected |
| 跨平台 CI | 运行 `46283819423` 的 Ubuntu／Windows job 及全部检查步骤通过 |
| 书籍与配图 | 第 1–5 章及本地、CI 构建通过 |
| 真实模型 | 测试已隔离；真实调用未验证 |

M1 的离线实现和跨平台验收已经完成。本机脚本入口仍记录环境限制，真实模型调用仍是独立的可选外部契约验证；二者都不能写成“已通过”，也不再阻塞已经取得证据的 M1 离线验收结论。

## 本章小结

本章为最小 Agent 建立了持续演进所需的工程基线：

- **模型与执行器替身**让控制流测试保持确定性。
- **live marker＋环境开关**防止默认测试意外联网。
- **skipped 与 deselected**分别记录跳过和主动过滤。
- **Ubuntu／Windows CI**实际复验了锁文件安装、两个 CLI 入口、静态检查、离线测试和书籍构建。
- **真实故障回归**把 Windows `cp1252` 帮助输出失败转化为可重复测试和针对性修复。
- **验收证据分层**避免把本地、远端和真实外部契约混为一谈。
- **未验证项保留在检查点中**，不因为 M1 离线验收完成而改写其他事实。

下一章属于 M2：从文本动作迁移到原生 Tool Calling。它需要新的书面实施计划，本章不会提前创建工具框架或文件工具。

## 本章检查点

完成本章后，确认：

- [x] live 测试具有 marker 和默认 `skipif` 双重隔离。
- [x] 默认全量测试实际为 51 项通过、1 项 skipped。
- [x] `-m "not live"` 实际为 51 项通过、1 项 deselected。
- [x] Ruff、格式检查和书籍构建在本机通过。
- [x] CI YAML 已解析，矩阵包含 Ubuntu 和 Windows。
- [x] CI 包含锁文件安装、两个 CLI 入口、Ruff、格式、离线测试和书籍构建。
- [x] 第 1–5 章进入书籍导航，正文包含配图、实验、练习和源码阅读。
- [x] 文档明确本机执行不是安全沙箱，真实模型不是常规测试前提。
- [ ] 本机 `coding-agent --help` 脚本进程入口通过；当前仍受本机环境限制。
- [x] GitHub Actions Ubuntu／Windows 实际运行通过；运行 `46283819423` 的全部检查成功。
- [ ] 真实模型 API 显式验证；当前未运行，保持“未验证”。
- [x] M1 离线实现与跨平台 CI 已验收；本机环境限制和真实 API 状态仍分别记录。
