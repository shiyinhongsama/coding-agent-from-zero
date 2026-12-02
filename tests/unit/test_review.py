import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from coding_agent.review import GitDiffError, GitDiffProvider
from coding_agent.workspace import Workspace


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def make_repo(root: Path) -> None:
    git(root, "init")
    git(root, "config", "user.email", "reader@example.com")
    git(root, "config", "user.name", "Book Reader")
    (root / "calculator.py").write_text(
        "def divide(a: float, b: float) -> float:\n    return a // b\n",
        encoding="utf-8",
    )
    git(root, "add", "calculator.py")
    git(root, "commit", "-m", "Initial calculator")


def test_collects_tracked_diff_but_not_untracked_files(tmp_path: Path) -> None:
    make_repo(tmp_path)
    (tmp_path / "calculator.py").write_text(
        "def divide(a: float, b: float) -> float:\n    return a / b\n",
        encoding="utf-8",
    )
    (root := tmp_path / "scratch.txt").write_text("not tracked\n", encoding="utf-8")
    assert root.exists()

    result = GitDiffProvider(Workspace(tmp_path)).collect()

    assert "-    return a // b" in result.content
    assert "+    return a / b" in result.content
    assert "scratch.txt" not in result.content
    assert result.truncated is False
    assert result.total_chars == len(result.content)


def test_clean_repository_has_empty_diff(tmp_path: Path) -> None:
    make_repo(tmp_path)

    result = GitDiffProvider(Workspace(tmp_path)).collect()

    assert result.content == ""
    assert result.total_chars == 0
    assert result.truncated is False


def test_non_repository_has_explicit_error(tmp_path: Path) -> None:
    with pytest.raises(GitDiffError, match="Git diff"):
        GitDiffProvider(Workspace(tmp_path)).collect()


def test_collect_uses_fixed_argv_without_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    def fake_run(args: list[str], **kwargs: object) -> object:
        captured["args"] = args
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="diff\n", stderr="")

    monkeypatch.setattr("coding_agent.review.subprocess.run", fake_run)
    workspace = Workspace(tmp_path)

    result = GitDiffProvider(workspace).collect()

    assert captured["args"] == [
        "git",
        "diff",
        "--no-ext-diff",
        "--no-color",
        "--",
        ".",
    ]
    assert captured["cwd"] == workspace.resolve(".")
    assert captured["shell"] is False
    assert captured["encoding"] == "utf-8"
    assert captured["errors"] == "replace"
    assert captured["check"] is False
    assert result.content == "diff\n"


def test_diff_is_truncated_with_original_character_count(tmp_path: Path) -> None:
    make_repo(tmp_path)
    (tmp_path / "calculator.py").write_text(
        "def divide(a: float, b: float) -> float:\n"
        "    # A longer comment makes the diff exceed the test budget.\n"
        "    return a / b\n",
        encoding="utf-8",
    )

    result = GitDiffProvider(Workspace(tmp_path), max_chars=40).collect()

    assert len(result.content) == 40
    assert result.total_chars > 40
    assert result.truncated is True


def test_timeout_is_an_explicit_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(args: list[str], **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd=args, timeout=kwargs["timeout"])

    monkeypatch.setattr("coding_agent.review.subprocess.run", fake_run)

    with pytest.raises(GitDiffError, match="超时"):
        GitDiffProvider(Workspace(tmp_path)).collect()


def test_git_failure_includes_bounded_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(args: list[str], **kwargs: object) -> object:
        return SimpleNamespace(returncode=128, stdout="", stderr="not a repo\n")

    monkeypatch.setattr("coding_agent.review.subprocess.run", fake_run)

    with pytest.raises(GitDiffError, match="not a repo"):
        GitDiffProvider(Workspace(tmp_path)).collect()


@pytest.mark.parametrize(
    ("max_chars", "timeout"),
    [(0, 1.0), (-1, 1.0), (100, 0.0), (100, -1.0)],
)
def test_invalid_budgets_are_rejected(
    tmp_path: Path, max_chars: int, timeout: float
) -> None:
    with pytest.raises(ValueError):
        GitDiffProvider(Workspace(tmp_path), max_chars=max_chars, timeout=timeout)
