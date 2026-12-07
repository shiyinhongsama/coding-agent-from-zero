import io
import json

import pytest

from coding_agent.events import (
    CompactionRecorded,
    ModelResponseReceived,
    ModelTextDelta,
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunStarted,
    StepStarted,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.messages import ModelResponse, ToolCall
from coding_agent.terminal_render import TerminalRenderer
from coding_agent.tools import ToolResult


def start(renderer: TerminalRenderer, *, step: int = 1) -> None:
    renderer.handle(
        RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
    )
    renderer.handle(
        StepStarted(run_id="run-1", turn_id="turn-1", sequence=2, step=step)
    )


def delta(renderer: TerminalRenderer, text: str, sequence: int = 3) -> None:
    renderer.handle(
        ModelTextDelta(
            run_id="run-1",
            turn_id="turn-1",
            sequence=sequence,
            step=1,
            text=text,
        )
    )


def response_event(renderer: TerminalRenderer, content: str, sequence: int = 5) -> None:
    renderer.handle(
        ModelResponseReceived(
            run_id="run-1",
            turn_id="turn-1",
            sequence=sequence,
            step=1,
            response=ModelResponse(content=content, model="fake-model"),
        )
    )


def call_event(renderer: TerminalRenderer, call: ToolCall, sequence: int = 4) -> None:
    renderer.handle(
        ToolCallStarted(
            run_id="run-1",
            turn_id="turn-1",
            sequence=sequence,
            step=1,
            call=call,
        )
    )


def result_event(
    renderer: TerminalRenderer,
    call_id: str,
    result: ToolResult,
    sequence: int = 5,
) -> None:
    renderer.handle(
        ToolResultReceived(
            run_id="run-1",
            turn_id="turn-1",
            sequence=sequence,
            step=1,
            call_id=call_id,
            result=result,
        )
    )


def test_streamed_answer_is_not_repeated_by_response_or_completion() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)
    delta(renderer, "你")
    delta(renderer, "好", sequence=4)
    response_event(renderer, "你好")
    renderer.handle(
        RunCompleted(
            run_id="run-1", turn_id="turn-1", sequence=6, answer="你好", steps=1
        )
    )
    assert output.getvalue().count("你好") == 1


def test_complete_fallback_prints_content_once() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)
    response_event(renderer, "完整回答", sequence=3)
    renderer.handle(
        RunCompleted(
            run_id="run-1", turn_id="turn-1", sequence=4, answer="完整回答", steps=1
        )
    )
    assert output.getvalue().count("完整回答") == 1


def test_finish_tool_answer_is_distinct_from_assistant_content() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)
    response_event(renderer, "正在整理结果", sequence=3)
    renderer.handle(
        RunCompleted(
            run_id="run-1",
            turn_id="turn-1",
            sequence=4,
            answer="最终报告",
            steps=1,
        )
    )
    assert output.getvalue().count("正在整理结果") == 1
    assert output.getvalue().count("最终报告") == 1


@pytest.mark.parametrize("terminal", ["tool", "failed", "cancelled"])
def test_partial_text_closes_exactly_one_line_before_terminal_status(
    terminal: str,
) -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)
    delta(renderer, "partial")
    if terminal == "tool":
        call_event(
            renderer,
            ToolCall(id="call-1", name="read_file", arguments='{"path":"a.txt"}'),
        )
    elif terminal == "failed":
        renderer.handle(
            RunFailed(
                run_id="run-1",
                turn_id="turn-1",
                sequence=4,
                error_type="ModelError",
                message="broken",
            )
        )
    else:
        renderer.handle(
            RunCancelled(run_id="run-1", turn_id="turn-1", sequence=4, step=1)
        )
    assert output.getvalue().startswith("partial\n")
    assert not output.getvalue().startswith("partial\n\n")


def test_tool_summaries_use_whitelisted_fields_only() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output, max_summary_chars=500)
    start(renderer)
    secret = "SECRET-BODY"
    calls = [
        ToolCall(
            id="call-write",
            name="write_file",
            arguments=json.dumps({"path": "note.txt", "content": secret}),
        ),
        ToolCall(
            id="call-edit",
            name="edit_file",
            arguments=json.dumps(
                {"path": "edit.txt", "old_text": secret, "new_text": secret}
            ),
        ),
        ToolCall(
            id="call-shell\nforged",
            name="shell",
            arguments=json.dumps({"command": "printf ok\nprintf forged"}),
        ),
        ToolCall(
            id="call-read",
            name="read_file",
            arguments=json.dumps({"path": "read.txt"}),
        ),
    ]
    for sequence, call in enumerate(calls, start=3):
        call_event(renderer, call, sequence=sequence)
    rendered = output.getvalue()
    assert all(
        name in rendered for name in ("write_file", "edit_file", "shell", "read_file")
    )
    assert all(path in rendered for path in ("note.txt", "edit.txt", "read.txt"))
    assert "printf ok printf forged" in rendered
    assert "printf ok\nprintf forged" not in rendered
    assert secret not in rendered
    assert "old_text" not in rendered
    assert "new_text" not in rendered


def test_invalid_tool_arguments_do_not_dump_raw_arguments() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)
    call_event(
        renderer,
        ToolCall(id="call-1", name="write_file", arguments="SECRET{not-json"),
    )
    assert "参数无效" in output.getvalue()
    assert "SECRET" not in output.getvalue()


def test_control_characters_are_never_written_as_terminal_commands() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)
    hostile = "\x1b[31mred\x1b]0;title\a\r\n"
    delta(renderer, hostile)
    call_event(
        renderer,
        ToolCall(id="call-1", name="read_file", arguments='{"path":"a.txt"}'),
        sequence=4,
    )
    result_event(
        renderer,
        "call-1",
        ToolResult(content=json.dumps({"error": {"message": hostile}}), is_error=True),
        sequence=5,
    )
    renderer.handle(
        RunFailed(
            run_id="run-1",
            turn_id="turn-1",
            sequence=6,
            error_type="ModelError",
            message=hostile,
        )
    )
    rendered = output.getvalue()
    assert "\x1b" not in rendered
    assert "\r" not in rendered
    assert "\a" not in rendered
    assert "red" in rendered


def test_unicode_and_long_summary_are_bounded_without_truncating_answer() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output, max_summary_chars=80)
    start(renderer)
    answer = "中文🙂é\t" + "x" * 1000
    delta(renderer, answer)
    response_event(renderer, answer, sequence=4)
    call_event(
        renderer,
        ToolCall(
            id="call-1",
            name="read_file",
            arguments=json.dumps({"path": "界🙂" + "p" * 1000}),
        ),
        sequence=5,
    )
    rendered = output.getvalue()
    assert answer in rendered
    summary = rendered.splitlines()[-1]
    assert len(summary) <= 80
    assert "…" in summary


def test_duplicate_and_unknown_tool_correlations_show_diagnostics() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)
    call = ToolCall(id="call-1", name="read_file", arguments='{"path":"a.txt"}')
    call_event(renderer, call, sequence=3)
    call_event(renderer, call, sequence=4)
    result_event(renderer, "call-1", ToolResult(content="ok"), sequence=5)
    result_event(renderer, "call-1", ToolResult(content="ok"), sequence=6)
    result_event(renderer, "missing", ToolResult(content="ok"), sequence=7)
    rendered = output.getvalue()
    assert rendered.count("重复工具关联") == 2
    assert rendered.count("未知工具结果") == 1
    assert rendered.count("工具完成") == 1


def test_compaction_notification_is_bounded_and_hides_summary() -> None:
    output = io.StringIO()
    renderer = TerminalRenderer(output)
    start(renderer)

    renderer.handle(
        CompactionRecorded(
            run_id="run-1",
            turn_id="turn-1",
            sequence=3,
            step=1,
            summary="SECRET-SUMMARY",
            first_kept_message_event_id="current-user",
            reason="threshold",
            estimated_before=2000,
            estimated_after=700,
        )
    )

    assert output.getvalue() == "上下文已压缩（估算 2000 → 700 tokens）\n"
    assert "SECRET-SUMMARY" not in output.getvalue()
