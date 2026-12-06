import asyncio
import json
from pathlib import Path

import pytest

from coding_agent.agent import Agent, AgentConfig
from coding_agent.events import (
    AgentEvent,
    EventDispatcher,
    PermissionChecked,
    RunCompleted,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.executor import CommandResult, format_observation
from coding_agent.file_tools import register_file_tools
from coding_agent.messages import ModelRequest, ModelResponse, ToolCall
from coding_agent.permissions import (
    ApprovalRequest,
    ApprovalResponse,
    ApprovalService,
    PermissionMode,
    PermissionOutcome,
    PermissionPolicy,
    ToolAccess,
)
from coding_agent.project_permissions import load_project_permission_rules
from coding_agent.session_lock import SessionLock
from coding_agent.session_records import event_from_record
from coding_agent.sessions import JsonlSessionStore, SessionWriter
from coding_agent.tools import ToolContext, ToolDefinition, ToolRegistry, ToolResult
from coding_agent.workspace import Workspace


class ScriptedModel:
    def __init__(self, responses: list[ModelResponse]) -> None:
        self._responses = list(responses)
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("ScriptedModel 没有剩余响应")
        return self._responses.pop(0)


class StaticApprovalHandler:
    def __init__(self, *, approved: bool) -> None:
        self.approved = approved
        self.requests: list[ApprovalRequest] = []

    async def request(self, request: ApprovalRequest) -> ApprovalResponse:
        self.requests.append(request)
        return ApprovalResponse(
            approved=self.approved,
            feedback="" if self.approved else "本次修改未获批准",
        )


class StubExecutor:
    description = "OS=test; shell=stub; workspace=test"

    def __init__(self) -> None:
        self.commands: list[str] = []

    async def execute(self, command: str, *, timeout: float) -> CommandResult:
        self.commands.append(command)
        return CommandResult(exit_code=0, stdout="ok", stderr="", timed_out=False)


def call(name: str, arguments: dict[str, object], call_id: str) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))


def tool_response(*calls: ToolCall) -> ModelResponse:
    return ModelResponse(content="", model="fake-model", tool_calls=calls)


def text_response(content: str) -> ModelResponse:
    return ModelResponse(content=content, model="fake-model")


def make_agent(
    root: Path,
    responses: list[ModelResponse],
    policy: PermissionPolicy,
    *,
    handler: StaticApprovalHandler | None = None,
    executor: StubExecutor | None = None,
    session: SessionWriter | None = None,
) -> tuple[Agent, ScriptedModel, list[AgentEvent]]:
    registry = ToolRegistry(approvals=ApprovalService(policy, handler))
    register_file_tools(registry, Workspace(root))
    if executor is not None:

        async def shell(
            arguments: dict[str, object], context: ToolContext
        ) -> ToolResult:
            result = await executor.execute(
                str(arguments["command"]), timeout=context.timeout
            )
            return ToolResult(
                content=format_observation(result),
                is_error=result.timed_out or result.exit_code != 0,
            )

        registry.register(
            ToolDefinition(
                name="shell",
                description="Run a command through the stub executor",
                parameters={
                    "type": "object",
                    "properties": {"command": {"type": "string", "minLength": 1}},
                    "required": ["command"],
                    "additionalProperties": False,
                },
                access=ToolAccess.SHELL,
            ),
            shell,
        )
    model = ScriptedModel(responses)
    events = EventDispatcher()
    observed: list[AgentEvent] = []
    events.subscribe(observed.append)
    agent = Agent(
        model=model,
        tools=registry,
        environment="test",
        config=AgentConfig(model="fake-model", max_consecutive_errors=3),
        events=events,
        session=session,
    )
    return agent, model, observed


def test_supervised_rejection_preserves_workspace_and_recovers(tmp_path: Path) -> None:
    async def scenario() -> None:
        target = tmp_path / "note.txt"
        handler = StaticApprovalHandler(approved=False)
        agent, model, observed = make_agent(
            tmp_path,
            [
                tool_response(
                    call(
                        "write_file",
                        {"path": "note.txt", "content": "不应写入"},
                        "write-1",
                    )
                ),
                text_response("用户拒绝后停止修改"),
            ],
            PermissionPolicy(),
            handler=handler,
        )

        result = await agent.run("创建 note.txt")

        assert result.answer == "用户拒绝后停止修改"
        assert not target.exists()
        assert len(handler.requests) == 1
        assert handler.requests[0].summary == "write_file: note.txt"
        assert [type(event) for event in observed].count(PermissionChecked) == 1
        checked = next(
            event for event in observed if isinstance(event, PermissionChecked)
        )
        assert checked.outcome is PermissionOutcome.REJECTED
        assert "approval_rejected" in model.requests[1].messages[-1].content
        assert isinstance(observed[-1], RunCompleted)
        assert observed[-1].answer == result.answer

    asyncio.run(scenario())


def test_supervised_approval_rechecks_every_edit(tmp_path: Path) -> None:
    async def scenario() -> None:
        target = tmp_path / "value.txt"
        target.write_text("value = 1\n", encoding="utf-8")
        handler = StaticApprovalHandler(approved=True)
        responses = [
            tool_response(call("read_file", {"path": "value.txt"}, "read-1")),
            tool_response(
                call(
                    "edit_file",
                    {
                        "path": "value.txt",
                        "old_text": "value = 1",
                        "new_text": "value = 2",
                    },
                    "edit-1",
                )
            ),
            text_response("第一次修改完成"),
            tool_response(call("read_file", {"path": "value.txt"}, "read-2")),
            tool_response(
                call(
                    "edit_file",
                    {
                        "path": "value.txt",
                        "old_text": "value = 2",
                        "new_text": "value = 3",
                    },
                    "edit-2",
                )
            ),
            text_response("第二次修改完成"),
        ]
        agent, _, observed = make_agent(
            tmp_path, responses, PermissionPolicy(), handler=handler
        )

        first = await agent.run("把 value 改为 2")
        assert first.answer == "第一次修改完成"
        assert target.read_text(encoding="utf-8") == "value = 2\n"
        second = await agent.run("把 value 改为 3")
        assert second.answer == "第二次修改完成"
        assert target.read_text(encoding="utf-8") == "value = 3\n"
        assert len(handler.requests) == 2
        assert [request.call_id for request in handler.requests] == ["edit-1", "edit-2"]
        approvals = [
            event
            for event in observed
            if isinstance(event, PermissionChecked)
            and event.outcome is PermissionOutcome.APPROVED
        ]
        assert [event.call_id for event in approvals] == ["edit-1", "edit-2"]

    asyncio.run(scenario())


def test_non_interactive_write_and_shell_fail_closed(tmp_path: Path) -> None:
    async def scenario() -> None:
        executor = StubExecutor()
        agent, model, observed = make_agent(
            tmp_path,
            [
                tool_response(
                    call(
                        "write_file",
                        {"path": "note.txt", "content": "不应写入"},
                        "write-1",
                    ),
                    call("shell", {"command": "python -m pytest -q"}, "shell-1"),
                ),
                text_response("没有审批界面，未执行操作"),
            ],
            PermissionPolicy(),
            executor=executor,
        )

        result = await agent.run("写文件并运行测试")

        assert result.answer == "没有审批界面，未执行操作"
        assert not (tmp_path / "note.txt").exists()
        assert executor.commands == []
        feedback = {
            message.tool_call_id: json.loads(message.content)["error"]["type"]
            for message in model.requests[1].messages
            if message.role == "tool"
        }
        assert feedback == {
            "write-1": "approval_unavailable",
            "shell-1": "approval_unavailable",
        }
        unavailable = [
            event
            for event in observed
            if isinstance(event, PermissionChecked)
            and event.outcome is PermissionOutcome.UNAVAILABLE
        ]
        assert len(unavailable) == 2

    asyncio.run(scenario())


def write_project_rule(root: Path, command: str) -> None:
    config = root / ".coding-agent" / "permissions.toml"
    config.parent.mkdir()
    config.write_text(
        '[[rules]]\ntool = "shell"\neffect = "allow"\n'
        f"command = {json.dumps(command, ensure_ascii=False)}\n",
        encoding="utf-8",
    )


def test_autonomous_allows_only_exact_project_command(tmp_path: Path) -> None:
    async def scenario() -> None:
        allowed = "python -m pytest -q"
        write_project_rule(tmp_path, allowed)
        workspace = Workspace(tmp_path)
        rules = load_project_permission_rules(workspace, trusted=True)
        executor = StubExecutor()
        agent, model, observed = make_agent(
            tmp_path,
            [
                tool_response(call("shell", {"command": allowed}, "exact")),
                tool_response(
                    call("shell", {"command": "python -m pytest"}, "different")
                ),
                text_response("仅精确命令被执行"),
            ],
            PermissionPolicy(PermissionMode.AUTONOMOUS, rules=rules, trusted=True),
            executor=executor,
        )

        result = await agent.run("运行允许的测试命令")

        assert result.answer == "仅精确命令被执行"
        assert executor.commands == [allowed]
        feedback = {
            message.tool_call_id: message.content
            for message in model.requests[-1].messages
            if message.role == "tool"
        }
        assert "exit_code: 0" in feedback["exact"]
        assert json.loads(feedback["different"])["error"]["type"] == "permission_denied"
        outcomes = {
            event.call_id: event.outcome
            for event in observed
            if isinstance(event, PermissionChecked)
        }
        assert outcomes == {
            "exact": PermissionOutcome.ALLOWED,
            "different": PermissionOutcome.DENIED,
        }

    asyncio.run(scenario())


def test_autonomous_dangerous_exact_allow_still_fails_closed(tmp_path: Path) -> None:
    async def scenario() -> None:
        command = "git reset --hard"
        write_project_rule(tmp_path, command)
        rules = load_project_permission_rules(Workspace(tmp_path), trusted=True)
        executor = StubExecutor()
        agent, model, _ = make_agent(
            tmp_path,
            [
                tool_response(call("shell", {"command": command}, "dangerous")),
                text_response("危险命令已拒绝"),
            ],
            PermissionPolicy(PermissionMode.AUTONOMOUS, rules=rules, trusted=True),
            executor=executor,
        )

        result = await agent.run("执行危险命令")

        assert result.answer == "危险命令已拒绝"
        assert executor.commands == []
        feedback = model.requests[-1].messages[-1].content
        assert json.loads(feedback)["error"]["type"] == "permission_denied"

    asyncio.run(scenario())


def test_untrusted_invalid_project_file_does_not_block_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        (tmp_path / "note.txt").write_text("safe\n", encoding="utf-8")
        config = tmp_path / ".coding-agent" / "permissions.toml"
        config.parent.mkdir()
        config.write_text("not valid TOML [", encoding="utf-8")
        workspace = Workspace(tmp_path)
        original_resolve = workspace.resolve

        def forbidden_resolve(path: str) -> Path:
            raise AssertionError("未信任项目不得解析权限配置")

        monkeypatch.setattr(workspace, "resolve", forbidden_resolve)
        rules = load_project_permission_rules(workspace, trusted=False)
        monkeypatch.setattr(workspace, "resolve", original_resolve)
        agent, model, _ = make_agent(
            tmp_path,
            [
                tool_response(call("read_file", {"path": "note.txt"}, "read-1")),
                text_response("读取完成"),
            ],
            PermissionPolicy(rules=rules),
        )

        result = await agent.run("读取 note.txt")

        assert result.answer == "读取完成"
        assert rules == ()
        observation = json.loads(model.requests[-1].messages[-1].content)
        assert observation["content"] == "1\tsafe"

    asyncio.run(scenario())


def test_permission_audit_survives_session_reload(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = JsonlSessionStore(tmp_path / "data")
        with store.create(tmp_path) as session:
            agent, _, _ = make_agent(
                tmp_path,
                [
                    tool_response(
                        call(
                            "write_file",
                            {"path": "note.txt", "content": "不应写入"},
                            "write-1",
                        )
                    ),
                    text_response("拒绝已记录"),
                ],
                PermissionPolicy(),
                handler=StaticApprovalHandler(approved=False),
                session=session,
            )
            result = await agent.run("创建文件")
            assert result.answer == "拒绝已记录"
            path = session.path

        lock = SessionLock(Path(f"{path}.lock"))
        lock.acquire()
        lock.release()
        with store.resume_latest(tmp_path) as restored:
            events = [
                event_from_record(record)
                for record in restored.records
                if record.kind not in {"session_header", "message", "branch_selected"}
            ]
            relevant = [
                event
                for event in events
                if isinstance(
                    event, ToolCallStarted | PermissionChecked | ToolResultReceived
                )
            ]
            assert [type(event) for event in relevant] == [
                ToolCallStarted,
                PermissionChecked,
                ToolResultReceived,
            ]
            checked = relevant[1]
            assert isinstance(checked, PermissionChecked)
            assert checked.outcome is PermissionOutcome.REJECTED
            assert checked.call_id == "write-1"
            assert checked.step == 1
        lock = SessionLock(Path(f"{path}.lock"))
        lock.acquire()
        lock.release()

    asyncio.run(scenario())
