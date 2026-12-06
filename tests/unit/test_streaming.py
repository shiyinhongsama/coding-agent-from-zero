import json

import pytest

from coding_agent.errors import ModelResponseError
from coding_agent.streaming import EmptyStreamError, SSEDecoder, StreamAssembler


def decode_in_chunks(payload: bytes, sizes: list[int]) -> tuple[str, ...]:
    decoder = SSEDecoder()
    events: list[str] = []
    offset = 0
    index = 0
    while offset < len(payload):
        size = sizes[index % len(sizes)]
        events.extend(decoder.feed(payload[offset : offset + size]))
        offset += size
        index += 1
    events.extend(decoder.finish())
    return tuple(events)


def test_crlf_comments_and_multiline_data_survive_every_byte_boundary() -> None:
    expected = {"choices": [], "note": "中文"}
    first = '{"choices": [],'
    second = ' "note": "中文"}'
    payload = (
        b": keep-alive\r\n"
        + b"data: "
        + first.encode()
        + b"\r\n"
        + b"data: "
        + second.encode()
        + b"\r\n\r\n"
    )

    events = decode_in_chunks(payload, [1])
    assert events == (first + "\n" + second,)
    assert json.loads(events[0]) == expected


def test_single_line_json_utf8_can_cross_arbitrary_byte_boundaries() -> None:
    encoded = json.dumps({"content": "中文🙂"}, ensure_ascii=False)
    payload = b"data: " + encoded.encode() + b"\n\n"
    assert decode_in_chunks(payload, [1, 2, 7, 3]) == (encoded,)


def test_non_data_events_and_comments_do_not_emit_output() -> None:
    payload = b": comment\nid: 7\nretry: 100\n\ndata: [DONE]\n\n"
    assert decode_in_chunks(payload, [2, 3, 5]) == ("[DONE]",)


def test_invalid_utf8_is_a_model_response_error() -> None:
    decoder = SSEDecoder()
    with pytest.raises(ModelResponseError, match="UTF-8"):
        decoder.feed(b"data: \xff\n\n")


def test_unterminated_data_event_is_rejected_at_eof() -> None:
    decoder = SSEDecoder()
    assert decoder.feed(b"data: [DONE]\n") == ()
    with pytest.raises(ModelResponseError, match="空行"):
        decoder.finish()


def chunk(*, delta=None, finish_reason=None, usage=None, model=None) -> str:
    value = {
        "choices": [
            {
                "delta": {} if delta is None else delta,
                "finish_reason": finish_reason,
            }
        ]
    }
    if usage is not None:
        value["usage"] = usage
    if model is not None:
        value["model"] = model
    return json.dumps(value)


def test_text_tool_arguments_usage_and_done_form_one_response() -> None:
    assembler = StreamAssembler(request_model="requested-model")

    assert (
        assembler.accept(chunk(delta={"content": "你好"}, model="actual-model"))
        == "你好"
    )
    assert (
        assembler.accept(
            chunk(
                delta={
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call-1",
                            "type": "function",
                            "function": {"name": "shell", "arguments": '{"command":'},
                        }
                    ]
                }
            )
        )
        is None
    )
    assert assembler.retry_safe is False
    assert (
        assembler.accept(
            chunk(
                delta={
                    "tool_calls": [{"index": 0, "function": {"arguments": '"pwd"}'}}]
                },
                finish_reason="tool_calls",
            )
        )
        is None
    )
    assert (
        assembler.accept(
            '{"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":2}}'
        )
        is None
    )
    assert assembler.accept("[DONE]") is None

    response = assembler.finish()
    assert response.content == "你好"
    assert response.model == "actual-model"
    assert response.stop_reason == "tool_calls"
    assert response.usage is not None
    assert response.usage.prompt_tokens == 4
    assert response.tool_calls[0].arguments == '{"command":"pwd"}'


def test_two_interleaved_calls_never_mix_arguments() -> None:
    assembler = StreamAssembler(request_model="test-model")
    fragments = [
        (0, "call-a", "read_file", '{"path":'),
        (1, "call-b", "read_file", '{"path":'),
        (0, None, None, '"a.txt"}'),
        (1, None, None, '"b.txt"}'),
    ]
    for index, call_id, name, arguments in fragments:
        function = {"arguments": arguments}
        if name is not None:
            function["name"] = name
        value = {"index": index, "function": function}
        if call_id is not None:
            value["id"] = call_id
        assembler.accept(chunk(delta={"tool_calls": [value]}))
    assembler.accept(chunk(finish_reason="tool_calls"))
    assembler.accept("[DONE]")

    response = assembler.finish()
    assert [(call.id, call.arguments) for call in response.tool_calls] == [
        ("call-a", '{"path":"a.txt"}'),
        ("call-b", '{"path":"b.txt"}'),
    ]


def test_empty_done_uses_dedicated_retry_signal() -> None:
    assembler = StreamAssembler(request_model="test-model")
    assembler.accept("[DONE]")
    with pytest.raises(EmptyStreamError):
        assembler.finish()


@pytest.mark.parametrize(
    "events",
    [
        ['{"choices":[]}'],
        ['{"choices":[]}', "[DONE]", '{"choices":[]}'],
        ["not-json", "[DONE]"],
        ['{"model":null,"choices":[]}', "[DONE]"],
        ['{"choices":[{"delta":{"content":7}}]}', "[DONE]"],
        [
            '{"choices":[{"delta":{"tool_calls":[{"index":true,"function":{}}]}}]}',
            "[DONE]",
        ],
        [
            '{"choices":[{"delta":{"tool_calls":[{"index":-1,"function":{}}]}}]}',
            "[DONE]",
        ],
        [
            '{"choices":[{"delta":{"tool_calls":[{"index":0,"id":"a","function":{"name":"x","arguments":7}}]}}]}',
            "[DONE]",
        ],
        [
            '{"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"x","arguments":"{}"}}]}}]}',
            "[DONE]",
        ],
    ],
)
def test_invalid_streams_fail_closed(events: list[str]) -> None:
    assembler = StreamAssembler(request_model="test-model")
    with pytest.raises(ModelResponseError):
        for event in events:
            assembler.accept(event)
        assembler.finish()


def test_conflicting_tool_id_and_name_are_rejected() -> None:
    for field, first, second in (("id", "a", "b"), ("name", "x", "y")):
        assembler = StreamAssembler(request_model="test-model")
        first_call = {"index": 0, "function": {}}
        second_call = {"index": 0, "function": {}}
        if field == "id":
            first_call["id"] = first
            second_call["id"] = second
        else:
            first_call["function"]["name"] = first
            second_call["function"]["name"] = second
        assembler.accept(chunk(delta={"tool_calls": [first_call]}))
        with pytest.raises(ModelResponseError, match="冲突"):
            assembler.accept(chunk(delta={"tool_calls": [second_call]}))


def test_duplicate_final_tool_ids_are_rejected() -> None:
    assembler = StreamAssembler(request_model="test-model")
    calls = [
        {"index": index, "id": "same", "function": {"name": f"tool-{index}"}}
        for index in range(2)
    ]
    assembler.accept(chunk(delta={"tool_calls": calls}))
    assembler.accept("[DONE]")
    with pytest.raises(ModelResponseError, match="重复"):
        assembler.finish()


def test_length_with_tool_calls_is_rejected() -> None:
    assembler = StreamAssembler(request_model="test-model")
    assembler.accept(
        chunk(
            delta={"tool_calls": [{"index": 0, "id": "a", "function": {"name": "x"}}]},
            finish_reason="length",
        )
    )
    assembler.accept("[DONE]")
    with pytest.raises(ModelResponseError, match="length"):
        assembler.finish()
