import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from coding_agent.agent import Agent, AgentConfig
from coding_agent.context_budget import ContextBudget
from coding_agent.errors import ContextOverflowError, ModelError, ModelResponseError
from coding_agent.events import (
    AgentEvent,
    EventDispatcher,
    ModelTextDelta,
    RunCancelled,
    RunFailed,
)
from coding_agent.messages import ModelRequest, ModelResponse, ToolCall
from coding_agent.model import ModelStreamDone, ModelStreamEvent, ModelStreamText
from coding_agent.permissions import ToolAccess
from coding_agent.session_records import event_to_payload
from coding_agent.sessions import JsonlSessionStore
from coding_agent.tools import ToolDefinition, ToolRegistry, ToolResult


class StreamingFake:
    def __init__(self, response: ModelResponse, fragments: tuple[str, ...]) -> None:
        self.response = response
        self.fragments = fragments
        self.complete_calls = 0
        self.stream_calls = 0

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.complete_calls += 1
        return self.response

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.stream_calls += 1
        for fragment in self.fragments:
            yield ModelStreamText(fragment)
        yield ModelStreamDone(self.response)


class CompleteOnlyFake:
    def __init__(self, content: str) -> None:
        self.response = ModelResponse(content=content, model="fake-model")
        self.complete_calls = 0

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.complete_calls += 1
        return self.response


def make_agent(
    model: object,
    *,
    events: EventDispatcher | None = None,
    session=None,
    tools: ToolRegistry | None = None,
) -> Agent:
    return Agent(
        model=model,  # type: ignore[arg-type]
        tools=tools or ToolRegistry(),
        environment="test",
        config=AgentConfig(model="fake-model"),
        events=events,
        session=session,
    )


def records_for(writer) -> list[dict[str, object]]:
    return [
        json.loads(line)
        for line in writer.path.read_text(encoding="utf-8").splitlines()
    ]


def terminal_tool_registry(writer=None) -> tuple[ToolRegistry, list[int]]:
    registry = ToolRegistry()
    calls: list[int] = []

    def handler(arguments: dict[str, object], context: object) -> ToolResult:
        if writer is not None:
            kinds = {record["kind"] for record in records_for(writer)}
            assert "model_response_received" in kinds
            assistant = [
                record
                for record in records_for(writer)
                if record["kind"] == "message"
                and record["payload"]["role"] == "assistant"
            ]
            assert assistant
        calls.append(1)
        return ToolResult(content="done", final_answer="done")

    registry.register(
        ToolDefinition(
            name="finish_test",
            description="Finish this test",
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            access=ToolAccess.READ,
        ),
        handler,
    )
    return registry, calls


def tool_call() -> ToolCall:
    return ToolCall(id="call-1", name="finish_test", arguments="{}")


def test_stream_emits_transient_deltas_but_persists_complete_response(
    tmp_path: Path,
) -> None:
    response = ModelResponse(content="你好，世界", model="fake-model")
    model = StreamingFake(response, ("你好", "，", "世界"))
    events = EventDispatcher()
    observed: list[AgentEvent] = []
    events.subscribe(observed.append)
    store = JsonlSessionStore(tmp_path / "data")
    with store.create(tmp_path) as writer:
        agent = make_agent(model, events=events, session=writer)
        result = asyncio.run(agent.run("回答", stream=True))

    assert result.answer == "你好，世界"
    assert model.complete_calls == 0
    assert [event.text for event in observed if isinstance(event, ModelTextDelta)] == [
        "你好",
        "，",
        "世界",
    ]
    sequences = [event.sequence for event in observed]
    assert sequences == sorted(sequences)
    assert len(sequences) == len(set(sequences))
    records = records_for(writer)
    assert all(record["kind"] != "model_text_delta" for record in records)
    persisted_sequences = [
        record["payload"]["sequence"]
        for record in records
        if "sequence" in record["payload"]
    ]
    assert any(
        later > earlier + 1
        for earlier, later in zip(
            persisted_sequences, persisted_sequences[1:], strict=False
        )
    )
    assistant = [record for record in records if record["kind"] == "message"][-1]
    assert assistant["payload"]["content"] == "你好，世界"


def test_stream_true_falls_back_to_complete_for_legacy_model() -> None:
    streaming = CompleteOnlyFake("same")
    fallback = asyncio.run(make_agent(streaming).run("回答", stream=True))
    default = asyncio.run(make_agent(CompleteOnlyFake("same")).run("回答"))
    assert fallback.answer == default.answer == "same"
    assert fallback.steps == default.steps == 1
    assert streaming.complete_calls == 1


def test_default_run_does_not_use_streaming_capability() -> None:
    response = ModelResponse(content="complete", model="fake-model")
    model = StreamingFake(response, ("ignored",))
    result = asyncio.run(make_agent(model).run("回答"))
    assert result.answer == "complete"
    assert model.complete_calls == 1
    assert model.stream_calls == 0


def test_mismatched_final_text_fails_before_persistence_or_tool(tmp_path: Path) -> None:
    response = ModelResponse(
        content="abd",
        model="fake-model",
        tool_calls=(tool_call(),),
    )
    model = StreamingFake(response, ("abc",))
    events = EventDispatcher()
    store = JsonlSessionStore(tmp_path / "data")
    with store.create(tmp_path) as writer:
        registry, calls = terminal_tool_registry()
        with pytest.raises(ModelResponseError, match="不一致"):
            asyncio.run(
                make_agent(model, events=events, session=writer, tools=registry).run(
                    "回答", stream=True
                )
            )
    records = records_for(writer)
    assert calls == []
    assert not any(
        record["kind"] == "message" and record["payload"]["role"] == "assistant"
        for record in records
    )
    assert not any(record["kind"] == "model_response_received" for record in records)
    assert any(record["kind"] == "run_failed" for record in records)


def test_midstream_failure_does_not_persist_partial_assistant(tmp_path: Path) -> None:
    class FailureFake(StreamingFake):
        async def stream(
            self, request: ModelRequest
        ) -> AsyncIterator[ModelStreamEvent]:
            yield ModelStreamText("partial")
            raise ModelError("broken")

    model = FailureFake(ModelResponse(content="unused", model="fake-model"), ())
    events = EventDispatcher()
    observed: list[AgentEvent] = []
    events.subscribe(observed.append)
    store = JsonlSessionStore(tmp_path / "data")
    with store.create(tmp_path) as writer, pytest.raises(ModelError):
        asyncio.run(
            make_agent(model, events=events, session=writer).run("回答", stream=True)
        )
    assert any(isinstance(event, RunFailed) for event in observed)
    records = records_for(writer)
    assert not any(
        record["kind"] == "message" and record["payload"]["role"] == "assistant"
        for record in records
    )
    assert not any(record["kind"] == "tool_result_received" for record in records)


def test_cancellation_does_not_persist_partial_assistant(tmp_path: Path) -> None:
    async def run() -> tuple[list[AgentEvent], list[dict[str, object]]]:
        first_text = asyncio.Event()

        class BlockingFake(StreamingFake):
            async def stream(
                self, request: ModelRequest
            ) -> AsyncIterator[ModelStreamEvent]:
                yield ModelStreamText("partial")
                first_text.set()
                await asyncio.Event().wait()
                yield ModelStreamDone(self.response)

        model = BlockingFake(ModelResponse(content="unused", model="fake-model"), ())
        events = EventDispatcher()
        observed: list[AgentEvent] = []
        events.subscribe(observed.append)
        store = JsonlSessionStore(tmp_path / "data")
        with store.create(tmp_path) as writer:
            task = asyncio.create_task(
                make_agent(model, events=events, session=writer).run(
                    "回答", stream=True
                )
            )
            await asyncio.wait_for(first_text.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return observed, records_for(writer)

    observed, records = asyncio.run(run())
    assert any(isinstance(event, RunCancelled) for event in observed)
    assert not any(
        record["kind"] == "message" and record["payload"]["role"] == "assistant"
        for record in records
    )


def test_tool_runs_only_after_assistant_and_response_are_persisted(
    tmp_path: Path,
) -> None:
    response = ModelResponse(content="", model="fake-model", tool_calls=(tool_call(),))
    model = StreamingFake(response, ())
    store = JsonlSessionStore(tmp_path / "data")
    with store.create(tmp_path) as writer:
        registry, calls = terminal_tool_registry(writer)
        result = asyncio.run(
            make_agent(model, session=writer, tools=registry).run("执行", stream=True)
        )
    assert result.answer == "done"
    assert calls == [1]
    records = records_for(writer)
    ordered = [
        record["kind"]
        for record in records
        if record["kind"] in {"message", "model_response_received", "tool_call_started"}
        and (record["kind"] != "message" or record["payload"]["role"] == "assistant")
    ]
    assert ordered[:3] == ["message", "model_response_received", "tool_call_started"]


def test_agent_rejects_length_with_tool_from_malicious_model(tmp_path: Path) -> None:
    response = ModelResponse(
        content="partial",
        model="fake-model",
        stop_reason="length",
        tool_calls=(tool_call(),),
    )
    model = StreamingFake(response, ("partial",))
    store = JsonlSessionStore(tmp_path / "data")
    with store.create(tmp_path) as writer:
        registry, calls = terminal_tool_registry()
        with pytest.raises(ModelResponseError, match="length"):
            asyncio.run(
                make_agent(model, session=writer, tools=registry).run(
                    "执行", stream=True
                )
            )
    assert calls == []
    assert not any(
        record["kind"] == "tool_call_started" for record in records_for(writer)
    )


def test_transient_delta_cannot_be_serialized() -> None:
    delta = ModelTextDelta(
        run_id="run-1", turn_id="turn-1", sequence=1, step=1, text="partial"
    )
    with pytest.raises(TypeError, match="ModelTextDelta"):
        event_to_payload(delta)


class OverflowThenSuccessStreamModel:
    def __init__(self) -> None:
        self.complete_requests: list[ModelRequest] = []
        self.stream_requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.complete_requests.append(request)
        return ModelResponse(content="目标：继续\n下一步：回答", model="fake-model")

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.stream_requests.append(request)
        if len(self.stream_requests) == 1:
            raise ContextOverflowError("overflow")
        yield ModelStreamText("继续")
        yield ModelStreamText("完成")
        yield ModelStreamDone(
            response=ModelResponse(content="继续完成", model="fake-model")
        )


def stream_budget() -> ContextBudget:
    return ContextBudget(
        context_window_tokens=8000,
        safety_margin_tokens=64,
        keep_recent_tokens=100,
        summary_max_tokens=64,
        minimum_savings_tokens=16,
    )


def make_stream_budget_agent(model: object, session) -> Agent:
    return Agent(
        model=model,  # type: ignore[arg-type]
        tools=ToolRegistry(),
        environment="test",
        config=AgentConfig(
            model="fake-model",
            max_tokens=512,
            max_steps=4,
            context_budget=stream_budget(),
        ),
        session=session,
    )


def test_stream_overflow_compacts_before_output_and_retries(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path / "data")
    with store.create(tmp_path) as writer:
        seed = CompleteOnlyFake("旧回答" * 150)
        asyncio.run(make_agent(seed, session=writer).run("旧任务" * 100))
        model = OverflowThenSuccessStreamModel()

        result = asyncio.run(
            make_stream_budget_agent(model, writer).run("继续", stream=True)
        )

        assert result.answer == "继续完成"
        assert len(model.stream_requests) == 2
        assert model.stream_requests[0].messages != model.stream_requests[1].messages
        assert len(model.complete_requests) == 1
        assert model.complete_requests[0].max_tokens == 64
        compactions = [
            record for record in records_for(writer) if record["kind"] == "compaction"
        ]
        assert len(compactions) == 1
        assert compactions[0]["payload"]["reason"] == "overflow"


def test_stream_overflow_after_text_is_not_retried_or_compacted(
    tmp_path: Path,
) -> None:
    class PartialOverflowModel(OverflowThenSuccessStreamModel):
        async def stream(
            self, request: ModelRequest
        ) -> AsyncIterator[ModelStreamEvent]:
            self.stream_requests.append(request)
            yield ModelStreamText("半截")
            raise ContextOverflowError("overflow after text")

    model = PartialOverflowModel()
    events = EventDispatcher()
    observed: list[AgentEvent] = []
    events.subscribe(observed.append)
    registry, calls = terminal_tool_registry()
    store = JsonlSessionStore(tmp_path / "data")
    with store.create(tmp_path) as writer:
        agent = Agent(
            model=model,
            tools=registry,
            environment="test",
            config=AgentConfig(
                model="fake-model",
                max_tokens=512,
                max_steps=4,
                context_budget=stream_budget(),
            ),
            events=events,
            session=writer,
        )
        with pytest.raises(ContextOverflowError, match="overflow after text"):
            asyncio.run(agent.run("继续", stream=True))
        records = records_for(writer)

    assert len(model.stream_requests) == 1
    assert model.complete_requests == []
    assert calls == []
    assert any(isinstance(event, RunFailed) for event in observed)
    assert not any(record["kind"] == "compaction" for record in records)
    assert not any(
        record["kind"] == "message" and record["payload"]["role"] == "assistant"
        for record in records
    )
    assert not any(record["kind"] == "tool_result_received" for record in records)
