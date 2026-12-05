import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from coding_agent.docker_executor import DockerExecutor
from coding_agent.errors import ExecutorError


class FakeProcess:
    def __init__(
        self,
        argv: tuple[str, ...],
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int = 0,
        blocking: bool = False,
        on_cleanup=None,
    ) -> None:
        self.argv = argv
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.blocking = blocking
        self.on_cleanup = on_cleanup
        self.released = asyncio.Event()
        self.killed = False

    async def communicate(self) -> tuple[bytes, bytes]:
        if self.on_cleanup is not None:
            self.on_cleanup()
        if self.blocking:
            await self.released.wait()
        return self.stdout, self.stderr

    def kill(self) -> None:
        self.killed = True
        self.released.set()


class FakeProcesses:
    def __init__(self, *, blocking: bool = False, cleanup_returncode: int = 0) -> None:
        self.blocking = blocking
        self.cleanup_returncode = cleanup_returncode
        self.processes: list[FakeProcess] = []
        self.kwargs: list[dict[str, Any]] = []
        self.started = asyncio.Event()

    async def spawn(self, *argv: str, **kwargs: Any) -> FakeProcess:
        self.kwargs.append(kwargs)
        if argv[1:3] == ("rm", "--force"):
            main = self.processes[0]

            def release_main() -> None:
                main.released.set()
                main.returncode = -9

            process = FakeProcess(
                argv,
                returncode=self.cleanup_returncode,
                stderr=b"cleanup failed" if self.cleanup_returncode else b"",
                on_cleanup=release_main,
            )
        else:
            process = FakeProcess(
                argv,
                stdout=b"ready\r\n123456",
                stderr=b"warning\r\n",
                blocking=self.blocking,
            )
            self.started.set()
        self.processes.append(process)
        return process


def install_processes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    blocking: bool = False,
    cleanup_returncode: int = 0,
) -> FakeProcesses:
    processes = FakeProcesses(
        blocking=blocking,
        cleanup_returncode=cleanup_returncode,
    )
    monkeypatch.setattr(
        "coding_agent.docker_executor.asyncio.create_subprocess_exec",
        processes.spawn,
    )
    return processes


def test_docker_argv_has_fixed_isolation_and_no_secret(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    executor = DockerExecutor(workspace=tmp_path)

    argv = executor._run_argv("printf ok", "coding-agent-test")

    assert argv[:3] == ["docker", "run", "--rm"]
    assert argv[argv.index("--pull") + 1] == "never"
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--read-only") + 1 : argv.index("--cap-drop")] == []
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--security-opt") + 1] == "no-new-privileges:true"
    assert argv[argv.index("--pids-limit") + 1] == "128"
    assert argv[argv.index("--memory") + 1] == "512m"
    assert argv[argv.index("--cpus") + 1] == "1"
    assert argv[argv.index("--workdir") + 1] == "/workspace"
    assert argv[argv.index("--volume") + 1] == f"{tmp_path.resolve()}:/workspace"
    assert argv[-4:] == ["python:3.12-alpine", "/bin/sh", "-c", "printf ok"]
    assert not any("must-not-leak" in item for item in argv)
    assert not any("OPENAI_API_KEY" in item for item in argv)
    if os.name == "posix":
        assert argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    else:
        assert "--user" not in argv


def test_missing_workspace_and_invalid_limits_fail_before_docker(
    tmp_path: Path,
) -> None:
    with pytest.raises(ExecutorError, match="工作区不存在"):
        DockerExecutor(workspace=tmp_path / "missing")
    with pytest.raises(ValueError, match="max_output_chars"):
        DockerExecutor(workspace=tmp_path, max_output_chars=0)
    with pytest.raises(ValueError, match="image"):
        DockerExecutor(workspace=tmp_path, image=" ")
    with pytest.raises(ValueError, match="docker_binary"):
        DockerExecutor(workspace=tmp_path, docker_binary=" ")

    executor = DockerExecutor(workspace=tmp_path)
    with pytest.raises(ValueError, match="command"):
        asyncio.run(executor.execute(" ", timeout=1))
    with pytest.raises(ValueError, match="timeout"):
        asyncio.run(executor.execute("true", timeout=0))


def test_success_uses_shared_output_contract_and_hides_client_secret(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    processes = install_processes(monkeypatch)
    executor = DockerExecutor(workspace=tmp_path, max_output_chars=8)

    result = asyncio.run(executor.execute("printf ready", timeout=5))

    assert result.exit_code == 0
    assert result.stdout == "ready\n12"
    assert result.stdout_length == 12
    assert result.stdout_truncated is True
    assert result.stderr == "warning\n"
    assert result.stderr_truncated is False
    assert "OPENAI_API_KEY" not in processes.kwargs[0]["env"]
    assert processes.kwargs[0]["cwd"] == tmp_path.resolve()
    assert processes.kwargs[0]["stdin"] == asyncio.subprocess.DEVNULL


def test_start_failure_is_executor_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_spawn(*argv: str, **kwargs: Any) -> FakeProcess:
        raise OSError("docker missing")

    monkeypatch.setattr(
        "coding_agent.docker_executor.asyncio.create_subprocess_exec",
        fail_spawn,
    )
    executor = DockerExecutor(workspace=tmp_path)

    with pytest.raises(ExecutorError, match="Docker CLI"):
        asyncio.run(executor.execute("true", timeout=5))


def test_timeout_removes_named_container_and_preserves_partial_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    processes = install_processes(monkeypatch, blocking=True)
    executor = DockerExecutor(workspace=tmp_path)

    result = asyncio.run(executor.execute("printf ready; sleep 30", timeout=0.01))

    assert result.timed_out is True
    assert result.exit_code is None
    assert "ready" in result.stdout
    run_process, cleanup = processes.processes
    container_name = run_process.argv[run_process.argv.index("--name") + 1]
    assert cleanup.argv == ("docker", "rm", "--force", container_name)
    assert run_process.released.is_set()


def test_cancellation_removes_named_container_and_reraises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        processes = install_processes(monkeypatch, blocking=True)
        executor = DockerExecutor(workspace=tmp_path)
        task = asyncio.create_task(executor.execute("sleep 30", timeout=30))
        await asyncio.wait_for(processes.started.wait(), timeout=1)

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)

        run_process, cleanup = processes.processes
        container_name = run_process.argv[run_process.argv.index("--name") + 1]
        assert cleanup.argv == ("docker", "rm", "--force", container_name)
        assert run_process.released.is_set()

    asyncio.run(scenario())


def test_cleanup_failure_is_not_reported_as_successful_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_processes(monkeypatch, blocking=True, cleanup_returncode=1)
    executor = DockerExecutor(workspace=tmp_path)

    with pytest.raises(ExecutorError, match="清理失败"):
        asyncio.run(executor.execute("sleep 30", timeout=0.01))
