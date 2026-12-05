import asyncio
import os
import uuid
from pathlib import Path

from coding_agent.errors import ExecutorError
from coding_agent.executor import CommandResult, host_environment, make_command_result


class DockerExecutor:
    """Run each command in a fresh, explicitly configured Linux container."""

    def __init__(
        self,
        *,
        workspace: Path,
        image: str = "python:3.12-alpine",
        docker_binary: str = "docker",
        max_output_chars: int = 12000,
    ) -> None:
        resolved = workspace.expanduser().resolve()
        if not resolved.is_dir():
            raise ExecutorError(f"工作区不存在或不是目录: {resolved}")
        if not image.strip():
            raise ValueError("image 不能为空")
        if not docker_binary.strip():
            raise ValueError("docker_binary 不能为空")
        if max_output_chars <= 0:
            raise ValueError("max_output_chars 必须大于 0")
        self._workspace = resolved
        self._image = image
        self._docker_binary = docker_binary
        self._max_output_chars = max_output_chars

    @property
    def description(self) -> str:
        return (
            f"backend=docker; image={self._image}; shell=/bin/sh; "
            f"workspace={self._workspace}; container_workspace=/workspace; network=none"
        )

    def _run_argv(self, command: str, container_name: str) -> list[str]:
        argv = [
            self._docker_binary,
            "run",
            "--rm",
            "--name",
            container_name,
            "--pull",
            "never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--pids-limit",
            "128",
            "--memory",
            "512m",
            "--cpus",
            "1",
            "--init",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=64m",
            "--workdir",
            "/workspace",
            "--volume",
            f"{self._workspace}:/workspace",
            "--env",
            "PYTHONIOENCODING=utf-8",
            "--env",
            "LANG=C.UTF-8",
            "--env",
            "HOME=/tmp",
            "--label",
            "coding-agent.managed=true",
        ]
        if os.name == "posix":
            argv.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
        argv.extend([self._image, "/bin/sh", "-c", command])
        return argv

    async def execute(self, command: str, *, timeout: float) -> CommandResult:
        if not command.strip():
            raise ValueError("command 不能为空")
        if timeout <= 0:
            raise ValueError("timeout 必须大于 0")
        container_name = f"coding-agent-{uuid.uuid4().hex}"
        try:
            process = await asyncio.create_subprocess_exec(
                *self._run_argv(command, container_name),
                cwd=self._workspace,
                env=host_environment(),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise ExecutorError(f"无法启动 Docker CLI: {exc}") from exc

        # The client can exit while the container remains alive, so cleanup uses
        # the unique container name rather than only killing this process.
        communication = asyncio.create_task(process.communicate())
        try:
            stdout, stderr = await asyncio.wait_for(
                asyncio.shield(communication),
                timeout=timeout,
            )
        except TimeoutError:
            await self._remove_container(container_name)
            stdout, stderr = await communication
            return make_command_result(
                exit_code=None,
                stdout=stdout,
                stderr=stderr,
                timed_out=True,
                max_output_chars=self._max_output_chars,
            )
        except asyncio.CancelledError as cancellation:
            try:
                await self._remove_container(container_name)
                await communication
            except Exception as cleanup_error:
                cancellation.add_note(f"Docker 容器清理失败: {cleanup_error}")
            raise

        return make_command_result(
            exit_code=process.returncode,
            stdout=stdout,
            stderr=stderr,
            timed_out=False,
            max_output_chars=self._max_output_chars,
        )

    async def _remove_container(self, container_name: str) -> None:
        try:
            cleanup = await asyncio.create_subprocess_exec(
                self._docker_binary,
                "rm",
                "--force",
                container_name,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=host_environment(),
            )
        except OSError as exc:
            raise ExecutorError(f"无法启动 docker rm: {exc}") from exc

        try:
            stdout, stderr = await asyncio.wait_for(cleanup.communicate(), timeout=10)
        except TimeoutError as exc:
            cleanup.kill()
            await cleanup.communicate()
            raise ExecutorError("docker rm 执行超时") from exc
        except asyncio.CancelledError:
            cleanup.kill()
            await cleanup.communicate()
            raise

        if cleanup.returncode != 0:
            diagnostic = (stderr or stdout).decode("utf-8", errors="replace").strip()
            raise ExecutorError(
                f"Docker 容器清理失败: exit_code={cleanup.returncode}; {diagnostic}"
            )
