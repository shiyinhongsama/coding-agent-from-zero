import json
from dataclasses import dataclass
from typing import Protocol

from coding_agent.executor import CommandResult
from coding_agent.permissions import ToolAccess
from coding_agent.review import GitDiffError, GitDiffResult
from coding_agent.tools import ToolContext, ToolDefinition, ToolResult


@dataclass(frozen=True, slots=True)
class CommandRecord:
    command: str
    result: CommandResult


class CommandJournal:
    def __init__(self) -> None:
        self._records: list[CommandRecord] = []

    def record(self, command: str, result: CommandResult) -> None:
        self._records.append(CommandRecord(command=command, result=result))

    def latest(self, command: str) -> CommandRecord | None:
        for record in reversed(self._records):
            if record.command == command:
                return record
        return None

    @property
    def records(self) -> tuple[CommandRecord, ...]:
        return tuple(self._records)


class DiffProvider(Protocol):
    def collect(self) -> GitDiffResult: ...


class FinishTool:
    def __init__(
        self,
        *,
        journal: CommandJournal,
        diff_provider: DiffProvider,
    ) -> None:
        self._journal = journal
        self._diff_provider = diff_provider
        self._definition = ToolDefinition(
            name="finish",
            description=(
                "在代码已修改、同一验证命令最近一次执行成功且未超时后，"
                "收集真实 Git diff 并结束任务。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "minLength": 1},
                    "verification_command": {"type": "string", "minLength": 1},
                },
                "required": ["summary", "verification_command"],
                "additionalProperties": False,
            },
            access=ToolAccess.READ,
        )

    @property
    def definition(self) -> ToolDefinition:
        return self._definition

    def __call__(
        self,
        arguments: dict[str, object],
        context: ToolContext,
    ) -> ToolResult:
        summary = arguments["summary"]
        command = arguments["verification_command"]
        if not isinstance(summary, str) or not isinstance(command, str):
            return self._error("invalid_arguments", "summary 和验证命令必须是字符串")
        if not summary.strip() or not command.strip():
            return self._error("invalid_arguments", "摘要和验证命令不能为空")

        record = self._journal.latest(command)
        if record is None:
            return self._error(
                "verification_required",
                "找不到该验证命令的执行记录；请先运行测试并观察结果。",
            )
        result = record.result
        if result.exit_code != 0 or result.timed_out:
            return self._error(
                "verification_failed",
                "同一验证命令最近一次执行未成功："
                f"exit_code={result.exit_code}, timed_out={result.timed_out}。",
            )

        try:
            diff = self._diff_provider.collect()
        except GitDiffError as exc:
            return self._error("git_diff_failed", str(exc))
        if not diff.content:
            return self._error(
                "empty_diff",
                "验证虽已成功，但 Git diff 为空；不能宣称 Bug 修复完成。",
            )

        omitted_chars = diff.total_chars - len(diff.content)
        if diff.truncated:
            diff_note = (
                f"Git diff 已截断：完整输出共 {diff.total_chars} 字符，"
                f"展示前 {len(diff.content)} 字符，省略 {omitted_chars} 字符。"
            )
        else:
            diff_note = "完整 Git diff"
        content = json.dumps(
            {
                "summary": summary.strip(),
                "verification": {
                    "command": command,
                    "exit_code": result.exit_code,
                    "timed_out": result.timed_out,
                },
                "diff": diff.content,
                "diff_truncated": diff.truncated,
                "diff_total_chars": diff.total_chars,
                "diff_omitted_chars": omitted_chars,
                "diff_note": diff_note,
            },
            ensure_ascii=False,
            indent=2,
        )
        return ToolResult(content=content, final_answer=content)

    @staticmethod
    def _error(error_type: str, message: str) -> ToolResult:
        return ToolResult(
            content=json.dumps(
                {"error": {"type": error_type, "message": message}},
                ensure_ascii=False,
            ),
            is_error=True,
        )
