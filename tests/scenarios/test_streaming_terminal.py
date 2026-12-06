import asyncio
import io
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from coding_agent.agent import Agent, AgentConfig
from coding_agent.cli import build_tools
from coding_agent.events import EventDispatcher, ModelTextDelta
from coding_agent.executor import ShellExecutor
from coding_agent.messages import ModelRequest, ModelResponse, ToolCall
from coding_agent.model import ModelStreamDone, ModelStreamText
from coding_agent.permissions import (
    ApprovalService,
    Decision,
    PermissionPolicy,
    PermissionRule,
)
from coding_agent.sessions import JsonlSessionStore
from coding_agent.terminal import Terminal, TerminalStatus
from coding_agent.workspace import Workspace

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


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def make_repo(root: Path) -> None:
    root.mkdir()
    git(root, "init")
    git(root, "config", "user.email", "reader@example.com")
    git(root, "config", "user.name", "Book Reader")
    (root / "calculator.py").write_text(SOURCE, encoding="utf-8")
    (root / "test_calculator.py").write_text(TEST_SOURCE, encoding="utf-8")
    (root / "other.txt").write_text("old\n", encoding="utf-8")
    git(root, "add", "calculator.py", "test_calculator.py", "other.txt")
    git(root, "commit", "-m", "Initial failing calculator")


def call(name: str, arguments: dict[str, object], call_id: str) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))


def tool_response(*calls: ToolCall, content: str = "") -> ModelResponse:
    return ModelResponse(content=content, model="fake-model", tool_calls=tuple(calls))


def text_response(content: str) -> ModelResponse:
    return ModelResponse(content=content, model="fake-model")


def bug_fix_responses(command: str) -> list[ModelResponse]:
    return [
        tool_response(
            call("read_file", {"path": "calculator.py"}, "read-source"),
            content="先检查源码",
        ),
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


class QueueModel:
    def __init__(self, responses: list[ModelResponse]) -> None:
        self.responses = list(responses)
        self.requests: list[ModelRequest] = []

    def _next(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.responses.pop(0)

    async def complete(self, request: ModelRequest) -> ModelResponse:
        return self._next(request)

    async def stream(self, request: ModelRequest):
        response = self._next(request)
        if response.content:
            midpoint = max(1, len(response.content) // 2)
            yield ModelStreamText(response.content[:midpoint])
            if response.content[midpoint:]:
                yield ModelStreamText(response.content[midpoint:])
        yield ModelStreamDone(response)


def approvals() -> ApprovalService:
    return ApprovalService(
        PermissionPolicy(
            rules=(
                PermissionRule(tool="write_file", effect=Decision.ALLOW),
                PermissionRule(tool="edit_file", effect=Decision.ALLOW),
                PermissionRule(tool="shell", effect=Decision.ALLOW),
            )
        )
    )


def make_agent(root: Path, model: QueueModel, writer, events) -> Agent:
    workspace = Workspace(root)
    executor = ShellExecutor(workspace=root)
    tools = build_tools(executor=executor, workspace=workspace, approvals=approvals())
    return Agent(
        model=model,
        tools=tools,
        environment="test",
        config=AgentConfig(model="fake-model", max_steps=8, command_timeout=30.0),
        events=events,
        session=writer,
    )


def normalize_timing(value):
    if isinstance(value, str):
        return re.sub(r"(?<= in )\d+\.\d+s(?=\n)", "<DURATION>", value)
    if isinstance(value, list):
        return [normalize_timing(item) for item in value]
    if isinstance(value, dict):
        return {key: normalize_timing(item) for key, item in value.items()}
    return value


def normalized_messages(messages) -> list[tuple[object, ...]]:
    return [
        (
            message.role,
            normalize_timing(message.content),
            message.tool_calls,
            message.tool_call_id,
        )
        for message in messages
    ]


def normalized_records(path: Path) -> list[tuple[str, dict[str, object]]]:
    normalized = []
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        payload = record["payload"]
        payload.pop("sequence", None)
        if record["kind"] == "session_header":
            payload["workspace"] = "WORKSPACE"
        normalized.append((record["kind"], normalize_timing(payload)))
    return normalized


def test_complete_and_stream_bug_fix_have_identical_persistent_facts(
    tmp_path: Path,
) -> None:
    complete_root = tmp_path / "complete-repo"
    stream_root = tmp_path / "stream-repo"
    make_repo(complete_root)
    make_repo(stream_root)
    command = verification_command()
    complete_model = QueueModel(bug_fix_responses(command))
    stream_model = QueueModel(bug_fix_responses(command))
    complete_events = EventDispatcher()
    stream_events = EventDispatcher()
    complete_observed = []
    stream_observed = []
    complete_events.subscribe(complete_observed.append)
    stream_events.subscribe(stream_observed.append)

    with JsonlSessionStore(tmp_path / "complete-data").create(
        complete_root
    ) as complete_writer:
        complete_agent = make_agent(
            complete_root, complete_model, complete_writer, complete_events
        )
        complete_result = asyncio.run(complete_agent.run("复现并修复", stream=False))
    with JsonlSessionStore(tmp_path / "stream-data").create(
        stream_root
    ) as stream_writer:
        stream_agent = make_agent(
            stream_root, stream_model, stream_writer, stream_events
        )
        stream_result = asyncio.run(stream_agent.run("复现并修复", stream=True))

    assert complete_result.answer == stream_result.answer
    assert complete_result.steps == stream_result.steps
    assert normalized_messages(complete_result.messages) == normalized_messages(
        stream_result.messages
    )
    assert (complete_root / "calculator.py").read_bytes() == (
        stream_root / "calculator.py"
    ).read_bytes()
    assert normalized_records(complete_writer.path) == normalized_records(
        stream_writer.path
    )
    assert any(isinstance(event, ModelTextDelta) for event in stream_observed)
    assert not any(isinstance(event, ModelTextDelta) for event in complete_observed)


def scripted_input(lines: list[str]):
    remaining = list(lines)

    def read() -> str:
        if not remaining:
            raise EOFError
        return remaining.pop(0)

    return read


def test_new_session_isolates_command_evidence_and_read_receipts(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    make_repo(root)
    command = verification_command()
    first_responses = [
        tool_response(call("read_file", {"path": "calculator.py"}, "read-old")),
        tool_response(
            call(
                "edit_file",
                {
                    "path": "calculator.py",
                    "old_text": "return a // b",
                    "new_text": "return a / b",
                },
                "edit-old",
            )
        ),
        tool_response(call("shell", {"command": command}, "verify-old")),
        tool_response(
            call(
                "finish",
                {"summary": "旧会话完成", "verification_command": command},
                "finish-old",
            )
        ),
    ]
    second_responses = [
        tool_response(
            call(
                "finish",
                {"summary": "伪造成品", "verification_command": command},
                "premature-finish",
            )
        ),
        text_response("没有验证证据"),
        tool_response(
            call(
                "write_file",
                {"path": "other.txt", "content": "new\n", "overwrite": True},
                "unread-write",
            )
        ),
        text_response("覆盖被拒绝"),
        tool_response(call("read_file", {"path": "other.txt"}, "read-new")),
        tool_response(
            call(
                "write_file",
                {"path": "other.txt", "content": "new\n", "overwrite": True},
                "write-new",
            )
        ),
        tool_response(call("shell", {"command": command}, "verify-new")),
        tool_response(
            call(
                "finish",
                {"summary": "新会话独立验证", "verification_command": command},
                "finish-new",
            )
        ),
    ]
    models = [QueueModel(first_responses), QueueModel(second_responses)]
    created: list[SimpleNamespace] = []
    output = io.StringIO()
    store = JsonlSessionStore(tmp_path / "data")

    def agent_factory(writer, events, approval):
        index = len(created)
        agent = make_agent(root, models[index], writer, events)
        created.append(SimpleNamespace(writer=writer, agent=agent, model=models[index]))
        return agent

    original_next = models[1]._next
    original_other_bytes = (root / "other.txt").read_bytes()

    def guarded_next(request: ModelRequest) -> ModelResponse:
        if len(models[1].requests) == 3:
            assert (root / "other.txt").read_bytes() == original_other_bytes
        return original_next(request)

    models[1]._next = guarded_next  # type: ignore[method-assign]
    terminal = Terminal(
        store=store,
        workspace=root,
        agent_factory=agent_factory,
        status=TerminalStatus("fake-model", "supervised", "local", root),
        read_line=scripted_input(
            ["第一轮", "/new", "直接完成", "覆盖文件", "正规流程", "/exit"]
        ),
        output=output,
    )
    initial = store.create(root)
    assert asyncio.run(terminal.run(initial)) == 0
    assert len(created) == 2

    messages = [
        record.payload
        for record in created[1].writer.records
        if record.kind == "message"
    ]
    tool_messages = {
        message["tool_call_id"]: message
        for message in messages
        if message["role"] == "tool"
    }
    premature = json.loads(tool_messages["premature-finish"]["content"])
    unread = json.loads(tool_messages["unread-write"]["content"])
    finished = json.loads(tool_messages["finish-new"]["content"])
    assert premature["error"]["type"] == "verification_required"
    assert unread["error"]["type"] == "read_required"
    assert finished["verification"]["exit_code"] == 0
    assert (root / "other.txt").read_bytes() == b"new\n"
