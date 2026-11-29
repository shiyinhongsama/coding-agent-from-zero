# M1 CLI、跨平台 CI 与第 4–5 章 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 完成第 4 章《命令行入口与本机执行边界》和第 5 章《测试隔离、跨平台 CI 与 M1 验收》，交付可运行 CLI、默认隔离的真实模型测试、Ubuntu／Windows CI 和对应中文书籍内容。

**Architecture:** 保留当前同步模型适配器、线性消息和单 Shell 动作内核，只新增 CLI 组合层。CLI 负责参数、环境变量、终端输出和退出码；`Agent` 继续不读写终端。真实模型测试通过 `live` 标记与环境开关隔离，新 CI 在两个操作系统运行相同的离线质量检查。

**Tech Stack:** Python 3.12+、uv、argparse、httpx、pytest、Ruff、Zensical、GitHub Actions、原创 SVG。

## Global Constraints

- 当前只完成 M1；不得提前实现 Tool Calling、文件工具、权限矩阵、异步事件、会话树、扩展或 MCP。
- 使用 Python 3.12+ 和 uv；通过 `uv run ...` 执行命令，不混用手工 pip 环境。
- `coding-agent` 和 `python -m coding_agent` 共用 `coding_agent.cli:main`。
- Core 不打印终端、不读取键盘；只有 CLI 处理 argv、环境变量、stdout、stderr 和退出码。
- 未显式传入 `--allow-shell` 时，CLI 必须在创建模型和执行器之前拒绝运行。
- `--allow-shell` 只是风险确认，不是权限系统或安全沙箱；工作目录也不是沙箱。
- Windows 使用 PowerShell，POSIX 使用 `/bin/sh`；文档同时给出跨平台说明。
- 子进程环境白名单继续排除 `OPENAI_API_KEY` 等秘密；CLI 错误输出不得包含 API Key 或供应商原始响应。
- 普通测试全部离线；真实模型测试标记为 `live`，且只有 `CODING_AGENT_RUN_LIVE_TESTS=1` 时才启用。
- 只有实际运行成功的命令才能写为通过；本地检查和 GitHub Actions 状态分别报告。
- 书籍沿用“目标 → 故障 → 原理 → 实现 → 测试 → 实验 → 练习 → 源码阅读 → 检查点”的技术书籍结构，并保留提示框和配图。
- 示例必须来自实现后的真实代码；测试数量和命令结果以实际输出为准。
- 每个 Task 是独立的建议提交边界，但未经用户明确要求，不执行 `git add`、`git commit`、`git push` 或其他 Git 写操作。

## Current State and File Map

当前前三章和 42 项离线测试已通过。`pyproject.toml` 已声明 `coding-agent = "coding_agent.cli:main"`，但 `cli.py`、`__main__.py` 和 CLI 测试尚不存在。`.github/workflows/book.yml` 已负责主分支书籍发布，本计划新增独立 CI，不改变 Pages 部署流程。

| 文件 | 职责 |
| --- | --- |
| `src/coding_agent/cli.py` | 参数解析、环境配置、依赖组装、终端输出和退出码 |
| `src/coding_agent/__main__.py` | 支持 `python -m coding_agent` |
| `tests/unit/test_cli.py` | 授权、配置、预算传递、输出和错误边界测试 |
| `tests/e2e/test_live_model.py` | 默认跳过的真实模型冒烟测试 |
| `.github/workflows/ci.yml` | Ubuntu／Windows 的 Ruff、离线测试和书籍构建 |
| `book/foundations/04-cli-and-execution-boundary.md` | 第 4 章正文 |
| `book/foundations/05-test-isolation-and-m1-acceptance.md` | 第 5 章正文 |
| `book/assets/images/chapter-04/` | 第 4 章原创技术图 |
| `book/assets/images/chapter-05/` | 第 5 章原创技术图 |
| `book/index.md`、`zensical.toml` | 已发布章节导航 |
| `README.md` | 当前能力、完整章节链接、CLI 用法和真实验证范围 |
| `AGENTS.md` | M1 验收后的当前阶段说明 |

---

### Task 1: 用测试定义并实现 CLI 边界

**Files:**
- Create: `tests/unit/test_cli.py`
- Create: `src/coding_agent/cli.py`
- Create: `src/coding_agent/__main__.py`
- Consume: `src/coding_agent/agent.py`
- Consume: `src/coding_agent/model.py`
- Consume: `src/coding_agent/executor.py`
- Consume: `src/coding_agent/errors.py`

**Interfaces:**
- Consumes: `Agent(model, executor, config).run(task) -> AgentResult`、`AgentConfig`、`OpenAICompatibleModel(client=...)`、`ShellExecutor(workspace=...)`。
- Produces: `build_parser() -> argparse.ArgumentParser`、`main(argv: Sequence[str] | None = None) -> int`；命令 `uv run coding-agent --prompt <任务> --allow-shell`。

- [ ] **Step 1: 写入八个 CLI 行为测试**

创建 `tests/unit/test_cli.py`，完整内容如下：

```python
from pathlib import Path

import pytest

from coding_agent import cli
from coding_agent.agent import AgentResult
from coding_agent.errors import StepLimitExceeded
from coding_agent.messages import ModelRequest, ModelResponse


class FinalModel:
    def complete(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(content="CLI 完成", model=request.model)


def set_model_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1/")


def test_shell_requires_explicit_opt_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["--prompt", "查看目录"])

    assert caught.value.code == 2
    assert "--allow-shell" in capsys.readouterr().err


def test_missing_api_key_is_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_MODEL", "test-model")

    exit_code = cli.main(["--prompt", "回答", "--allow-shell"])

    assert exit_code == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_missing_model_is_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_MODEL", raising=False)

    exit_code = cli.main(["--prompt", "回答", "--allow-shell"])

    assert exit_code == 2
    assert "OPENAI_MODEL" in capsys.readouterr().err


def test_blank_prompt_is_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)

    exit_code = cli.main(["--prompt", "   ", "--allow-shell"])

    assert exit_code == 2
    assert "--prompt 不能为空" in capsys.readouterr().err


def test_cli_prints_only_final_answer_to_stdout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: FinalModel(),
    )

    exit_code = cli.main(
        ["--prompt", "直接回答，不执行命令", "--allow-shell"]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == "CLI 完成\n"
    assert captured.err == ""


def test_runtime_error_uses_stderr_and_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: FinalModel(),
    )
    monkeypatch.setattr(
        cli.Agent,
        "run",
        lambda self, task: (_ for _ in ()).throw(
            StepLimitExceeded("已达到最大步数限制: 8 步")
        ),
    )

    exit_code = cli.main(["--prompt", "任务", "--allow-shell"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert "最大步数" in captured.err
    assert "test-key" not in captured.err


def test_nonpositive_budget_is_rejected_by_parser(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main([
            "--prompt",
            "任务",
            "--allow-shell",
            "--max-steps",
            "0",
        ])

    assert caught.value.code == 2
    assert "必须大于 0" in capsys.readouterr().err


def test_cli_passes_budget_overrides_and_current_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: FinalModel(),
    )
    created = []

    class RecordingAgent:
        def __init__(self, *, model, executor, config) -> None:
            self.model = model
            self.executor = executor
            self.config = config
            created.append(self)

        def run(self, task: str) -> AgentResult:
            self.task = task
            return AgentResult(answer="参数完成", steps=1, messages=())

    monkeypatch.setattr(cli, "Agent", RecordingAgent)

    exit_code = cli.main([
        "--prompt",
        "检查参数",
        "--allow-shell",
        "--max-steps",
        "3",
        "--max-seconds",
        "45",
        "--command-timeout",
        "7",
    ])

    assert exit_code == 0
    assert len(created) == 1
    assert created[0].config.max_steps == 3
    assert created[0].config.max_seconds == 45.0
    assert created[0].config.command_timeout == 7.0
    assert created[0].task == "检查参数"
    assert str(Path.cwd().resolve()) in created[0].executor.description
```

- [ ] **Step 2: 运行测试并确认因 CLI 模块缺失而失败**

Run:

```bash
uv run pytest tests/unit/test_cli.py -v
```

Expected: collection FAIL，提示无法导入 `coding_agent.cli`。不要通过删除测试或替换断言绕过失败。

- [ ] **Step 3: 实现参数、依赖组装和终端错误边界**

创建 `src/coding_agent/cli.py`：

```python
import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from coding_agent.agent import Agent, AgentConfig
from coding_agent.errors import AgentError, ConfigurationError
from coding_agent.executor import ShellExecutor
from coding_agent.model import OpenAICompatibleModel


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed


def positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coding-agent",
        description="M1：最小 Shell 编码 Agent（本机执行，不是沙箱）",
    )
    parser.add_argument("--prompt", required=True, help="要完成的任务")
    parser.add_argument(
        "--allow-shell",
        action="store_true",
        help="明确允许模型生成的命令以当前用户权限在本机执行",
    )
    parser.add_argument("--max-steps", type=positive_int, default=8)
    parser.add_argument("--max-seconds", type=positive_float, default=120.0)
    parser.add_argument("--command-timeout", type=positive_float, default=20.0)
    parser.add_argument("--model-timeout", type=positive_float, default=60.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.allow_shell:
        parser.error(
            "M1 会执行模型生成的本机命令；确认风险后显式传入 --allow-shell"
        )

    try:
        if not args.prompt.strip():
            raise ConfigurationError("--prompt 不能为空")
        api_key = os.environ.get("OPENAI_API_KEY")
        model_name = os.environ.get("OPENAI_MODEL")
        if not api_key:
            raise ConfigurationError("缺少环境变量 OPENAI_API_KEY")
        if not model_name:
            raise ConfigurationError("缺少环境变量 OPENAI_MODEL")
        base_url = os.environ.get(
            "OPENAI_BASE_URL", "https://api.openai.com/v1/"
        )

        config = AgentConfig(
            model=model_name,
            max_steps=args.max_steps,
            max_seconds=args.max_seconds,
            command_timeout=args.command_timeout,
        )
        executor = ShellExecutor(workspace=Path.cwd())
        with httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=args.model_timeout,
        ) as client:
            model = OpenAICompatibleModel(client=client)
            agent = Agent(model=model, executor=executor, config=config)
            result = agent.run(args.prompt)
    except ConfigurationError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2
    except AgentError as exc:
        print(f"运行失败: {exc}", file=sys.stderr)
        return 1

    print(result.answer)
    return 0
```

创建 `src/coding_agent/__main__.py`：

```python
from coding_agent.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: 验证 CLI 测试和已有行为**

Run:

```bash
uv run pytest tests/unit/test_cli.py -v
uv run pytest -q
uv run ruff check src/coding_agent/cli.py src/coding_agent/__main__.py tests/unit/test_cli.py
uv run ruff format --check src/coding_agent/cli.py src/coding_agent/__main__.py tests/unit/test_cli.py
```

Expected: 8 个 CLI 测试 PASS；全量为 50 项 PASS；Ruff 和格式检查退出码为 0。若格式检查失败，运行 `uv run ruff format` 仅格式化这三个新文件，再重跑本步骤。

- [ ] **Step 5: 验证两个真实命令入口的帮助输出**

Run:

```bash
uv sync --frozen
uv run coding-agent --help
uv run python -m coding_agent --help
```

Expected: 两条命令退出码均为 0，帮助包含 `--prompt`、`--allow-shell` 和四个预算参数。此步骤不访问真实模型。

---

### Task 2: 编写并接入第 4 章

**Files:**
- Create: `book/foundations/04-cli-and-execution-boundary.md`
- Create: `book/assets/images/chapter-04/cli-composition.svg`
- Create: `book/assets/images/chapter-04/stdout-stderr-exit.svg`
- Create: `book/assets/images/chapter-04/allow-shell-boundary.svg`
- Modify: `book/index.md`
- Modify: `zensical.toml`

**Interfaces:**
- Consumes: Task 1 的真实 CLI、8 项 CLI 测试和两个入口的帮助输出。
- Produces: 可构建的第 4 章、三张可从正文加载的 SVG，以及指向第 5 章的读者路线。

- [ ] **Step 1: 写第 4 章正文的主线与技术解释**

正文标题使用 `# 第 4 章：命令行入口与本机执行边界`，开篇主线明确为“把已有内核组装成用户可运行的命令，同时让授权、输出和失败具有稳定契约”。正文依次包含：

1. **学习目标**：解释组合根、CLI 与 Core 的依赖方向、环境配置、`--allow-shell`、stdout／stderr 和退出码。
2. **前置知识**：只要求前三章、基础命令行和环境变量，不要求 Web 或异步知识。
3. **故障或需求演示**：展示直接调用 `Agent` 时调用者仍需手工创建 HTTP Client、模型、执行器和配置；说明未授权启动、错误混入 stdout、异常堆栈泄漏秘密等问题。
4. **原理**：定义 CLI 为组合根；给出“argv＋环境变量 → CLI → Model／Executor／Agent → AgentResult 或 AgentError → 终端契约”的数据流。
5. **实现**：逐段使用 Task 1 的真实代码解释 `positive_int()`、`build_parser()`、`main()` 和 `__main__.py`，代码注释说明授权检查为何早于 HTTP Client 创建。
6. **测试**：解释八个测试分别固定的行为，运行 `uv run pytest tests/unit/test_cli.py -v` 和全量测试，并记录实际通过数量。

本章必须包含以下命令，不添加只对 Windows 有效的路径假设：

```bash
uv run coding-agent --help
uv run python -m coding-agent --help
```

第二条是故意用于常见错误分析的无效模块名，正文必须紧接正确命令并说明连字符与下划线的区别：

```bash
uv run python -m coding_agent --help
```

环境配置示例必须同时给出 POSIX 与 PowerShell，密钥只写占位说明，不写真实值：

```bash
export OPENAI_API_KEY="替换为你的密钥"
export OPENAI_MODEL="替换为你的模型名"
export OPENAI_BASE_URL="https://api.openai.com/v1/"
uv run coding-agent --prompt "查看当前目录并说明结构" --allow-shell
```

```powershell
$env:OPENAI_API_KEY = "替换为你的密钥"
$env:OPENAI_MODEL = "替换为你的模型名"
$env:OPENAI_BASE_URL = "https://api.openai.com/v1/"
uv run coding-agent --prompt "查看当前目录并说明结构" --allow-shell
```

- [ ] **Step 2: 制作三张第 4 章技术图并嵌入正文**

三张 SVG 使用与前三章一致的浅色背景、深色文字、有限强调色和可读中文字体，不使用外部图片或远程资源：

1. `cli-composition.svg`：左侧为 argv 与环境变量，中间为 CLI 组合根，右侧为 Model、Executor、Agent；箭头标出依赖只从 CLI 指向 Core。
2. `stdout-stderr-exit.svg`：比较成功、配置错误、运行错误三行，分别标出 stdout、stderr 和退出码 `0`、`2`、`1`。
3. `allow-shell-boundary.svg`：缺少 flag 时在执行前拒绝；提供 flag 后仍以当前用户权限运行，并用独立警示区域注明“不等于审批系统，不等于沙箱”。

正文使用相对路径 `../assets/images/chapter-04/<文件名>` 嵌入，图号依次为图 4-1、图 4-2、图 4-3，每图后附一句解释数据流的图注。

- [ ] **Step 3: 补齐实验、常见错误、练习和源码阅读**

加入五个可执行实验：

1. 去掉 `--allow-shell`，确认退出码为 2，且 Fake Model 没有收到请求。
2. 分别缺少 `OPENAI_API_KEY` 与 `OPENAI_MODEL`，比较配置错误。
3. 让 Fake Model 直接回答，验证 stdout 只有最终文本。
4. 注入 `StepLimitExceeded`，验证 stderr 和退出码 1，且假密钥不出现在输出中。
5. 把三个预算参数改为非默认值，通过 RecordingAgent 检查实际传入 `AgentConfig`。

加入五个练习：

1. 为 `--model-timeout 0` 添加解析失败测试。
2. 为空 `OPENAI_BASE_URL` 设计配置诊断和测试，不在本章提前实现配置系统。
3. 为成功、配置错误和运行错误设计 shell 脚本退出码检查。
4. 解释为什么 CLI 不应捕获所有 `Exception` 并返回 1。
5. 画出 Core、CLI、模型适配器和执行器的依赖方向，检查是否存在反向依赖。

常见错误至少覆盖：把 `print()` 放进 Core、把诊断写 stdout、在授权前创建依赖、把 flag 当沙箱、打印完整异常和密钥、假设 Bash 在所有平台可用、混淆 `coding-agent` 与 `coding_agent`。

源码阅读保持三个明确目标：Pi 的界面与小内核边界、Kimi Code 的 Core／SDK 与界面分离、mini-SWE-agent 的最小入口和配置组装。参考项目能力不得写成本项目已有能力。

- [ ] **Step 4: 完成小结和检查点并更新导航**

小结明确下一章是测试隔离、跨平台 CI 和 M1 验收。检查点覆盖两个入口、显式授权、三个预算参数、stdout／stderr、0／1／2 退出码、秘密不泄漏、8 项 CLI 测试和“真实模型未验证”的如实记录。

在 `book/index.md` 的“当前章节”加入：

```markdown
- [第 4 章：命令行入口与本机执行边界](foundations/04-cli-and-execution-boundary.md)
```

“后续章节”只保留第 5 章。在 `zensical.toml` 的“基础”导航中第 3 章之后加入：

```toml
{ "第 4 章：命令行入口与本机执行边界" = "foundations/04-cli-and-execution-boundary.md" },
```

- [ ] **Step 5: 构建并检查第 4 章**

Run:

```bash
uv run zensical build --clean
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
git diff --check
```

Expected: 书籍构建成功；50 项测试 PASS；Ruff 和格式检查通过；无空白错误。若当前开发环境必须沿用已有的 `PYTHONPATH=src uv run --no-sync ...` 方式，应在验证记录中写明实际命令，不能声称标准命令也已运行。

---

### Task 3: 隔离真实模型冒烟测试

**Files:**
- Create: `tests/e2e/test_live_model.py`
- Consume: `pyproject.toml` 中已有 `live` marker

**Interfaces:**
- Consumes: `OpenAICompatibleModel.complete(ModelRequest) -> ModelResponse`。
- Produces: 默认跳过、只有显式环境开关才访问网络的 `test_live_model_returns_normalized_content()`。

- [ ] **Step 1: 写入显式启用的真实模型测试**

创建 `tests/e2e/test_live_model.py`：

```python
import os

import httpx
import pytest

from coding_agent.messages import Message, ModelRequest
from coding_agent.model import OpenAICompatibleModel

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("CODING_AGENT_RUN_LIVE_TESTS") != "1",
        reason="设置 CODING_AGENT_RUN_LIVE_TESTS=1 后才访问真实模型",
    ),
]


def test_live_model_returns_normalized_content() -> None:
    api_key = os.environ.get("OPENAI_API_KEY")
    model_name = os.environ.get("OPENAI_MODEL")
    assert api_key, "live 测试需要 OPENAI_API_KEY"
    assert model_name, "live 测试需要 OPENAI_MODEL"
    base_url = os.environ.get(
        "OPENAI_BASE_URL", "https://api.openai.com/v1/"
    )

    with httpx.Client(
        base_url=base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=60.0,
    ) as client:
        model = OpenAICompatibleModel(client=client, max_retries=1)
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

- [ ] **Step 2: 验证默认运行不会访问真实模型**

确保当前 shell 没有设置 `CODING_AGENT_RUN_LIVE_TESTS=1`，然后运行：

```bash
uv run pytest tests/e2e/test_live_model.py -q
uv run pytest -q
uv run pytest -m "not live" -q
```

Expected: 单文件为 1 项 SKIPPED；全量为 50 项 PASS、1 项 SKIPPED；排除 live 时为 50 项 PASS、1 项 deselected。不得为了让测试通过而请求真实 API。

- [ ] **Step 3: 验证静态质量**

Run:

```bash
uv run ruff check tests/e2e/test_live_model.py
uv run ruff format --check tests/e2e/test_live_model.py
```

Expected: 两个命令退出码均为 0。真实模型仍标记为“未验证”，除非用户之后明确提供自己的环境配置并同意网络调用。

---

### Task 4: 建立 Ubuntu／Windows 离线 CI

**Files:**
- Create: `.github/workflows/ci.yml`
- Reuse: `.github/workflows/book.yml` 中已固定的 checkout 和 setup-uv Action 提交

**Interfaces:**
- Consumes: Task 1–3 的测试、Ruff 和书籍构建命令。
- Produces: push 和 pull request 上运行的 `CI/test (ubuntu-latest)` 与 `CI/test (windows-latest)`。

- [ ] **Step 1: 创建跨平台工作流**

创建 `.github/workflows/ci.yml`：

```yaml
name: CI

on:
  push:
  pull_request:

permissions:
  contents: read

jobs:
  test:
    strategy:
      fail-fast: false
      matrix:
        os: [ubuntu-latest, windows-latest]
    runs-on: ${{ matrix.os }}
    timeout-minutes: 15
    steps:
      - name: Check out repository
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false

      - name: Install uv and Python
        uses: astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d # v10.4.0
        with:
          python-version: "3.12"
          enable-cache: true

      - name: Install locked dependencies
        run: uv sync --frozen

      - name: Check lint
        run: uv run ruff check .

      - name: Check formatting
        run: uv run ruff format --check .

      - name: Run offline tests
        run: uv run pytest -m "not live" -q

      - name: Build book
        run: uv run zensical build --clean
```

不得把 API Key 或真实模型调用加入 CI。`fail-fast: false` 用于保留另一个操作系统的结果。

- [ ] **Step 2: 本地解析工作流并核对矩阵**

Run:

```bash
uv run python -c "from pathlib import Path; import yaml; p=Path('.github/workflows/ci.yml'); data=yaml.safe_load(p.read_text(encoding='utf-8')); assert data['jobs']['test']['strategy']['matrix']['os'] == ['ubuntu-latest', 'windows-latest']; assert data['jobs']['test']['timeout-minutes'] == 15; print('CI YAML parsed')"
```

Expected: 输出 `CI YAML parsed`。如果当前依赖环境没有 `yaml`，只安装或同步既有锁定依赖，不为这一项检查引入新的运行时依赖；无法解析时明确记录“YAML 解析未验证”，不能用肉眼检查冒充命令通过。

- [ ] **Step 3: 在本地复现 CI 的离线命令**

Run:

```bash
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run pytest -m "not live" -q
uv run zensical build --clean
```

Expected: 五条命令退出码均为 0；50 项离线测试 PASS，1 项 live 测试 deselected。此结果只代表当前本机，不代表 Ubuntu 和 Windows CI 已通过。

- [ ] **Step 4: 明确远端验证边界**

本 Task 不自动提交或推送。用户明确要求发布后，再检查两个 matrix job 的真实 GitHub Actions 结果；只有实际状态为成功，才能把远端 Ubuntu／Windows CI 写为通过。发布前正文和交付说明应写“CI 配置已完成，远端状态未验证”。

---

### Task 5: 编写第 5 章并完成 M1 文档验收

**Files:**
- Create: `book/foundations/05-test-isolation-and-m1-acceptance.md`
- Create: `book/assets/images/chapter-05/offline-test-boundary.svg`
- Create: `book/assets/images/chapter-05/ci-matrix.svg`
- Create: `book/assets/images/chapter-05/m1-acceptance.svg`
- Modify: `book/index.md`
- Modify: `zensical.toml`
- Modify: `README.md`
- Modify: `AGENTS.md`

**Interfaces:**
- Consumes: 50 项离线测试、1 项默认跳过的 live 测试、CI 工作流和第 4 章 CLI。
- Produces: M1 验收章、完整书籍导航、准确 README 和“等待进入 M2”的仓库阶段说明。

- [ ] **Step 1: 写第 5 章的故障主线和原理**

正文标题使用 `# 第 5 章：测试隔离、跨平台 CI 与 M1 验收`，依次说明：

1. **学习目标**：区分单元、场景、真实模型和 CI 验证；理解默认离线、跨平台矩阵和阶段验收。
2. **前置知识**：第 1–4 章和基本 GitHub Actions 概念，不要求发布经验。
3. **故障或需求演示**：真实 API 测试让常规套件产生网络、费用、密钥和不确定性；只在本机运行又会漏掉 Windows 路径、Shell 和子进程差异。
4. **原理**：Fake Model 固定控制流，MockTransport 固定 HTTP 边界，临时目录固定文件和进程副作用，live 测试只验证外部契约，CI 固定多平台重复执行。
5. **实现**：使用 Task 3 的真实 `pytestmark` 和测试代码；解释 `skipif`、`CODING_AGENT_RUN_LIVE_TESTS`、`-m "not live"` 的区别。
6. **CI**：逐项解释 Task 4 的 YAML，包括 Action 固定提交、最小权限、锁文件、矩阵、超时、Ruff、离线测试和书籍构建。

本章必须明确：“测试被跳过”与“测试失败”不同；“CI 配置完成”与“两个远端平台通过”不同；“真实模型测试存在”与“真实模型已经验证”不同。

- [ ] **Step 2: 制作三张第 5 章技术图并嵌入正文**

1. `offline-test-boundary.svg`：中心为 Agent 控制流，周围为 Fake Model、MockTransport、Stub Executor、临时目录；真实 API 位于默认测试边界之外。
2. `ci-matrix.svg`：一次 push／pull request 分叉到 Ubuntu 和 Windows，两列均包含 uv sync、Ruff、格式、离线测试和书籍构建。
3. `m1-acceptance.svg`：将模型、消息、动作、观察、执行器、循环、限制、CLI、测试和 CI 连接为 M1 检查点，同时把 M2 Tool Calling 放在虚线边界外。

使用相对路径 `../assets/images/chapter-05/<文件名>`，图号为图 5-1 至图 5-3，每图附数据流图注。

- [ ] **Step 3: 写测试、实验、练习、源码阅读和 M1 检查点**

测试部分运行并记录实际结果：

```bash
uv run pytest -q
uv run pytest -m "not live" -q
uv run ruff check .
uv run ruff format --check .
uv run zensical build --clean
```

加入五个实验：

1. 默认运行 live 文件，观察 SKIPPED 和原因。
2. 使用 `-m "not live"`，比较 deselected 与 skipped。
3. 删除 Fake Model 的预置响应，观察确定性失败，而不是网络重试。
4. 在 Windows 与 POSIX 文档命令之间比较环境变量设置方式。
5. 模拟 CI 中一步失败，解释 `fail-fast: false` 为什么仍保留另一个平台结果；不故意向远端推送失败提交。

加入五个练习：

1. 为 live 测试缺少模型名的情况写独立单元级配置测试，但不访问网络。
2. 给一个假想的 macOS job 写矩阵扩展，并说明当前 v1.0 最低 CI 仍只要求 Ubuntu／Windows。
3. 为 CI 增加书籍链接检查的步骤草案，不引入未经需要验证的新依赖。
4. 解释为什么一次真实 API 成功不能替代 Fake Model 的十条 Agent 场景。
5. 把 M1 验收项映射到对应测试文件，找出只能由人工检查的安全说明。

源码阅读聚焦 Pi 的可替换边界、Kimi Code 的 Fake Model 和跨界面场景、mini-SWE-agent 的最小测试与运行限制。小结指向第 6 章“从文本动作到原生 Tool Calling”，但不提前实现 M2。

M1 检查点必须逐项对应：uv 锁文件、无 Agent 框架、有限模型重试、三类运行限制、结构化 Observation、秘密环境隔离、CLI 显式授权、50 项离线测试、1 项默认跳过 live 测试、Ubuntu／Windows CI 配置、书籍构建和本机执行非沙箱说明。远端 CI 与真实 API 按实际状态单独列出，未运行就写“未验证”。

- [ ] **Step 4: 更新书籍和项目导航**

在 `book/index.md` 的“当前章节”加入：

```markdown
- [第 5 章：测试隔离、跨平台 CI 与 M1 验收](foundations/05-test-isolation-and-m1-acceptance.md)
```

将“后续章节”改为只列出第 6 章，并注明它属于下一里程碑、尚未开始：

```markdown
## 后续章节

- 第 6 章：从文本动作到原生 Tool Calling（M2，尚未开始）。
```

在 `zensical.toml` 的第 4 章之后加入：

```toml
{ "第 5 章：测试隔离、跨平台 CI 与 M1 验收" = "foundations/05-test-isolation-and-m1-acceptance.md" },
```

更新 `README.md`：保留渐进式内核说明；当前状态改为 M1 已完成并等待进入 M2；测试数量改为实际全量结果；真实 API 写为“测试已隔离，真实模型未验证”，除非实际运行过；补齐第 1–5 章链接，特别修正当前遗漏的第 3 章。新增运行小节：

````markdown
## 运行最小 CLI

配置 `OPENAI_API_KEY`、`OPENAI_MODEL` 和可选的 `OPENAI_BASE_URL` 后：

```bash
uv run coding-agent --prompt "查看当前目录并说明结构" --allow-shell
```

`--allow-shell` 允许模型生成的命令以当前操作系统用户权限运行，不是沙箱或完整审批机制。请只在临时目录或可信仓库中使用。
````

- [ ] **Step 5: 更新仓库阶段说明**

只有 Task 1–4 的验证全部通过后，才把 `AGENTS.md` 的“当前阶段：M1 最小闭环”改为以下内容；随后仍须执行 Step 6 和 Task 6，若任一验收失败，则恢复“实施中”状态并先修复问题：

```markdown
## 当前阶段：M1 已验收，等待进入 M2

M1 已完成模型 API、统一消息、最小 Shell Agent、运行限制、CLI、默认离线测试、真实模型测试隔离、Ubuntu／Windows CI 配置和对应书籍内容。

下一阶段是 M2：原生 Tool Calling、Workspace、文件读取、精确编辑和综合 Bug 修复。进入 M2 前仍需要独立书面实施计划；不得因为路线图已经列出后续能力而提前创建空模块。
```

保留 `AGENTS.md` 的其余核心原则、uv、测试、安全和 Git 约束不变。

- [ ] **Step 6: 构建并检查全部文档**

Run:

```bash
uv run zensical build --clean
git diff --check
git status --short
```

Expected: 第 1–5 章均进入导航，三张第 4 章和三张第 5 章 SVG 均包含在构建产物中；README 不再遗漏第 3 章；没有无关文件被修改；没有自动 Git 提交。

---

### Task 6: 执行 M1 最终验收

**Files:**
- Verify: 本计划列出的全部文件
- Modify only when verification exposes a defect: 对应实现、测试或文档文件

**Interfaces:**
- Consumes: Task 1–5 的全部交付物。
- Produces: 可如实报告的 M1 本地验收记录；远端 CI 和真实模型仍按实际运行状态报告。

- [ ] **Step 1: 运行完整本地验收**

Run:

```bash
uv sync --frozen
uv run coding-agent --help
uv run python -m coding_agent --help
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
uv run pytest -m "not live" -q
uv run zensical build --clean
git diff --check
```

Expected: 所有命令退出码为 0；两个 CLI 入口可用；默认测试为 50 项 PASS、1 项 SKIPPED；排除 live 时为 50 项 PASS、1 项 deselected；书籍构建成功。若实现或环境导致数量不同，先定位原因，再同步实际文档，不能机械保留计划数字。

- [ ] **Step 2: 核对没有越界进入 M2**

Run:

```bash
git status --short
```

检查新增模块仅限 CLI、`__main__` 和测试／文档；不得出现 Tool Calling、文件工具、会话、权限、异步事件或扩展骨架。若存在用户已有无关改动，保留并在交付说明中区分，不覆盖或回滚。

- [ ] **Step 3: 记录未验证范围和发布前置条件**

交付记录必须分别列出：

- 本地实际命令及结果。
- GitHub Actions Ubuntu／Windows：未运行时写“未验证”。
- 真实模型 API：未运行时写“未验证”。
- Git：未提交、未推送，除非用户另行明确要求。

用户要求发布后，才能推送并检查实际 CI 和 Pages；远端成功后再更新验证记录。任何失败都先定位和修复，不重试到偶然通过。

## M1 完成判据

- 两个 CLI 入口共用 `main()`，帮助命令可运行。
- 未提供 `--allow-shell` 时在创建模型与执行器之前拒绝。
- 配置错误返回 2，运行错误返回 1，成功返回 0。
- stdout 只承载最终回答，诊断写 stderr，秘密不进入错误输出。
- 三个 Agent 预算参数和当前工作区正确传入核心。
- 50 项离线测试通过；1 项真实模型测试默认跳过且不访问网络。
- CI 同时在 Ubuntu／Windows 运行 Ruff、格式、离线测试和书籍构建；远端结果单独验证。
- 第 4、5 章包含完整技术书籍结构、原创 SVG、实验、练习、源码阅读和检查点。
- README、书籍首页、导航和 AGENTS 当前阶段与真实实现一致。
- 没有提前创建 M2–M7 模块，没有未经要求的 Git 写操作。
