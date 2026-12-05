import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from coding_agent.docker_executor import DockerExecutor

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(
        os.environ.get("CODING_AGENT_RUN_DOCKER_TESTS") != "1"
        or shutil.which("docker") is None,
        reason="需要 CODING_AGENT_RUN_DOCKER_TESTS=1、Docker CLI 和 Linux daemon",
    ),
]


def managed_containers() -> set[str]:
    completed = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=coding-agent.managed=true"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return set(completed.stdout.splitlines())


def test_real_container_shares_workspace_and_hides_api_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    executor = DockerExecutor(workspace=tmp_path)
    before = managed_containers()

    result = asyncio.run(
        executor.execute(
            'test "$PWD" = /workspace && '
            'test -z "$OPENAI_API_KEY" && '
            "printf fixed > result.txt && printf ok",
            timeout=30,
        )
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout == "ok"
    assert (tmp_path / "result.txt").read_text(encoding="utf-8") == "fixed"
    assert managed_containers() == before


def test_real_timeout_returns_partial_output_and_removes_container(
    tmp_path: Path,
) -> None:
    executor = DockerExecutor(workspace=tmp_path)
    before = managed_containers()

    result = asyncio.run(executor.execute("printf ready; sleep 30", timeout=1))

    assert result.timed_out is True
    assert result.exit_code is None
    assert "ready" in result.stdout
    assert managed_containers() == before
