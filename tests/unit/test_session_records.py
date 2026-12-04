import json
from dataclasses import replace

import pytest

from coding_agent.events import (
    AgentEvent,
    ModelResponseReceived,
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunStarted,
    StepStarted,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.messages import Message, ModelResponse, ToolCall, Usage
from coding_agent.session_records import (
    FORMAT_VERSION,
    SessionRecord,
    decode_message,
    encode_message,
    event_from_record,
    event_to_payload,
    record_from_json,
    record_to_json,
)
from coding_agent.tools import ToolResult


def record(kind: str, payload: dict[str, object]) -> SessionRecord:
    return SessionRecord(
        format_version=FORMAT_VERSION,
        session_id="session-test",
        event_id="event-test",
        parent_id=None,
        run_id="run-test" if kind != "session_header" else None,
        turn_id="turn-test" if kind != "session_header" else None,
        timestamp="2026-12-04T12:00:00+00:00",
        kind=kind,
        payload=payload,
    )


def test_header_json_is_single_line_utf8_and_versioned() -> None:
    encoded = record_to_json(record("session_header", {"workspace": "C:\\项目"}))

    assert "\n" not in encoded
    assert "项目" in encoded
    decoded = record_from_json(encoded)
    assert decoded.format_version == 1
    assert decoded.kind == "session_header"
    assert decoded.run_id is None
    assert decoded.payload == {"workspace": "C:\\项目"}


def test_message_round_trip_preserves_calls_and_tool_result_id() -> None:
    messages = [
        Message(role="user", content="中文任务"),
        Message(
            role="assistant",
            content="",
            tool_calls=(ToolCall(id="call-1", name="shell", arguments="{}"),),
        ),
        Message(role="tool", content="ok", tool_call_id="call-1"),
    ]

    for message in messages:
        assert decode_message(encode_message(message)) == message


def complete_response() -> ModelResponse:
    return ModelResponse(
        content="完成",
        model="fake-model",
        stop_reason="stop",
        usage=Usage(prompt_tokens=3, completion_tokens=2),
        tool_calls=(ToolCall(id="call-1", name="shell", arguments="{}"),),
    )


def all_events() -> list[AgentEvent]:
    call = ToolCall(id="call-1", name="shell", arguments="{}")
    common = {"run_id": "run-test", "turn_id": "turn-test", "sequence": 1}
    return [
        RunStarted(**common, task="任务"),
        StepStarted(**common, step=1),
        ModelResponseReceived(**common, step=1, response=complete_response()),
        ToolCallStarted(**common, step=1, call=call),
        ToolResultReceived(
            **common,
            step=1,
            call_id="call-1",
            result=ToolResult(content="done", final_answer="完成"),
        ),
        RunCompleted(**common, answer="完成", steps=1),
        RunFailed(**common, error_type="ModelError", message="offline"),
        RunCancelled(**common, step=1),
    ]


@pytest.mark.parametrize("event", all_events())
def test_every_runtime_event_round_trips(event: AgentEvent) -> None:
    kind, payload = event_to_payload(event)
    restored = event_from_record(record(kind, payload))
    assert restored == event


def test_response_round_trip_preserves_none_usage_and_cancelled_step() -> None:
    response_event = ModelResponseReceived(
        run_id="run-test",
        turn_id="turn-test",
        sequence=1,
        step=1,
        response=ModelResponse(content="完成", model="fake-model"),
    )
    cancelled = RunCancelled(
        run_id="run-test", turn_id="turn-test", sequence=2, step=None
    )

    for event in (response_event, cancelled):
        kind, payload = event_to_payload(event)
        assert event_from_record(record(kind, payload)) == event


def test_unknown_version_kind_and_non_object_payload_fail() -> None:
    from coding_agent.errors import SessionFormatError

    unknown_version = json.loads(
        record_to_json(record("session_header", {"workspace": "/tmp/project"}))
    )
    unknown_version["format_version"] = 99
    with pytest.raises(SessionFormatError, match="版本"):
        record_from_json(json.dumps(unknown_version))

    with pytest.raises(SessionFormatError, match="未知"):
        event_from_record(record("future_event", {}))

    unknown_version["format_version"] = 1
    unknown_version["payload"] = []
    with pytest.raises(SessionFormatError, match="信封"):
        record_from_json(json.dumps(unknown_version))


@pytest.mark.parametrize("field", ["session_id", "event_id", "timestamp", "kind"])
def test_envelope_rejects_empty_required_strings(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        replace(record("session_header", {"workspace": "/tmp/project"}), **{field: " "})


def test_envelope_rejects_boolean_version_and_non_object_payload() -> None:
    header = record("session_header", {"workspace": "/tmp/project"})
    with pytest.raises(TypeError, match="format_version"):
        replace(header, format_version=True)
    with pytest.raises(TypeError, match="payload"):
        replace(header, payload=[])


def test_event_rejects_boolean_sequence() -> None:
    from coding_agent.errors import SessionFormatError

    kind, payload = event_to_payload(all_events()[0])
    payload["sequence"] = True
    with pytest.raises(SessionFormatError, match="事件字段"):
        event_from_record(record(kind, payload))
