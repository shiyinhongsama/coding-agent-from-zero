import time
from collections.abc import Callable
from dataclasses import dataclass

from coding_agent.errors import (
    ActionParseError,
    ConsecutiveErrorLimitExceeded,
    StepLimitExceeded,
    TimeLimitExceeded,
)
from coding_agent.executor import Executor, format_observation
from coding_agent.messages import Message, ModelRequest
from coding_agent.model import Model
from coding_agent.protocol import parse_action

_SYSTEM_PROMPT = """你是一个最小编码 Agent。每次响应只能选择一种动作：
1. 要执行命令时，只提供一个完整的 ```bash fenced code block。
2. 任务完成时，直接给出最终文本，不要包含 Bash block。
不要一次提供多个 Bash block。命令观察结果会以 user 消息返回。
工作目录不是安全沙箱；只执行与用户任务直接相关、可读性明确的命令。
当前执行环境：{environment}
"""

_PROTOCOL_FEEDBACK = """协议错误：{error}
请重新响应：要么只提供一个完整且非空的 ```bash block，要么直接给最终回答。
"""


@dataclass(frozen=True, slots=True)
class AgentConfig:
    model: str
    max_tokens: int = 2048
    max_steps: int = 8
    max_seconds: float = 120.0
    command_timeout: float = 20.0
    max_consecutive_errors: int = 2

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("model 不能为空")
        if self.max_tokens <= 0:
            raise ValueError("max_tokens 必须大于 0")
        if self.max_steps <= 0:
            raise ValueError("max_steps 必须大于 0")
        if self.max_seconds <= 0:
            raise ValueError("max_seconds 必须大于 0")
        if self.command_timeout <= 0:
            raise ValueError("command_timeout 必须大于 0")
        if self.max_consecutive_errors <= 0:
            raise ValueError("max_consecutive_errors 必须大于 0")


@dataclass(frozen=True, slots=True)
class AgentResult:
    answer: str
    steps: int
    messages: tuple[Message, ...]


class Agent:
    def __init__(
        self,
        *,
        model: Model,
        executor: Executor,
        config: AgentConfig,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model = model
        self._executor = executor
        self._config = config
        self._clock = clock

    def run(self, task: str) -> AgentResult:
        if not task.strip():
            raise ValueError("task 不能为空")
        started = self._clock()
        messages = [
            Message(
                role="system",
                content=_SYSTEM_PROMPT.format(environment=self._executor.description),
            ),
            Message(role="user", content=task),
        ]
        steps = 0
        consecutive_errors = 0

        while True:
            if steps >= self._config.max_steps:
                raise StepLimitExceeded(
                    f"已达到最大步数限制: {self._config.max_steps} 步"
                )
            remaining = self._remaining(started)
            if remaining <= 0:
                raise TimeLimitExceeded("Agent 已达到总时间限制")

            response = self._model.complete(
                ModelRequest(
                    messages=tuple(messages),
                    model=self._config.model,
                    max_tokens=self._config.max_tokens,
                )
            )
            steps += 1
            messages.append(Message(role="assistant", content=response.content))

            try:
                action = parse_action(response.content)
            except ActionParseError as exc:
                consecutive_errors += 1
                if consecutive_errors >= self._config.max_consecutive_errors:
                    raise ConsecutiveErrorLimitExceeded(
                        "模型响应达到连续错误限制"
                    ) from exc
                messages.append(
                    Message(
                        role="user",
                        content=_PROTOCOL_FEEDBACK.format(error=exc),
                    )
                )
                continue

            if action.kind == "final":
                return AgentResult(
                    answer=action.content,
                    steps=steps,
                    messages=tuple(messages),
                )

            remaining = self._remaining(started)
            if remaining <= 0:
                raise TimeLimitExceeded("Agent 在命令执行前达到时间限制")
            result = self._executor.execute(
                action.content,
                timeout=min(self._config.command_timeout, remaining),
            )
            messages.append(Message(role="user", content=format_observation(result)))

            if result.timed_out or result.exit_code != 0:
                consecutive_errors += 1
                if consecutive_errors >= self._config.max_consecutive_errors:
                    raise ConsecutiveErrorLimitExceeded("命令或协议达到连续错误限制")
            else:
                consecutive_errors = 0

    def _remaining(self, started: float) -> float:
        elapsed = self._clock() - started
        return self._config.max_seconds - elapsed
