import asyncio
import json

import pytest

from coding_agent.agent import Agent, AgentConfig
from coding_agent.context_budget import (
    ContextBudget,
    estimate_messages,
    estimate_request,
)
from coding_agent.errors import ContextOverflowError, ModelRequestError, SessionError
from coding_agent.events import CompactionRecorded
from coding_agent.messages import ModelRequest, ModelResponse, ToolCall, Usage
from coding_agent.permissions import ToolAccess
from coding_agent.sessions import JsonlSessionStore
from coding_agent.tools import ToolContext, ToolDefinition, ToolRegistry, ToolResult
from conftest import FakeModel


def small_budget() -> ContextBudget:
    return ContextBudget(
        context_window_tokens=1100,
        safety_margin_tokens=64,
        keep_recent_tokens=100,
        summary_max_tokens=64,
        minimum_savings_tokens=16,
    )


def make_agent(model: FakeModel, session, budget: ContextBudget | None) -> Agent:
    return Agent(
        model=model,
        tools=ToolRegistry(),
        environment="test",
        config=AgentConfig(
            model="fake-model", max_tokens=512, max_steps=4, context_budget=budget
        ),
        session=session,
    )


def test_threshold_compaction_preserves_raw_history_and_continues(tmp_path) -> None:
    store = JsonlSessionStore(tmp_path / "sessions")
    session = store.create(tmp_path)
    with session:
        first = make_agent(
            FakeModel([ModelResponse(content="旧回答" * 150, model="fake-model")]),
            session,
            None,
        )
        asyncio.run(first.run("旧任务" * 100))
        second_model = FakeModel(
            [
                ModelResponse(
                    content="目标：继续当前任务\n已完成：旧回答", model="fake-model"
                ),
                ModelResponse(content="继续完成", model="fake-model"),
            ]
        )
        result = asyncio.run(
            make_agent(second_model, session, small_budget()).run("继续当前任务")
        )

        assert result.answer == "继续完成"
        assert second_model.requests[0].tools == ()
        assert second_model.requests[0].max_tokens == 64
        assert "上下文压缩摘要" in second_model.requests[1].messages[1].content
        assert session.model_view().compaction_event_id is not None
        assert all(
            message.content != "目标：继续当前任务\n已完成：旧回答"
            for message in session.messages
        )
        records = [
            json.loads(line)
            for line in session.path.read_text(encoding="utf-8").splitlines()
        ]
        kinds = [item["kind"] for item in records]
        assert kinds.count("compaction") == 1


def seed_history(session, *, task: str, answer: str) -> None:
    model = FakeModel([ModelResponse(content=answer, model="fake-model")])
    asyncio.run(make_agent(model, session, None).run(task))


def compaction_payloads(session) -> list[dict[str, object]]:
    records = [
        json.loads(line)
        for line in session.path.read_text(encoding="utf-8").splitlines()
    ]
    return [item["payload"] for item in records if item["kind"] == "compaction"]


def test_complete_overflow_compacts_and_retries_once(tmp_path) -> None:
    session = JsonlSessionStore(tmp_path / "sessions").create(tmp_path)
    with session:
        seed_history(session, task="旧任务" * 20, answer="旧回答" * 50)
        model = FakeModel(
            [
                ContextOverflowError("overflow"),
                ModelResponse(content="目标：继续\n已完成：旧任务", model="fake-model"),
                ModelResponse(content="恢复完成", model="fake-model"),
            ]
        )

        result = asyncio.run(make_agent(model, session, small_budget()).run("继续"))

        assert result.answer == "恢复完成"
        task_requests = [item for item in model.requests if item.max_tokens == 512]
        assert len(task_requests) == 2
        assert "上下文压缩摘要" in task_requests[1].messages[1].content
        assert [item["reason"] for item in compaction_payloads(session)] == ["overflow"]


def test_overflow_after_threshold_compaction_is_not_retried(tmp_path) -> None:
    session = JsonlSessionStore(tmp_path / "sessions").create(tmp_path)
    with session:
        seed_history(session, task="旧任务" * 100, answer="旧回答" * 150)
        model = FakeModel(
            [
                ModelResponse(content="目标：继续\n已完成：旧任务", model="fake-model"),
                ContextOverflowError("still overflow"),
                ModelResponse(content="不应使用", model="fake-model"),
            ]
        )

        with pytest.raises(ContextOverflowError, match="still overflow"):
            asyncio.run(make_agent(model, session, small_budget()).run("继续"))

        assert len(model.requests) == 2
        assert len(compaction_payloads(session)) == 1


def test_generic_model_request_error_does_not_compact(tmp_path) -> None:
    session = JsonlSessionStore(tmp_path / "sessions").create(tmp_path)
    with session:
        model = FakeModel([ModelRequestError("HTTP 400")])

        with pytest.raises(ModelRequestError, match="HTTP 400"):
            asyncio.run(make_agent(model, session, small_budget()).run("当前任务"))

        assert len(model.requests) == 1
        assert compaction_payloads(session) == []


def test_usage_baseline_measures_only_new_tool_exchange(tmp_path) -> None:
    session = JsonlSessionStore(tmp_path / "sessions").create(tmp_path)
    with session:
        seed_history(session, task="旧任务" * 50, answer="旧回答" * 50)
        registry = ToolRegistry()

        def read_tool(arguments: dict[str, object], context: ToolContext) -> ToolResult:
            return ToolResult(content="工具结果" * 50)

        registry.register(
            ToolDefinition(
                name="read_tool",
                description="Read test data",
                parameters={"type": "object", "properties": {}},
                access=ToolAccess.READ,
            ),
            read_tool,
        )
        model = FakeModel(
            [
                ModelResponse(
                    content="",
                    model="fake-model",
                    tool_calls=(
                        ToolCall(id="call-1", name="read_tool", arguments="{}"),
                    ),
                    usage=Usage(prompt_tokens=100, completion_tokens=8),
                ),
                ModelResponse(content="完成", model="fake-model"),
            ]
        )
        agent = Agent(
            model=model,
            tools=registry,
            environment="test",
            config=AgentConfig(
                model="fake-model",
                max_tokens=512,
                max_steps=4,
                context_budget=small_budget(),
            ),
            session=session,
        )

        result = asyncio.run(agent.run("继续"))

        assert result.answer == "完成"
        assert len(model.requests) == 2
        first, second = model.requests
        suffix = second.messages[len(first.messages) :]
        budget = small_budget().input_budget(512)
        assert 100 + estimate_messages(suffix) <= budget
        assert (
            estimate_request(
                first.messages[0].content,
                second.messages[1:],
                second.tools,
            )
            > budget
        )
        assert compaction_payloads(session) == []


def test_compaction_write_failure_never_issues_compacted_task_request(
    tmp_path, monkeypatch
) -> None:
    session = JsonlSessionStore(tmp_path / "sessions").create(tmp_path)
    with session:
        seed_history(session, task="旧任务" * 100, answer="旧回答" * 150)
        raw_before = session.messages
        model = FakeModel(
            [
                ModelResponse(content="目标：继续\n已完成：旧任务", model="fake-model"),
                ModelResponse(content="不应请求", model="fake-model"),
            ]
        )
        original_append_event = session.append_event

        def fail_compaction(event) -> None:
            if isinstance(event, CompactionRecorded):
                raise SessionError("disk failed")
            original_append_event(event)

        monkeypatch.setattr(session, "append_event", fail_compaction)

        with pytest.raises(SessionError, match="disk failed"):
            asyncio.run(make_agent(model, session, small_budget()).run("继续"))

        assert len(model.requests) == 1
        assert model.requests[0].max_tokens == 64
        assert session.messages[:-1] == raw_before
        assert session.messages[-1].role == "user"
        assert session.messages[-1].content == "继续"
        assert session.model_view().messages == session.messages
        assert session.model_view().compaction_event_id is None
        assert compaction_payloads(session) == []


def test_cancelling_summary_preserves_cancellation_and_writes_no_compaction(
    tmp_path,
) -> None:
    session = JsonlSessionStore(tmp_path / "sessions").create(tmp_path)
    with session:
        seed_history(session, task="旧任务" * 100, answer="旧回答" * 150)

        async def scenario() -> list[ModelRequest]:
            started = asyncio.Event()
            requests: list[ModelRequest] = []

            class BlockingSummaryModel:
                async def complete(self, request: ModelRequest) -> ModelResponse:
                    requests.append(request)
                    started.set()
                    await asyncio.Event().wait()
                    raise AssertionError("unreachable")

            task = asyncio.create_task(
                make_agent(BlockingSummaryModel(), session, small_budget()).run("继续")
            )
            await asyncio.wait_for(started.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return requests

        requests = asyncio.run(scenario())

        assert len(requests) == 1
        assert requests[0].max_tokens == 64
        assert compaction_payloads(session) == []
        records = [
            json.loads(line)
            for line in session.path.read_text(encoding="utf-8").splitlines()
        ]
        assert records[-1]["kind"] == "run_cancelled"
