import pytest

from coding_agent.events import (
    EventDispatcher,
    RunStarted,
    StepStarted,
)


def started(sequence: int = 1) -> RunStarted:
    return RunStarted(
        run_id="run-test",
        turn_id="turn-test",
        sequence=sequence,
        task="观察事件",
    )


def test_event_requires_ids_and_positive_numbers() -> None:
    with pytest.raises(ValueError, match="run_id"):
        RunStarted(run_id="", turn_id="turn-test", sequence=1, task="任务")
    with pytest.raises(ValueError, match="turn_id"):
        RunStarted(run_id="run-test", turn_id=" ", sequence=1, task="任务")
    with pytest.raises(ValueError, match="sequence"):
        started(sequence=0)
    with pytest.raises(ValueError, match="step"):
        StepStarted(
            run_id="run-test",
            turn_id="turn-test",
            sequence=1,
            step=0,
        )


def test_dispatcher_calls_listeners_in_order_and_unsubscribes() -> None:
    dispatcher = EventDispatcher()
    received: list[str] = []

    dispatcher.subscribe(lambda event: received.append("first"))
    unsubscribe_second = dispatcher.subscribe(lambda event: received.append("second"))

    dispatcher.emit(started())
    unsubscribe_second()
    unsubscribe_second()
    dispatcher.emit(started(sequence=2))

    assert received == ["first", "second", "first"]


def test_emit_uses_listener_snapshot() -> None:
    dispatcher = EventDispatcher()
    received: list[str] = []

    def third(event: object) -> None:
        received.append("third")

    def second(event: object) -> None:
        received.append("second")

    unsubscribe_second = dispatcher.subscribe(second)

    def first(event: object) -> None:
        received.append("first")
        unsubscribe_second()
        dispatcher.subscribe(third)

    dispatcher.subscribe(first)
    dispatcher.emit(started())
    assert received == ["second", "first"]

    received.clear()
    dispatcher.emit(started(sequence=2))
    assert received == ["first", "third"]


def test_listener_exception_propagates_and_stops_current_broadcast() -> None:
    dispatcher = EventDispatcher()
    received: list[str] = []
    error = RuntimeError("broken observer")

    def broken(event: object) -> None:
        raise error

    dispatcher.subscribe(broken)
    dispatcher.subscribe(lambda event: received.append("not reached"))

    with pytest.raises(RuntimeError) as caught:
        dispatcher.emit(started())

    assert caught.value is error
    assert received == []


def test_permission_checked_requires_call_id_reason_and_valid_step() -> None:
    from coding_agent.events import PermissionChecked
    from coding_agent.permissions import PermissionOutcome

    common = {
        "run_id": "run-test",
        "turn_id": "turn-test",
        "sequence": 1,
        "call_id": "call-1",
        "outcome": PermissionOutcome.DENIED,
        "reason": "rule:deny",
    }
    with pytest.raises(ValueError, match="step"):
        PermissionChecked(**common, step=0)
    with pytest.raises(ValueError, match="call_id"):
        PermissionChecked(**(common | {"call_id": " "}), step=1)
    with pytest.raises(ValueError, match="reason"):
        PermissionChecked(**(common | {"reason": ""}), step=1)


def test_interrupted_events_validate_required_fields() -> None:
    from coding_agent.events import RunInterrupted, ToolCallInterrupted

    with pytest.raises(ValueError, match="call_id"):
        ToolCallInterrupted(
            run_id="run-test",
            turn_id="turn-test",
            sequence=1,
            step=1,
            call_id=" ",
            reason="结果未持久化",
        )
    with pytest.raises(ValueError, match="reason"):
        ToolCallInterrupted(
            run_id="run-test",
            turn_id="turn-test",
            sequence=1,
            step=1,
            call_id="call-1",
            reason="",
        )
    with pytest.raises(ValueError, match="reason"):
        RunInterrupted(
            run_id="run-test",
            turn_id="turn-test",
            sequence=2,
            step=None,
            reason="",
        )
    with pytest.raises(ValueError, match="step"):
        RunInterrupted(
            run_id="run-test",
            turn_id="turn-test",
            sequence=2,
            step=0,
            reason="恢复时发现未完成 Run",
        )
