import asyncio
import contextlib
import csv
import inspect
import io
import os
import shlex
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from coding_agent.errors import ExecutorError
from coding_agent.executor import ShellExecutor, format_observation


def shell_command(parts: list[str]) -> str:
    if os.name == "nt":
        quoted = " ".join("'" + part.replace("'", "''") + "'" for part in parts)
        return f"& {quoted}"
    return shlex.join(parts)


def python_command(source: str) -> str:
    if os.name == "nt":
        executable = Path(sys.base_prefix) / "python.exe"
    else:
        executable = Path(sys.base_prefix) / "bin" / "python"
    return shell_command([str(executable), "-c", source])


def pid_exists(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    completed = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        check=False,
    )
    return any(
        len(row) > 1 and row[1] == str(pid)
        for row in csv.reader(io.StringIO(completed.stdout))
    )


def spawn_tree_command(parent_pid_file: Path, child_pid_file: Path) -> str:
    source = (
        "import os, subprocess, sys, time; "
        "from pathlib import Path; "
        f"parent_file = Path({str(parent_pid_file)!r}); "
        f"child_file = Path({str(child_pid_file)!r}); "
        "child = subprocess.Popen("
        "[sys.executable, '-c', 'import time; time.sleep(60)']); "
        "parent_file.write_text(str(os.getpid()), encoding='utf-8'); "
        "child_file.write_text(str(child.pid), encoding='utf-8'); "
        "print('tree-ready', flush=True); "
        "time.sleep(60)"
    )
    return python_command(source)


async def wait_for_tree(
    parent_pid_file: Path,
    child_pid_file: Path,
) -> tuple[int, int]:
    for _ in range(250):
        if parent_pid_file.exists() and child_pid_file.exists():
            parent_pid = int(parent_pid_file.read_text(encoding="utf-8"))
            child_pid = int(child_pid_file.read_text(encoding="utf-8"))
            if pid_exists(parent_pid) and pid_exists(child_pid):
                return parent_pid, child_pid
        await asyncio.sleep(0.02)
    raise TimeoutError("测试进程树未及时启动")


async def wait_for_exit(*pids: int) -> None:
    for _ in range(250):
        if not any(pid_exists(pid) for pid in pids):
            return
        await asyncio.sleep(0.02)
    alive = [pid for pid in pids if pid_exists(pid)]
    raise AssertionError(f"受管进程仍然存活: {alive}")


def force_kill_test_process(pid: int) -> None:
    if not pid_exists(pid):
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    else:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def test_command_runs_in_workspace_and_captures_both_streams(
    tmp_path: Path,
) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = asyncio.run(
        executor.execute(
            python_command(
                "import os, sys; print(os.getcwd()); print('warning', file=sys.stderr)"
            ),
            timeout=5,
        )
    )

    assert result.exit_code == 0
    assert not result.timed_out
    assert str(tmp_path) in result.stdout
    assert "warning" in result.stderr


def test_command_timeout_is_structured(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = asyncio.run(
        executor.execute(
            python_command("import time; time.sleep(5)"),
            timeout=0.05,
        )
    )

    assert result.timed_out
    assert result.exit_code is None
    observation = format_observation(result)
    assert "timed_out: true" in observation


def test_windows_taskkill_leaves_process_completion_to_communication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeKiller:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

    class ExitedProcess:
        pid = 123
        returncode = 1

        async def wait(self) -> int:
            raise AssertionError("communicate() already owns process completion")

    async def create_killer(*args: str, **kwargs: object) -> FakeKiller:
        assert args == ("taskkill", "/PID", "123", "/T", "/F")
        return FakeKiller()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create_killer)
    executor = ShellExecutor(workspace=tmp_path)

    asyncio.run(executor._terminate_windows_tree(ExitedProcess()))


def test_output_is_truncated_with_total_length(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path, max_output_chars=4)

    result = asyncio.run(
        executor.execute(
            python_command("print('123456')"),
            timeout=5,
        )
    )

    assert result.stdout == "1234"
    assert result.stdout_truncated
    assert result.stdout_length == 7
    observation = format_observation(result)
    assert "omitted 3 of 7 characters" in observation


def test_api_key_is_not_inherited_by_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    executor = ShellExecutor(workspace=tmp_path)

    result = asyncio.run(
        executor.execute(
            python_command(
                "import os; print(os.environ.get('OPENAI_API_KEY', 'absent'))"
            ),
            timeout=5,
        )
    )

    assert result.stdout.strip() == "absent"
    assert "must-not-leak" not in result.stdout


def test_missing_workspace_fails_before_spawning(tmp_path: Path) -> None:
    with pytest.raises(ExecutorError, match="工作区不存在"):
        ShellExecutor(workspace=tmp_path / "missing")


def test_empty_success_output_is_explicit(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path)
    result = asyncio.run(executor.execute(python_command("pass"), timeout=5))
    observation = format_observation(result)

    assert "exit_code: 0" in observation
    assert observation.count("(empty)") == 2


def test_timeout_kills_parent_and_child_and_returns_partial_output(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        parent_file = tmp_path / "parent.pid"
        child_file = tmp_path / "child.pid"
        executor = ShellExecutor(workspace=tmp_path)
        assert inspect.iscoroutinefunction(executor.execute)
        # The timeout also covers PowerShell and Python startup. Leave enough
        # time for wait_for_tree() to prove that both processes are running.
        task = asyncio.create_task(
            executor.execute(
                spawn_tree_command(parent_file, child_file),
                timeout=5,
            )
        )
        parent_pid, child_pid = await wait_for_tree(parent_file, child_file)
        try:
            result = await asyncio.wait_for(task, timeout=15)
            assert result.timed_out is True
            assert result.exit_code is None
            assert "tree-ready" in result.stdout
            await wait_for_exit(parent_pid, child_pid)
        finally:
            force_kill_test_process(child_pid)
            force_kill_test_process(parent_pid)

    asyncio.run(scenario())


def test_cancellation_kills_parent_and_child_and_reraises(tmp_path: Path) -> None:
    async def scenario() -> None:
        parent_file = tmp_path / "parent.pid"
        child_file = tmp_path / "child.pid"
        executor = ShellExecutor(workspace=tmp_path)
        assert inspect.iscoroutinefunction(executor.execute)
        task = asyncio.create_task(
            executor.execute(
                spawn_tree_command(parent_file, child_file),
                timeout=30,
            )
        )
        parent_pid, child_pid = await wait_for_tree(parent_file, child_file)
        try:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=8)
            await wait_for_exit(parent_pid, child_pid)
        finally:
            force_kill_test_process(child_pid)
            force_kill_test_process(parent_pid)

    asyncio.run(scenario())
