from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from coding_agent.tools import ToolDefinition

Role = Literal["system", "user", "assistant", "tool"]
_VALID_ROLES = {"system", "user", "assistant", "tool"}


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("工具调用 id 不能为空")
        if not self.name.strip():
            raise ValueError("工具调用 name 不能为空")
        if not isinstance(self.arguments, str):
            raise TypeError("工具调用 arguments 必须保留为 JSON 字符串")


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None

    def __post_init__(self) -> None:
        if self.role not in _VALID_ROLES:
            raise ValueError(f"未知消息角色: {self.role}")
        if not isinstance(self.content, str):
            raise TypeError("消息 content 必须是字符串")
        if self.tool_calls and self.role != "assistant":
            raise ValueError("只有 assistant 消息可以携带 tool_calls")
        if self.role == "tool" and not self.tool_call_id:
            raise ValueError("tool 消息必须包含 tool_call_id")
        if self.role != "tool" and self.tool_call_id is not None:
            raise ValueError("只有 tool 消息可以包含 tool_call_id")


@dataclass(frozen=True, slots=True)
class ModelRequest:
    messages: tuple[Message, ...]
    model: str
    max_tokens: int = 2048
    tools: tuple[ToolDefinition, ...] = ()

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValueError("模型请求必须包含至少一条消息")
        if not self.model.strip():
            raise ValueError("model 不能为空")
        if self.max_tokens <= 0:
            raise ValueError("max_tokens 必须大于 0")


@dataclass(frozen=True, slots=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int

    def __post_init__(self) -> None:
        if self.prompt_tokens < 0 or self.completion_tokens < 0:
            raise ValueError("token 用量不能为负数")


@dataclass(frozen=True, slots=True)
class ModelResponse:
    content: str
    model: str
    stop_reason: str | None = None
    usage: Usage | None = None
    tool_calls: tuple[ToolCall, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.content, str):
            raise TypeError("模型响应 content 必须是字符串")
        if not self.model.strip():
            raise ValueError("响应 model 不能为空")
