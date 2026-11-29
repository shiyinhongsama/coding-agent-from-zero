# 第 4 章：命令行入口与本机执行边界

> **本章主线**：把前三章的内核组装成一条真正可启动的命令，并为授权、终端输出和退出码建立稳定契约。CLI 只负责组合与交互，不在终端层复制一套 Agent 逻辑。

前三章已经在内存中完成了模型、动作、执行器和 Agent 循环。调用者仍然需要亲自创建 HTTP Client、模型适配器、执行器和配置，再把它们传给 `Agent`。本章把这些工作收拢到一个**组合根**中：命令行读取参数与环境配置，组装同一套内核，然后把结果交给终端。

这条命令还跨过了一条重要边界：它可以让模型生成的命令以当前操作系统用户权限在本机执行。因此，启动条件、错误输出和进程退出码都不是附属细节，而是接口设计的一部分。

!!! warning "本章仍不是无人值守 Agent"
    `--allow-shell` 只表示用户显式接受本机执行风险。它不是逐命令审批，不是权限矩阵，也不是安全沙箱。请只在临时目录或可信仓库中实验，不要向实验环境注入不必要的凭据。

!!! note "本章地图"
    **argv 与环境变量 → CLI 校验 → 创建 Model、Executor 和 Agent → 运行内核 → stdout／stderr＋退出码**

**本章关键词**：CLI、组合根、argparse、环境变量、显式授权、stdout、stderr、退出码、依赖方向。

## 学习目标

完成本章后，你将能够：

1. 解释为什么 CLI 是组合根，而不是新的 Agent 实现。
2. 使用 `argparse` 定义提示词、显式 Shell 授权和运行预算参数。
3. 从环境变量读取 OpenAI-compatible API 配置，并避免在错误中泄漏密钥。
4. 保持 Core 不读取键盘、不打印终端，由 CLI 统一处理输入输出。
5. 区分成功、配置错误和运行错误的 stdout、stderr 与退出码。
6. 通过 `coding-agent` 项目脚本和 `python -m coding_agent` 使用同一入口。
7. 用离线测试固定授权检查、预算传递、工作区和异常输出。
8. 解释为什么 `--allow-shell`、运行预算和工作目录都不能替代安全沙箱。

## 前置知识

你需要已经完成前三章，并能读懂：

- `OpenAICompatibleModel(client=httpx.Client(...))`。
- `ShellExecutor(workspace=Path(...))` 和它的 `description`。
- `AgentConfig` 中的步数、总时间和命令超时。
- `Agent.run(task) -> AgentResult`。
- `AgentError` 与 `ConfigurationError` 的继承关系。

本章仍使用同步代码。所有单元测试默认离线，不需要真实模型、网络或 API Key。

## 故障或需求演示

不使用 CLI 时，一次运行至少需要调用者完成以下工作：

```python
config = AgentConfig(model="demo", max_steps=8)
executor = ShellExecutor(workspace=Path.cwd())

with httpx.Client(base_url=base_url, headers=headers, timeout=60) as client:
    model = OpenAICompatibleModel(client=client)
    agent = Agent(model=model, executor=executor, config=config)
    result = agent.run("查看当前目录")

print(result.answer)
```

这段组合代码本身没有问题，但如果每个调用者都自己实现一遍，很快会出现不同答案：

- 是否允许模型命令直接运行，还是需要用户显式确认？
- 缺少 API Key 时，是抛堆栈、打印帮助，还是返回特定退出码？
- `--max-steps 0` 是拒绝、使用默认值，还是直到运行时才失败？
- 最终回答和诊断是否都写 stdout，导致脚本无法区分？
- 当前工作目录如何传入执行器？
- 模型错误、权限错误和预算耗尽是否采用同一种用户提示？

如果没有统一边界，不同入口会让同一个 Agent 表现出不同的安全与错误语义。

!!! abstract "工程视角｜组合根值得保持无聊"
    Agent 的复杂性应该留在可测试的内核。组合根只做参数校验、依赖创建、异常转换和结果展示；它不解析动作，不执行命令，也不重新实现重试。

## 原理

### CLI 负责组装，Core 不反向依赖界面

本章把 CLI 视为组合根：它是少数允许知道所有具体实现的模块。它同时认识 HTTP Client、模型适配器、执行器、配置和 Agent，但 Agent 仍只依赖抽象接口。

![argv 和环境变量进入 CLI 组合根，CLI 创建模型、执行器和配置，再调用同一个 Agent 内核](../assets/images/chapter-04/cli-composition.svg)

*图 4-1　CLI 组合根。依赖方向从界面指向 Core，`agent.py` 不导入 CLI，也不调用 `print()`。*

这种方向让测试可以直接注入 Fake Model 和 Stub Executor，不必启动终端；未来的结构化输出或 Python API 也可以复用 Core，而不是从 CLI 函数里反向拆逻辑。

### 终端输出是调用者可见的契约

一个命令行程序至少向调用者暴露三类信息：

| 结果 | stdout | stderr | 退出码 |
| --- | --- | --- | ---: |
| 成功 | 最终回答 | 空 | `0` |
| 配置错误 | 空 | `配置错误: ...` | `2` |
| 运行错误 | 空 | `运行失败: ...` | `1` |

![成功、配置错误和运行错误分别对应不同输出流与退出码](../assets/images/chapter-04/stdout-stderr-exit.svg)

*图 4-2　输出流与退出码。stdout 保留可消费结果，stderr 保留诊断，进程状态供脚本判断。*

这里有两类退出码 `2`：缺少 `--allow-shell` 或预算不是正数时，`argparse` 自己打印用法并抛出 `SystemExit(2)`；运行过程中的 `ConfigurationError` 则由 `main()` 捕获并返回 `2`。两者对用户都表示配置或调用方式有误，但测试方式不同。

### 授权检查发生在依赖创建之前

本章要求用户显式提供 `--allow-shell`。如果缺失，`parser.error()` 立即终止参数解析流程，HTTP Client、模型和执行器都尚未创建。

![缺少 allow-shell 时执行前拒绝，提供后仍以当前用户权限在本机运行，不构成沙箱](../assets/images/chapter-04/allow-shell-boundary.svg)

*图 4-3　显式授权边界。flag 是一道启动闸门，而不是逐命令审批或操作系统隔离。*

这个顺序减少不必要的资源创建，也让“未授权”成为容易测试的独立路径。但它不会分析具体命令，更不会限制命令只能访问当前目录。M3 才会引入统一权限和审批机制。

## 实现

### 1. 正数参数在解析阶段失败

两个转换函数把字符串转换成数字，并在值不大于零时产生 `ArgumentTypeError`：

```python
def positive_int(value: str) -> int:
    parsed = int(value)  # argparse 负责把转换错误显示为参数错误
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed


def positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed
```

把校验放在参数层，可以避免无意义地创建 HTTP Client。`AgentConfig` 仍保留自己的校验，因为 Python 调用者可以绕过 CLI 直接创建配置。

### 2. 定义最小命令接口

```python
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coding-agent",
        description="M1：最小 Shell 编码 Agent（本机执行，不是沙箱）",
    )
    parser.add_argument("--prompt", required=True, help="要完成的任务")
    parser.add_argument(
        "--allow-shell",
        action="store_true",  # 默认 False；只有显式出现才为 True
        help="明确允许模型生成的命令以当前用户权限在本机执行",
    )
    parser.add_argument("--max-steps", type=positive_int, default=8)
    parser.add_argument("--max-seconds", type=positive_float, default=120.0)
    parser.add_argument("--command-timeout", type=positive_float, default=20.0)
    parser.add_argument("--model-timeout", type=positive_float, default=60.0)
    return parser
```

前三个预算进入 `AgentConfig`；`--model-timeout` 进入 `httpx.Client`。这两个层次不能混为一谈：命令超时只约束单条命令，模型超时约束网络请求，总时间预算约束整次 Agent 运行。

### 3. 先检查授权，再读取模型配置

`main()` 接受可选 argv，使测试不必修改全局 `sys.argv`：

```python
def main(argv: Sequence[str] | None = None) -> int:
    # Windows 的 legacy 控制台可能使用 cp1252，无法直接编码中文帮助和诊断。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.allow_shell:
        # 此时尚未创建模型、HTTP Client 或执行器。
        parser.error("M1 会执行模型生成的本机命令；确认风险后显式传入 --allow-shell")

    try:
        if not args.prompt.strip():
            raise ConfigurationError("--prompt 不能为空")
        api_key = os.environ.get("OPENAI_API_KEY")
        model_name = os.environ.get("OPENAI_MODEL")
        if not api_key:
            raise ConfigurationError("缺少环境变量 OPENAI_API_KEY")
        if not model_name:
            raise ConfigurationError("缺少环境变量 OPENAI_MODEL")
```

密钥只从环境读取。代码不会把密钥放入 `AgentConfig` 或消息历史，也不会在配置错误中打印它的值。

### 4. 组装真实依赖并运行同一个内核

```python
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1/")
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
```

`Path.cwd()` 把启动命令时的当前目录作为工作区。执行器的 `description` 会把操作系统、Shell 和规范化后的工作区提供给系统提示词。

!!! tip "为什么使用 with 管理 HTTP Client"
    无论正常回答还是公开异常，上下文管理器都会关闭客户端及其网络资源。测试替换的是模型适配器，因此不需要真实网络连接。

### 5. 把公开异常转换为终端结果

```python
    except ConfigurationError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2
    except AgentError as exc:
        print(f"运行失败: {exc}", file=sys.stderr)
        return 1

    print(result.answer)
    return 0
```

`ConfigurationError` 是 `AgentError` 的子类，所以更具体的捕获必须放在前面。本章不捕获所有 `Exception`：编程错误不应被伪装成正常、可恢复的模型运行结果。

`src/coding_agent/__main__.py` 只负责模块入口：

```python
from coding_agent.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
```

项目配置中的脚本也指向同一个函数：

```toml
[project.scripts]
coding-agent = "coding_agent.cli:main"
```

因此两个入口不会形成两套参数或两套 Agent 行为。

## 运行方式

### POSIX：Linux 与 macOS

```bash
export OPENAI_API_KEY="替换为你的密钥"
export OPENAI_MODEL="替换为你的模型名"
export OPENAI_BASE_URL="https://api.openai.com/v1/"
uv run coding-agent --prompt "查看当前目录并说明结构" --allow-shell
```

### Windows PowerShell

```powershell
$env:OPENAI_API_KEY = "替换为你的密钥"
$env:OPENAI_MODEL = "替换为你的模型名"
$env:OPENAI_BASE_URL = "https://api.openai.com/v1/"
uv run coding-agent --prompt "查看当前目录并说明结构" --allow-shell
```

如果使用兼容服务和自定义 `OPENAI_BASE_URL`，保留服务要求的路径与末尾斜杠语义。不要把真实密钥写入仓库、终端记录、测试夹具或书籍。

也可以不经过项目脚本，直接运行模块：

```bash
uv run python -m coding_agent --help
```

本章实际验证的模块帮助输出包含 `--prompt`、`--allow-shell`、`--max-steps`、`--max-seconds`、`--command-timeout` 和 `--model-timeout`，退出码为 `0`。

!!! note "本机与远端验证范围"
    当前开发机的 `.venv` 存在权限和路径编码问题，`coding-agent --help` 的已安装脚本入口未能在本机验证；`python -m coding_agent --help` 已实际通过。提交 `f630182` 的 GitHub Actions 已在 Ubuntu 和 Windows 分别验证两个入口，全部通过。这里保留“本机未验证”和“远端已通过”的区别，不把单元测试或 CI 成功冒充本机脚本进程已经启动成功。

## 测试

### 1. 缺少授权时拒绝启动

```python
def test_shell_requires_explicit_opt_in(capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["--prompt", "查看目录"])

    assert caught.value.code == 2
    assert "--allow-shell" in capsys.readouterr().err
```

这条路径不会访问模型。它验证的是用户可见的授权契约，而不是模型是否“足够谨慎”。

### 2. 配置错误使用 stderr 和退出码 2

分别删除 `OPENAI_API_KEY` 和 `OPENAI_MODEL`，断言错误包含缺失变量名。空白提示词也应返回 `2`，并显示 `--prompt 不能为空`。

### 3. 成功路径只打印最终回答

测试用 `FinalModel` 替代真实网络模型：

```python
class FinalModel:
    def complete(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(content="CLI 完成", model=request.model)
```

真实的 Agent、执行器和配置仍然被创建，但模型直接返回最终回答，因此不会执行 Shell。断言 `captured.out == "CLI 完成\n"`，且 `captured.err == ""`。

### 4. 运行错误不泄漏密钥

让 `Agent.run()` 抛出 `StepLimitExceeded`，断言：

- 返回码为 `1`。
- stdout 为空。
- stderr 包含“最大步数”。
- 测试假密钥 `test-key` 不出现在 stderr。

### 5. 参数确实进入配置和执行器

`RecordingAgent` 记录创建时收到的对象。传入：

```text
--max-steps 3 --max-seconds 45 --command-timeout 7
```

测试断言 `AgentConfig` 得到 `3`、`45.0` 和 `7.0`，任务文本原样传入，并且执行器 `description` 包含 `Path.cwd().resolve()`。这防止 CLI 只“接受参数”却忘记应用参数。

### 6. 复现 Windows 控制台编码问题

首次远端 CI 中，Ubuntu 全部通过，Windows 却在打印中文帮助时失败：标准输出使用 `cp1252`，`argparse` 因此抛出 `UnicodeEncodeError`。下面的测试用真实的 `TextIOWrapper` 重建这个编码边界，而不是只检查实现是否调用了某个方法：

```python
def test_help_supports_legacy_windows_console_encoding(monkeypatch):
    output = io.BytesIO()
    stdout = io.TextIOWrapper(output, encoding="cp1252")
    monkeypatch.setattr(cli.sys, "stdout", stdout)

    with pytest.raises(SystemExit) as caught:
        cli.main(["--help"])

    assert caught.value.code == 0
    stdout.flush()
    assert "编码 Agent" in output.getvalue().decode("utf-8")
```

修复前，该测试在与 CI 相同的 `UnicodeEncodeError` 上失败；在 `main()` 入口把 stdout／stderr 重配置为 UTF-8 后通过。它既保留了真实故障的回归证据，也说明跨平台检查不能只看 Python 源码是否相同。

### 7. 运行本章检查

常规环境使用：

```bash
uv run pytest tests/unit/test_cli.py -q
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

本章新增 **9 项 CLI 测试**；当前全量基线为 **51 项通过**。当前开发机实际使用：

```bash
PYTHONPATH=src uv run --no-sync pytest tests/unit/test_cli.py -q
PYTHONPATH=src uv run --no-sync pytest -q
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
```

真实模型 API 未验证。本章的模型替身和错误注入不需要网络。

## 对照实验

### 实验 1：授权检查是否真的足够早

把 `--allow-shell` 去掉，同时用一个“一旦被创建就抛出 AssertionError”的模型工厂替换 `OpenAICompatibleModel`。预期仍只得到参数错误，证明没有进入依赖组装。

### 实验 2：配置错误是否具有可操作诊断

分别缺少 `OPENAI_API_KEY` 与 `OPENAI_MODEL`。比较两条 stderr，确认它们指出具体变量，却不显示任何密钥值。

### 实验 3：stdout 能否被安全消费

让 Fake Model 直接回答，捕获输出。预期 stdout 只有最终回答。再把一条诊断临时移到 stdout，观察“脚本消费结果”和“人类阅读日志”如何互相干扰，然后恢复实现并重新运行测试。

### 实验 4：运行错误与配置错误有何区别

先注入 `StepLimitExceeded`，再缺少 API Key。前者应返回 `1`，后者应返回 `2`；两者都写 stderr，但语义不同。

### 实验 5：预算参数是否只是摆设

分别使用默认值和覆盖值运行 RecordingAgent 场景。只有覆盖值真实进入 `AgentConfig`，参数解析才算连接到了核心行为。

## 常见错误

1. **在 Core 中调用 `print()`**：测试、结构化输出和其他界面都会被迫共享终端行为。
2. **把诊断写进 stdout**：调用者无法把最终回答交给管道或脚本。
3. **授权检查之前创建依赖**：即使最终拒绝，也已进行了不必要的客户端和执行器初始化。
4. **把 `--allow-shell` 当沙箱**：它不能阻止危险命令或限制文件访问。
5. **打印完整异常和配置**：可能泄漏 API Key、请求头或供应商响应。
6. **假设 Bash 在所有平台可用**：Windows 使用 PowerShell，POSIX 使用 `/bin/sh`。
7. **混淆命令名和模块名**：项目脚本是 `coding-agent`，Python 模块是 `coding_agent`；`python -m coding-agent` 不是有效入口。
8. **捕获所有 `Exception` 并返回 1**：编程错误被隐藏，调用者无法区分缺陷与预期运行失败。
9. **只测试帮助文本**：帮助存在不代表预算、工作区和异常契约已经连接。
10. **用 Fake Model 成功声称真实 API 通过**：两者验证的是不同边界。

## 练习

### 练习 1：模型超时也必须为正数

为 `--model-timeout 0` 添加解析失败测试，断言 `SystemExit.code == 2` 且 stderr 包含“必须大于 0”。

### 练习 2：空 Base URL

设计一个空 `OPENAI_BASE_URL` 的配置诊断和测试。说明它应在哪个层失败；本章只设计，不提前实现完整配置系统。

### 练习 3：检查退出码

分别为成功、配置错误和运行错误写一段 Shell 或 PowerShell 调用草案，说明脚本如何根据 `0`、`1`、`2` 采取不同动作。

### 练习 4：保留编程错误

解释为什么 CLI 不应捕获所有 `Exception`。比较公开 `AgentError` 与代码中的 `TypeError`，讨论哪一种需要修复实现，而不是反馈给模型。

### 练习 5：检查依赖方向

画出 CLI、Core、模型适配器和执行器的依赖图。若 `agent.py` 开始导入 `cli.py`，指出会破坏哪些测试和未来界面。

## 开源源码阅读

### Pi

阅读 [Pi](https://github.com/badlogic/pi-mono) 时，关注界面、扩展与小内核之间怎样保持边界。对照本章思考：哪些工作属于组合和交互，哪些能力不应进入 `Agent.run()`。

### Kimi Code

阅读 [Kimi Code](https://github.com/MoonshotAI/kimi-code) 时，观察 Core／SDK 与不同界面的分离，以及测试替身如何固定控制流。本章只实现一个极简 CLI，不代表已经具备其产品矩阵。

### mini-SWE-agent

阅读 [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) 时，跟踪配置如何组装成模型、环境和循环。比较它与本章的显式 Shell 授权、输出契约和限制参数，不必照搬完整配置体系。

阅读时继续区分“参考项目的做法”“本项目的决策”和“当前已经实现的能力”。

## 本章小结

本章没有修改 Agent 的核心控制流，而是为它建立了第一个完整界面：

- **组合根**集中创建模型、执行器、配置和 Agent。
- **显式授权**让本机 Shell 执行必须经过用户确认。
- **参数校验**在依赖创建前拒绝无效预算。
- **stdout／stderr 与退出码**构成调用者可见的稳定契约。
- **异常分类**把配置错误和运行错误转换为不同终端结果。
- **离线测试**固定授权、配置、输出、秘密保护和预算传递。
- **同一入口函数**同时服务项目脚本与 Python 模块调用。

下一章将处理另一个工程边界：如何让普通测试始终离线，如何把真实模型测试显式隔离，以及如何用 Ubuntu／Windows CI 完成 M1 的可重复验收。

## 本章检查点

完成本章后，确认：

- [ ] CLI 与 Core 的依赖方向为 Interfaces → Core，Core 不打印终端。
- [ ] 缺少 `--allow-shell` 时在创建模型和执行器之前拒绝。
- [ ] 空白提示词、缺少 API Key 和缺少模型名均为配置错误。
- [ ] 非正数预算由 argparse 拒绝，并返回退出码 `2`。
- [ ] 成功只向 stdout 输出最终回答并返回 `0`。
- [ ] 配置错误写 stderr 并返回 `2`，运行错误写 stderr 并返回 `1`。
- [ ] 错误输出不包含测试密钥或供应商原始响应。
- [ ] 三个 Agent 预算覆盖值和当前工作区正确传入核心。
- [ ] `coding-agent` 项目脚本与 `python -m coding_agent` 指向同一个 `main()`。
- [ ] stdout／stderr 在 legacy Windows 控制台编码下仍能输出中文。
- [ ] 本章 9 项 CLI 测试通过，全量 51 项离线测试通过。
- [ ] 当前开发机模块帮助入口已通过；已安装脚本入口仍标记为本机未验证，Ubuntu／Windows CI 均已通过。
- [ ] 文档明确说明显式授权、工作目录和运行预算都不是安全沙箱。
- [ ] 如果没有运行真实 API，验证记录明确写“真实模型未验证”。
