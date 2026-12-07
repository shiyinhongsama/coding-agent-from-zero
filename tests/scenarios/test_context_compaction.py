import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from coding_agent.agent import Agent, AgentConfig
from coding_agent.cli import build_tools
from coding_agent.context_budget import ContextBudget
from coding_agent.executor import ShellExecutor
from coding_agent.messages import ModelResponse, ToolCall
from coding_agent.permissions import (
    ApprovalService,
    Decision,
    PermissionPolicy,
    PermissionRule,
)
from coding_agent.sessions import JsonlSessionStore
from coding_agent.workspace import Workspace
from conftest import FakeModel

SOURCE = "def divide(a: float, b: float) -> float:\n    return a // b\n"
FIXED_SOURCE = "def divide(a: float, b: float) -> float:\n    return a / b\n"
TEST_SOURCE = (
    "from calculator import divide\n\n\n"
    "def test_divide_returns_fraction() -> None:\n"
    "    assert divide(5, 2) == 2.5\n"
)


def shell_command(parts: list[str]) -> str:
    if os.name == "nt":
        quoted = " ".join("'" + part.replace("'", "''") + "'" for part in parts)
        return f"& {quoted}"
    return shlex.join(parts)


def verification_command() -> str:
    parts = [sys.executable]
    if not sys.flags.no_site:
        parts.extend(["-m", "pytest", "-q"])
        return shell_command(parts)
    parts.extend(["-S", "-m", "pytest", "-q"])
    command = shell_command(parts)
    python_path = os.environ["PYTHONPATH"]
    if os.name == "nt":
        escaped = python_path.replace("'", "''")
        return f"$env:PYTHONPATH = '{escaped}'; {command}"
    return f"PYTHONPATH={shlex.quote(python_path)} {command}"


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def make_repo(root: Path) -> None:
    git(root, "init")
    git(root, "config", "user.email", "reader@example.com")
    git(root, "config", "user.name", "Book Reader")
    (root / "calculator.py").write_text(SOURCE, encoding="utf-8")
    (root / "test_calculator.py").write_text(TEST_SOURCE, encoding="utf-8")
    git(root, "add", "calculator.py", "test_calculator.py")
    git(root, "commit", "-m", "Initial failing calculator")


def call(name: str, arguments: dict[str, object], call_id: str) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))


def tool_response(*calls: ToolCall) -> ModelResponse:
    return ModelResponse(content="", model="fake-model", tool_calls=calls)


def test_compacted_agent_continues_real_bug_fix_and_finish(tmp_path: Path) -> None:
    make_repo(tmp_path)
    command = verification_command()
    workspace = Workspace(tmp_path)
    executor = ShellExecutor(workspace=tmp_path)
    tools = build_tools(
        executor=executor,
        workspace=workspace,
        approvals=ApprovalService(
            PermissionPolicy(
                rules=(
                    PermissionRule(tool="write_file", effect=Decision.ALLOW),
                    PermissionRule(tool="edit_file", effect=Decision.ALLOW),
                    PermissionRule(tool="shell", effect=Decision.ALLOW),
                )
            )
        ),
    )
    session = JsonlSessionStore(tmp_path / "data").create(tmp_path)
    with session:
        first_model = FakeModel(
            [ModelResponse(content="旧回答" * 1500, model="fake-model")]
        )
        first = Agent(
            model=first_model,
            tools=tools,
            environment=executor.description,
            config=AgentConfig(model="fake-model", max_tokens=512),
            session=session,
        )
        asyncio.run(first.run("旧任务"))

        second_model = FakeModel(
            [
                ModelResponse(
                    content=(
                        "当前目标：修复浮点除法。\n"
                        "关键文件：calculator.py 与 test_calculator.py。\n"
                        "下一步：读取文件，复现失败，精确编辑并运行测试。"
                    ),
                    model="fake-model",
                ),
                tool_response(
                    call("read_file", {"path": "calculator.py"}, "read-source")
                ),
                tool_response(
                    call("read_file", {"path": "test_calculator.py"}, "read-test")
                ),
                tool_response(call("shell", {"command": command}, "test-fails")),
                tool_response(
                    call(
                        "edit_file",
                        {
                            "path": "calculator.py",
                            "old_text": "return a // b",
                            "new_text": "return a / b",
                        },
                        "edit-source",
                    )
                ),
                tool_response(call("shell", {"command": command}, "test-passes")),
                tool_response(
                    call(
                        "finish",
                        {
                            "summary": "压缩后继续修复除法",
                            "verification_command": command,
                        },
                        "finish",
                    )
                ),
            ]
        )
        budget = ContextBudget(
            context_window_tokens=6000,
            safety_margin_tokens=64,
            keep_recent_tokens=512,
            summary_max_tokens=64,
            minimum_savings_tokens=16,
        )
        second = Agent(
            model=second_model,
            tools=tools,
            environment=executor.description,
            config=AgentConfig(
                model="fake-model",
                max_tokens=512,
                max_steps=8,
                max_seconds=120.0,
                command_timeout=30.0,
                context_budget=budget,
            ),
            session=session,
        )

        result = asyncio.run(second.run("继续修复除法"))

        assert result.steps == 6
        assert len(second_model.requests) == 7
        assert second_model.requests[0].tools == ()
        assert second_model.requests[1].messages[1].role == "user"
        assert "上下文压缩摘要" in second_model.requests[1].messages[1].content
        assert "旧回答" not in second_model.requests[1].messages[1].content
        assert json.loads(result.answer)["verification"]["exit_code"] == 0
        assert (tmp_path / "calculator.py").read_text(encoding="utf-8") == FIXED_SOURCE
        raw_records = session.path.read_text(encoding="utf-8")
        assert raw_records.count('"kind":"compaction"') == 1
        assert any(message.content == "旧任务" for message in session.messages)
        assert any(message.content == "旧回答" * 1500 for message in session.messages)
        assert all(
            "当前目标：修复浮点除法" not in message.content
            for message in session.messages
        )
        assert any(message.content == "继续修复除法" for message in session.messages)
        assert session.messages[-1].role == "tool"
        assert session.messages[-1].tool_call_id == "finish"
        observations = {
            message.tool_call_id: message.content
            for message in result.messages
            if message.role == "tool"
        }
        assert "exit_code: 1" in observations["test-fails"]
        assert "exit_code: 0" in observations["test-passes"]
        assert "1 passed" in observations["test-passes"]
