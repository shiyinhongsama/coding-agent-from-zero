# Minimal Agent Opening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在第一章开头加入一个独立、短小、可连接真实 OpenAI-compatible API 运行的 Coding Agent，并用离线测试固定其最小闭环。

**Architecture:** 新增 `examples/ch01_minimal_agent.py`，只使用字典消息、正则、`httpx` 和 `subprocess`，不导入现有核心抽象。第一章嵌入同一份源码并用后续内容解释它有意省略的工程能力；测试通过替身模拟模型和进程，不访问真实 API。

**Tech Stack:** Python 3.12+、uv、httpx、pytest、Ruff、Zensical。

## Global Constraints

- 示例不引入 Agent 框架，也不导入 `coding_agent` 包中的模型、协议或执行器抽象。
- 只使用项目已有依赖 `httpx` 和 Python 标准库，不新增依赖。
- 最多进行 8 轮模型调用，单次命令具有 60 秒超时。
- 子进程环境中移除 `OPENAI_API_KEY`，文档明确当前工作目录不是安全沙箱。
- Windows 使用 PowerShell 固定参数，POSIX 使用 `/bin/sh -c`。
- 不使用真实凭据进行自动测试，不虚构模型输出或在线验证结论。
- 本次改动不执行 Git 提交或推送，除非用户另行明确要求。

---

### Task 1: 用离线测试定义最小闭环和书籍源码一致性

**Files:**
- Create: `tests/unit/test_minimal_agent_example.py`
- Test: `tests/unit/test_minimal_agent_example.py`
- Future implementation: `examples/ch01_minimal_agent.py`
- Future documentation: `book/foundations/01-first-model-call.md`

**Interfaces:**
- Consumes: 未来将创建的 `examples/ch01_minimal_agent.py`，其 `main() -> None` 可通过 `runpy.run_path()` 取得。
- Produces: 对两轮闭环、8 轮停止条件、子进程秘密隔离和书籍源码一致性的可执行约束。

- [ ] **Step 1: 写入失败的离线测试**

```python
import copy
import re
import runpy
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "examples" / "ch01_minimal_agent.py"
CHAPTER = ROOT / "book" / "foundations" / "01-first-model-call.md"


class FakeResponse:
    def __init__(self, content: str) -> None:
        self._content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": self._content}}]}


def load_main() -> Any:
    return runpy.run_path(str(SCRIPT))["main"]


def test_minimal_agent_executes_command_and_returns_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fake-secret")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1/")
    monkeypatch.setattr("builtins.input", lambda _: "Inspect this project")
    payloads: list[dict[str, Any]] = []
    commands: list[dict[str, Any]] = []
    responses = iter(["```bash\npwd\n```", "这是一个 Python 项目。"])

    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        payloads.append(copy.deepcopy(kwargs["json"]))
        return FakeResponse(next(responses))

    def fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        commands.append({"argv": argv, **kwargs})
        return SimpleNamespace(returncode=0, stdout="C:\\demo\n", stderr="")

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(subprocess, "run", fake_run)

    load_main()()

    assert len(payloads) == 2
    assert payloads[0]["model"] == "test-model"
    observation = payloads[1]["messages"][-1]
    assert observation["role"] == "user"
    assert "exit_code: 0" in observation["content"]
    assert "C:\\demo" in observation["content"]
    assert len(commands) == 1
    assert commands[0]["argv"][-1] == "pwd"
    assert commands[0]["timeout"] == 60
    assert commands[0]["check"] is False
    assert "OPENAI_API_KEY" not in commands[0]["env"]


def test_minimal_agent_stops_at_eight_model_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fake-secret")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setattr("builtins.input", lambda _: "Loop")
    payloads: list[dict[str, Any]] = []

    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        payloads.append(copy.deepcopy(kwargs["json"]))
        return FakeResponse("```bash\npwd\n```")

    def fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(subprocess, "run", fake_run)

    load_main()()

    assert len(payloads) == 8


def test_chapter_embeds_the_exact_minimal_agent_source() -> None:
    section = CHAPTER.read_text(encoding="utf-8").split(
        "## 先跑起来：一个最小 Coding Agent", 1
    )[1]
    match = re.search(r"```python\n(.*?)```", section, re.DOTALL)
    assert match is not None
    assert match.group(1) == SCRIPT.read_text(encoding="utf-8")
```

- [ ] **Step 2: 运行测试并确认失败原因是示例尚不存在**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_minimal_agent_example.py -q`
Expected: 3 项失败，出现 `FileNotFoundError` 或章节分隔缺失，而不是测试语法错误。

### Task 2: 实现独立的最小 Coding Agent 脚本

**Files:**
- Create: `examples/ch01_minimal_agent.py`
- Test: `tests/unit/test_minimal_agent_example.py`

**Interfaces:**
- Consumes: `OPENAI_API_KEY`、`OPENAI_MODEL`、可选 `OPENAI_BASE_URL` 和终端输入。
- Produces: `main() -> None`；发送 Chat Completions 请求，执行模型返回的一个 Bash 块，并回传文本 Observation。

- [ ] **Step 1: 创建完整脚本**

```python
"""A deliberately minimal coding agent, without the project harness."""

import os
import re
import subprocess

import httpx

COMMAND_PATTERN = re.compile(r"```bash\s*\n(.*?)```", re.DOTALL)
SYSTEM_PROMPT = """你是编码智能体。需要执行命令时，只输出一个 bash 代码块：
```bash
命令
```
任务完成时，直接用普通文本回答，不要再输出 bash 代码块。"""


def main() -> None:
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": input("任务：")},
    ]

    for _ in range(8):
        response = httpx.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={"model": os.environ["OPENAI_MODEL"], "messages": messages},
            timeout=60,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        print(f"\n{content}")
        messages.append({"role": "assistant", "content": content})

        match = COMMAND_PATTERN.search(content)
        if match is None:
            return

        command = match.group(1).strip()
        print(f"\n$ {command}")
        argv = (
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command]
            if os.name == "nt"
            else ["/bin/sh", "-c", command]
        )
        environment = os.environ.copy()
        environment.pop("OPENAI_API_KEY", None)
        result = subprocess.run(
            argv,
            cwd=os.getcwd(),
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        messages.append(
            {
                "role": "user",
                "content": (
                    f"<observation>\nexit_code: {result.returncode}\n"
                    f"<stdout>\n{result.stdout}\n</stdout>\n"
                    f"<stderr>\n{result.stderr}\n</stderr>\n</observation>"
                ),
            }
        )

    print("已达到 8 轮上限，停止。")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: 格式化脚本并运行闭环测试**

Run: `uv run --no-sync ruff format examples/ch01_minimal_agent.py tests/unit/test_minimal_agent_example.py`
Expected: 两个文件可解析并完成格式化。

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_minimal_agent_example.py::test_minimal_agent_executes_command_and_returns_observation tests/unit/test_minimal_agent_example.py::test_minimal_agent_stops_at_eight_model_calls -q`
Expected: 2 项通过；书籍一致性测试此时尚未通过。

- [ ] **Step 3: 执行语法编译检查**

Run: `uv run --no-sync python -m py_compile examples/ch01_minimal_agent.py`
Expected: 退出码 0，无输出。该检查不调用真实模型。

### Task 3: 把完整示例放到第一章最前面并衔接原有主线

**Files:**
- Modify: `book/foundations/01-first-model-call.md:1-40`
- Test: `tests/unit/test_minimal_agent_example.py`

**Interfaces:**
- Consumes: Task 2 的完整脚本和运行接口。
- Produces: 标题之后立即出现的“## 先跑起来：一个最小 Coding Agent”章节；其中第一个 Python 代码块与脚本逐字一致。

- [ ] **Step 1: 在第一章标题后插入完整开篇**

插入以下完整内容：

````markdown
## 先跑起来：一个最小 Coding Agent

在正式设计接口之前，我们先用几十行代码做出一个真正能行动的 Agent。它没有框架、没有统一消息类型、没有执行器抽象，只有一个循环：**模型提出命令，程序执行命令，再把结果交还给模型。**

!!! warning "只在可信的临时项目目录中实验"
    这个版本会执行模型生成的命令。当前工作目录只是启动位置，不是安全沙箱。不要让它操作重要文件，也不要在带有不必要凭据的环境中运行。

先同步项目环境：

```bash
uv sync
```

配置 OpenAI-compatible 服务。PowerShell：

```powershell
$env:OPENAI_API_KEY = "你的 API Key"
$env:OPENAI_MODEL = "你的模型名称"
$env:OPENAI_BASE_URL = "https://api.openai.com/v1"  # 按服务商修改
```

POSIX Shell：

```bash
export OPENAI_API_KEY="你的 API Key"
export OPENAI_MODEL="你的模型名称"
export OPENAI_BASE_URL="https://api.openai.com/v1"  # 按服务商修改
```

在仓库根目录创建 `examples/ch01_minimal_agent.py`：

```python
"""A deliberately minimal coding agent, without the project harness."""

import os
import re
import subprocess

import httpx

COMMAND_PATTERN = re.compile(r"```bash\s*\n(.*?)```", re.DOTALL)
SYSTEM_PROMPT = """你是编码智能体。需要执行命令时，只输出一个 bash 代码块：
```bash
命令
```
任务完成时，直接用普通文本回答，不要再输出 bash 代码块。"""


def main() -> None:
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": input("任务：")},
    ]

    for _ in range(8):
        response = httpx.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={"model": os.environ["OPENAI_MODEL"], "messages": messages},
            timeout=60,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        print(f"\n{content}")
        messages.append({"role": "assistant", "content": content})

        match = COMMAND_PATTERN.search(content)
        if match is None:
            return

        command = match.group(1).strip()
        print(f"\n$ {command}")
        argv = (
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                command,
            ]
            if os.name == "nt"
            else ["/bin/sh", "-c", command]
        )
        environment = os.environ.copy()
        environment.pop("OPENAI_API_KEY", None)
        result = subprocess.run(
            argv,
            cwd=os.getcwd(),
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        messages.append(
            {
                "role": "user",
                "content": (
                    f"<observation>\nexit_code: {result.returncode}\n"
                    f"<stdout>\n{result.stdout}\n</stdout>\n"
                    f"<stderr>\n{result.stderr}\n</stderr>\n</observation>"
                ),
            }
        )

    print("已达到 8 轮上限，停止。")


if __name__ == "__main__":
    main()
```

运行：

```bash
uv run python examples/ch01_minimal_agent.py
```

看到“任务：”后，可以输入：

```text
查看当前目录中的文件，判断这是不是 Python 项目。只做读取，不要修改文件。
```

如果模型先返回一个 Bash 块，程序会执行它；命令输出成为下一轮的用户消息；模型随后可以给出最终回答。你已经看到了 Coding Agent 最基本的数据流：

```text
用户任务 → 模型 → Bash 动作 → 命令执行 → Observation → 模型 → 最终回答
```

!!! tip "Agent 的核心并不神秘"
    模型本身没有执行命令的能力。是外面的循环把文本变成动作，再把环境反馈写回消息历史。后面的工程化工作，都是为了让这个简单闭环更可靠、更安全、更容易测试。

!!! danger "这只是起点，不是可长期使用的工具"
    这段代码会尝试抢救第一个 Bash 块，不能可靠处理多个块和未闭合块；它会直接执行模型命令，输出没有长度预算；网络、鉴权、空响应和重试也没有系统处理。正因为这些省略，下面才需要重新设计模型边界、动作协议和执行器。

> **本章主线**：开篇脚本证明了最小闭环可以很简单；接下来退回模型边界，建立一个可替换、可测试、失败时可诊断的基础。
````

- [ ] **Step 2: 修改原开场，消除“尚未实现 Shell”的矛盾**

将原来第 5～7 行的两段改为：

```markdown
开篇版本直接使用供应商字典、正则和子进程，因此足够短，也把许多问题留给了运气。本章接下来的任务是退回最小闭环的第一条边：**向模型发送一组消息，得到一个可检查的响应。**

我们会定义统一消息和 `Model` 接口，再实现一个 OpenAI-compatible 适配器。开篇脚本与未来主线都能接入真实模型，但只有后者让后续 Agent 循环不依赖供应商字典，并能注入确定性的 Fake Model。
```

在学习目标开头加入：

```markdown
1. 用几十行代码解释并运行“模型 → 命令 → 观察 → 模型”的最小闭环。
```

原学习目标顺延编号。

- [ ] **Step 3: 验证书籍与脚本逐字一致**

Run: `PYTHONPATH=src uv run --no-sync pytest tests/unit/test_minimal_agent_example.py -q`
Expected: 3 项通过。

### Task 4: 全量回归与书籍构建

**Files:**
- Verify: `examples/ch01_minimal_agent.py`
- Verify: `tests/unit/test_minimal_agent_example.py`
- Verify: `book/foundations/01-first-model-call.md`

**Interfaces:**
- Consumes: 前三个任务的全部改动。
- Produces: 可交付的本地书籍改动和明确的验证记录。

- [ ] **Step 1: 运行全量离线测试**

Run: `PYTHONPATH=src uv run --no-sync pytest -q`
Expected: 42 项通过，0 项失败；如果基线数量因无关改动发生变化，以实际列表核对新增 3 项，不掩盖失败。

- [ ] **Step 2: 运行静态检查与格式检查**

Run: `uv run --no-sync ruff check .`
Expected: `All checks passed!`

Run: `uv run --no-sync ruff format --check .`
Expected: 所有已纳入检查的文件均已格式化。

- [ ] **Step 3: 构建静态书籍**

Run: `uv run --no-sync zensical build --clean`
Expected: 退出码 0，`site/foundations/01-first-model-call/index.html` 存在。

- [ ] **Step 4: 检查最终差异与未验证范围**

Run: `git diff --check && git status --short`
Expected: 无空白错误；状态只包含本计划的设计、计划、示例、测试和第一章改动。真实模型在线运行标记为“未验证”，不执行 commit 或 push。
