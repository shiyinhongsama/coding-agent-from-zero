from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from coding_agent.messages import ModelResponse, ToolCall, Usage
from coding_agent.permissions import PermissionOutcome
from coding_agent.tools import ToolResult


@dataclass(frozen=True, slots=True)
class Event:
    run_id: str
    turn_id: str
    sequence: int

    def __post_init__(self) -> None:
        if not self.run_id.strip():
            raise ValueError("事件 run_id 不能为空")
        if not self.turn_id.strip():
            raise ValueError("事件 turn_id 不能为空")
        if self.sequence < 1:
            raise ValueError("事件 sequence 必须大于 0")


@dataclass(frozen=True, slots=True)
class StepEvent(Event):
    step: int

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if self.step < 1:
            raise ValueError("事件 step 必须大于 0")


@dataclass(frozen=True, slots=True)
class RunStarted(Event):
    task: str

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if not self.task.strip():
            raise ValueError("运行事件 task 不能为空")


@dataclass(frozen=True, slots=True)
class StepStarted(StepEvent):
    pass


CompactionReason = Literal["threshold", "overflow"]


@dataclass(frozen=True, slots=True)
class CompactionRecorded(StepEvent):
    summary: str
    first_kept_message_event_id: str
    reason: CompactionReason
    estimated_before: int
    estimated_after: int
    summary_usage: Usage | None = None

    def __post_init__(self) -> None:
        StepEvent.__post_init__(self)
        if not self.summary.strip():
            raise ValueError("压缩摘要不能为空")
        if not self.first_kept_message_event_id.strip():
            raise ValueError("首个保留消息 ID 不能为空")
        if self.reason not in {"threshold", "overflow"}:
            raise ValueError("压缩原因无效")
        _positive_estimate("estimated_before", self.estimated_before)
        _positive_estimate("estimated_after", self.estimated_after)
        if self.estimated_after >= self.estimated_before:
            raise ValueError("estimated_after 必须小于 estimated_before")


def _positive_estimate(name: str, value: int) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} 必须是大于 0 的整数")


@dataclass(frozen=True, slots=True)
class ModelResponseReceived(StepEvent):
    response: ModelResponse


@dataclass(frozen=True, slots=True)
class ModelTextDelta(StepEvent):
    text: str

    def __post_init__(self) -> None:
        StepEvent.__post_init__(self)
        if not isinstance(self.text, str) or not self.text:
            raise ValueError("临时文本事件 text 必须是非空字符串")


@dataclass(frozen=True, slots=True)
class ToolCallStarted(StepEvent):
    call: ToolCall


@dataclass(frozen=True, slots=True)
class ToolResultReceived(StepEvent):
    call_id: str
    result: ToolResult

    def __post_init__(self) -> None:
        StepEvent.__post_init__(self)
        if not self.call_id.strip():
            raise ValueError("工具结果事件 call_id 不能为空")


@dataclass(frozen=True, slots=True)
class PermissionChecked(StepEvent):
    call_id: str
    outcome: PermissionOutcome
    reason: str

    def __post_init__(self) -> None:
        StepEvent.__post_init__(self)
        if not self.call_id.strip():
            raise ValueError("权限事件 call_id 不能为空")
        if not self.reason.strip():
            raise ValueError("权限事件 reason 不能为空")


@dataclass(frozen=True, slots=True)
class RunCompleted(Event):
    answer: str
    steps: int

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if not self.answer.strip():
            raise ValueError("完成事件 answer 不能为空")
        if self.steps < 1:
            raise ValueError("完成事件 steps 必须大于 0")


@dataclass(frozen=True, slots=True)
class RunFailed(Event):
    error_type: str
    message: str

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if not self.error_type.strip():
            raise ValueError("失败事件 error_type 不能为空")
        if not isinstance(self.message, str):
            raise TypeError("失败事件 message 必须是字符串")


@dataclass(frozen=True, slots=True)
class RunCancelled(Event):
    step: int | None = None

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if self.step is not None and self.step < 1:
            raise ValueError("取消事件 step 必须为 None 或大于 0")


@dataclass(frozen=True, slots=True)
class ToolCallInterrupted(StepEvent):
    call_id: str
    reason: str

    def __post_init__(self) -> None:
        StepEvent.__post_init__(self)
        if not self.call_id.strip():
            raise ValueError("中断工具事件 call_id 不能为空")
        if not self.reason.strip():
            raise ValueError("中断工具事件 reason 不能为空")


@dataclass(frozen=True, slots=True)
class RunInterrupted(Event):
    step: int | None
    reason: str

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if self.step is not None and self.step < 1:
            raise ValueError("中断事件 step 必须为 None 或大于 0")
        if not self.reason.strip():
            raise ValueError("中断事件 reason 不能为空")


AgentEvent = (
    RunStarted
    | StepStarted
    | CompactionRecorded
    | ModelResponseReceived
    | ModelTextDelta
    | ToolCallStarted
    | ToolResultReceived
    | ToolCallInterrupted
    | PermissionChecked
    | RunCompleted
    | RunFailed
    | RunCancelled
    | RunInterrupted
)
EventListener = Callable[[AgentEvent], None]


class EventDispatcher:
    def __init__(self) -> None:
        self._listeners: list[EventListener] = []

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def emit(self, event: AgentEvent) -> None:
        for listener in tuple(self._listeners):
            listener(event)
