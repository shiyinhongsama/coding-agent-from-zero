import asyncio
import json
import subprocess
from pathlib import Path

from coding_agent.agent import Agent, AgentConfig
from coding_agent.cli import build_tools
from coding_agent.events import (
    AgentEvent,
    EventDispatcher,
    PermissionChecked,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.executor import CommandResult
from coding_agent.messages import ModelResponse, ToolCall
from coding_agent.permissions import (
    ApprovalService,
    Decision,
    PermissionOutcome,
    PermissionPolicy,
    PermissionRule,
)
from coding_agent.workspace import Workspace
from conftest import FakeModel

SOURCE = "def divide(a: float, b: float) -> float:\n    return a // b\n"
COMMAND = "python -m pytest -q"


class RecordingExecutor:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.commands: list[str] = []

    @property
    def description(self) -> str:
        return f"backend=recording; workspace={self.workspace}"

    async def execute(self, command: str, *, timeout: float) -> CommandResult:
        self.commands.append(command)
        source = (self.workspace / "calculator.py").read_text(encoding="utf-8")
        succeeded = "return a / b" in source
        return CommandResult(
            exit_code=0 if succeeded else 1,
            stdout=source,
            stderr="",
            timed_out=False,
        )


def call(name: str, arguments: dict[str, object], call_id: str) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))


def response(*calls: ToolCall) -> ModelResponse:
    return ModelResponse(content="", model="fake-model", tool_calls=calls)


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_custom_executor_preserves_permissions_evidence_and_finish(
    tmp_path: Path,
) -> None:
    git(tmp_path, "init")
    git(tmp_path, "config", "user.email", "reader@example.com")
    git(tmp_path, "config", "user.name", "Book Reader")
    (tmp_path / "calculator.py").write_text(SOURCE, encoding="utf-8")
    git(tmp_path, "add", "calculator.py")
    git(tmp_path, "commit", "-m", "Initial calculator")

    executor = RecordingExecutor(tmp_path)
    tools = build_tools(
        executor=executor,
        workspace=Workspace(tmp_path),
        approvals=ApprovalService(
            PermissionPolicy(
                rules=(
                    PermissionRule(tool="edit_file", effect=Decision.ALLOW),
                    PermissionRule(tool="shell", effect=Decision.ALLOW),
                )
            )
        ),
    )
    model = FakeModel(
        [
            response(call("read_file", {"path": "calculator.py"}, "read-1")),
            response(
                call(
                    "edit_file",
                    {
                        "path": "calculator.py",
                        "old_text": "return a // b",
                        "new_text": "return a / b",
                    },
                    "edit-1",
                )
            ),
            response(call("shell", {"command": COMMAND}, "shell-1")),
            response(
                call(
                    "finish",
                    {
                        "summary": "自定义后端保留完整闭环",
                        "verification_command": COMMAND,
                    },
                    "finish-1",
                )
            ),
        ]
    )
    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    agent = Agent(
        model=model,
        tools=tools,
        environment=executor.description,
        config=AgentConfig(model="fake-model", max_steps=6),
        events=dispatcher,
    )

    result = asyncio.run(agent.run("修复除法并用自定义后端验证"))

    assert result.steps == 4
    assert executor.commands == [COMMAND]
    assert executor.description in model.requests[0].messages[0].content
    report = json.loads(result.answer)
    assert report["verification"] == {
        "command": COMMAND,
        "exit_code": 0,
        "timed_out": False,
    }
    assert "-    return a // b" in report["diff"]
    assert "+    return a / b" in report["diff"]

    checked = [event for event in observed if isinstance(event, PermissionChecked)]
    assert [event.call_id for event in checked] == [
        "read-1",
        "edit-1",
        "shell-1",
        "finish-1",
    ]
    assert all(event.outcome is PermissionOutcome.ALLOWED for event in checked)
    for call_id in ("edit-1", "shell-1", "finish-1"):
        related = [
            event
            for event in observed
            if getattr(event, "call_id", None) == call_id
            or getattr(getattr(event, "call", None), "id", None) == call_id
        ]
        assert [type(event) for event in related] == [
            ToolCallStarted,
            PermissionChecked,
            ToolResultReceived,
        ]
