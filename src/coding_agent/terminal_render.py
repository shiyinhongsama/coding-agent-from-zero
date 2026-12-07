from __future__ import annotations

import json
import unicodedata
from typing import TextIO

from coding_agent.events import (
    AgentEvent,
    CompactionRecorded,
    ModelResponseReceived,
    ModelTextDelta,
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunInterrupted,
    RunStarted,
    StepStarted,
    ToolCallInterrupted,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.messages import ToolCall
from coding_agent.tools import ToolResult


def safe_text(text: str) -> str:
    output: list[str] = []
    for char in text:
        if char in "\n\t" or unicodedata.category(char) != "Cc":
            output.append(char)
        elif char == "\x1b":
            output.append("␛")
        elif char == "\r":
            output.append("␍")
        else:
            output.append("�")
    return "".join(output)


def single_line(text: str, limit: int) -> str:
    value = " ".join(safe_text(text).splitlines())
    return value if len(value) <= limit else value[: max(0, limit - 1)] + "…"


class TerminalRenderer:
    def __init__(self, stream: TextIO, *, max_summary_chars: int = 160) -> None:
        if max_summary_chars < 1:
            raise ValueError("摘要字符预算必须大于 0")
        self._stream = stream
        self._max_summary_chars = max_summary_chars
        self._line_open = False
        self._streamed_steps: set[int] = set()
        self._last_model_content = ""
        self._calls: dict[str, str] = {}
        self._completed_calls: set[str] = set()

    def before_input(self) -> None:
        if self._line_open:
            self._write("\n")
            self._line_open = False

    def handle(self, event: AgentEvent) -> None:
        if isinstance(event, RunStarted):
            self.before_input()
            self._streamed_steps.clear()
            self._last_model_content = ""
            self._calls.clear()
            self._completed_calls.clear()
        elif isinstance(event, StepStarted):
            self._last_model_content = ""
        elif isinstance(event, CompactionRecorded):
            self.before_input()
            self._write_line(
                "上下文已压缩（估算 "
                f"{event.estimated_before} → {event.estimated_after} tokens）"
            )
        elif isinstance(event, ModelTextDelta):
            self._streamed_steps.add(event.step)
            self._write(safe_text(event.text))
            self._line_open = not event.text.endswith("\n")
        elif isinstance(event, ModelResponseReceived):
            content = event.response.content
            if event.step not in self._streamed_steps and content:
                self._write(safe_text(content))
                self._line_open = not content.endswith("\n")
            self._last_model_content = content
        elif isinstance(event, ToolCallStarted):
            self.before_input()
            if event.call.id in self._calls:
                self._write_line("内部显示诊断：重复工具关联")
                return
            self._calls[event.call.id] = event.call.name
            self._write_line(self._call_summary(event.call))
        elif isinstance(event, ToolResultReceived):
            self.before_input()
            name = self._calls.get(event.call_id)
            if name is None:
                self._write_line("内部显示诊断：未知工具结果")
                return
            if event.call_id in self._completed_calls:
                self._write_line("内部显示诊断：重复工具关联")
                return
            self._completed_calls.add(event.call_id)
            self._write_line(self._result_summary(name, event.result))
        elif isinstance(event, ToolCallInterrupted):
            self.before_input()
            self._write_line(
                f"工具中断：{single_line(event.reason, self._max_summary_chars)}"
            )
        elif isinstance(event, RunCompleted):
            self.before_input()
            if event.answer != self._last_model_content:
                self._write(safe_text(event.answer))
                self._line_open = not event.answer.endswith("\n")
                self.before_input()
            self._write_line(f"运行完成（{event.steps} 步）")
        elif isinstance(event, RunFailed):
            self.before_input()
            message = f"运行失败 [{event.error_type}]：{event.message}"
            self._write_line(single_line(message, self._max_summary_chars))
        elif isinstance(event, RunCancelled):
            self.before_input()
            self._write_line("运行已取消")
        elif isinstance(event, RunInterrupted):
            self.before_input()
            self._write_line(
                f"运行中断：{single_line(event.reason, self._max_summary_chars)}"
            )

    def _call_summary(self, call: ToolCall) -> str:
        summary = f"工具 {call.name}"
        try:
            arguments = json.loads(call.arguments)
            if not isinstance(arguments, dict):
                raise ValueError
        except (ValueError, TypeError):
            return single_line(f"{summary}：参数无效", self._max_summary_chars)
        field = "command" if call.name == "shell" else "path"
        if field in arguments:
            value = arguments[field]
            if not isinstance(value, str):
                return single_line(f"{summary}：参数无效", self._max_summary_chars)
            summary = f"{summary}：{field}={value}"
        return single_line(summary, self._max_summary_chars)

    def _result_summary(self, name: str, result: ToolResult) -> str:
        if not result.is_error:
            return single_line(f"工具完成：{name}", self._max_summary_chars)
        message = "工具返回失败"
        try:
            content = json.loads(result.content)
            raw_error = content.get("error") if isinstance(content, dict) else None
            if isinstance(raw_error, dict) and isinstance(
                raw_error.get("message"), str
            ):
                message = raw_error["message"]
        except (ValueError, TypeError):
            pass
        return single_line(f"工具失败：{name}：{message}", self._max_summary_chars)

    def _write_line(self, text: str) -> None:
        self._write(text + "\n")
        self._line_open = False

    def _write(self, text: str) -> None:
        self._stream.write(text)
        self._stream.flush()
