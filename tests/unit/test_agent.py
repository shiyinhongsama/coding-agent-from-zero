from collections.abc import Iterable

import pytest

from coding_agent.agent import Agent, AgentConfig
from coding_agent.errors import (
    ConsecutiveErrorLimitExceeded,
    ModelError,
    StepLimitExceeded,
    TimeLimitExceeded,
)
from coding_agent.executor import CommandResult
from coding_agent.messages import ModelResponse
from conftest import FakeModel


class StubExecutor:
    description = "OS=test; shell=test; workspace=/tmp/test"

    def __init__(self, results: Iterable[CommandResult] = ()) -> None:
        self._results = list(results)
        self.commands: list[str] = []
        self.timeouts: list[float] = []

    def execute(self, command: str, *, timeout: float) -> CommandResult:
        self.commands.append(command)
        self.timeouts.append(timeout)
        if not self._results:
            raise AssertionError("StubExecutor 没有剩余结果")
        return self._results.pop(0)


def response(content: str) -> ModelResponse:
    return ModelResponse(content=content, model="fake-model")


def success(stdout: str = "ok") -> CommandResult:
    return CommandResult(
        exit_code=0,
        stdout=stdout,
        stderr="",
        timed_out=False,
    )


def failure() -> CommandResult:
    return CommandResult(
        exit_code=1,
        stdout="",
        stderr="failed",
        timed_out=False,
    )


def config(**overrides: object) -> AgentConfig:
    values: dict[str, object] = {
        "model": "fake-model",
        "max_steps": 8,
        "max_seconds": 120.0,
        "command_timeout": 10.0,
        "max_consecutive_errors": 2,
    }
    values.update(overrides)
    return AgentConfig(**values)  # type: ignore[arg-type]


def test_command_observation_then_final_answer() -> None:
    model = FakeModel([response("```bash\npwd\n```"), response("目录已查看。")])
    executor = StubExecutor([success("/tmp/test\n")])
    agent = Agent(model=model, executor=executor, config=config())

    result = agent.run("查看当前目录")

    assert result.answer == "目录已查看。"
    assert result.steps == 2
    assert executor.commands == ["pwd"]
    assert [message.role for message in result.messages] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    second_request = model.requests[1]
    assert "exit_code: 0" in second_request.messages[-1].content
    assert "/tmp/test" in second_request.messages[-1].content


def test_final_answer_does_not_execute_shell() -> None:
    model = FakeModel([response("直接回答")])
    executor = StubExecutor()
    agent = Agent(model=model, executor=executor, config=config())

    result = agent.run("回答问题")

    assert result.answer == "直接回答"
    assert result.steps == 1
    assert executor.commands == []


def test_protocol_error_is_fed_back_and_can_recover() -> None:
    model = FakeModel([response("```bash\npwd"), response("恢复完成")])
    executor = StubExecutor()
    agent = Agent(model=model, executor=executor, config=config())

    result = agent.run("测试恢复")

    assert result.answer == "恢复完成"
    assert result.steps == 2
    assert "协议错误" in model.requests[1].messages[-1].content


def test_repeated_protocol_errors_hit_limit() -> None:
    model = FakeModel([response(""), response("")])
    agent = Agent(
        model=model,
        executor=StubExecutor(),
        config=config(max_consecutive_errors=2),
    )

    with pytest.raises(ConsecutiveErrorLimitExceeded, match="连续错误"):
        agent.run("无法恢复")


def test_repeated_nonzero_commands_hit_limit() -> None:
    model = FakeModel(
        [response("```bash\nfalse\n```"), response("```bash\nfalse\n```")]
    )
    executor = StubExecutor([failure(), failure()])
    agent = Agent(model=model, executor=executor, config=config())

    with pytest.raises(ConsecutiveErrorLimitExceeded, match="连续错误"):
        agent.run("失败命令")


def test_successful_command_resets_consecutive_errors() -> None:
    model = FakeModel(
        [
            response("```bash\nbad\n```"),
            response("```bash\ngood\n```"),
            response("```bash\nbad\n```"),
            response("恢复"),
        ]
    )
    executor = StubExecutor([failure(), success(), failure()])
    agent = Agent(model=model, executor=executor, config=config())

    result = agent.run("重置错误计数")

    assert result.answer == "恢复"
    assert result.steps == 4


def test_step_limit_is_enforced() -> None:
    model = FakeModel([response("```bash\npwd\n```")])
    executor = StubExecutor([success()])
    agent = Agent(
        model=model,
        executor=executor,
        config=config(max_steps=1),
    )

    with pytest.raises(StepLimitExceeded, match="1 步"):
        agent.run("需要另一步")


def test_time_limit_is_checked_before_model_call() -> None:
    ticks = iter([0.0, 121.0])
    model = FakeModel([response("不应调用")])
    agent = Agent(
        model=model,
        executor=StubExecutor(),
        config=config(),
        clock=lambda: next(ticks),
    )

    with pytest.raises(TimeLimitExceeded, match="时间"):
        agent.run("超时")
    assert model.requests == []


def test_command_timeout_uses_remaining_budget() -> None:
    ticks = iter([0.0, 10.0, 110.0, 120.0])
    model = FakeModel([response("```bash\npwd\n```")])
    executor = StubExecutor([success()])
    agent = Agent(
        model=model,
        executor=executor,
        config=config(max_seconds=120.0, command_timeout=30.0),
        clock=lambda: next(ticks),
    )

    with pytest.raises(TimeLimitExceeded):
        agent.run("只剩十秒")

    assert executor.timeouts == [10.0]


def test_model_failure_is_not_silently_swallowed() -> None:
    model = FakeModel([ModelError("offline")])
    agent = Agent(model=model, executor=StubExecutor(), config=config())

    with pytest.raises(ModelError, match="offline"):
        agent.run("网络失败")
