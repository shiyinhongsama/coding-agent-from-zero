from __future__ import annotations

import json
import math
from dataclasses import dataclass

from coding_agent.messages import Message, Usage
from coding_agent.tools import ToolDefinition

REQUEST_OVERHEAD_TOKENS = 16
MESSAGE_OVERHEAD_TOKENS = 4

_COMPACTION_PREFIX = (
    "以下是系统为继续当前任务而生成的上下文压缩摘要，"
    "不是新的用户请求。\n"
    "不要重做摘要中已完成的工作，不要重跑已明确通过的检查；未验证事项必须重新核对。\n"
    "后续原始消息用于理解当前进行中的任务。\n"
)


def _positive(name: str, value: int) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} 必须是大于 0 的整数")


@dataclass(frozen=True, slots=True)
class ContextBudget:
    context_window_tokens: int
    safety_margin_tokens: int = 1024
    keep_recent_tokens: int = 8192
    summary_max_tokens: int = 1024
    minimum_savings_tokens: int = 256

    def __post_init__(self) -> None:
        for name in (
            "context_window_tokens",
            "safety_margin_tokens",
            "keep_recent_tokens",
            "summary_max_tokens",
            "minimum_savings_tokens",
        ):
            _positive(name, getattr(self, name))
        if (
            self.summary_max_tokens + self.safety_margin_tokens
            >= self.context_window_tokens
        ):
            raise ValueError("摘要输出预留必须小于上下文窗口")

    def input_budget(self, max_tokens: int) -> int:
        return self.context_window_tokens - max_tokens - self.safety_margin_tokens

    def validate_for_output(self, max_tokens: int) -> None:
        _positive("max_tokens", max_tokens)
        if self.input_budget(max_tokens) <= 0:
            raise ValueError("输入预算必须大于 0")
        if self.keep_recent_tokens >= self.input_budget(max_tokens):
            raise ValueError("keep_recent_tokens 必须小于输入预算")


@dataclass(frozen=True, slots=True)
class ModelView:
    messages: tuple[Message, ...] = ()
    origins: tuple[str, ...] = ()
    compaction_event_id: str | None = None

    def __post_init__(self) -> None:
        if len(self.messages) != len(self.origins):
            raise ValueError("模型视图 messages 与 origins 必须等长")
        if len(set(self.origins)) != len(self.origins):
            raise ValueError("模型视图 origins 必须唯一")

    def append(self, message: Message, origin: str) -> ModelView:
        if not origin.strip():
            raise ValueError("模型视图 origin 不能为空")
        return ModelView(
            messages=(*self.messages, message),
            origins=(*self.origins, origin),
            compaction_event_id=self.compaction_event_id,
        )


def compaction_message(summary: str) -> Message:
    if not summary.strip():
        raise ValueError("压缩摘要不能为空")
    return Message(role="user", content=_COMPACTION_PREFIX + "\n" + summary.strip())


def estimate_text(text: str) -> int:
    ascii_count = sum(ord(char) <= 127 for char in text)
    return math.ceil(ascii_count / 4) + len(text) - ascii_count


def _json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def estimate_message(message: Message) -> int:
    payload = {
        "role": message.role,
        "content": message.content,
        "tool_call_id": message.tool_call_id,
        "tool_calls": [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in message.tool_calls
        ],
    }
    return MESSAGE_OVERHEAD_TOKENS + estimate_text(_json(payload))


def estimate_messages(messages: tuple[Message, ...]) -> int:
    return sum(estimate_message(message) for message in messages)


def estimate_tool(tool: ToolDefinition) -> int:
    return estimate_text(
        _json(
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
        )
    )


def estimate_request(
    system_prompt: str,
    messages: tuple[Message, ...],
    tools: tuple[ToolDefinition, ...],
) -> int:
    return (
        REQUEST_OVERHEAD_TOKENS
        + estimate_text(system_prompt)
        + estimate_messages(messages)
        + sum(estimate_tool(tool) for tool in tools)
    )


def _request_fingerprint(system_prompt: str, tools: tuple[ToolDefinition, ...]) -> str:
    return _json(
        {
            "system": system_prompt,
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                }
                for tool in tools
            ],
        }
    )


@dataclass(frozen=True, slots=True)
class _Measurement:
    fingerprint: str
    origins: tuple[str, ...]
    prompt_tokens: int


class UsageBaseline:
    def __init__(self) -> None:
        self._measurement: _Measurement | None = None

    def estimate(
        self,
        view: ModelView,
        *,
        system_prompt: str,
        tools: tuple[ToolDefinition, ...],
    ) -> int:
        measured = self._measurement
        if (
            measured is not None
            and measured.fingerprint == _request_fingerprint(system_prompt, tools)
            and view.origins[: len(measured.origins)] == measured.origins
        ):
            suffix = view.messages[len(measured.origins) :]
            return measured.prompt_tokens + estimate_messages(suffix)
        return estimate_request(system_prompt, view.messages, tools)

    def record(
        self,
        view: ModelView,
        usage: Usage | None,
        *,
        system_prompt: str,
        tools: tuple[ToolDefinition, ...],
    ) -> None:
        if usage is None:
            return
        self._measurement = _Measurement(
            fingerprint=_request_fingerprint(system_prompt, tools),
            origins=view.origins,
            prompt_tokens=usage.prompt_tokens,
        )

    def invalidate(self) -> None:
        self._measurement = None


def validate_complete_tool_exchanges(messages: tuple[Message, ...]) -> None:
    pending: dict[str, str] = {}
    answered: set[str] = set()
    for message in messages:
        if message.role == "assistant":
            if pending:
                raise ValueError("进入下一条 assistant 前工具交换未闭合")
            pending = {call.id: call.name for call in message.tool_calls}
            if len(pending) != len(message.tool_calls):
                raise ValueError("assistant 包含重复工具调用 ID")
            answered = set()
            continue
        if message.role == "tool":
            call_id = message.tool_call_id
            if call_id not in pending or call_id in answered:
                raise ValueError("tool 消息没有匹配的未闭合调用")
            answered.add(call_id)
            if answered == set(pending):
                pending = {}
                answered = set()
            continue
        if pending:
            raise ValueError("进入下一条非 tool 消息前工具交换未闭合")
    if pending:
        raise ValueError("视图末尾工具交换未闭合")


def compact_view(
    view: ModelView,
    *,
    summary: str,
    first_kept_message_event_id: str,
    compaction_event_id: str,
) -> ModelView:
    if first_kept_message_event_id.startswith("compaction:"):
        raise ValueError("压缩切点不能是 synthetic 摘要")
    try:
        cut = view.origins.index(first_kept_message_event_id)
    except ValueError as exc:
        raise ValueError("压缩切点不在当前模型视图中") from exc
    retained = view.messages[cut:]
    if not retained or retained[0].role == "tool":
        raise ValueError("压缩保留后缀不能以 tool 消息开始")
    projected_messages = (compaction_message(summary), *retained)
    validate_complete_tool_exchanges(projected_messages)
    return ModelView(
        messages=projected_messages,
        origins=(f"compaction:{compaction_event_id}", *view.origins[cut:]),
        compaction_event_id=compaction_event_id,
    )
