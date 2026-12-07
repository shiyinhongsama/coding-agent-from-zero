import asyncio
import json

import pytest

from coding_agent.compaction import Compactor, select_cut
from coding_agent.context_budget import ContextBudget, ModelView
from coding_agent.errors import CompactionError
from coding_agent.messages import Message, ModelResponse, ToolCall, Usage
from conftest import FakeModel


def long_view() -> ModelView:
    return (
        ModelView()
        .append(Message(role="user", content="旧目标" * 200), "old-user")
        .append(Message(role="assistant", content="旧进展" * 200), "old-answer")
        .append(Message(role="user", content="继续修复 calculator.py"), "current-user")
    )


def make_compactor(model: FakeModel) -> Compactor:
    return Compactor(
        model=model,
        model_name="fake-model",
        task_max_tokens=512,
        task_system="system",
        task_tools=(),
        budget=ContextBudget(
            context_window_tokens=1600,
            safety_margin_tokens=64,
            keep_recent_tokens=100,
            summary_max_tokens=64,
            minimum_savings_tokens=16,
        ),
    )


def test_select_cut_keeps_current_user() -> None:
    view = long_view()
    cut = select_cut(view, current_user_event_id="current-user", keep_recent_tokens=100)
    assert view.origins[cut] == "current-user"


def test_compactor_uses_no_tools_and_checks_real_result_view() -> None:
    model = FakeModel(
        [
            ModelResponse(
                content="目标：继续修复 calculator.py\n已完成：读取旧源码",
                model="fake-model",
                usage=Usage(prompt_tokens=500, completion_tokens=40),
            )
        ]
    )
    compactor = make_compactor(model)
    plan = asyncio.run(
        compactor.compact(
            long_view(), current_user_event_id="current-user", reason="threshold"
        )
    )
    assert plan.first_kept_message_event_id == "current-user"
    assert plan.estimated_after < plan.estimated_before
    assert model.requests[0].tools == ()
    assert model.requests[0].max_tokens == 64
    source = model.requests[0].messages[-1].content
    assert "旧目标" in source


def test_compactor_rejects_tool_calling_summary() -> None:
    model = FakeModel(
        [
            ModelResponse(
                content="摘要",
                model="fake-model",
                tool_calls=(ToolCall(id="x", name="shell", arguments="{}"),),
            )
        ]
    )
    compactor = make_compactor(model)
    with pytest.raises(CompactionError, match="工具"):
        asyncio.run(
            compactor.compact(
                long_view(), current_user_event_id="current-user", reason="threshold"
            )
        )


@pytest.mark.parametrize(
    ("response", "match"),
    [
        (ModelResponse(content="  \n", model="fake-model"), "不能为空"),
        (
            ModelResponse(
                content="未完成的摘要",
                model="fake-model",
                stop_reason="length",
            ),
            "length",
        ),
    ],
)
def test_compactor_rejects_unusable_summary(
    response: ModelResponse, match: str
) -> None:
    model = FakeModel([response])
    compactor = make_compactor(model)
    with pytest.raises(CompactionError, match=match):
        asyncio.run(
            compactor.compact(
                long_view(), current_user_event_id="current-user", reason="threshold"
            )
        )


def test_summary_source_elides_long_tool_content_without_mutating_message() -> None:
    from coding_agent.compaction import serialize_summary_source

    original = "HEAD" + "中" * 2500 + "TAIL"
    message = Message(role="tool", content=original, tool_call_id="call-1")
    source = serialize_summary_source((message,))
    content = json.loads(source)[0]["content"]
    assert content.startswith("HEAD")
    assert content.endswith("TAIL")
    assert f"摘要输入省略 {len(original) - 2000} 个字符" in content
    assert len(content) < len(original)
    assert message.content == original


def test_compactor_rejects_insufficient_savings() -> None:
    model = FakeModel([ModelResponse(content="摘要", model="fake-model")])
    compactor = Compactor(
        model=model,
        model_name="fake-model",
        task_max_tokens=512,
        task_system="system",
        task_tools=(),
        budget=ContextBudget(
            context_window_tokens=1600,
            safety_margin_tokens=64,
            keep_recent_tokens=100,
            summary_max_tokens=64,
            minimum_savings_tokens=10**6,
        ),
    )
    with pytest.raises(CompactionError, match="收益"):
        asyncio.run(
            compactor.compact(
                long_view(), current_user_event_id="current-user", reason="threshold"
            )
        )


def test_summary_request_over_window_fails_before_model_call() -> None:
    model = FakeModel([])
    compactor = Compactor(
        model=model,
        model_name="fake-model",
        task_max_tokens=64,
        task_system="system",
        task_tools=(),
        budget=ContextBudget(
            context_window_tokens=300,
            safety_margin_tokens=64,
            keep_recent_tokens=100,
            summary_max_tokens=64,
            minimum_savings_tokens=16,
        ),
    )
    with pytest.raises(CompactionError, match="摘要请求自身"):
        asyncio.run(
            compactor.compact(
                long_view(), current_user_event_id="current-user", reason="threshold"
            )
        )
    assert model.requests == []
