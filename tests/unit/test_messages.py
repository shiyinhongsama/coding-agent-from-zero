import pytest

from coding_agent.errors import ConfigurationError, ModelError
from coding_agent.messages import Message, ModelRequest, ModelResponse, Usage


def test_message_is_immutable() -> None:
    message = Message(role="user", content="hello")

    with pytest.raises(AttributeError):
        message.content = "changed"  # type: ignore[misc]


def test_message_rejects_unknown_role() -> None:
    with pytest.raises(ValueError, match="未知消息角色"):
        Message(role="tool", content="not supported in M1")  # type: ignore[arg-type]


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
