import asyncio
import contextlib
import os
import platform
import signal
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

    async def execute(self, command: str, *, timeout: float) -> CommandResult: ...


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

    async def execute(self, command: str, *, timeout: float) -> CommandResult:
        if not command.strip():
            raise ValueError("command 不能为空")
        if timeout <= 0:
            raise ValueError("timeout 必须大于 0")

        kwargs: dict[str, object] = {
            "cwd": self._workspace,
            "env": self._child_environment(),
            "stdin": asyncio.subprocess.DEVNULL,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True

        try:
            process = await asyncio.create_subprocess_exec(
                *self._argv(command), **kwargs
            )
        except OSError as exc:
            raise ExecutorError(f"无法启动 Shell 子进程: {exc}") from exc

        # Keep collecting output when wait_for times out or this task is cancelled.
        communication = asyncio.create_task(process.communicate())
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                asyncio.shield(communication),
                timeout=timeout,
            )
        except TimeoutError:
            await self._terminate_process_tree(process)
            stdout_bytes, stderr_bytes = await communication
            return self._result(
                exit_code=None,
                stdout=self._decode_output(stdout_bytes),
                stderr=self._decode_output(stderr_bytes),
                timed_out=True,
            )
        except asyncio.CancelledError as cancellation:
            try:
                await self._terminate_process_tree(process)
                await communication
            except Exception as cleanup_error:
                cancellation.add_note(f"Shell 进程清理失败: {cleanup_error}")
            raise

        return self._result(
            exit_code=process.returncode,
            stdout=self._decode_output(stdout_bytes),
            stderr=self._decode_output(stderr_bytes),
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

    @staticmethod
    def _decode_output(value: bytes) -> str:
        decoded = value.decode("utf-8", errors="replace")
        return decoded.replace("\r\n", "\n").replace("\r", "\n")

    async def _terminate_process_tree(
        self,
        process: asyncio.subprocess.Process,
    ) -> None:
        if os.name == "nt":
            await self._terminate_windows_tree(process)
            return

        # start_new_session makes the direct child's PID its process group ID.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return

        await asyncio.sleep(0.2)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)

        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except TimeoutError as exc:
            raise ExecutorError(
                f"Shell 子进程在 SIGKILL 后仍未退出: PID {process.pid}"
            ) from exc

    async def _terminate_windows_tree(
        self,
        process: asyncio.subprocess.Process,
    ) -> None:
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise ExecutorError(f"无法启动 taskkill: {exc}") from exc

        try:
            stdout, stderr = await asyncio.wait_for(killer.communicate(), timeout=5)
        except TimeoutError as exc:
            killer.kill()
            await killer.communicate()
            raise ExecutorError("taskkill 执行超时") from exc

        # 128 means the target disappeared between the failure and cleanup.
        if killer.returncode not in {0, 128}:
            diagnostic = (stderr or stdout).decode("utf-8", errors="replace").strip()
            raise ExecutorError(
                f"taskkill 清理失败: exit_code={killer.returncode}; {diagnostic}"
            )

        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except TimeoutError as exc:
            raise ExecutorError(
                f"Shell 子进程在 taskkill 后仍未退出: PID {process.pid}"
            ) from exc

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
