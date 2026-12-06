import json
from collections.abc import Iterable
from pathlib import Path

import pytest

from coding_agent.errors import SessionError, SessionFormatError, SessionRecoveryError
from coding_agent.events import (
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunStarted,
    StepStarted,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.messages import Message, ToolCall
from coding_agent.recovery import (
    RecoveryAction,
    RecoveryCall,
    diagnostic_message,
    inspect_active_run,
    plan_recovery,
)
from coding_agent.session_tree import SessionTree
from coding_agent.sessions import JsonlSessionStore, SessionWriter
from coding_agent.tools import ToolResult


def create_writer(tmp_path: Path) -> SessionWriter:
    ids = (f"event-{index}" for index in range(1, 100))
    store = JsonlSessionStore(tmp_path / "data", id_factory=lambda: next(ids))
    return store.create(tmp_path)


def call(call_id: str, name: str = "write_file") -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments='{"path":"result.txt"}')


def begin_run(
    writer: SessionWriter,
    *,
    run_id: str = "run-1",
    task: str = "任务",
    calls: Iterable[ToolCall] = (call("call-1"),),
) -> None:
    turn_id = f"turn-{run_id}"
    writer.append_event(
        RunStarted(run_id=run_id, turn_id=turn_id, sequence=1, task=task)
    )
    writer.append_message(
        Message(role="user", content=task), run_id=run_id, turn_id=turn_id
    )
    writer.append_event(StepStarted(run_id=run_id, turn_id=turn_id, sequence=2, step=1))
    writer.append_message(
        Message(role="assistant", content="", tool_calls=tuple(calls)),
        run_id=run_id,
        turn_id=turn_id,
    )


def start_call(
    writer: SessionWriter, call_value: ToolCall, *, sequence: int = 3
) -> None:
    writer.append_event(
        ToolCallStarted(
            run_id="run-1",
            turn_id="turn-run-1",
            sequence=sequence,
            step=1,
            call=call_value,
        )
    )


def append_tool_message(
    writer: SessionWriter,
    call_id: str,
    *,
    content: str = "已写入",
) -> None:
    writer.append_message(
        Message(role="tool", content=content, tool_call_id=call_id),
        run_id="run-1",
        turn_id="turn-run-1",
    )


def append_result(writer: SessionWriter, call_id: str, *, sequence: int = 4) -> None:
    writer.append_event(
        ToolResultReceived(
            run_id="run-1",
            turn_id="turn-run-1",
            sequence=sequence,
            step=1,
            call_id=call_id,
            result=ToolResult(content="已写入"),
        )
    )


def test_single_started_call_requires_interrupted_marker_and_message(
    tmp_path: Path,
) -> None:
    with create_writer(tmp_path) as writer:
        begin_run(writer)
        start_call(writer, call("call-1"))
        plan = plan_recovery(SessionTree(writer.records), session_id=writer.session_id)

    assert plan.report.previous_state == "unfinished"
    assert plan.report.interrupted_calls == (
        RecoveryCall(call_id="call-1", name="write_file", step=1),
    )
    assert plan.append_run_interrupted is True
    assert plan.next_sequence == 4
    assert plan.active_step == 1
    assert plan.actions == (
        RecoveryAction(
            call=RecoveryCall(call_id="call-1", name="write_file", step=1),
            disposition="interrupted",
            needs_marker=True,
            needs_message=True,
        ),
    )


def test_multiple_calls_preserve_order_and_dispositions(tmp_path: Path) -> None:
    calls = (call("call-1"), call("call-2"), call("call-3"))
    with create_writer(tmp_path) as writer:
        begin_run(writer, calls=calls)
        start_call(writer, calls[0], sequence=3)
        append_tool_message(writer, "call-1")
        append_result(writer, "call-1", sequence=4)
        start_call(writer, calls[1], sequence=5)
        plan = plan_recovery(SessionTree(writer.records), session_id=writer.session_id)

    assert plan.report.interrupted_calls == (
        RecoveryCall(call_id="call-2", name="write_file", step=1),
    )
    assert plan.report.not_started_calls == (
        RecoveryCall(call_id="call-3", name="write_file", step=1),
    )
    assert plan.report.result_event_missing_calls == ()
    assert [action.disposition for action in plan.actions] == [
        "interrupted",
        "not_started",
    ]
    assert [action.call.call_id for action in plan.actions] == ["call-2", "call-3"]
    assert plan.actions[0].needs_marker is True
    assert plan.actions[1].needs_marker is False


def test_saved_tool_message_without_result_event_is_not_unknown_side_effect(
    tmp_path: Path,
) -> None:
    with create_writer(tmp_path) as writer:
        begin_run(writer)
        start_call(writer, call("call-1"))
        append_tool_message(writer, "call-1")
        plan = plan_recovery(SessionTree(writer.records), session_id=writer.session_id)

    assert plan.report.result_event_missing_calls == (
        RecoveryCall(call_id="call-1", name="write_file", step=1),
    )
    assert plan.report.interrupted_calls == ()
    assert plan.actions == ()
    assert plan.append_run_interrupted is True


def test_selection_boundary_has_no_old_run_recovery_actions(tmp_path: Path) -> None:
    with create_writer(tmp_path) as writer:
        writer.append_event(
            RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
        )
        writer.append_message(
            Message(role="user", content="任务"), run_id="run-1", turn_id="turn-1"
        )
        writer.append_event(
            RunCompleted(
                run_id="run-1", turn_id="turn-1", sequence=2, answer="完成", steps=1
            )
        )
        target = writer.records[-2].event_id
        writer.select(target, reason="fork")
        inspection = inspect_active_run(SessionTree(writer.records))
        plan = plan_recovery(SessionTree(writer.records), session_id=writer.session_id)

    assert inspection.state == "selected"
    assert inspection.run_id is None
    assert plan.report.previous_state == "selected"
    assert plan.report.run_id is None
    assert plan.actions == ()
    assert plan.append_run_interrupted is False


def test_inactive_unfinished_branch_does_not_leak_into_recovery(
    tmp_path: Path,
) -> None:
    writer = create_writer(tmp_path)
    writer.append_event(
        RunStarted(
            run_id="run-old-good", turn_id="turn-old-good", sequence=1, task="旧任务"
        )
    )
    writer.append_message(
        Message(role="user", content="旧任务"),
        run_id="run-old-good",
        turn_id="turn-old-good",
    )
    writer.append_event(
        RunCompleted(
            run_id="run-old-good",
            turn_id="turn-old-good",
            sequence=2,
            answer="完成",
            steps=1,
        )
    )
    fork_target = writer.records[-1].event_id
    writer.append_event(
        RunStarted(
            run_id="run-old-bad", turn_id="turn-old-bad", sequence=1, task="旧异常"
        )
    )
    writer.append_event(
        StepStarted(run_id="run-old-bad", turn_id="turn-old-bad", sequence=2, step=1)
    )
    writer.append_message(
        Message(role="assistant", content="", tool_calls=(call("call-old"),)),
        run_id="run-old-bad",
        turn_id="turn-old-bad",
    )
    writer.append_event(
        ToolCallStarted(
            run_id="run-old-bad",
            turn_id="turn-old-bad",
            sequence=3,
            step=1,
            call=call("call-old"),
        )
    )
    writer.close()

    store = JsonlSessionStore(tmp_path / "data")
    with store.fork_latest(tmp_path, fork_target) as forked:
        forked.append_event(
            RunStarted(run_id="run-1", turn_id="turn-run-1", sequence=1, task="新任务")
        )
        forked.append_event(
            StepStarted(run_id="run-1", turn_id="turn-run-1", sequence=2, step=1)
        )
        forked.append_message(
            Message(role="assistant", content="", tool_calls=(call("call-new"),)),
            run_id="run-1",
            turn_id="turn-run-1",
        )
        start_call(forked, call("call-new"))
        plan = plan_recovery(SessionTree(forked.records), session_id=forked.session_id)

    assert [item.call_id for item in plan.report.interrupted_calls] == ["call-new"]
    assert [action.call.call_id for action in plan.actions] == ["call-new"]
    assert "call-old" not in repr(plan.report)


@pytest.mark.parametrize("state", ["empty", "completed"])
def test_normal_boundaries_do_not_need_recovery(tmp_path: Path, state: str) -> None:
    with create_writer(tmp_path) as writer:
        if state == "completed":
            writer.append_event(
                RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
            )
            writer.append_event(
                RunCompleted(
                    run_id="run-1",
                    turn_id="turn-1",
                    sequence=2,
                    answer="完成",
                    steps=1,
                )
            )
        tree = SessionTree(writer.records)
        assert inspect_active_run(tree).state == state
        with pytest.raises(SessionRecoveryError, match="无需恢复"):
            plan_recovery(tree, session_id=writer.session_id)


def test_conflicting_tool_records_fail_closed(tmp_path: Path) -> None:
    scenarios = ("duplicate_started", "duplicate_message", "orphan", "missing_message")
    for index, scenario in enumerate(scenarios):
        root = tmp_path / str(index)
        root.mkdir()
        with create_writer(root) as writer:
            if scenario == "orphan":
                writer.append_event(
                    RunStarted(
                        run_id="run-1", turn_id="turn-run-1", sequence=1, task="任务"
                    )
                )
                start_call(writer, call("call-1"))
            else:
                begin_run(writer)
                start_call(writer, call("call-1"))
                if scenario == "duplicate_started":
                    start_call(writer, call("call-1"), sequence=4)
                elif scenario == "duplicate_message":
                    append_tool_message(writer, "call-1")
                    append_tool_message(writer, "call-1")
                else:
                    append_result(writer, "call-1")

            with pytest.raises(SessionFormatError):
                plan_recovery(SessionTree(writer.records), session_id=writer.session_id)


def test_nested_run_is_rejected(tmp_path: Path) -> None:
    with create_writer(tmp_path) as writer:
        begin_run(writer)
        writer.append_event(
            RunStarted(run_id="run-2", turn_id="turn-2", sequence=4, task="嵌套")
        )
        with pytest.raises(SessionFormatError, match="嵌套"):
            inspect_active_run(SessionTree(writer.records))


def test_diagnostic_messages_have_stable_machine_readable_type() -> None:
    for disposition, error_type in (
        ("interrupted", "tool_interrupted"),
        ("not_started", "tool_not_started"),
    ):
        action = RecoveryAction(
            call=RecoveryCall(call_id="call-1", name="write_file", step=1),
            disposition=disposition,
            needs_marker=disposition == "interrupted",
            needs_message=True,
        )
        message = diagnostic_message(action)
        payload = json.loads(message.content)
        assert message.role == "tool"
        assert message.tool_call_id == "call-1"
        assert payload["error"]["type"] == error_type
        assert payload["error"]["call_id"] == "call-1"
        assert "未被自动重放" in payload["error"]["message"]


def test_failed_cancelled_and_interrupted_states_are_classified(
    tmp_path: Path,
) -> None:
    terminals = (
        RunFailed(
            run_id="run-1",
            turn_id="turn-1",
            sequence=2,
            error_type="ModelError",
            message="offline",
        ),
        RunCancelled(run_id="run-1", turn_id="turn-1", sequence=2, step=1),
    )
    for index, terminal in enumerate(terminals):
        root = tmp_path / str(index)
        root.mkdir()
        with create_writer(root) as writer:
            writer.append_event(
                RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
            )
            writer.append_event(terminal)
            assert inspect_active_run(SessionTree(writer.records)).state == (
                "failed" if index == 0 else "cancelled"
            )


def recovery_store(tmp_path: Path) -> JsonlSessionStore:
    ids = (f"event-{index}" for index in range(1, 200))
    return JsonlSessionStore(tmp_path / "data", id_factory=lambda: next(ids))


def test_store_appends_minimal_recovery_and_is_idempotent(tmp_path: Path) -> None:
    store = recovery_store(tmp_path)
    with store.create(tmp_path) as writer:
        begin_run(writer)
        start_call(writer, call("call-1"))

    with store.recover_latest(tmp_path) as recovered:
        report = recovered.recovery_report
        assert report is not None
        assert report.run_id == "run-1"
        assert [item.call_id for item in report.interrupted_calls] == ["call-1"]
        kinds = [record.kind for record in recovered.records]
        assert kinds[-3:] == [
            "tool_call_interrupted",
            "message",
            "run_interrupted",
        ]
        error = json.loads(recovered.messages[-1].content)["error"]
        assert error["type"] == "tool_interrupted"
        first_bytes = recovered.path.read_bytes()

    with store.recover_latest(tmp_path) as repeated:
        assert repeated.recovery_report is not None
        assert repeated.recovery_report.previous_state == "interrupted"
        assert repeated.path.read_bytes() == first_bytes


@pytest.mark.parametrize("state", ["empty", "completed"])
def test_store_rejects_normal_boundaries_without_writes(
    tmp_path: Path, state: str
) -> None:
    store = recovery_store(tmp_path)
    with store.create(tmp_path) as writer:
        if state == "completed":
            writer.append_event(
                RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
            )
            writer.append_event(
                RunCompleted(
                    run_id="run-1",
                    turn_id="turn-1",
                    sequence=2,
                    answer="完成",
                    steps=1,
                )
            )
        path = writer.path
    original = path.read_bytes()

    with pytest.raises(SessionRecoveryError, match="无需恢复"):
        store.recover_latest(tmp_path)

    assert path.read_bytes() == original


@pytest.mark.parametrize("terminal", ["failed", "cancelled"])
def test_terminal_run_receives_no_second_terminal(
    tmp_path: Path, terminal: str
) -> None:
    store = recovery_store(tmp_path)
    with store.create(tmp_path) as writer:
        begin_run(writer)
        start_call(writer, call("call-1"))
        event = (
            RunFailed(
                run_id="run-1",
                turn_id="turn-run-1",
                sequence=4,
                error_type="ModelError",
                message="offline",
            )
            if terminal == "failed"
            else RunCancelled(run_id="run-1", turn_id="turn-run-1", sequence=4, step=1)
        )
        writer.append_event(event)

    with store.recover_latest(tmp_path) as recovered:
        kinds = [record.kind for record in recovered.records]
        assert kinds.count(f"run_{terminal}") == 1
        assert kinds.count("run_interrupted") == 0
        assert kinds.count("tool_call_interrupted") == 1
        assert recovered.messages[-1].tool_call_id == "call-1"


def test_failure_during_recovery_can_be_completed_without_duplicate_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = recovery_store(tmp_path)
    with store.create(tmp_path) as writer:
        begin_run(writer)
        start_call(writer, call("call-1"))

    import coding_agent.sessions as sessions_module

    real_fsync = sessions_module.os.fsync
    attempts = 0

    def fail_second_fsync(fd: int) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise OSError("disk unavailable")
        real_fsync(fd)

    monkeypatch.setattr(sessions_module.os, "fsync", fail_second_fsync)
    with pytest.raises(SessionError, match="会话写盘失败") as caught:
        store.recover_latest(tmp_path)
    assert isinstance(caught.value.__cause__, OSError)
    assert str(caught.value.__cause__) == "disk unavailable"
    monkeypatch.undo()

    with store.recover_latest(tmp_path) as recovered:
        kinds = [record.kind for record in recovered.records]
        assert kinds.count("tool_call_interrupted") == 1
        assert kinds.count("run_interrupted") == 1
        diagnostics = [
            message
            for message in recovered.messages
            if message.role == "tool" and message.tool_call_id == "call-1"
        ]
        assert len(diagnostics) == 1
        assert json.loads(diagnostics[0].content)["error"]["type"] == (
            "tool_interrupted"
        )


def test_partial_multi_call_recovery_resumes_at_missing_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = recovery_store(tmp_path)
    calls = (call("call-1"), call("call-2"), call("call-3"))
    with store.create(tmp_path) as writer:
        begin_run(writer, calls=calls)
        start_call(writer, calls[0], sequence=3)
        append_tool_message(writer, "call-1")
        append_result(writer, "call-1", sequence=4)
        start_call(writer, calls[1], sequence=5)

    original_append_message = SessionWriter.append_message
    attempts = 0

    def fail_second_diagnostic(
        self: SessionWriter, message: Message, *, run_id: str, turn_id: str
    ) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise OSError("disk unavailable")
        original_append_message(self, message, run_id=run_id, turn_id=turn_id)

    monkeypatch.setattr(SessionWriter, "append_message", fail_second_diagnostic)
    with pytest.raises(OSError, match="disk unavailable"):
        store.recover_latest(tmp_path)
    monkeypatch.undo()

    with store.recover_latest(tmp_path) as recovered:
        kinds = [record.kind for record in recovered.records]
        assert kinds.count("tool_call_interrupted") == 1
        assert kinds.count("run_interrupted") == 1
        diagnostics = [
            message
            for message in recovered.messages
            if message.role == "tool" and message.tool_call_id in {"call-2", "call-3"}
        ]
        assert len(diagnostics) == 2
        assert json.loads(diagnostics[0].content)["error"]["type"] == (
            "tool_interrupted"
        )
        assert json.loads(diagnostics[1].content)["error"]["type"] == (
            "tool_not_started"
        )
