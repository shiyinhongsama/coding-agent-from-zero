import asyncio
import json

import pytest

from coding_agent.completion import CommandJournal, FinishTool
from coding_agent.executor import CommandResult
from coding_agent.messages import ToolCall
from coding_agent.permissions import ToolAccess
from coding_agent.review import GitDiffError, GitDiffResult
from coding_agent.tools import ToolContext, ToolRegistry, ToolResult

COMMAND = "python -m pytest -q"


def command_result(
    exit_code: int | None,
    *,
    timed_out: bool = False,
) -> CommandResult:
    return CommandResult(
        exit_code=exit_code,
        stdout="",
        stderr="",
        timed_out=timed_out,
    )


class StubDiffProvider:
    def __init__(self, result: GitDiffResult) -> None:
        self.result = result
        self.calls = 0

    def collect(self) -> GitDiffResult:
        self.calls += 1
        return self.result


class FailingDiffProvider:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def collect(self) -> GitDiffResult:
        raise self.error


def nonempty_diff() -> GitDiffResult:
    content = (
        "diff --git a/calculator.py b/calculator.py\n"
        "--- a/calculator.py\n"
        "+++ b/calculator.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-    return a // b\n"
        "+    return a / b\n"
    )
    return GitDiffResult(
        content=content,
        truncated=False,
        total_chars=len(content),
    )


def invoke_finish(
    journal: CommandJournal,
    provider: StubDiffProvider | FailingDiffProvider,
    *,
    summary: str = "修复除法",
    command: str = COMMAND,
) -> ToolResult:
    return FinishTool(journal=journal, diff_provider=provider)(
        {"summary": summary, "verification_command": command},
        ToolContext(timeout=5.0),
    )


def error_type(result: ToolResult) -> str:
    assert result.is_error is True
    assert result.final_answer is None
    return json.loads(result.content)["error"]["type"]


def test_journal_returns_latest_exact_command_only() -> None:
    journal = CommandJournal()
    journal.record("pytest -q", command_result(1))
    journal.record(COMMAND, command_result(0))
    journal.record("pytest -q", command_result(0))

    latest = journal.latest("pytest -q")
    other = journal.latest(COMMAND)
    assert latest is not None
    assert other is not None
    assert latest.result.exit_code == 0
    assert other.result.exit_code == 0
    assert journal.latest("pytest") is None
    assert len(journal.records) == 3


def test_journal_does_not_let_older_success_hide_latest_failure() -> None:
    journal = CommandJournal()
    journal.record(COMMAND, command_result(0))
    journal.record(COMMAND, command_result(1))

    latest = journal.latest(COMMAND)

    assert latest is not None
    assert latest.result.exit_code == 1


def test_finish_requires_command_evidence() -> None:
    provider = StubDiffProvider(nonempty_diff())

    result = invoke_finish(CommandJournal(), provider)

    assert error_type(result) == "verification_required"
    assert provider.calls == 0


@pytest.mark.parametrize(
    "result",
    [
        command_result(1),
        command_result(None, timed_out=True),
        command_result(0, timed_out=True),
    ],
)
def test_finish_rejects_failed_or_timed_out_latest_command(
    result: CommandResult,
) -> None:
    journal = CommandJournal()
    journal.record(COMMAND, result)
    provider = StubDiffProvider(nonempty_diff())

    finish_result = invoke_finish(journal, provider)

    assert error_type(finish_result) == "verification_failed"
    assert provider.calls == 0


def test_finish_uses_latest_failure_instead_of_older_success() -> None:
    journal = CommandJournal()
    journal.record(COMMAND, command_result(0))
    journal.record(COMMAND, command_result(1))
    provider = StubDiffProvider(nonempty_diff())

    result = invoke_finish(journal, provider)

    assert error_type(result) == "verification_failed"
    assert provider.calls == 0


def test_finish_does_not_accept_another_commands_success() -> None:
    journal = CommandJournal()
    journal.record("pytest -q", command_result(0))
    provider = StubDiffProvider(nonempty_diff())

    result = invoke_finish(journal, provider)

    assert error_type(result) == "verification_required"
    assert provider.calls == 0


def test_finish_returns_verified_report_and_terminal_answer() -> None:
    journal = CommandJournal()
    journal.record(COMMAND, command_result(0))
    provider = StubDiffProvider(nonempty_diff())

    result = invoke_finish(journal, provider)
    payload = json.loads(result.content)

    assert result.is_error is False
    assert result.final_answer == result.content
    assert payload["summary"] == "修复除法"
    assert payload["verification"] == {
        "command": COMMAND,
        "exit_code": 0,
        "timed_out": False,
    }
    assert "+    return a / b" in payload["diff"]
    assert payload["diff_truncated"] is False
    assert payload["diff_total_chars"] == len(provider.result.content)
    assert payload["diff_omitted_chars"] == 0
    assert provider.calls == 1


def test_finish_rejects_empty_diff() -> None:
    journal = CommandJournal()
    journal.record(COMMAND, command_result(0))
    provider = StubDiffProvider(
        GitDiffResult(content="", truncated=False, total_chars=0)
    )

    result = invoke_finish(journal, provider)

    assert error_type(result) == "empty_diff"


def test_finish_reports_truncated_diff_and_omitted_character_count() -> None:
    journal = CommandJournal()
    journal.record(COMMAND, command_result(0))
    provider = StubDiffProvider(
        GitDiffResult(content="x" * 40, truncated=True, total_chars=100)
    )

    result = invoke_finish(journal, provider)
    payload = json.loads(result.content)

    assert result.final_answer == result.content
    assert payload["diff_truncated"] is True
    assert payload["diff_total_chars"] == 100
    assert payload["diff_omitted_chars"] == 60
    assert "已截断" in payload["diff_note"]
    assert "100" in payload["diff_note"]
    assert "40" in payload["diff_note"]
    assert "60" in payload["diff_note"]


def test_finish_turns_expected_git_error_into_recoverable_feedback() -> None:
    journal = CommandJournal()
    journal.record(COMMAND, command_result(0))

    result = invoke_finish(journal, FailingDiffProvider(GitDiffError("not a repo")))

    assert error_type(result) == "git_diff_failed"


def test_finish_does_not_hide_unknown_programming_errors() -> None:
    journal = CommandJournal()
    journal.record(COMMAND, command_result(0))

    with pytest.raises(RuntimeError, match="bug"):
        invoke_finish(journal, FailingDiffProvider(RuntimeError("bug")))


@pytest.mark.parametrize(
    ("summary", "command"),
    [("   ", COMMAND), ("修复除法", "   ")],
)
def test_finish_rejects_whitespace_only_arguments(summary: str, command: str) -> None:
    result = invoke_finish(
        CommandJournal(),
        StubDiffProvider(nonempty_diff()),
        summary=summary,
        command=command,
    )

    assert error_type(result) == "invalid_arguments"


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"summary": "修复除法"},
        {"verification_command": COMMAND},
        {"summary": "修复除法", "verification_command": COMMAND, "extra": True},
        {"summary": 1, "verification_command": COMMAND},
    ],
)
def test_finish_schema_rejects_invalid_calls_before_handler(
    arguments: dict[str, object],
) -> None:
    journal = CommandJournal()
    provider = StubDiffProvider(nonempty_diff())
    tool = FinishTool(journal=journal, diff_provider=provider)
    registry = ToolRegistry()
    registry.register(tool.definition, tool)

    result = asyncio.run(
        registry.dispatch(
            ToolCall(id="finish-1", name="finish", arguments=json.dumps(arguments)),
            context=ToolContext(timeout=5.0),
        )
    )

    assert error_type(result) == "invalid_arguments"
    assert provider.calls == 0


def test_finish_declares_read_access() -> None:
    tool = FinishTool(
        journal=CommandJournal(),
        diff_provider=StubDiffProvider(nonempty_diff()),
    )

    assert tool.definition.access is ToolAccess.READ
