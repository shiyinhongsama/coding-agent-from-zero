from dataclasses import dataclass
from typing import Literal

Role = Literal["system", "user", "assistant"]
_VALID_ROLES = {"system", "user", "assistant"}


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str

    def __post_init__(self) -> None:
        if self.role not in _VALID_ROLES:
            raise ValueError(f"未知消息角色: {self.role}")
        if not isinstance(self.content, str):
            raise TypeError("消息 content 必须是字符串")


@dataclass(frozen=True, slots=True)
class ModelRequest:
    messages: tuple[Message, ...]
    model: str
    max_tokens: int = 2048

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

    def __post_init__(self) -> None:
        if not isinstance(self.content, str):
            raise TypeError("模型响应 content 必须是字符串")
        if not self.model.strip():
            raise ValueError("响应 model 不能为空")
