import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from coding_agent.agent import Agent, AgentConfig
from coding_agent.cli import build_tools
from coding_agent.executor import ShellExecutor
from coding_agent.messages import ModelResponse, ToolCall
from coding_agent.permissions import (
    ApprovalService,
    Decision,
    PermissionPolicy,
    PermissionRule,
)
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


def text_response(content: str) -> ModelResponse:
    return ModelResponse(content=content, model="fake-model")


def make_agent(
    root: Path,
    responses: list[ModelResponse],
    *,
    max_consecutive_errors: int = 2,
) -> tuple[Agent, FakeModel]:
    workspace = Workspace(root)
    executor = ShellExecutor(workspace=root)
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
    model = FakeModel(responses)
    agent = Agent(
        model=model,
        tools=tools,
        environment=executor.description,
        config=AgentConfig(
            model="fake-model",
            max_steps=8,
            max_seconds=120.0,
            command_timeout=30.0,
            max_consecutive_errors=max_consecutive_errors,
        ),
    )
    return agent, model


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


def test_agent_reproduces_failure_fixes_bug_and_finishes_with_real_diff(
    tmp_path: Path,
) -> None:
    make_repo(tmp_path)
    command = verification_command()
    responses = [
        tool_response(call("read_file", {"path": "calculator.py"}, "read-source")),
        tool_response(call("read_file", {"path": "test_calculator.py"}, "read-test")),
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
                    "summary": "修复浮点除法并通过回归测试",
                    "verification_command": command,
                },
                "finish",
            )
        ),
    ]
    agent, model = make_agent(tmp_path, responses)

    result = asyncio.run(agent.run("复现失败测试并修复除法"))

    assert result.steps == 6
    assert len(model.requests) == 6
    report = json.loads(result.answer)
    assert report["summary"] == "修复浮点除法并通过回归测试"
    assert report["verification"] == {
        "command": command,
        "exit_code": 0,
        "timed_out": False,
    }
    assert "-    return a // b" in report["diff"]
    assert "+    return a / b" in report["diff"]
    assert "test_calculator.py" not in report["diff"]
    assert (tmp_path / "calculator.py").read_text(encoding="utf-8") == FIXED_SOURCE

    observations = {
        message.tool_call_id: message.content
        for message in result.messages
        if message.role == "tool"
    }
    assert "exit_code: 1" in observations["test-fails"]
    assert "assert divide(5, 2) == 2.5" in observations["test-fails"]
    assert "exit_code: 0" in observations["test-passes"]
    assert "1 passed" in observations["test-passes"]


def test_agent_recovers_from_ambiguous_edit_without_extra_changes(
    tmp_path: Path,
) -> None:
    make_repo(tmp_path)
    command = verification_command()
    responses = [
        tool_response(call("read_file", {"path": "calculator.py"}, "read-source")),
        tool_response(call("shell", {"command": command}, "test-fails")),
        tool_response(
            call(
                "edit_file",
                {"path": "calculator.py", "old_text": " ", "new_text": "  "},
                "ambiguous-edit",
            )
        ),
        tool_response(
            call(
                "edit_file",
                {
                    "path": "calculator.py",
                    "old_text": "return a // b",
                    "new_text": "return a / b",
                },
                "exact-edit",
            )
        ),
        tool_response(call("shell", {"command": command}, "test-passes")),
        tool_response(
            call(
                "finish",
                {
                    "summary": "拒绝模糊编辑后完成精确修复",
                    "verification_command": command,
                },
                "finish",
            )
        ),
    ]
    agent, model = make_agent(tmp_path, responses, max_consecutive_errors=3)

    result = asyncio.run(agent.run("修复除法；若编辑失败则恢复"))

    assert result.steps == 6
    assert len(model.requests) == 6
    observations = {
        message.tool_call_id: message.content
        for message in result.messages
        if message.role == "tool"
    }
    edit_error = json.loads(observations["ambiguous-edit"])["error"]
    assert edit_error["type"] == "match_not_unique"
    assert (tmp_path / "calculator.py").read_text(encoding="utf-8") == FIXED_SOURCE
    report = json.loads(result.answer)
    assert "-    return a // b" in report["diff"]
    assert "+    return a / b" in report["diff"]
    assert report["verification"]["exit_code"] == 0


def test_finish_without_command_evidence_does_not_terminate(tmp_path: Path) -> None:
    make_repo(tmp_path)
    (tmp_path / "calculator.py").write_text(FIXED_SOURCE, encoding="utf-8")
    command = verification_command()
    responses = [
        tool_response(
            call(
                "finish",
                {"summary": "伪造完成", "verification_command": command},
                "premature-finish",
            )
        ),
        text_response("无法完成：尚未运行验证命令。"),
    ]
    agent, model = make_agent(tmp_path, responses)

    result = asyncio.run(agent.run("不运行测试就直接完成"))

    assert result.answer == "无法完成：尚未运行验证命令。"
    assert result.steps == 2
    assert len(model.requests) == 2
    observation = next(
        message
        for message in result.messages
        if message.tool_call_id == "premature-finish"
    )
    assert json.loads(observation.content)["error"]["type"] == "verification_required"
