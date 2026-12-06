from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

from coding_agent.errors import SessionFormatError, SessionRecoveryError
from coding_agent.events import (
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunInterrupted,
    RunStarted,
    StepStarted,
    ToolCallInterrupted,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.messages import Message, ToolCall
from coding_agent.session_records import (
    SessionRecord,
    decode_message,
    event_from_record,
)
from coding_agent.session_tree import SessionTree

RunState = Literal[
    "empty",
    "selected",
    "unfinished",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
]
RecoverableState = Literal[
    "unfinished", "failed", "cancelled", "interrupted", "selected"
]


@dataclass(frozen=True, slots=True)
class RunInspection:
    state: RunState
    run_id: str | None
    turn_id: str | None
    records: tuple[SessionRecord, ...]
    next_sequence: int
    active_step: int | None


@dataclass(frozen=True, slots=True)
class RecoveryCall:
    call_id: str
    name: str
    step: int


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    session_id: str
    run_id: str | None
    previous_state: RecoverableState
    interrupted_calls: tuple[RecoveryCall, ...] = ()
    not_started_calls: tuple[RecoveryCall, ...] = ()
    result_event_missing_calls: tuple[RecoveryCall, ...] = ()


@dataclass(frozen=True, slots=True)
class RecoveryAction:
    call: RecoveryCall
    disposition: Literal["interrupted", "not_started"]
    needs_marker: bool
    needs_message: bool


@dataclass(frozen=True, slots=True)
class RecoveryPlan:
    report: RecoveryReport
    turn_id: str | None
    next_sequence: int
    active_step: int | None
    append_run_interrupted: bool
    actions: tuple[RecoveryAction, ...]


def _inspection(
    state: RunState,
    records: list[SessionRecord],
) -> RunInspection:
    if not records:
        return RunInspection(state, None, None, (), 1, None)
    first = records[0]
    next_sequence = 1
    active_step: int | None = None
    for record in records:
        if record.kind == "message":
            continue
        event = event_from_record(record)
        next_sequence = max(next_sequence, event.sequence + 1)
        if isinstance(
            event,
            (
                StepStarted
                | ToolCallStarted
                | ToolResultReceived
                | ToolCallInterrupted,
                RunCancelled | RunInterrupted,
            ),
        ):
            active_step = event.step
    return RunInspection(
        state=state,
        run_id=first.run_id,
        turn_id=first.turn_id,
        records=tuple(records),
        next_sequence=next_sequence,
        active_step=active_step,
    )


def _inspect_records(path: tuple[SessionRecord, ...]) -> RunInspection:
    active_run: str | None = None
    current: list[SessionRecord] = []
    result = _inspection("empty", [])
    terminals = (RunCompleted, RunFailed, RunCancelled, RunInterrupted)
    for record in path:
        if record.kind == "message":
            if active_run is not None:
                current.append(record)
            continue
        event = event_from_record(record)
        if isinstance(event, RunStarted):
            if active_run is not None:
                raise SessionFormatError("会话包含嵌套 Run")
            active_run = event.run_id
            current = [record]
            result = _inspection("unfinished", current)
            continue
        if active_run is None:
            raise SessionFormatError("运行事件没有对应的活动 Run")
        if event.run_id != active_run:
            raise SessionFormatError("运行事件与活动 Run 不匹配")
        current.append(record)
        if isinstance(event, terminals):
            states = {
                RunCompleted: "completed",
                RunFailed: "failed",
                RunCancelled: "cancelled",
                RunInterrupted: "interrupted",
            }
            state = states[type(event)]
            result = _inspection(state, current)
            active_run = None
        else:
            result = _inspection("unfinished", current)
    if active_run is not None:
        result = _inspection("unfinished", current)
    return result


def inspect_active_run(tree: SessionTree) -> RunInspection:
    path = tree.active_path
    reset_index = tree.run_reset_index
    if reset_index is None:
        return _inspect_records(path)
    for index in range(reset_index, len(path)):
        if path[index].kind == "run_started":
            return _inspect_records(path[index:])
    if any(record.kind != "message" for record in path[reset_index:]):
        raise SessionFormatError("选择边界后只能直接开始新 Run")
    return RunInspection("selected", None, None, (), 1, None)


def _diagnostic_type(message: Message) -> str | None:
    try:
        payload = json.loads(message.content)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("error"), dict):
        return None
    error = payload["error"]
    error_type = error.get("type")
    if error_type not in {"tool_interrupted", "tool_not_started"}:
        return None
    if error.get("call_id") != message.tool_call_id or not isinstance(
        error.get("message"), str
    ):
        raise SessionFormatError("恢复诊断消息内容无效")
    return error_type


def diagnostic_message(action: RecoveryAction) -> Message:
    if action.disposition == "interrupted":
        text = "工具结果未持久化；副作用状态未知，旧调用未被自动重放。"
    else:
        text = "该工具调用从未进入执行；旧调用未被自动重放。"
    content = json.dumps(
        {
            "error": {
                "type": f"tool_{action.disposition}",
                "call_id": action.call.call_id,
                "message": text,
            }
        },
        ensure_ascii=False,
    )
    return Message(role="tool", content=content, tool_call_id=action.call.call_id)


def plan_recovery(tree: SessionTree, *, session_id: str) -> RecoveryPlan:
    inspection = inspect_active_run(tree)
    if inspection.state in {"empty", "completed"}:
        raise SessionRecoveryError("会话无需恢复，请使用 --resume")
    if inspection.state == "selected":
        return RecoveryPlan(
            report=RecoveryReport(
                session_id=session_id,
                run_id=None,
                previous_state="selected",
            ),
            turn_id=None,
            next_sequence=1,
            active_step=None,
            append_run_interrupted=False,
            actions=(),
        )

    expected: list[ToolCall] = []
    expected_steps: dict[str, int] = {}
    expected_by_id: dict[str, ToolCall] = {}
    current_step = 1
    for record in inspection.records:
        if record.kind == "message":
            message = decode_message(record.payload)
            if message.role != "assistant":
                continue
            for tool_call in message.tool_calls:
                if tool_call.id in expected_by_id:
                    raise SessionFormatError(
                        f"assistant 工具调用 ID 重复: {tool_call.id}"
                    )
                expected.append(tool_call)
                expected_by_id[tool_call.id] = tool_call
                expected_steps[tool_call.id] = current_step
        else:
            event = event_from_record(record)
            if isinstance(event, StepStarted):
                current_step = event.step

    started: dict[str, ToolCallStarted] = {}
    tool_messages: dict[str, Message] = {}
    results: dict[str, ToolResultReceived] = {}
    markers: dict[str, ToolCallInterrupted] = {}
    for record in inspection.records:
        if record.kind == "message":
            message = decode_message(record.payload)
            if message.role != "tool":
                continue
            call_id = message.tool_call_id
            assert call_id is not None
            if call_id not in expected_by_id:
                raise SessionFormatError(f"tool 消息没有 assistant 调用: {call_id}")
            if call_id in tool_messages:
                raise SessionFormatError(f"tool 消息重复: {call_id}")
            tool_messages[call_id] = message
            continue
        event = event_from_record(record)
        if isinstance(event, ToolCallStarted):
            call_id = event.call.id
            if call_id not in expected_by_id:
                raise SessionFormatError(f"工具开始没有 assistant 调用: {call_id}")
            if event.call != expected_by_id[call_id]:
                raise SessionFormatError(f"工具开始与 assistant 调用冲突: {call_id}")
            target = started
        elif isinstance(event, ToolResultReceived):
            call_id = event.call_id
            if call_id not in expected_by_id:
                raise SessionFormatError(f"工具结果没有 assistant 调用: {call_id}")
            target = results
        elif isinstance(event, ToolCallInterrupted):
            call_id = event.call_id
            if call_id not in expected_by_id:
                raise SessionFormatError(f"中断标记没有 assistant 调用: {call_id}")
            target = markers
        else:
            continue
        if call_id in target:
            raise SessionFormatError(f"工具调用记录重复: {call_id}")
        target[call_id] = event

    interrupted: list[RecoveryCall] = []
    not_started: list[RecoveryCall] = []
    result_missing: list[RecoveryCall] = []
    actions: list[RecoveryAction] = []
    for tool_call in expected:
        call_id = tool_call.id
        recovery_call = RecoveryCall(
            call_id=call_id,
            name=tool_call.name,
            step=started[call_id].step
            if call_id in started
            else expected_steps[call_id],
        )
        message = tool_messages.get(call_id)
        diagnosis = _diagnostic_type(message) if message is not None else None
        if call_id not in started:
            if call_id in results or call_id in markers:
                raise SessionFormatError(f"未开始调用却有结果或中断标记: {call_id}")
            if diagnosis == "tool_interrupted":
                raise SessionFormatError(f"未开始调用的诊断类型冲突: {call_id}")
            if message is not None and diagnosis != "tool_not_started":
                raise SessionFormatError(f"未开始调用却有普通 tool 消息: {call_id}")
            not_started.append(recovery_call)
            if message is None:
                actions.append(
                    RecoveryAction(recovery_call, "not_started", False, True)
                )
            continue

        if diagnosis == "tool_not_started":
            raise SessionFormatError(f"已开始调用的诊断类型冲突: {call_id}")
        if call_id in results:
            if message is None or diagnosis is not None:
                raise SessionFormatError(f"工具结果事件与 tool 消息不完整: {call_id}")
            continue
        if call_id in markers:
            if message is not None and diagnosis != "tool_interrupted":
                raise SessionFormatError(f"中断标记与 tool 消息冲突: {call_id}")
            interrupted.append(recovery_call)
            if message is None:
                actions.append(
                    RecoveryAction(recovery_call, "interrupted", False, True)
                )
            continue
        if diagnosis == "tool_interrupted":
            raise SessionFormatError(f"中断诊断消息缺少标记: {call_id}")
        if message is not None:
            result_missing.append(recovery_call)
            continue
        interrupted.append(recovery_call)
        actions.append(RecoveryAction(recovery_call, "interrupted", True, True))

    report = RecoveryReport(
        session_id=session_id,
        run_id=inspection.run_id,
        previous_state=inspection.state,
        interrupted_calls=tuple(interrupted),
        not_started_calls=tuple(not_started),
        result_event_missing_calls=tuple(result_missing),
    )
    return RecoveryPlan(
        report=report,
        turn_id=inspection.turn_id,
        next_sequence=inspection.next_sequence,
        active_step=inspection.active_step,
        append_run_interrupted=inspection.state == "unfinished",
        actions=tuple(actions),
    )
