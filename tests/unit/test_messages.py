import pytest

from coding_agent.errors import ConfigurationError, ModelError
from coding_agent.messages import (
    Message,
    ModelRequest,
    ModelResponse,
    ToolCall,
    Usage,
)


def test_message_is_immutable() -> None:
    message = Message(role="user", content="hello")

    with pytest.raises(AttributeError):
        message.content = "changed"  # type: ignore[misc]


def test_message_rejects_unknown_role() -> None:
    with pytest.raises(ValueError, match="未知消息角色"):
        Message(role="invalid", content="not supported")  # type: ignore[arg-type]


def test_tool_call_requires_identity_and_raw_json_arguments() -> None:
    call = ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}')
    assert call.arguments == '{"command":"pwd"}'

    with pytest.raises(ValueError, match="id"):
        ToolCall(id="", name="shell", arguments="{}")
    with pytest.raises(ValueError, match="name"):
        ToolCall(id="call-1", name="", arguments="{}")
    with pytest.raises(TypeError, match="arguments"):
        ToolCall(id="call-1", name="shell", arguments={})  # type: ignore[arg-type]


def test_tool_message_requires_matching_id_and_rejects_nested_calls() -> None:
    call = ToolCall(id="call-1", name="shell", arguments="{}")
    message = Message(role="tool", content="ok", tool_call_id="call-1")
    assert message.tool_call_id == "call-1"

    with pytest.raises(ValueError, match="tool_call_id"):
        Message(role="tool", content="missing id")
    with pytest.raises(ValueError, match="assistant"):
        Message(
            role="tool",
            content="nested",
            tool_call_id="call-1",
            tool_calls=(call,),
        )
    with pytest.raises(ValueError, match="tool_call_id"):
        Message(role="user", content="wrong", tool_call_id="call-1")


def test_assistant_message_and_response_can_carry_tool_calls() -> None:
    call = ToolCall(id="call-1", name="shell", arguments="{}")
    message = Message(role="assistant", content="", tool_calls=(call,))
    response = ModelResponse(content="", model="fake", tool_calls=(call,))
    request = ModelRequest(
        messages=(message,),
        model="fake",
        tools=(),
    )
    assert message.tool_calls == (call,)
    assert response.tool_calls == (call,)
    assert request.tools == ()


def test_non_assistant_message_cannot_carry_calls() -> None:
    call = ToolCall(id="call-1", name="shell", arguments="{}")
    with pytest.raises(ValueError, match="assistant"):
        Message(role="user", content="", tool_calls=(call,))


def test_request_requires_messages_and_positive_output_limit() -> None:
    with pytest.raises(ValueError, match="至少一条消息"):
        ModelRequest(messages=(), model="test-model", max_tokens=10)

    with pytest.raises(ValueError, match="max_tokens"):
        ModelRequest(
            messages=(Message(role="user", content="hello"),),
            model="test-model",
            max_tokens=0,
        )


def test_response_carries_normalized_usage() -> None:
    response = ModelResponse(
        content="done",
        model="test-model",
        stop_reason="stop",
        usage=Usage(prompt_tokens=3, completion_tokens=2),
    )

    assert response.usage is not None
    assert response.usage.prompt_tokens == 3
    assert response.usage.completion_tokens == 2


def test_usage_rejects_negative_values() -> None:
    with pytest.raises(ValueError, match="不能为负数"):
        Usage(prompt_tokens=-1, completion_tokens=0)


def test_configuration_error_is_an_agent_error_but_not_a_model_error() -> None:
    assert issubclass(ConfigurationError, Exception)
    assert not issubclass(ConfigurationError, ModelError)
