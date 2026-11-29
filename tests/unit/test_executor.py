import os
import shlex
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


def test_command_runs_in_workspace_and_captures_both_streams(
    tmp_path: Path,
) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(
        python_command(
            "import os, sys; print(os.getcwd()); print('warning', file=sys.stderr)"
        ),
        timeout=5,
    )

    assert result.exit_code == 0
    assert not result.timed_out
    assert str(tmp_path) in result.stdout
    assert "warning" in result.stderr


def test_command_timeout_is_structured(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(
        python_command("import time; time.sleep(5)"),
        timeout=0.05,
    )

    assert result.timed_out
    assert result.exit_code is None
    observation = format_observation(result)
    assert "timed_out: true" in observation


def test_output_is_truncated_with_total_length(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path, max_output_chars=4)

    result = executor.execute(
        python_command("print('123456')"),
        timeout=5,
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

    result = executor.execute(
        python_command("import os; print(os.environ.get('OPENAI_API_KEY', 'absent'))"),
        timeout=5,
    )

    assert result.stdout.strip() == "absent"
    assert "must-not-leak" not in result.stdout


def test_missing_workspace_fails_before_spawning(tmp_path: Path) -> None:
    with pytest.raises(ExecutorError, match="工作区不存在"):
        ShellExecutor(workspace=tmp_path / "missing")


def test_empty_success_output_is_explicit(tmp_path: Path) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    result = executor.execute(python_command("pass"), timeout=5)
    observation = format_observation(result)

    assert "exit_code: 0" in observation
    assert observation.count("(empty)") == 2
