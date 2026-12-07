import json
from dataclasses import dataclass
from typing import Any, cast

from coding_agent.errors import SessionFormatError
from coding_agent.events import (
    AgentEvent,
    CompactionRecorded,
    ModelResponseReceived,
    PermissionChecked,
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
from coding_agent.messages import Message, ModelResponse, Role, ToolCall, Usage
from coding_agent.permissions import PermissionOutcome
from coding_agent.tools import ToolResult

FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True)
class SessionRecord:
    format_version: int
    session_id: str
    event_id: str
    parent_id: str | None
    run_id: str | None
    turn_id: str | None
    timestamp: str
    kind: str
    payload: dict[str, Any]

    def __post_init__(self) -> None:
        if type(self.format_version) is not int:
            raise TypeError("format_version 必须是整数")
        for name in ("session_id", "event_id", "timestamp", "kind"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} 不能为空")
        for name in ("parent_id", "run_id", "turn_id"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name} 必须为 None 或非空字符串")
        if not isinstance(self.payload, dict):
            raise TypeError("payload 必须是字典")


def record_to_json(record: SessionRecord) -> str:
    return json.dumps(
        {
            "format_version": record.format_version,
            "session_id": record.session_id,
            "event_id": record.event_id,
            "parent_id": record.parent_id,
            "run_id": record.run_id,
            "turn_id": record.turn_id,
            "timestamp": record.timestamp,
            "kind": record.kind,
            "payload": record.payload,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def record_from_json(line: str) -> SessionRecord:
    try:
        raw = json.loads(line)
    except json.JSONDecodeError as exc:
        raise SessionFormatError(f"会话记录不是有效 JSON: {exc.msg}") from exc
    if not isinstance(raw, dict):
        raise SessionFormatError("会话记录顶层必须是 JSON 对象")
    try:
        version = raw["format_version"]
        if type(version) is not int:
            raise TypeError
        if version != FORMAT_VERSION:
            raise SessionFormatError(f"不支持的会话格式版本: {version}")
        payload = raw["payload"]
        if not isinstance(payload, dict):
            raise TypeError
        return SessionRecord(
            format_version=version,
            session_id=raw["session_id"],
            event_id=raw["event_id"],
            parent_id=raw["parent_id"],
            run_id=raw["run_id"],
            turn_id=raw["turn_id"],
            timestamp=raw["timestamp"],
            kind=raw["kind"],
            payload=payload,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("会话记录信封字段无效") from exc


def _encode_call(call: ToolCall) -> dict[str, Any]:
    return {"id": call.id, "name": call.name, "arguments": call.arguments}


def _decode_call(raw: dict[str, Any]) -> ToolCall:
    try:
        return ToolCall(id=raw["id"], name=raw["name"], arguments=raw["arguments"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("工具调用记录格式无效") from exc


def encode_message(message: Message) -> dict[str, Any]:
    return {
        "role": message.role,
        "content": message.content,
        "tool_calls": [_encode_call(call) for call in message.tool_calls],
        "tool_call_id": message.tool_call_id,
    }


def decode_message(payload: dict[str, Any]) -> Message:
    try:
        calls = tuple(_decode_call(call) for call in payload["tool_calls"])
        role = payload["role"]
        if role not in {"system", "user", "assistant", "tool"}:
            raise ValueError("未知消息角色")
        return Message(
            role=cast(Role, role),
            content=payload["content"],
            tool_calls=calls,
            tool_call_id=payload["tool_call_id"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("会话消息格式无效") from exc


def _encode_usage(usage: Usage | None) -> dict[str, int] | None:
    if usage is None:
        return None
    return {
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
    }


def _decode_usage(raw: object) -> Usage | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SessionFormatError("summary_usage 格式无效")
    try:
        return Usage(
            prompt_tokens=raw["prompt_tokens"],
            completion_tokens=raw["completion_tokens"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("summary_usage 格式无效") from exc


def _encode_response(response: ModelResponse) -> dict[str, Any]:
    return {
        "content": response.content,
        "model": response.model,
        "stop_reason": response.stop_reason,
        "usage": _encode_usage(response.usage),
        "tool_calls": [_encode_call(call) for call in response.tool_calls],
    }


def _decode_response(raw: dict[str, Any]) -> ModelResponse:
    try:
        usage = raw["usage"]
        return ModelResponse(
            content=raw["content"],
            model=raw["model"],
            stop_reason=raw["stop_reason"],
            usage=None
            if usage is None
            else Usage(
                prompt_tokens=usage["prompt_tokens"],
                completion_tokens=usage["completion_tokens"],
            ),
            tool_calls=tuple(_decode_call(call) for call in raw["tool_calls"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("模型响应记录格式无效") from exc


def _encode_result(result: ToolResult) -> dict[str, Any]:
    return {
        "content": result.content,
        "is_error": result.is_error,
        "final_answer": result.final_answer,
    }


def _decode_result(raw: dict[str, Any]) -> ToolResult:
    try:
        return ToolResult(
            content=raw["content"],
            is_error=raw["is_error"],
            final_answer=raw["final_answer"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError("工具结果记录格式无效") from exc


def event_to_payload(event: AgentEvent) -> tuple[str, dict[str, Any]]:
    payload: dict[str, Any] = {"sequence": event.sequence}
    if isinstance(event, RunStarted):
        kind = "run_started"
        payload["task"] = event.task
    elif isinstance(event, StepStarted):
        kind = "step_started"
        payload["step"] = event.step
    elif isinstance(event, CompactionRecorded):
        kind = "compaction"
        payload.update(
            step=event.step,
            summary=event.summary,
            first_kept_message_event_id=event.first_kept_message_event_id,
            reason=event.reason,
            estimated_before=event.estimated_before,
            estimated_after=event.estimated_after,
            summary_usage=_encode_usage(event.summary_usage),
        )
    elif isinstance(event, ModelResponseReceived):
        kind = "model_response_received"
        payload.update(step=event.step, response=_encode_response(event.response))
    elif isinstance(event, ToolCallStarted):
        kind = "tool_call_started"
        payload.update(step=event.step, call=_encode_call(event.call))
    elif isinstance(event, ToolResultReceived):
        kind = "tool_result_received"
        payload.update(
            step=event.step,
            call_id=event.call_id,
            result=_encode_result(event.result),
        )
    elif isinstance(event, ToolCallInterrupted):
        kind = "tool_call_interrupted"
        payload.update(step=event.step, call_id=event.call_id, reason=event.reason)
    elif isinstance(event, PermissionChecked):
        kind = "permission_checked"
        payload.update(
            step=event.step,
            call_id=event.call_id,
            outcome=event.outcome.value,
            reason=event.reason,
        )
    elif isinstance(event, RunCompleted):
        kind = "run_completed"
        payload.update(answer=event.answer, steps=event.steps)
    elif isinstance(event, RunFailed):
        kind = "run_failed"
        payload.update(error_type=event.error_type, message=event.message)
    elif isinstance(event, RunCancelled):
        kind = "run_cancelled"
        payload["step"] = event.step
    elif isinstance(event, RunInterrupted):
        kind = "run_interrupted"
        payload.update(step=event.step, reason=event.reason)
    else:
        raise TypeError(f"不支持的运行事件: {type(event).__name__}")
    return kind, payload


def event_from_record(record: SessionRecord) -> AgentEvent:
    known = {
        "run_started",
        "step_started",
        "compaction",
        "model_response_received",
        "tool_call_started",
        "tool_result_received",
        "tool_call_interrupted",
        "permission_checked",
        "run_completed",
        "run_failed",
        "run_cancelled",
        "run_interrupted",
    }
    if record.kind not in known:
        raise SessionFormatError(f"未知会话事件类型: {record.kind}")
    if not record.run_id or not record.turn_id:
        raise SessionFormatError("运行事件必须包含 run_id 和 turn_id")
    try:
        payload = record.payload
        sequence = payload["sequence"]
        if type(sequence) is not int:
            raise TypeError("sequence 必须是整数")
        common = {
            "run_id": record.run_id,
            "turn_id": record.turn_id,
            "sequence": sequence,
        }
        if record.kind == "run_started":
            return RunStarted(**common, task=payload["task"])
        if record.kind == "step_started":
            return StepStarted(**common, step=payload["step"])
        if record.kind == "compaction":
            return CompactionRecorded(
                **common,
                step=payload["step"],
                summary=payload["summary"],
                first_kept_message_event_id=payload["first_kept_message_event_id"],
                reason=payload["reason"],
                estimated_before=payload["estimated_before"],
                estimated_after=payload["estimated_after"],
                summary_usage=_decode_usage(payload["summary_usage"]),
            )
        if record.kind == "model_response_received":
            return ModelResponseReceived(
                **common,
                step=payload["step"],
                response=_decode_response(payload["response"]),
            )
        if record.kind == "tool_call_started":
            return ToolCallStarted(
                **common,
                step=payload["step"],
                call=_decode_call(payload["call"]),
            )
        if record.kind == "tool_result_received":
            return ToolResultReceived(
                **common,
                step=payload["step"],
                call_id=payload["call_id"],
                result=_decode_result(payload["result"]),
            )
        if record.kind == "tool_call_interrupted":
            return ToolCallInterrupted(
                **common,
                step=payload["step"],
                call_id=payload["call_id"],
                reason=payload["reason"],
            )
        if record.kind == "permission_checked":
            return PermissionChecked(
                **common,
                step=payload["step"],
                call_id=payload["call_id"],
                outcome=PermissionOutcome(payload["outcome"]),
                reason=payload["reason"],
            )
        if record.kind == "run_completed":
            return RunCompleted(
                **common, answer=payload["answer"], steps=payload["steps"]
            )
        if record.kind == "run_failed":
            return RunFailed(
                **common,
                error_type=payload["error_type"],
                message=payload["message"],
            )
        if record.kind == "run_interrupted":
            return RunInterrupted(
                **common, step=payload["step"], reason=payload["reason"]
            )
        return RunCancelled(**common, step=payload["step"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SessionFormatError(f"会话事件字段无效: {record.kind}") from exc
