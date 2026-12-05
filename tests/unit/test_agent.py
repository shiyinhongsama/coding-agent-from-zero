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
from coding_agent.events import (
    AgentEvent,
    EventDispatcher,
    ModelResponseReceived,
    PermissionChecked,
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunStarted,
    StepStarted,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.executor import CommandResult, format_observation
from coding_agent.file_tools import register_file_tools
from coding_agent.messages import ModelRequest, ModelResponse, ToolCall
from coding_agent.permissions import (
    ApprovalService,
    Decision,
    PermissionPolicy,
    PermissionRule,
    ToolAccess,
)
from coding_agent.sessions import JsonlSessionStore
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
    registry = ToolRegistry(
        approvals=ApprovalService(
            PermissionPolicy(
                rules=(PermissionRule(tool="shell", effect=Decision.ALLOW),)
            )
        )
    )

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
            access=ToolAccess.SHELL,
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
        "write_file",
        "edit_file",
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


def writable_file_registry(root: Path) -> ToolRegistry:
    registry = ToolRegistry(
        approvals=ApprovalService(
            PermissionPolicy(
                rules=(
                    PermissionRule(tool="write_file", effect=Decision.ALLOW),
                    PermissionRule(tool="edit_file", effect=Decision.ALLOW),
                )
            )
        )
    )
    register_file_tools(registry, Workspace(root))
    return registry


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
    registry = writable_file_registry(tmp_path)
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
    registry = writable_file_registry(root)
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
        access=ToolAccess.READ,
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
                access=ToolAccess.READ,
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


def observed_agent(
    model: FakeModel,
    executor: StubExecutor,
    **overrides: object,
) -> tuple[Agent, list[AgentEvent]]:
    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    ids = iter(["run-test", "turn-test"])
    agent = Agent(
        model=model,
        tools=registry_for(executor),
        environment=executor.description,
        config=config(**overrides),
        events=dispatcher,
        id_factory=lambda: next(ids),
    )
    return agent, observed


def test_direct_answer_emits_ordered_run_and_step_events() -> None:
    agent, observed = observed_agent(FakeModel([response("完成")]), StubExecutor())

    result = asyncio.run(agent.run("回答问题"))

    assert result.answer == "完成"
    assert [type(event) for event in observed] == [
        RunStarted,
        StepStarted,
        ModelResponseReceived,
        RunCompleted,
    ]
    assert [event.sequence for event in observed] == [1, 2, 3, 4]
    assert {event.run_id for event in observed} == {"run-test"}
    assert {event.turn_id for event in observed} == {"turn-test"}
    assert isinstance(observed[0], RunStarted)
    assert observed[0].task == "回答问题"
    assert isinstance(observed[1], StepStarted)
    assert observed[1].step == 1
    assert isinstance(observed[2], ModelResponseReceived)
    assert observed[2].response == response("完成")
    assert isinstance(observed[3], RunCompleted)
    assert observed[3].answer == "完成"
    assert observed[3].steps == 1


def test_each_real_model_response_has_one_step() -> None:
    agent, observed = observed_agent(
        FakeModel([response(""), response("恢复完成")]),
        StubExecutor(),
    )

    result = asyncio.run(agent.run("测试恢复"))

    assert result.steps == 2
    steps = [event.step for event in observed if isinstance(event, StepStarted)]
    responses = [
        event.step for event in observed if isinstance(event, ModelResponseReceived)
    ]
    assert steps == [1, 2]
    assert responses == [1, 2]
    assert [event.sequence for event in observed] == list(range(1, len(observed) + 1))
    assert isinstance(observed[-1], RunCompleted)


def test_tool_events_follow_execution_order_and_keep_call_ids() -> None:
    model = FakeModel(
        [
            tool_response(shell_call("first", "a"), shell_call("second", "b")),
            response("两个命令完成"),
        ]
    )
    executor = StubExecutor([success("one"), success("two")])
    agent, observed = observed_agent(model, executor)

    result = asyncio.run(agent.run("依次执行"))

    assert result.answer == "两个命令完成"
    assert [type(event) for event in observed] == [
        RunStarted,
        StepStarted,
        ModelResponseReceived,
        ToolCallStarted,
        PermissionChecked,
        ToolResultReceived,
        ToolCallStarted,
        PermissionChecked,
        ToolResultReceived,
        StepStarted,
        ModelResponseReceived,
        RunCompleted,
    ]
    starts = [event for event in observed if isinstance(event, ToolCallStarted)]
    results = [event for event in observed if isinstance(event, ToolResultReceived)]
    assert [event.call.id for event in starts] == ["a", "b"]
    assert [event.call_id for event in results] == ["a", "b"]
    assert [event.step for event in starts + results] == [1, 1, 1, 1]
    assert all(not event.result.is_error for event in results)
    assert [event.sequence for event in observed] == list(range(1, 13))


def test_unknown_tool_still_emits_structured_result() -> None:
    model = FakeModel(
        [
            tool_response(ToolCall(id="x", name="missing", arguments="{}")),
            response("已报告未知工具"),
        ]
    )
    agent, observed = observed_agent(model, StubExecutor())

    asyncio.run(agent.run("未知工具"))

    result_events = [
        event for event in observed if isinstance(event, ToolResultReceived)
    ]
    assert len(result_events) == 1
    assert result_events[0].call_id == "x"
    assert result_events[0].result.is_error
    assert "未知工具" in result_events[0].result.content


def test_terminal_tool_emits_result_before_completion() -> None:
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
    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    ids = iter(["run-test", "turn-test"])

    result = asyncio.run(
        Agent(
            model=model,
            tools=registry,
            environment="test",
            config=config(),
            events=dispatcher,
            id_factory=lambda: next(ids),
        ).run("修复 Bug")
    )

    assert result.answer == "修复完成"
    assert [type(event) for event in observed] == [
        RunStarted,
        StepStarted,
        ModelResponseReceived,
        ToolCallStarted,
        PermissionChecked,
        ToolResultReceived,
        RunCompleted,
    ]
    result_event = observed[5]
    completed_event = observed[6]
    assert isinstance(result_event, ToolResultReceived)
    assert result_event.call_id == "finish-call"
    assert result_event.result.content == '{"status":"done"}'
    assert isinstance(completed_event, RunCompleted)
    assert completed_event.answer == "修复完成"
    assert len(model.requests) == 1


def test_mixed_terminal_tool_emits_invalid_finish_result() -> None:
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
    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    ids = iter(["run-test", "turn-test"])

    result = asyncio.run(
        Agent(
            model=model,
            tools=registry,
            environment="test",
            config=config(),
            events=dispatcher,
            id_factory=lambda: next(ids),
        ).run("执行任务并完成")
    )

    assert result.answer == "已修正"
    finish_events = [
        event
        for event in observed
        if isinstance(event, ToolResultReceived) and event.call_id == "finish-call"
    ]
    assert len(finish_events) == 1
    assert finish_events[0].result.is_error
    error = json.loads(finish_events[0].result.content)["error"]
    assert error["type"] == "invalid_finish"
    assert isinstance(observed[-1], RunCompleted)


def test_model_failure_emits_run_failed_and_reraises_same_error() -> None:
    error = ModelError("offline")
    agent, observed = observed_agent(FakeModel([error]), StubExecutor())

    with pytest.raises(ModelError) as caught:
        asyncio.run(agent.run("网络失败"))

    assert caught.value is error
    assert [type(event) for event in observed] == [
        RunStarted,
        StepStarted,
        RunFailed,
    ]
    assert isinstance(observed[-1], RunFailed)
    assert observed[-1].error_type == "ModelError"
    assert observed[-1].message == "offline"


def test_step_limit_fails_without_starting_extra_step() -> None:
    model = FakeModel([tool_response(shell_call("pwd"))])
    agent, observed = observed_agent(
        model,
        StubExecutor([success()]),
        max_steps=1,
    )

    with pytest.raises(StepLimitExceeded):
        asyncio.run(agent.run("需要另一步"))

    assert [event.step for event in observed if isinstance(event, StepStarted)] == [1]
    assert isinstance(observed[-1], RunFailed)
    assert observed[-1].error_type == "StepLimitExceeded"


def test_time_limit_before_model_has_no_step_started() -> None:
    ticks = iter([0.0, 121.0])
    model = FakeModel([response("不应调用")])
    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    ids = iter(["run-test", "turn-test"])
    agent = Agent(
        model=model,
        tools=registry_for(StubExecutor()),
        environment="test",
        config=config(),
        clock=lambda: next(ticks),
        events=dispatcher,
        id_factory=lambda: next(ids),
    )

    with pytest.raises(TimeLimitExceeded):
        asyncio.run(agent.run("超时"))

    assert [type(event) for event in observed] == [RunStarted, RunFailed]
    assert model.requests == []


def test_model_cancellation_emits_cancelled_without_retry() -> None:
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
        dispatcher = EventDispatcher()
        observed: list[AgentEvent] = []
        dispatcher.subscribe(observed.append)
        ids = iter(["run-test", "turn-test"])
        agent = Agent(
            model=model,
            tools=ToolRegistry(),
            environment="test",
            config=config(),
            events=dispatcher,
            id_factory=lambda: next(ids),
        )
        task = asyncio.create_task(agent.run("等待模型"))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert [type(event) for event in observed] == [
            RunStarted,
            StepStarted,
            RunCancelled,
        ]
        assert isinstance(observed[-1], RunCancelled)
        assert observed[-1].step == 1
        assert len(model.requests) == 1

    asyncio.run(scenario())


def test_tool_cancellation_has_no_tool_result_event() -> None:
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
                access=ToolAccess.READ,
            ),
            blocking_tool,
        )
        model = FakeModel(
            [tool_response(ToolCall(id="block-1", name="blocking", arguments="{}"))]
        )
        dispatcher = EventDispatcher()
        observed: list[AgentEvent] = []
        dispatcher.subscribe(observed.append)
        ids = iter(["run-test", "turn-test"])
        agent = Agent(
            model=model,
            tools=registry,
            environment="test",
            config=config(),
            events=dispatcher,
            id_factory=lambda: next(ids),
        )
        task = asyncio.create_task(agent.run("执行可取消工具"))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert [type(event) for event in observed] == [
            RunStarted,
            StepStarted,
            ModelResponseReceived,
            ToolCallStarted,
            PermissionChecked,
            RunCancelled,
        ]
        assert isinstance(observed[-1], RunCancelled)
        assert observed[-1].step == 1
        assert not any(isinstance(event, ToolResultReceived) for event in observed)
        assert cleaned.is_set()
        assert len(model.requests) == 1

    asyncio.run(scenario())


def test_multiple_listeners_observe_the_same_ordered_facts() -> None:
    dispatcher = EventDispatcher()
    first: list[AgentEvent] = []
    second: list[AgentEvent] = []
    dispatcher.subscribe(first.append)
    dispatcher.subscribe(second.append)
    ids = iter(["run-test", "turn-test"])
    agent = Agent(
        model=FakeModel([response("完成")]),
        tools=registry_for(StubExecutor()),
        environment="test",
        config=config(),
        events=dispatcher,
        id_factory=lambda: next(ids),
    )

    asyncio.run(agent.run("回答问题"))

    assert first == second
    assert len(first) == 4
    assert all(left is right for left, right in zip(first, second, strict=True))


def test_listener_error_is_not_relabelled_as_run_failure() -> None:
    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    error = RuntimeError("broken observer")

    def broken(event: AgentEvent) -> None:
        raise error

    dispatcher.subscribe(broken)
    model = FakeModel([response("不应调用")])
    agent = Agent(
        model=model,
        tools=registry_for(StubExecutor()),
        environment="test",
        config=config(),
        events=dispatcher,
        id_factory=iter(["run-test", "turn-test"]).__next__,
    )

    with pytest.raises(RuntimeError) as caught:
        asyncio.run(agent.run("回答问题"))

    assert caught.value is error
    assert [type(event) for event in observed] == [RunStarted]
    assert not any(isinstance(event, RunFailed) for event in observed)
    assert model.requests == []


def test_session_restores_all_messages_and_starts_a_new_run(tmp_path: Path) -> None:
    ids = iter(
        [
            "session-1",
            "header-event",
            *[f"stored-{index}" for index in range(30)],
        ]
    )
    store = JsonlSessionStore(tmp_path / "data", id_factory=lambda: next(ids))
    with store.create(tmp_path) as session:
        first_agent = Agent(
            model=FakeModel([response("第一次回答")]),
            tools=registry_for(StubExecutor()),
            environment="test",
            config=config(),
            id_factory=iter(["run-1", "turn-1"]).__next__,
            session=session,
        )
        first = asyncio.run(first_agent.run("第一次任务"))

    second_model = FakeModel([response("第二次回答")])
    with store.resume_latest(tmp_path) as restored:
        second_agent = Agent(
            model=second_model,
            tools=registry_for(StubExecutor()),
            environment="test",
            config=config(),
            id_factory=iter(["run-2", "turn-2"]).__next__,
            session=restored,
        )
        second = asyncio.run(second_agent.run("第二次任务"))

    assert first.answer == "第一次回答"
    assert second.answer == "第二次回答"
    request = second_model.requests[0]
    assert [message.role for message in request.messages] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert [message.content for message in request.messages[1:]] == [
        "第一次任务",
        "第一次回答",
        "第二次任务",
    ]
    with store.resume_latest(tmp_path) as check:
        assert len(check.messages) == 4
        run_ids = {
            record.run_id for record in check.records if record.kind == "run_started"
        }
        assert run_ids == {"run-1", "run-2"}


def test_session_persists_empty_response_feedback_and_events(tmp_path: Path) -> None:
    ids = iter(
        [
            "session-1",
            "header-event",
            *[f"stored-{index}" for index in range(20)],
        ]
    )
    store = JsonlSessionStore(tmp_path / "data", id_factory=lambda: next(ids))
    with store.create(tmp_path) as session:
        agent = Agent(
            model=FakeModel([response(""), response("完成")]),
            tools=registry_for(StubExecutor()),
            environment="test",
            config=config(),
            id_factory=iter(["run-1", "turn-1"]).__next__,
            session=session,
        )
        result = asyncio.run(agent.run("测试空响应恢复"))

    assert result.answer == "完成"
    with store.resume_latest(tmp_path) as restored:
        assert [message.role for message in restored.messages] == [
            "user",
            "assistant",
            "user",
            "assistant",
        ]
        assert "没有工具调用" in restored.messages[2].content
        kinds = [record.kind for record in restored.records]
        assert kinds.count("message") == 4
        assert kinds.count("step_started") == 2
        assert "run_started" in kinds
        assert kinds[-1] == "run_completed"


def test_session_error_is_not_relabelled_as_run_failure(tmp_path: Path) -> None:
    error = RuntimeError("session unavailable")

    class BrokenSession:
        messages = ()

        def append_event(self, event: AgentEvent) -> None:
            raise error

        def append_message(self, message: object, *, run_id: str, turn_id: str) -> None:
            raise AssertionError("不应追加消息")

    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    model = FakeModel([response("不应调用")])
    agent = Agent(
        model=model,
        tools=registry_for(StubExecutor()),
        environment="test",
        config=config(),
        events=dispatcher,
        id_factory=iter(["run-test", "turn-test"]).__next__,
        session=BrokenSession(),
    )

    with pytest.raises(RuntimeError) as caught:
        asyncio.run(agent.run("回答问题"))

    assert caught.value is error
    assert observed == []
    assert model.requests == []


def test_fork_restores_only_active_messages_and_empty_response_feedback(
    tmp_path: Path,
) -> None:
    ids = iter(["session-1", "header-event", *[f"stored-{i}" for i in range(60)]])
    store = JsonlSessionStore(tmp_path / "data", id_factory=lambda: next(ids))
    with store.create(tmp_path) as session:
        first_agent = Agent(
            model=FakeModel([response(""), response("第一次回答")]),
            tools=registry_for(StubExecutor()),
            environment="test",
            config=config(),
            id_factory=iter(["run-1", "turn-1"]).__next__,
            session=session,
        )
        assert asyncio.run(first_agent.run("第一次任务")).answer == "第一次回答"
        first_completed = next(
            record.event_id
            for record in reversed(session.records)
            if record.kind == "run_completed"
        )
        empty_assistant = next(
            record.event_id
            for record in session.records
            if record.kind == "message"
            and record.payload["role"] == "assistant"
            and record.payload["content"] == ""
        )

    second_model = FakeModel([response("第二次回答")])
    with store.fork_latest(tmp_path, first_completed) as session:
        second_agent = Agent(
            model=second_model,
            tools=registry_for(StubExecutor()),
            environment="test",
            config=config(),
            id_factory=iter(["run-2", "turn-2"]).__next__,
            session=session,
        )
        assert asyncio.run(second_agent.run("第二次任务")).answer == "第二次回答"

    second_request = second_model.requests[0]
    assert [message.role for message in second_request.messages] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert [message.content for message in second_request.messages[1:]] == [
        "第一次任务",
        "",
        second_request.messages[3].content,
        "第一次回答",
        "第二次任务",
    ]
    assert "没有工具调用" in second_request.messages[3].content

    third_model = FakeModel([response("第三次回答")])
    with store.fork_latest(tmp_path, empty_assistant) as session:
        third_agent = Agent(
            model=third_model,
            tools=registry_for(StubExecutor()),
            environment="test",
            config=config(),
            id_factory=iter(["run-3", "turn-3"]).__next__,
            session=session,
        )
        assert asyncio.run(third_agent.run("第三次任务")).answer == "第三次回答"

    assert [message.content for message in third_model.requests[0].messages[1:]] == [
        "第一次任务",
        "",
        "第三次任务",
    ]
    with store.resume_latest(tmp_path) as check:
        run_ids = {
            record.run_id for record in check.records if record.kind == "run_started"
        }
        assert run_ids == {"run-1", "run-2", "run-3"}
        assert sum(record.kind == "branch_selected" for record in check.records) == 2
        assert [message.content for message in check.messages] == [
            "第一次任务",
            "",
            "第三次任务",
            "第三次回答",
        ]


def test_rejected_write_emits_permission_event_without_running_handler() -> None:
    from coding_agent.events import PermissionChecked
    from coding_agent.permissions import ApprovalResponse, PermissionOutcome

    class RejectingApproval:
        async def request(self, request: object) -> ApprovalResponse:
            return ApprovalResponse(approved=False, feedback="请保留原文件")

    calls: list[dict[str, object]] = []
    registry = ToolRegistry(
        approvals=ApprovalService(PermissionPolicy(), RejectingApproval())
    )
    registry.register(
        ToolDefinition(
            name="write_file",
            description="Write a file",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            access=ToolAccess.WRITE,
        ),
        lambda arguments, context: (
            calls.append(arguments) or ToolResult(content="unexpected")
        ),
    )
    model = FakeModel(
        [
            tool_response(
                ToolCall(
                    id="write-1",
                    name="write_file",
                    arguments=json.dumps({"path": "note.txt", "content": "secret"}),
                )
            ),
            response("已停止修改"),
        ]
    )
    dispatcher = EventDispatcher()
    observed: list[AgentEvent] = []
    dispatcher.subscribe(observed.append)
    agent = Agent(
        model=model,
        tools=registry,
        environment="test",
        config=config(),
        events=dispatcher,
    )

    result = asyncio.run(agent.run("修改 note.txt"))

    assert result.answer == "已停止修改"
    assert calls == []
    assert [type(event) for event in observed[3:6]] == [
        ToolCallStarted,
        PermissionChecked,
        ToolResultReceived,
    ]
    checked = observed[4]
    assert isinstance(checked, PermissionChecked)
    assert checked.outcome is PermissionOutcome.REJECTED
    assert checked.reason == "请保留原文件"
    assert checked.step == 1
    assert "approval_rejected" in model.requests[1].messages[-1].content


def test_cancelling_approval_emits_cancelled_permission_before_run_cancelled() -> None:
    from coding_agent.events import PermissionChecked
    from coding_agent.permissions import (
        ApprovalRequest,
        ApprovalResponse,
        PermissionOutcome,
    )

    async def scenario() -> None:
        waiting = asyncio.Event()

        class BlockingApproval:
            async def request(self, request: ApprovalRequest) -> ApprovalResponse:
                waiting.set()
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

        calls: list[dict[str, object]] = []
        registry = ToolRegistry(
            approvals=ApprovalService(PermissionPolicy(), BlockingApproval())
        )
        registry.register(
            ToolDefinition(
                name="write_file",
                description="Write a file",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                    "additionalProperties": False,
                },
                access=ToolAccess.WRITE,
            ),
            lambda arguments, context: (
                calls.append(arguments) or ToolResult(content="unexpected")
            ),
        )
        model = FakeModel(
            [
                tool_response(
                    ToolCall(
                        id="write-1",
                        name="write_file",
                        arguments=json.dumps({"path": "note.txt", "content": "x"}),
                    )
                )
            ]
        )
        dispatcher = EventDispatcher()
        observed: list[AgentEvent] = []
        dispatcher.subscribe(observed.append)
        agent = Agent(
            model=model,
            tools=registry,
            environment="test",
            config=config(),
            events=dispatcher,
        )
        task = asyncio.create_task(agent.run("修改 note.txt"))
        await asyncio.wait_for(waiting.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert calls == []
        assert [type(event) for event in observed[-3:]] == [
            ToolCallStarted,
            PermissionChecked,
            RunCancelled,
        ]
        checked = observed[-2]
        assert isinstance(checked, PermissionChecked)
        assert checked.outcome is PermissionOutcome.CANCELLED
        assert not any(isinstance(event, ToolResultReceived) for event in observed)

    asyncio.run(scenario())
