import asyncio
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from coding_agent.agent import Agent, AgentConfig
from coding_agent.errors import ModelError, SessionNotFoundError
from coding_agent.messages import ModelRequest, ModelResponse
from coding_agent.model import ModelStreamDone, ModelStreamText
from coding_agent.permissions import ApprovalRequest
from coding_agent.session_lock import SessionLock
from coding_agent.sessions import JsonlSessionStore
from coding_agent.terminal import ReplApprovalHandler, Terminal, TerminalStatus
from coding_agent.tools import ToolRegistry


def scripted_input(lines: list[str], interrupts: set[int] | None = None):
    remaining = list(lines)
    interrupts = set() if interrupts is None else interrupts

    def read() -> str:
        index = len(lines) - len(remaining)
        if index in interrupts:
            interrupts.remove(index)
            raise KeyboardInterrupt
        if not remaining:
            raise EOFError
        return remaining.pop(0)

    return read


class RecordingModel:
    def __init__(self, responses: list[str | Exception]) -> None:
        self.responses = list(responses)
        self.requests: list[ModelRequest] = []

    def _next(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError("没有剩余模型响应")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return ModelResponse(content=response, model="fake-model")

    async def complete(self, request: ModelRequest) -> ModelResponse:
        return self._next(request)

    async def stream(self, request: ModelRequest):
        response = self._next(request)
        yield ModelStreamText(response.content)
        yield ModelStreamDone(response)


def make_terminal(
    tmp_path: Path,
    lines: list[str],
    *,
    responses: list[str | Exception] | None = None,
    store: JsonlSessionStore | None = None,
):
    store = store or JsonlSessionStore(tmp_path / "data")
    created: list[SimpleNamespace] = []
    output = io.StringIO()

    def agent_factory(writer, events, approval):
        model = RecordingModel(list(responses or ["回答"]))
        agent = Agent(
            model=model,
            tools=ToolRegistry(),
            environment="test",
            config=AgentConfig(model="fake-model"),
            events=events,
            session=writer,
        )
        created.append(
            SimpleNamespace(
                writer=writer,
                events=events,
                model=model,
                agent=agent,
                approval=approval,
            )
        )
        return agent

    terminal = Terminal(
        store=store,
        workspace=tmp_path,
        agent_factory=agent_factory,
        status=TerminalStatus(
            model="fake-model",
            permission_mode="supervised",
            executor="local",
            workspace=tmp_path.resolve(),
        ),
        read_line=scripted_input(lines),
        output=output,
    )
    return terminal, store, created, output


def assert_lock_released(path: Path) -> None:
    lock = SessionLock(Path(f"{path}.lock"))
    lock.acquire()
    lock.release()


def test_continuous_turns_help_status_and_exit(tmp_path: Path) -> None:
    terminal, store, created, output = make_terminal(
        tmp_path,
        ["/help", "/status", "", "第一轮", "第二轮", "/exit"],
        responses=["第一答", "第二答"],
    )
    initial = store.create(tmp_path)
    exit_code = asyncio.run(terminal.run(initial))

    assert exit_code == 0
    assert len(created) == 1
    assert len(created[0].model.requests) == 2
    second = created[0].model.requests[1]
    assert [
        message.content for message in second.messages if message.role == "user"
    ] == [
        "第一轮",
        "第二轮",
    ]
    assert "/help" not in [message.content for message in second.messages]
    rendered = output.getvalue()
    for command in ("/help", "/status", "/new", "/resume", "/exit"):
        assert command in rendered
    for value in (
        "fake-model",
        "supervised",
        "local",
        str(tmp_path.resolve()),
        initial.session_id,
        "idle",
    ):
        assert value in rendered
    assert created[0].events._listeners == []
    assert_lock_released(initial.path)


def test_new_rebuilds_session_and_removes_old_history(tmp_path: Path) -> None:
    terminal, store, created, output = make_terminal(
        tmp_path,
        ["第一轮", "/new", "第二轮", "/exit"],
        responses=["第一答", "第二答"],
    )
    initial = store.create(tmp_path)
    assert asyncio.run(terminal.run(initial)) == 0
    assert len(created) == 2
    first, second = created
    assert first.writer.session_id != second.writer.session_id
    second_request = second.model.requests[0]
    assert [
        message.content for message in second_request.messages if message.role == "user"
    ] == ["第二轮"]
    assert_lock_released(first.writer.path)
    assert_lock_released(second.writer.path)


def test_resume_reopens_completed_history_with_new_run(tmp_path: Path) -> None:
    terminal, store, created, output = make_terminal(
        tmp_path,
        ["第一轮", "/resume", "第二轮", "/exit"],
        responses=["第一答", "第二答"],
    )
    initial = store.create(tmp_path)
    assert asyncio.run(terminal.run(initial)) == 0
    assert len(created) == 2
    assert created[0].writer.session_id == created[1].writer.session_id
    request = created[1].model.requests[0]
    assert [
        message.content for message in request.messages if message.role == "user"
    ] == [
        "第一轮",
        "第二轮",
    ]
    records = created[1].writer.records
    run_ids = [record.run_id for record in records if record.kind == "run_started"]
    assert len(run_ids) == 2
    assert run_ids[0] != run_ids[1]


def test_failed_session_cannot_resume_until_explicit_new(tmp_path: Path) -> None:
    terminal, store, created, output = make_terminal(
        tmp_path,
        ["失败轮", "/resume", "不应调用", "/new", "新轮", "/exit"],
        responses=[ModelError("bad"), "新回答"],
    )
    initial = store.create(tmp_path)
    assert asyncio.run(terminal.run(initial)) == 0
    assert len(created) == 2
    assert len(created[0].model.requests) == 1
    assert len(created[1].model.requests) == 1
    assert "无活动会话" in output.getvalue()
    assert "无法切换会话" in output.getvalue()


def test_resume_failure_preserves_old_bytes_and_releases_lock(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path / "data")
    initial = store.create(tmp_path)
    initial_bytes = initial.path.read_bytes()

    def missing(workspace: Path):
        raise SessionNotFoundError("没有会话")

    store.resume_latest = missing  # type: ignore[method-assign]
    terminal, store, created, output = make_terminal(
        tmp_path, ["/resume", "/exit"], store=store
    )
    assert asyncio.run(terminal.run(initial)) == 0
    assert initial.path.read_bytes() == initial_bytes
    assert_lock_released(initial.path)
    assert "无法切换会话" in output.getvalue()
    assert len(created) == 1


def test_invalid_commands_do_not_call_model(tmp_path: Path) -> None:
    terminal, store, created, output = make_terminal(
        tmp_path,
        ["/unknown", "/", "/new extra", "/status extra", "/exit extra", "/exit"],
    )
    initial = store.create(tmp_path)
    assert asyncio.run(terminal.run(initial)) == 0
    assert created[0].model.requests == []
    assert output.getvalue().count("命令错误") == 5


def test_eof_releases_writer_and_subscriptions(tmp_path: Path) -> None:
    terminal, store, created, output = make_terminal(tmp_path, [])
    initial = store.create(tmp_path)
    assert asyncio.run(terminal.run(initial)) == 0
    initial.close()
    assert created[0].events._listeners == []
    assert_lock_released(initial.path)


def test_session_write_failure_closes_active_until_new(tmp_path: Path) -> None:
    terminal, store, created, output = make_terminal(
        tmp_path, ["第一轮", "不应调用", "/exit"]
    )
    initial = store.create(tmp_path)

    def broken(event):
        raise OSError("disk full")

    initial.append_event = broken  # type: ignore[method-assign]
    assert asyncio.run(terminal.run(initial)) == 0
    assert created[0].model.requests == []
    assert "会话失败" in output.getvalue()
    assert "无活动会话" in output.getvalue()
    assert created[0].events._listeners == []
    assert_lock_released(initial.path)


def test_cancelling_active_model_run_allows_next_prompt(tmp_path: Path) -> None:
    async def run() -> tuple[str, list[dict[str, object]]]:
        first_text = asyncio.Event()

        class BlockingModel:
            def __init__(self) -> None:
                self.calls = 0

            async def complete(self, request: ModelRequest) -> ModelResponse:
                raise AssertionError("不应调用 complete")

            async def stream(self, request: ModelRequest):
                self.calls += 1
                if self.calls == 1:
                    yield ModelStreamText("partial")
                    first_text.set()
                    await asyncio.Event().wait()
                response = ModelResponse(content="第二次完成", model="fake-model")
                yield ModelStreamText(response.content)
                yield ModelStreamDone(response)

        store = JsonlSessionStore(tmp_path / "data")
        output = io.StringIO()
        model = BlockingModel()

        def agent_factory(writer, events, approval):
            return Agent(
                model=model,
                tools=ToolRegistry(),
                environment="test",
                config=AgentConfig(model="fake-model"),
                events=events,
                session=writer,
            )

        terminal = Terminal(
            store=store,
            workspace=tmp_path,
            agent_factory=agent_factory,
            status=TerminalStatus("fake-model", "supervised", "local", tmp_path),
            read_line=scripted_input(["第一轮", "第二轮", "/exit"]),
            output=output,
        )
        initial = store.create(tmp_path)
        task = asyncio.create_task(terminal.run(initial))
        await asyncio.wait_for(first_text.wait(), timeout=1)
        task.cancel()
        assert await asyncio.wait_for(task, timeout=1) == 0
        records = [
            {
                "kind": record.kind,
                "payload": record.payload,
            }
            for record in initial.records
        ]
        return output.getvalue(), records

    rendered, records = asyncio.run(run())
    assert any(record["kind"] == "run_cancelled" for record in records)
    assert "运行已取消" in rendered
    assert "第二次完成" in rendered
    assert not any(
        record["kind"] == "message"
        and record["payload"].get("role") == "assistant"
        and record["payload"].get("content") == "partial"
        for record in records
    )


@pytest.mark.parametrize(
    ("answers", "approved", "feedback"),
    [(["y"], True, ""), (["YES"], True, ""), (["no"], False, "用户拒绝本次调用")],
)
def test_repl_approval_answers(
    answers: list[str], approved: bool, feedback: str
) -> None:
    output = io.StringIO()
    from coding_agent.terminal_render import TerminalRenderer

    renderer = TerminalRenderer(output)
    states: list[str] = []
    handler = ReplApprovalHandler(
        renderer=renderer,
        read_line=scripted_input(answers),
        output=output,
        state_changed=states.append,
    )
    request = ApprovalRequest(
        call_id="call-1",
        tool_name="write_file",
        summary="write_file: note.txt\r\n\x1b[31m",
    )
    response = asyncio.run(handler.request(request))
    assert response.approved is approved
    assert response.feedback == feedback
    assert states == ["waiting_approval", "executing_tool"]
    assert "\x1b" not in output.getvalue()
    assert "\r" not in output.getvalue()


def test_repl_approval_eof_rejects_and_interrupt_cancels() -> None:
    from coding_agent.terminal_render import TerminalRenderer

    for answer, expected_feedback in (([], "审批输入不可用"),):
        handler = ReplApprovalHandler(
            renderer=TerminalRenderer(io.StringIO()),
            read_line=scripted_input(answer),
            output=io.StringIO(),
            state_changed=lambda state: None,
        )
        request = ApprovalRequest("call-1", "shell", "shell: pwd")
        response = asyncio.run(handler.request(request))
        assert response.approved is False
        assert response.feedback == expected_feedback

    handler = ReplApprovalHandler(
        renderer=TerminalRenderer(io.StringIO()),
        read_line=scripted_input(["ignored"], interrupts={0}),
        output=io.StringIO(),
        state_changed=lambda state: None,
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(handler.request(ApprovalRequest("call-1", "shell", "shell: pwd")))
