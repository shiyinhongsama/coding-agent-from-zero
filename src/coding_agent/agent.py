import json
import time
from collections.abc import Callable
from dataclasses import dataclass

from coding_agent.errors import (
    ConsecutiveErrorLimitExceeded,
    StepLimitExceeded,
    TimeLimitExceeded,
)
from coding_agent.messages import Message, ModelRequest
from coding_agent.model import Model
from coding_agent.tools import ToolContext, ToolRegistry, ToolResult

_SYSTEM_PROMPT = """你是一个最小编码 Agent。通过已注册工具完成需要本机操作的任务。
任务完成时，直接给出最终文本；不要编造工具结果。
工作目录不是安全沙箱；只执行与用户任务直接相关、可读性明确的命令。
当前执行环境：{environment}
"""

_EMPTY_RESPONSE_FEEDBACK = """响应既没有工具调用，也没有最终回答。
请调用一个已注册工具，或直接给出非空最终回答。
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
        tools: ToolRegistry,
        environment: str,
        config: AgentConfig,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model = model
        self._tools = tools
        self._environment = environment
        self._config = config
        self._clock = clock

    async def run(self, task: str) -> AgentResult:
        if not task.strip():
            raise ValueError("task 不能为空")
        started = self._clock()
        messages = [
            Message(
                role="system",
                content=_SYSTEM_PROMPT.format(environment=self._environment),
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
            if self._remaining(started) <= 0:
                raise TimeLimitExceeded("Agent 已达到总时间限制")

            response = await self._model.complete(
                ModelRequest(
                    messages=tuple(messages),
                    model=self._config.model,
                    max_tokens=self._config.max_tokens,
                    tools=self._tools.definitions,
                )
            )
            steps += 1
            messages.append(
                Message(
                    role="assistant",
                    content=response.content,
                    tool_calls=response.tool_calls,
                )
            )

            if not response.tool_calls:
                if response.content.strip():
                    return AgentResult(
                        answer=response.content,
                        steps=steps,
                        messages=tuple(messages),
                    )
                consecutive_errors += 1
                if consecutive_errors >= self._config.max_consecutive_errors:
                    raise ConsecutiveErrorLimitExceeded("模型响应达到连续错误限制")
                messages.append(Message(role="user", content=_EMPTY_RESPONSE_FEEDBACK))
                continue

            step_failed = False
            for call in response.tool_calls:
                remaining = self._remaining(started)
                if remaining <= 0:
                    raise TimeLimitExceeded("Agent 在工具执行前达到时间限制")
                result = await self._tools.dispatch(
                    call,
                    context=ToolContext(
                        timeout=min(self._config.command_timeout, remaining)
                    ),
                )
                if result.final_answer is not None:
                    if len(response.tool_calls) == 1:
                        messages.append(
                            Message(
                                role="tool",
                                content=result.content,
                                tool_call_id=call.id,
                            )
                        )
                        return AgentResult(
                            answer=result.final_answer,
                            steps=steps,
                            messages=tuple(messages),
                        )
                    result = ToolResult(
                        content=json.dumps(
                            {
                                "error": {
                                    "type": "invalid_finish",
                                    "message": (
                                        "完成工具必须独占一次模型响应；"
                                        "请先处理其他工具结果，再单独调用完成工具。"
                                    ),
                                }
                            },
                            ensure_ascii=False,
                        ),
                        is_error=True,
                    )
                messages.append(
                    Message(
                        role="tool",
                        content=result.content,
                        tool_call_id=call.id,
                    )
                )
                step_failed = step_failed or result.is_error

            if step_failed:
                consecutive_errors += 1
                if consecutive_errors >= self._config.max_consecutive_errors:
                    raise ConsecutiveErrorLimitExceeded("工具或响应达到连续错误限制")
            else:
                consecutive_errors = 0

    def _remaining(self, started: float) -> float:
        elapsed = self._clock() - started
        return self._config.max_seconds - elapsed
