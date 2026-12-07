import pytest

from coding_agent.agent import AgentConfig
from coding_agent.context_budget import (
    ContextBudget,
    ModelView,
    UsageBaseline,
    compact_view,
    estimate_messages,
    estimate_request,
    estimate_text,
    validate_complete_tool_exchanges,
)
from coding_agent.messages import Message, ToolCall, Usage
from coding_agent.permissions import ToolAccess
from coding_agent.tools import ToolDefinition


def test_text_estimate_counts_ascii_and_non_ascii() -> None:
    assert estimate_text("abcd") == 1
    assert estimate_text("abcde") == 2
    assert estimate_text("中文") == 2
    assert estimate_text("a中") == 2


def test_budget_validates_against_normal_output_reserve() -> None:
    budget = ContextBudget(context_window_tokens=16_000)
    budget.validate_for_output(2048)
    assert budget.input_budget(2048) == 12_928
    with pytest.raises(ValueError, match="输入预算"):
        ContextBudget(context_window_tokens=4096).validate_for_output(4096)


def test_request_estimate_includes_system_calls_and_tool_schema() -> None:
    tool = ToolDefinition(
        name="read_file",
        description="读取文件",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}},
        access=ToolAccess.READ,
    )
    call = ToolCall(id="call-1", name="read_file", arguments='{"path":"a.py"}')
    view = (
        ModelView()
        .append(
            Message(role="assistant", content="", tool_calls=(call,)), "assistant-1"
        )
        .append(Message(role="tool", content="ok", tool_call_id="call-1"), "tool-1")
    )
    bare = estimate_request("system", (), ())
    complete = estimate_request("system", view.messages, (tool,))
    assert complete > bare


def test_agent_config_accepts_optional_budget() -> None:
    assert AgentConfig(model="fake").context_budget is None
    configured = AgentConfig(
        model="fake", context_budget=ContextBudget(context_window_tokens=16_000)
    )
    assert configured.context_budget is not None


def test_usage_baseline_only_extends_same_request_prefix() -> None:
    baseline = UsageBaseline()
    first = ModelView().append(Message(role="user", content="旧任务"), "user-1")
    baseline.record(
        first,
        Usage(prompt_tokens=100, completion_tokens=5),
        system_prompt="sys",
        tools=(),
    )
    second = first.append(Message(role="assistant", content="旧回答"), "assistant-1")
    assert baseline.estimate(second, system_prompt="sys", tools=()) == (
        100 + estimate_messages((second.messages[-1],))
    )
    assert baseline.estimate(
        second, system_prompt="changed", tools=()
    ) == estimate_request("changed", second.messages, ())
    baseline.invalidate()
    assert baseline.estimate(second, system_prompt="sys", tools=()) == estimate_request(
        "sys", second.messages, ()
    )


def test_missing_usage_does_not_create_measurement() -> None:
    baseline = UsageBaseline()
    view = ModelView().append(Message(role="user", content="任务"), "user-1")
    baseline.record(view, None, system_prompt="sys", tools=())
    assert baseline.estimate(view, system_prompt="sys", tools=()) == estimate_request(
        "sys", view.messages, ()
    )


def test_tool_exchange_cannot_be_cut_in_half() -> None:
    call = ToolCall(id="call-1", name="read_file", arguments='{"path":"a.py"}')
    with pytest.raises(ValueError, match="tool"):
        validate_complete_tool_exchanges(
            (Message(role="tool", content="孤立", tool_call_id="call-1"),)
        )
    with pytest.raises(ValueError, match="闭合"):
        validate_complete_tool_exchanges(
            (Message(role="assistant", content="", tool_calls=(call,)),)
        )


def test_compact_view_uses_summary_and_raw_suffix() -> None:
    view = (
        ModelView()
        .append(Message(role="user", content="旧任务"), "old-user")
        .append(Message(role="assistant", content="旧回答"), "old-answer")
        .append(Message(role="user", content="当前任务"), "current-user")
    )
    compacted = compact_view(
        view,
        summary="旧任务已完成",
        first_kept_message_event_id="current-user",
        compaction_event_id="compaction-1",
    )
    assert compacted.messages[0].content.startswith("以下是系统")
    assert compacted.messages[1].content == "当前任务"
    assert compacted.origins == ("compaction:compaction-1", "current-user")
    assert [message.content for message in view.messages] == [
        "旧任务",
        "旧回答",
        "当前任务",
    ]
