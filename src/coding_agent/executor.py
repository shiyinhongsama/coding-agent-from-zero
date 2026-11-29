import os
import platform
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from coding_agent.errors import ExecutorError


@dataclass(frozen=True, slots=True)
class CommandResult:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    stdout_length: int = 0
    stderr_length: int = 0


class Executor(Protocol):
    @property
    def description(self) -> str: ...

    def execute(self, command: str, *, timeout: float) -> CommandResult: ...


class ShellExecutor:
    def __init__(self, *, workspace: Path, max_output_chars: int = 12000) -> None:
        resolved = workspace.expanduser().resolve()
        if not resolved.is_dir():
            raise ExecutorError(f"工作区不存在或不是目录: {resolved}")
        if max_output_chars <= 0:
            raise ValueError("max_output_chars 必须大于 0")
        self._workspace = resolved
        self._max_output_chars = max_output_chars

    @property
    def description(self) -> str:
        shell = "PowerShell" if os.name == "nt" else "POSIX /bin/sh"
        return f"OS={platform.system()}; shell={shell}; workspace={self._workspace}"

    def execute(self, command: str, *, timeout: float) -> CommandResult:
        if not command.strip():
            raise ValueError("command 不能为空")
        if timeout <= 0:
            raise ValueError("timeout 必须大于 0")

        argv = self._argv(command)
        try:
            completed = subprocess.run(
                argv,
                cwd=self._workspace,
                env=self._child_environment(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return self._result(
                exit_code=None,
                stdout=self._coerce_output(exc.stdout),
                stderr=self._coerce_output(exc.stderr),
                timed_out=True,
            )
        except OSError as exc:
            raise ExecutorError(f"无法启动 Shell 子进程: {exc}") from exc

        return self._result(
            exit_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
            timed_out=False,
        )

    @staticmethod
    def _argv(command: str) -> list[str]:
        if os.name == "nt":
            return [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                command,
            ]
        return ["/bin/sh", "-c", command]

    @staticmethod
    def _child_environment() -> dict[str, str]:
        names = (
            "PATH",
            "PATHEXT",
            "HOME",
            "USERPROFILE",
            "SYSTEMROOT",
            "WINDIR",
            "TMPDIR",
            "TEMP",
            "TMP",
            "LANG",
            "LC_ALL",
        )
        environment = {name: os.environ[name] for name in names if name in os.environ}
        environment["PYTHONIOENCODING"] = "utf-8"
        return environment

    def _result(
        self,
        *,
        exit_code: int | None,
        stdout: str,
        stderr: str,
        timed_out: bool,
    ) -> CommandResult:
        short_stdout, stdout_truncated = self._truncate(stdout)
        short_stderr, stderr_truncated = self._truncate(stderr)
        return CommandResult(
            exit_code=exit_code,
            stdout=short_stdout,
            stderr=short_stderr,
            timed_out=timed_out,
            stdout_truncated=stdout_truncated,
            stderr_truncated=stderr_truncated,
            stdout_length=len(stdout),
            stderr_length=len(stderr),
        )

    def _truncate(self, value: str) -> tuple[str, bool]:
        if len(value) <= self._max_output_chars:
            return value, False
        return value[: self._max_output_chars], True

    @staticmethod
    def _coerce_output(value: str | bytes | None) -> str:
        if value is None:
            return ""
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return value


def format_observation(result: CommandResult) -> str:
    stdout = result.stdout if result.stdout else "(empty)"
    stderr = result.stderr if result.stderr else "(empty)"
    stdout_length = result.stdout_length or len(result.stdout)
    stderr_length = result.stderr_length or len(result.stderr)
    if result.stdout_truncated:
        omitted = stdout_length - len(result.stdout)
        stdout += f"\n[omitted {omitted} of {stdout_length} characters]"
    if result.stderr_truncated:
        omitted = stderr_length - len(result.stderr)
        stderr += f"\n[omitted {omitted} of {stderr_length} characters]"
    exit_code = "none" if result.exit_code is None else str(result.exit_code)
    return (
        "<observation>\n"
        f"exit_code: {exit_code}\n"
        f"timed_out: {str(result.timed_out).lower()}\n"
        f"<stdout>\n{stdout}\n</stdout>\n"
        f"<stderr>\n{stderr}\n</stderr>\n"
        "</observation>"
    )
