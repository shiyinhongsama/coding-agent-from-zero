import subprocess
from dataclasses import dataclass

from coding_agent.errors import AgentError
from coding_agent.workspace import Workspace


class GitDiffError(AgentError):
    """Git diff could not be collected."""


@dataclass(frozen=True, slots=True)
class GitDiffResult:
    content: str
    truncated: bool
    total_chars: int


class GitDiffProvider:
    def __init__(
        self,
        workspace: Workspace,
        *,
        max_chars: int = 20_000,
        timeout: float = 10.0,
    ) -> None:
        if max_chars <= 0:
            raise ValueError("max_chars 必须大于 0")
        if timeout <= 0:
            raise ValueError("timeout 必须大于 0")
        self._workspace = workspace
        self._max_chars = max_chars
        self._timeout = timeout

    def collect(self) -> GitDiffResult:
        try:
            completed = subprocess.run(
                ["git", "diff", "--no-ext-diff", "--no-color", "--", "."],
                cwd=self._workspace.resolve("."),
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise GitDiffError("Git diff 失败：未找到 Git 可执行文件") from exc
        except subprocess.TimeoutExpired as exc:
            raise GitDiffError(f"Git diff 超时（{self._timeout:g} 秒）") from exc
        except OSError as exc:
            raise GitDiffError(f"Git diff 启动失败：{exc}") from exc

        if completed.returncode != 0:
            detail = completed.stderr.strip()[:500]
            message = f"Git diff 失败（exit_code={completed.returncode}）"
            if detail:
                message = f"{message}：{detail}"
            raise GitDiffError(message)

        total_chars = len(completed.stdout)
        truncated = total_chars > self._max_chars
        return GitDiffResult(
            content=completed.stdout[: self._max_chars],
            truncated=truncated,
            total_chars=total_chars,
        )
