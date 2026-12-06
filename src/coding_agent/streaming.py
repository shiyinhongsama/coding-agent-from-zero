from __future__ import annotations

import codecs
import json
from dataclasses import dataclass, field

from coding_agent.errors import ModelResponseError
from coding_agent.messages import ModelResponse, ToolCall, Usage


class SSEDecoder:
    def __init__(self) -> None:
        self._utf8 = codecs.getincrementaldecoder("utf-8")()
        self._buffer = ""
        self._data: list[str] = []
        self._finished = False

    def feed(self, chunk: bytes) -> tuple[str, ...]:
        if self._finished:
            raise ModelResponseError("SSE 解码器已经结束")
        try:
            self._buffer += self._utf8.decode(chunk)
        except UnicodeError as exc:
            raise ModelResponseError("SSE 不是合法 UTF-8") from exc
        return tuple(self._drain_lines())

    def finish(self) -> tuple[str, ...]:
        if self._finished:
            raise ModelResponseError("SSE 解码器重复结束")
        self._finished = True
        try:
            self._buffer += self._utf8.decode(b"", final=True)
        except UnicodeError as exc:
            raise ModelResponseError("SSE 不是合法 UTF-8") from exc
        events = self._drain_lines()
        if self._buffer:
            event = self._consume_line(self._buffer)
            self._buffer = ""
            if event is not None:
                events.append(event)
        if self._data:
            raise ModelResponseError("SSE 事件缺少空行终止")
        return tuple(events)

    def _drain_lines(self) -> list[str]:
        events: list[str] = []
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if line.endswith("\r"):
                line = line[:-1]
            event = self._consume_line(line)
            if event is not None:
                events.append(event)
        return events

    def _consume_line(self, line: str) -> str | None:
        if line == "":
            if not self._data:
                return None
            data = "\n".join(self._data)
            self._data.clear()
            return data
        if line.startswith(":"):
            return None
        if line == "data":
            self._data.append("")
        elif line.startswith("data:"):
            value = line[5:]
            self._data.append(value[1:] if value.startswith(" ") else value)
        return None


class EmptyStreamError(Exception):
    pass


@dataclass(slots=True)
class _CallState:
    call_id: str | None = None
    name: str | None = None
    arguments: list[str] = field(default_factory=list)


class StreamAssembler:
    def __init__(self, *, request_model: str) -> None:
        self._request_model = request_model
        self._model: str | None = None
        self._content: list[str] = []
        self._calls: dict[int, _CallState] = {}
        self._stop_reason: str | None = None
        self._usage: Usage | None = None
        self._done = False
        self._text_seen = False
        self._tool_seen = False

    @property
    def retry_safe(self) -> bool:
        return not self._text_seen and not self._tool_seen

    def accept(self, data: str) -> str | None:
        if self._done:
            raise ModelResponseError("[DONE] 后收到额外模型数据")
        if data == "[DONE]":
            self._done = True
            return None
        try:
            raw = json.loads(data)
        except ValueError as exc:
            raise ModelResponseError("模型流包含非法 JSON") from exc
        if not isinstance(raw, dict):
            raise ModelResponseError("模型流 chunk 必须是对象")
        if "model" in raw:
            self._accept_model(raw["model"])
        self._accept_usage(raw.get("usage"))
        choices = raw.get("choices")
        if not isinstance(choices, list):
            raise ModelResponseError("模型流 choices 必须是数组")
        if not choices:
            return None
        choice = choices[0]
        if not isinstance(choice, dict):
            raise ModelResponseError("模型流 choice 结构无效")
        finish_reason = choice.get("finish_reason")
        if finish_reason is not None:
            if not isinstance(finish_reason, str):
                raise ModelResponseError("模型流 finish_reason 类型无效")
            self._stop_reason = finish_reason
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            raise ModelResponseError("模型流 delta 必须是对象")
        content = delta.get("content")
        if content is not None and not isinstance(content, str):
            raise ModelResponseError("模型流 content 必须是字符串或 null")
        raw_calls = delta.get("tool_calls")
        if raw_calls is not None:
            self._accept_calls(raw_calls)
        if content:
            self._content.append(content)
            self._text_seen = True
            return content
        return None

    def finish(self) -> ModelResponse:
        if not self._done:
            raise ModelResponseError("模型流缺少 [DONE]")
        content = "".join(self._content)
        calls = tuple(self._final_calls())
        if not calls and not content.strip():
            raise EmptyStreamError
        if self._stop_reason == "length" and calls:
            raise ModelResponseError("工具调用在 length 停止原因下可能已截断")
        return ModelResponse(
            content=content,
            model=self._model or self._request_model,
            stop_reason=self._stop_reason,
            usage=self._usage,
            tool_calls=calls,
        )

    def _accept_model(self, model: object) -> None:
        if not isinstance(model, str) or not model.strip():
            raise ModelResponseError("模型流 model 格式无效")
        self._model = model

    def _accept_usage(self, raw_usage: object) -> None:
        if raw_usage is None:
            return
        try:
            if not isinstance(raw_usage, dict):
                raise TypeError
            self._usage = Usage(
                prompt_tokens=int(raw_usage["prompt_tokens"]),
                completion_tokens=int(raw_usage["completion_tokens"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ModelResponseError("模型流 usage 格式无效") from exc

    def _accept_calls(self, raw_calls: object) -> None:
        if not isinstance(raw_calls, list):
            raise ModelResponseError("模型流 tool_calls 必须是数组")
        for raw_call in raw_calls:
            if not isinstance(raw_call, dict):
                raise ModelResponseError("模型流 tool_call 必须是对象")
            index = raw_call.get("index")
            if type(index) is not int or index < 0:
                raise ModelResponseError("模型流工具 index 必须是非负整数")
            self._tool_seen = True
            state = self._calls.setdefault(index, _CallState())
            call_id = raw_call.get("id")
            if call_id is not None:
                if not isinstance(call_id, str) or not call_id.strip():
                    raise ModelResponseError("模型流工具 id 类型无效")
                if state.call_id is not None and state.call_id != call_id:
                    raise ModelResponseError("模型流工具 id 冲突")
                state.call_id = call_id
            call_type = raw_call.get("type")
            if call_type is not None and call_type != "function":
                raise ModelResponseError("模型流只支持 function 工具")
            function = raw_call.get("function", {})
            if not isinstance(function, dict):
                raise ModelResponseError("模型流 function 结构无效")
            name = function.get("name")
            if name is not None:
                if not isinstance(name, str) or not name.strip():
                    raise ModelResponseError("模型流工具 name 类型无效")
                if state.name is not None and state.name != name:
                    raise ModelResponseError("模型流工具 name 冲突")
                state.name = name
            arguments = function.get("arguments")
            if arguments is not None:
                if not isinstance(arguments, str):
                    raise ModelResponseError("模型流工具 arguments 类型无效")
                state.arguments.append(arguments)

    def _final_calls(self) -> list[ToolCall]:
        calls: list[ToolCall] = []
        ids: set[str] = set()
        for index in sorted(self._calls):
            state = self._calls[index]
            if state.call_id is None or state.name is None:
                raise ModelResponseError("模型流工具调用缺少 id 或 name")
            if state.call_id in ids:
                raise ModelResponseError("模型流包含重复的工具调用 id")
            ids.add(state.call_id)
            calls.append(
                ToolCall(
                    id=state.call_id,
                    name=state.name,
                    arguments="".join(state.arguments),
                )
            )
        return calls
