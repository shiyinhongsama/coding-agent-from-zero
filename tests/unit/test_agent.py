import asyncio
import json
import time
from collections.abc import Callable, Iterable
from pathlib import Path

import pytest

from coding_agent.agent import Agent, AgentConfig
from coding_agent.errors import (
    ConsecutiveErrorLimitExceeded,
    ModelError,
    StepLimitExceeded,
    TimeLimitExceeded,
)
from coding_agent.executor import CommandResult, format_observation
from coding_agent.file_tools import register_file_tools
from coding_agent.messages import ModelRequest, ModelResponse, ToolCall
from coding_agent.tools import ToolContext, ToolDefinition, ToolRegistry, ToolResult
from coding_agent.workspace import Workspace
from conftest import FakeModel


class StubExecutor:
    description = "OS=test; shell=test; workspace=/tmp/test"

    def __init__(self, results: Iterable[CommandResult] = ()) -> None:
        self._results = list(results)
        self.commands: list[str] = []
        self.timeouts: list[float] = []

    async def execute(self, command: str, *, timeout: float) -> CommandResult:
        self.commands.append(command)
        self.timeouts.append(timeout)
        if not self._results:
            raise AssertionError("StubExecutor 没有剩余结果")
        return self._results.pop(0)


def response(content: str) -> ModelResponse:
    return ModelResponse(content=content, model="fake-model")


def tool_response(*calls: ToolCall) -> ModelResponse:
    return ModelResponse(content="", model="fake-model", tool_calls=calls)


def shell_call(command: str, call_id: str = "call-1") -> ToolCall:
    encoded = json.dumps({"command": command})
    return ToolCall(id=call_id, name="shell", arguments=encoded)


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


def registry_for(executor: StubExecutor) -> ToolRegistry:
    registry = ToolRegistry()

    async def shell(arguments: dict[str, object], context: ToolContext) -> ToolResult:
        result = await executor.execute(
            str(arguments["command"]), timeout=context.timeout
        )
        return ToolResult(
            content=format_observation(result),
            is_error=result.timed_out or result.exit_code != 0,
        )

    registry.register(
        ToolDefinition(
            name="shell",
            description="Run a shell command",
            parameters={
                "type": "object",
                "properties": {"command": {"type": "string", "minLength": 1}},
                "required": ["command"],
                "additionalProperties": False,
            },
        ),
        shell,
    )
    return registry


def make_agent(
    model: FakeModel,
    executor: StubExecutor,
    *,
    clock: Callable[[], float] = time.monotonic,
    **overrides: object,
) -> Agent:
    return Agent(
        model=model,
        tools=registry_for(executor),
        environment=executor.description,
        config=config(**overrides),
        clock=clock,
    )


def test_tool_observation_then_final_answer() -> None:
    model = FakeModel([tool_response(shell_call("pwd")), response("目录已查看。")])
    executor = StubExecutor([success("/tmp/test\n")])
    result = asyncio.run(make_agent(model, executor).run("查看当前目录"))

    assert result.answer == "目录已查看。"
    assert result.steps == 2
    assert executor.commands == ["pwd"]
    assert [message.role for message in result.messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert result.messages[2].tool_calls[0].id == "call-1"
    assert result.messages[3].tool_call_id == "call-1"
    assert "exit_code: 0" in model.requests[1].messages[-1].content
    assert "/tmp/test" in model.requests[1].messages[-1].content
    assert model.requests[0].tools[0].name == "shell"


def test_final_answer_does_not_execute_shell() -> None:
    model = FakeModel([response("直接回答")])
    executor = StubExecutor()
    result = asyncio.run(make_agent(model, executor).run("回答问题"))

    assert result.answer == "直接回答"
    assert result.steps == 1
    assert executor.commands == []


def test_multiple_calls_run_in_order_and_keep_result_ids() -> None:
    model = FakeModel(
        [
            tool_response(shell_call("first", "a"), shell_call("second", "b")),
            response("两个命令完成"),
        ]
    )
    executor = StubExecutor([success("one"), success("two")])
    result = asyncio.run(make_agent(model, executor).run("依次执行"))

    assert executor.commands == ["first", "second"]
    tool_messages = result.messages[3:5]
    assert [message.tool_call_id for message in tool_messages] == ["a", "b"]
    assert [message.content for message in tool_messages] != ["", ""]


def test_unknown_tool_is_feedback_and_never_calls_executor() -> None:
    model = FakeModel(
        [
            tool_response(ToolCall(id="x", name="missing", arguments="{}")),
            response("已报告未知工具"),
        ]
    )
    executor = StubExecutor()
    result = asyncio.run(make_agent(model, executor).run("未知工具"))

    assert result.answer == "已报告未知工具"
    assert executor.commands == []
    feedback = model.requests[1].messages[-1]
    assert feedback.role == "tool"
    assert feedback.tool_call_id == "x"
    assert "未知工具" in feedback.content


def test_invalid_arguments_are_feedback_and_never_call_executor() -> None:
    model = FakeModel(
        [
            tool_response(ToolCall(id="x", name="shell", arguments="{}")),
            response("参数已修正"),
        ]
    )
    executor = StubExecutor()
    result = asyncio.run(make_agent(model, executor).run("非法参数"))

    assert result.answer == "参数已修正"
    assert executor.commands == []
    assert "invalid_arguments" in model.requests[1].messages[-1].content


def test_empty_response_is_fed_back_and_can_recover() -> None:
    model = FakeModel([response(""), response("恢复完成")])
    executor = StubExecutor()
    result = asyncio.run(make_agent(model, executor).run("测试恢复"))

    assert result.answer == "恢复完成"
    assert result.steps == 2
    assert "没有工具调用" in model.requests[1].messages[-1].content


def test_repeated_empty_responses_hit_limit() -> None:
    model = FakeModel([response(""), response("")])
    agent = make_agent(model, StubExecutor(), max_consecutive_errors=2)

    with pytest.raises(ConsecutiveErrorLimitExceeded, match="连续错误"):
        asyncio.run(agent.run("无法恢复"))


def test_repeated_nonzero_commands_hit_limit() -> None:
    model = FakeModel(
        [tool_response(shell_call("false")), tool_response(shell_call("false"))]
    )
    executor = StubExecutor([failure(), failure()])
    agent = make_agent(model, executor)

    with pytest.raises(ConsecutiveErrorLimitExceeded, match="连续错误"):
        asyncio.run(agent.run("失败命令"))


def test_successful_command_resets_consecutive_errors() -> None:
    model = FakeModel(
        [
            tool_response(shell_call("bad")),
            tool_response(shell_call("good")),
            tool_response(shell_call("bad")),
            response("恢复"),
        ]
    )
    executor = StubExecutor([failure(), success(), failure()])
    agent = make_agent(model, executor)

    result = asyncio.run(agent.run("重置错误计数"))

    assert result.answer == "恢复"
    assert result.steps == 4


def test_any_failed_result_marks_whole_step_as_failed() -> None:
    responses = [
        tool_response(shell_call("ok-1", "a"), shell_call("bad-1", "b")),
        tool_response(shell_call("ok-2", "c"), shell_call("bad-2", "d")),
    ]
    executor = StubExecutor([success(), failure(), success(), failure()])

    with pytest.raises(ConsecutiveErrorLimitExceeded, match="连续错误"):
        asyncio.run(make_agent(FakeModel(responses), executor).run("统计失败步骤"))
    assert executor.commands == ["ok-1", "bad-1", "ok-2", "bad-2"]


def test_step_limit_is_enforced() -> None:
    model = FakeModel([tool_response(shell_call("pwd"))])
    executor = StubExecutor([success()])
    agent = make_agent(model, executor, max_steps=1)

    with pytest.raises(StepLimitExceeded, match="1 步"):
        asyncio.run(agent.run("需要另一步"))


def test_time_limit_is_checked_before_model_call() -> None:
    ticks = iter([0.0, 121.0])
    model = FakeModel([response("不应调用")])
    agent = make_agent(model, StubExecutor(), clock=lambda: next(ticks))

    with pytest.raises(TimeLimitExceeded, match="时间"):
        asyncio.run(agent.run("超时"))
    assert model.requests == []


def test_command_timeout_uses_remaining_budget() -> None:
    ticks = iter([0.0, 10.0, 110.0, 120.0])
    model = FakeModel([tool_response(shell_call("pwd"))])
    executor = StubExecutor([success()])
    agent = make_agent(
        model,
        executor,
        max_seconds=120.0,
        command_timeout=30.0,
        clock=lambda: next(ticks),
    )

    with pytest.raises(TimeLimitExceeded):
        asyncio.run(agent.run("只剩十秒"))

    assert executor.timeouts == [10.0]


def test_model_failure_is_not_silently_swallowed() -> None:
    model = FakeModel([ModelError("offline")])
    agent = make_agent(model, StubExecutor())

    with pytest.raises(ModelError, match="offline"):
        asyncio.run(agent.run("网络失败"))


def test_agent_reads_repository_without_shell(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "example.py").write_text("needle = 42\n", encoding="utf-8")
    calls = (
        ToolCall(
            id="read-1",
            name="read_file",
            arguments='{"path":"src/example.py","line_count":10}',
        ),
        ToolCall(
            id="search-1",
            name="search_text",
            arguments='{"path":"src","query":"needle"}',
        ),
    )
    model = FakeModel(
        [
            tool_response(*calls),
            response("example.py 第 1 行包含 needle。"),
        ]
    )
    registry = ToolRegistry()
    register_file_tools(registry, Workspace(tmp_path))
    agent = Agent(
        model=model,
        tools=registry,
        environment="OS=test; workspace=read-only",
        config=config(),
    )

    result = asyncio.run(agent.run("阅读 example.py 并定位 needle"))

    assert result.answer == "example.py 第 1 行包含 needle。"
    assert result.steps == 2
    assert [tool.name for tool in model.requests[0].tools] == [
        "list_files",
        "read_file",
        "search_text",
    ]
    assert [message.role for message in result.messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "assistant",
    ]
    observations = [json.loads(message.content) for message in result.messages[3:5]]
    assert observations[0]["content"] == "1\tneedle = 42"
    assert observations[1]["content"] == "src/example.py:1:needle = 42"
    assert model.requests[1].messages[-2].tool_call_id == "read-1"
    assert model.requests[1].messages[-1].tool_call_id == "search-1"


def test_agent_reads_edits_and_rereads_without_shell(tmp_path: Path) -> None:
    target = tmp_path / "example.py"
    target.write_bytes(b"value = 1\n")
    model = FakeModel(
        [
            tool_response(
                ToolCall(
                    id="read-1",
                    name="read_file",
                    arguments='{"path":"example.py"}',
                )
            ),
            tool_response(
                ToolCall(
                    id="edit-1",
                    name="edit_file",
                    arguments=json.dumps(
                        {
                            "path": "example.py",
                            "old_text": "value = 1",
                            "new_text": "value = 2",
                        }
                    ),
                )
            ),
            tool_response(
                ToolCall(
                    id="read-2",
                    name="read_file",
                    arguments='{"path":"example.py"}',
                )
            ),
            response("已将 value 改为 2，并重读确认。"),
        ]
    )
    registry = ToolRegistry()
    register_file_tools(registry, Workspace(tmp_path), allow_write=True)
    agent = Agent(
        model=model,
        tools=registry,
        environment="OS=test; workspace=write-enabled; shell=unavailable",
        config=config(),
    )

    result = asyncio.run(agent.run("把 value 改为 2 并确认"))

    assert result.answer == "已将 value 改为 2，并重读确认。"
    assert result.steps == 4
    assert target.read_bytes() == b"value = 2\n"
    observations = [
        json.loads(message.content)
        for message in result.messages
        if message.role == "tool"
    ]
    assert observations[0]["content"] == "1\tvalue = 1"
    assert observations[1]["type"] == "file_edited"
    assert observations[1]["replacements"] == 1
    assert observations[2]["content"] == "1\tvalue = 2"
    assert [tool.name for tool in model.requests[0].tools] == [
        "list_files",
        "read_file",
        "search_text",
        "write_file",
        "edit_file",
    ]


def write_agent(model: FakeModel, root: Path) -> Agent:
    registry = ToolRegistry()
    register_file_tools(registry, Workspace(root), allow_write=True)
    return Agent(
        model=model,
        tools=registry,
        environment="OS=test; workspace=write-enabled; shell=unavailable",
        config=config(),
    )


def test_agent_unread_overwrite_is_feedback_without_side_effects(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"original")
    model = FakeModel(
        [
            tool_response(
                ToolCall(
                    id="write-1",
                    name="write_file",
                    arguments=json.dumps(
                        {"path": "a.txt", "content": "new", "overwrite": True}
                    ),
                )
            ),
            response("覆盖被拒绝；需要先完整读取文件。"),
        ]
    )

    result = asyncio.run(write_agent(model, tmp_path).run("覆盖 a.txt"))

    observation = json.loads(result.messages[3].content)
    assert result.messages[3].role == "tool"
    assert observation["error"]["type"] == "read_required"
    assert target.read_bytes() == b"original"
    assert result.answer == "覆盖被拒绝；需要先完整读取文件。"


def test_agent_ambiguous_edit_is_feedback_without_side_effects(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"alpha beta alpha")
    model = FakeModel(
        [
            tool_response(
                ToolCall(id="read-1", name="read_file", arguments='{"path":"a.txt"}')
            ),
            tool_response(
                ToolCall(
                    id="edit-1",
                    name="edit_file",
                    arguments=json.dumps(
                        {"path": "a.txt", "old_text": "alpha", "new_text": "x"}
                    ),
                )
            ),
            response("匹配不唯一；需要提供更多上下文。"),
        ]
    )

    result = asyncio.run(write_agent(model, tmp_path).run("把 alpha 改为 x"))

    observations = [
        json.loads(message.content)
        for message in result.messages
        if message.role == "tool"
    ]
    assert observations[0]["type"] == "file_content"
    assert observations[1]["error"]["type"] == "match_not_unique"
    assert target.read_bytes() == b"alpha beta alpha"
    assert result.answer == "匹配不唯一；需要提供更多上下文。"


def terminal_definition() -> ToolDefinition:
    return ToolDefinition(
        name="finish",
        description="Finish a verified task",
        parameters={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    )


def test_terminal_tool_appends_observation_and_stops_without_extra_call() -> None:
    registry = ToolRegistry()
    registry.register(
        terminal_definition(),
        lambda arguments, context: ToolResult(
            content='{"status":"done"}',
            final_answer="修复完成",
        ),
    )
    model = FakeModel(
        [tool_response(ToolCall(id="finish-call", name="finish", arguments="{}"))]
    )

    result = asyncio.run(
        Agent(
            model=model,
            tools=registry,
            environment="test",
            config=config(),
        ).run("修复 Bug")
    )

    assert result.answer == "修复完成"
    assert result.steps == 1
    assert len(model.requests) == 1
    assert result.messages[-1].role == "tool"
    assert result.messages[-1].tool_call_id == "finish-call"
    assert result.messages[-1].content == '{"status":"done"}'


def test_terminal_tool_must_be_the_only_call_in_model_response() -> None:
    executor = StubExecutor([success("ok")])
    registry = registry_for(executor)
    registry.register(
        terminal_definition(),
        lambda arguments, context: ToolResult(
            content='{"status":"done"}',
            final_answer="不应提前结束",
        ),
    )
    model = FakeModel(
        [
            tool_response(
                shell_call("pwd", "shell-call"),
                ToolCall(id="finish-call", name="finish", arguments="{}"),
            ),
            response("已修正"),
        ]
    )
    result = asyncio.run(
        Agent(
            model=model,
            tools=registry,
            environment="test",
            config=config(),
        ).run("执行任务并完成")
    )

    assert executor.commands == ["pwd"]
    assert result.answer == "已修正"
    assert len(model.requests) == 2
    finish_messages = [
        message
        for message in result.messages
        if message.role == "tool" and message.tool_call_id == "finish-call"
    ]
    assert len(finish_messages) == 1
    error = json.loads(finish_messages[0].content)["error"]
    assert error["type"] == "invalid_finish"


def test_agent_cancellation_during_model_call_does_not_retry() -> None:
    async def scenario() -> None:
        started = asyncio.Event()

        class BlockingModel:
            def __init__(self) -> None:
                self.requests: list[ModelRequest] = []

            async def complete(self, request: ModelRequest) -> ModelResponse:
                self.requests.append(request)
                started.set()
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

        model = BlockingModel()
        agent = Agent(
            model=model,
            tools=ToolRegistry(),
            environment="test",
            config=config(),
        )
        task = asyncio.create_task(agent.run("等待模型"))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(model.requests) == 1

    asyncio.run(scenario())


def test_agent_cancellation_during_tool_finishes_handler_and_stops() -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        cleaned = asyncio.Event()
        registry = ToolRegistry()

        async def blocking_tool(
            arguments: dict[str, object],
            context: ToolContext,
        ) -> ToolResult:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()
            return ToolResult(content="unreachable")

        registry.register(
            ToolDefinition(
                name="blocking",
                description="Block until cancelled",
                parameters={"type": "object", "additionalProperties": False},
            ),
            blocking_tool,
        )
        model = FakeModel(
            [tool_response(ToolCall(id="block-1", name="blocking", arguments="{}"))]
        )
        agent = Agent(
            model=model,
            tools=registry,
            environment="test",
            config=config(),
        )
        task = asyncio.create_task(agent.run("执行可取消工具"))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned.is_set()
        assert len(model.requests) == 1

    asyncio.run(scenario())
