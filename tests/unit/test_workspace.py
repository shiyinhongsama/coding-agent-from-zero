import codecs
from pathlib import Path

import pytest

from coding_agent.workspace import (
    DirectoryListing,
    FileEditResult,
    FileWriteResult,
    Workspace,
    WorkspaceError,
)


def error_kind(exc: pytest.ExceptionInfo[WorkspaceError]) -> str:
    return exc.value.kind


def test_workspace_requires_existing_directory(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="工作区"):
        Workspace(tmp_path / "missing")

    file_root = tmp_path / "file.txt"
    file_root.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="工作区"):
        Workspace(file_root)


def test_resolve_normalizes_relative_path(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    assert workspace.resolve("./pkg/../a.py") == tmp_path.resolve() / "a.py"
    assert workspace.resolve(".") == tmp_path.resolve()


@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        "nested/../../outside.txt",
        "/tmp/outside.txt",
        r"C:\outside.txt",
        r"C:outside.txt",
        r"\\server\share\outside.txt",
        r"\outside.txt",
    ],
)
def test_parent_and_cross_platform_absolute_paths_are_rejected(
    tmp_path: Path,
    path: str,
) -> None:
    workspace = Workspace(tmp_path)
    with pytest.raises(WorkspaceError) as caught:
        workspace.resolve(path)
    assert error_kind(caught) == "path_escape"


def test_absolute_path_is_rejected_even_inside_workspace(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    with pytest.raises(WorkspaceError) as caught:
        workspace.resolve(str(tmp_path / "a.py"))
    assert error_kind(caught) == "path_escape"


@pytest.mark.parametrize("path", ["", "   ", "bad\0name"])
def test_blank_or_nul_path_is_invalid(tmp_path: Path, path: str) -> None:
    workspace = Workspace(tmp_path)
    with pytest.raises(WorkspaceError) as caught:
        workspace.resolve(path)
    assert error_kind(caught) == "invalid_path"


def make_symlink(link: Path, target: Path, *, directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(f"当前平台无法创建符号链接: {exc}")


def test_symlink_target_outside_workspace_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = root / "link.txt"
    make_symlink(link, outside)

    with pytest.raises(WorkspaceError) as caught:
        Workspace(root).resolve("link.txt")
    assert error_kind(caught) == "path_escape"


def test_symlink_target_inside_workspace_is_accepted(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    target = root / "target.txt"
    target.write_text("ok", encoding="utf-8")
    link = root / "alias.txt"
    make_symlink(link, target)

    assert Workspace(root).resolve("alias.txt") == target.resolve()


def test_list_files_returns_stable_recursive_paths(tmp_path: Path) -> None:
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "empty").mkdir()
    (tmp_path / "README.md").write_text("read me", encoding="utf-8")
    (tmp_path / "src" / "main.py").write_text("main", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "mod.py").write_text("mod", encoding="utf-8")

    result = Workspace(tmp_path).list_files()

    assert isinstance(result, DirectoryListing)
    assert result.path == "."
    assert result.content.splitlines() == [
        "empty/",
        "README.md",
        "src/",
        "src/main.py",
        "src/pkg/",
        "src/pkg/mod.py",
    ]
    assert result.entries == 6
    assert result.truncated is False


def test_empty_directory_is_success_not_error(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    result = Workspace(tmp_path).list_files("empty")
    assert result.content == ""
    assert result.entries == 0
    assert result.truncated is False


def test_list_missing_path_and_file_have_different_errors(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError) as missing:
        workspace.list_files("missing")
    with pytest.raises(WorkspaceError) as not_directory:
        workspace.list_files("a.txt")

    assert error_kind(missing) == "not_found"
    assert error_kind(not_directory) == "not_a_directory"


def test_list_limit_and_character_budget_are_explicit(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")

    limited = Workspace(tmp_path).list_files(limit=1)
    assert limited.content == "a.txt"
    assert limited.entries == 1
    assert limited.truncated is True

    exact = Workspace(tmp_path).list_files(limit=2)
    assert exact.entries == 2
    assert exact.truncated is False

    chars = Workspace(tmp_path, max_content_chars=5).list_files()
    assert chars.content == "a.txt"
    assert chars.entries == 1
    assert chars.truncated is True


def test_list_does_not_follow_or_report_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    make_symlink(root / "linked", outside, directory=True)

    result = Workspace(root).list_files()
    assert result.content == ""
    assert result.entries == 0
    assert result.truncated is False


def test_read_file_decodes_utf8_bom_and_numbers_lines(tmp_path: Path) -> None:
    (tmp_path / "utf8.txt").write_bytes("第一行\nsecond\n".encode("utf-8-sig"))
    page = Workspace(tmp_path).read_file("utf8.txt")

    assert page.content == "1\t第一行\n2\tsecond"
    assert page.start_line == 1
    assert page.end_line == 2
    assert page.total_lines == 2
    assert page.truncated is False
    assert page.next_start_line is None


def test_read_empty_file_is_success(tmp_path: Path) -> None:
    (tmp_path / "empty.txt").write_bytes(b"")
    page = Workspace(tmp_path).read_file("empty.txt")
    assert page.content == ""
    assert page.start_line == 1
    assert page.end_line == 0
    assert page.total_lines == 0
    assert page.truncated is False


def test_read_range_and_beyond_eof_are_deterministic(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one\ntwo\nthree", encoding="utf-8")
    workspace = Workspace(tmp_path)

    page = workspace.read_file("a.txt", start_line=2, line_count=1)
    assert page.content == "2\ttwo"
    assert page.end_line == 2
    assert page.truncated is True
    assert page.next_start_line == 3

    beyond = workspace.read_file("a.txt", start_line=9)
    assert beyond.content == ""
    assert beyond.start_line == 9
    assert beyond.end_line == 8
    assert beyond.total_lines == 3
    assert beyond.truncated is False
    assert beyond.next_start_line is None


def test_read_rejects_large_and_non_utf8_files(tmp_path: Path) -> None:
    (tmp_path / "large.txt").write_bytes(b"12345")
    (tmp_path / "binary.bin").write_bytes(b"\xff\xfe\x00")
    workspace = Workspace(tmp_path, max_file_bytes=4)

    with pytest.raises(WorkspaceError) as large:
        workspace.read_file("large.txt")
    with pytest.raises(WorkspaceError) as encoding:
        workspace.read_file("binary.bin")

    assert error_kind(large) == "file_too_large"
    assert error_kind(encoding) == "invalid_encoding"


def test_read_content_budget_sets_truncation_and_next_line(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("12345\n12345", encoding="utf-8")
    page = Workspace(tmp_path, max_content_chars=8).read_file("a.txt")

    assert page.content == "1\t12345"
    assert page.end_line == 1
    assert page.total_lines == 2
    assert page.truncated is True
    assert page.next_start_line == 2


def test_read_missing_and_directory_errors_differ(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    with pytest.raises(WorkspaceError) as missing:
        workspace.read_file("missing.txt")
    with pytest.raises(WorkspaceError) as directory:
        workspace.read_file(".")

    assert error_kind(missing) == "not_found"
    assert error_kind(directory) == "not_a_file"


def test_search_returns_root_relative_paths_and_line_numbers(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("alpha\nbeta alpha\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("beta\n", encoding="utf-8")

    result = Workspace(tmp_path).search_text("alpha", "src")

    assert result.content.splitlines() == [
        "src/a.py:1:alpha",
        "src/a.py:2:beta alpha",
    ]
    assert result.matches == 2
    assert result.files_searched == 2
    assert result.skipped_files == 0
    assert result.truncated is False


def test_search_no_matches_is_success(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    result = Workspace(tmp_path).search_text("missing")
    assert result.content == ""
    assert result.matches == 0
    assert result.files_searched == 1
    assert result.truncated is False


def test_search_reports_skipped_large_and_non_utf8_files(tmp_path: Path) -> None:
    (tmp_path / "large.txt").write_bytes(b"123456")
    (tmp_path / "binary.bin").write_bytes(b"\xff")
    (tmp_path / "ok.txt").write_text("alpha", encoding="utf-8")

    result = Workspace(tmp_path, max_file_bytes=5).search_text("alpha")

    assert result.content == "ok.txt:1:alpha"
    assert result.matches == 1
    assert result.files_searched == 1
    assert result.skipped_files == 2


def test_search_match_limit_requires_one_extra_match(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hit\nhit", encoding="utf-8")

    limited = Workspace(tmp_path).search_text("hit", max_results=1)
    assert limited.matches == 1
    assert limited.truncated is True

    exact = Workspace(tmp_path).search_text("hit", max_results=2)
    assert exact.matches == 2
    assert exact.truncated is False


def test_search_candidate_file_budget_is_explicit(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("none", encoding="utf-8")
    (tmp_path / "b.txt").write_text("hit", encoding="utf-8")

    result = Workspace(tmp_path, max_search_files=1).search_text("hit")
    assert result.matches == 0
    assert result.files_searched == 1
    assert result.truncated is True


def test_search_character_budget_is_explicit(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hit-12345\nhit-67890", encoding="utf-8")
    result = Workspace(tmp_path, max_content_chars=17).search_text("hit")

    assert result.content == "a.txt:1:hit-12345"
    assert result.matches == 1
    assert result.truncated is True


def test_write_creates_exact_utf8_content_without_creating_parents(
    tmp_path: Path,
) -> None:
    workspace = Workspace(tmp_path)

    created = workspace.write_file("notes.txt", "第一行\nsecond")
    empty = workspace.write_file("empty.txt", "")

    assert isinstance(created, FileWriteResult)
    assert created.path == "notes.txt"
    assert created.operation == "created"
    assert created.bytes_written == len("第一行\nsecond".encode())
    assert (tmp_path / "notes.txt").read_bytes() == "第一行\nsecond".encode()
    assert empty.bytes_written == 0
    assert (tmp_path / "empty.txt").read_bytes() == b""


def test_write_rejects_missing_or_non_directory_parent(tmp_path: Path) -> None:
    (tmp_path / "plain.txt").write_text("x", encoding="utf-8")
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError) as missing:
        workspace.write_file("missing/a.txt", "x")
    with pytest.raises(WorkspaceError) as not_directory:
        workspace.write_file("plain.txt/a.txt", "x")

    assert error_kind(missing) == "parent_not_found"
    assert error_kind(not_directory) == "not_a_directory"
    assert not (tmp_path / "missing").exists()


def test_existing_file_requires_explicit_overwrite_and_full_read(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    target.write_text("old", encoding="utf-8")
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError) as overwrite:
        workspace.write_file("a.txt", "new")
    with pytest.raises(WorkspaceError) as unread:
        workspace.write_file("a.txt", "new", overwrite=True)

    assert error_kind(overwrite) == "overwrite_required"
    assert error_kind(unread) == "read_required"
    assert target.read_bytes() == b"old"


def test_write_rejects_directory_target_and_large_content(tmp_path: Path) -> None:
    (tmp_path / "directory").mkdir()
    workspace = Workspace(tmp_path, max_file_bytes=4)

    with pytest.raises(WorkspaceError) as directory:
        workspace.write_file("directory", "x")
    with pytest.raises(WorkspaceError) as large:
        workspace.write_file("large.txt", "12345")

    assert error_kind(directory) == "not_a_file"
    assert error_kind(large) == "file_too_large"
    assert not (tmp_path / "large.txt").exists()


def test_overwrite_requires_complete_current_read_in_same_workspace(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    target.write_text("one\ntwo\nthree", encoding="utf-8")
    original = target.read_bytes()
    workspace = Workspace(tmp_path, max_content_chars=8)

    page = workspace.read_file("a.txt")
    assert page.truncated is True
    with pytest.raises(WorkspaceError) as partial:
        workspace.write_file("a.txt", "new", overwrite=True)
    assert error_kind(partial) == "read_required"
    assert target.read_bytes() == original

    tail_workspace = Workspace(tmp_path)
    tail_workspace.read_file("a.txt", start_line=2)
    with pytest.raises(WorkspaceError) as tail:
        tail_workspace.write_file("a.txt", "new", overwrite=True)
    assert error_kind(tail) == "read_required"
    assert target.read_bytes() == original

    full_workspace = Workspace(tmp_path)
    other_workspace = Workspace(tmp_path)
    full_workspace.read_file("a.txt")
    with pytest.raises(WorkspaceError) as other_instance:
        other_workspace.write_file("a.txt", "new", overwrite=True)
    assert error_kind(other_instance) == "read_required"
    assert target.read_bytes() == original

    target.write_text("external", encoding="utf-8")
    with pytest.raises(WorkspaceError) as changed:
        full_workspace.write_file("a.txt", "new", overwrite=True)
    assert error_kind(changed) == "file_changed"
    assert target.read_bytes() == b"external"

    full_workspace.read_file("a.txt")
    result = full_workspace.write_file("a.txt", "new", overwrite=True)
    assert result.operation == "overwritten"
    with pytest.raises(WorkspaceError) as stale_success:
        full_workspace.write_file("a.txt", "again", overwrite=True)
    assert error_kind(stale_success) == "read_required"
    assert target.read_bytes() == b"new"


def test_search_does_not_authorize_overwrite(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("needle", encoding="utf-8")
    workspace = Workspace(tmp_path)
    workspace.search_text("needle", "a.txt")

    with pytest.raises(WorkspaceError) as caught:
        workspace.write_file("a.txt", "new", overwrite=True)
    assert error_kind(caught) == "read_required"
    assert target.read_bytes() == b"needle"


@pytest.mark.parametrize(
    "path",
    [
        ".git/config",
        "nested/.git/HEAD",
        ".env",
        ".env.local",
        "id_ed25519",
        "certs/server.pem",
        "keys/prod.KEY",
    ],
)
def test_sensitive_write_targets_are_rejected_without_creating_files(
    tmp_path: Path,
    path: str,
) -> None:
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError) as caught:
        workspace.write_file(path, "do-not-write")
    assert error_kind(caught) == "protected_path"
    assert not target.exists()


def test_env_example_is_explicitly_writable(tmp_path: Path) -> None:
    result = Workspace(tmp_path).write_file(".env.example", "OPENAI_API_KEY=\n")
    assert result.operation == "created"
    assert (tmp_path / ".env.example").read_text(encoding="utf-8") == (
        "OPENAI_API_KEY=\n"
    )


def test_write_through_internal_symlink_preserves_link(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    target = root / "target.txt"
    target.write_text("old", encoding="utf-8")
    link = root / "alias.txt"
    make_symlink(link, target)
    workspace = Workspace(root)
    workspace.read_file("alias.txt")

    result = workspace.write_file("alias.txt", "new", overwrite=True)

    assert result.path == "target.txt"
    assert target.read_bytes() == b"new"
    assert link.is_symlink()


def test_write_through_external_symlink_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    make_symlink(root / "alias.txt", outside)

    with pytest.raises(WorkspaceError) as caught:
        Workspace(root).write_file("alias.txt", "new", overwrite=True)

    assert error_kind(caught) == "path_escape"
    assert outside.read_bytes() == b"secret"


def test_edit_replaces_one_exact_unique_match(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    target.write_text("def value():\n    return 1\n", encoding="utf-8")
    workspace = Workspace(tmp_path)
    workspace.read_file("sample.py")

    result = workspace.edit_file("sample.py", "return 1", "return 2")

    assert isinstance(result, FileEditResult)
    assert result.path == "sample.py"
    assert result.replacements == 1
    assert result.bytes_written == target.stat().st_size
    assert target.read_text(encoding="utf-8") == "def value():\n    return 2\n"


def test_edit_requires_read_and_rejects_invalid_or_missing_matches(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    original = b"alpha beta alpha"
    target.write_bytes(original)
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError) as unread:
        workspace.edit_file("a.txt", "alpha", "x")
    assert error_kind(unread) == "read_required"
    assert target.read_bytes() == original

    workspace.read_file("a.txt")
    cases = [
        ("", "x", "invalid_edit"),
        ("alpha", "alpha", "invalid_edit"),
        ("missing", "x", "match_not_found"),
        ("alpha", "x", "match_not_unique"),
    ]
    for old_text, new_text, kind in cases:
        with pytest.raises(WorkspaceError) as caught:
            workspace.edit_file("a.txt", old_text, new_text)
        assert error_kind(caught) == kind
        assert target.read_bytes() == original


def test_overlapping_matches_are_not_mistaken_for_unique(tmp_path: Path) -> None:
    target = tmp_path / "overlap.txt"
    target.write_text("aaa", encoding="utf-8")
    workspace = Workspace(tmp_path)
    workspace.read_file("overlap.txt")

    with pytest.raises(WorkspaceError) as caught:
        workspace.edit_file("overlap.txt", "aa", "b")
    assert error_kind(caught) == "match_not_unique"
    assert target.read_bytes() == b"aaa"


def test_edit_rejects_file_changed_after_read(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("old", encoding="utf-8")
    workspace = Workspace(tmp_path)
    workspace.read_file("a.txt")
    target.write_text("external", encoding="utf-8")

    with pytest.raises(WorkspaceError) as caught:
        workspace.edit_file("a.txt", "old", "new")

    assert error_kind(caught) == "file_changed"
    assert target.read_bytes() == b"external"


def test_edit_preserves_bom_and_untouched_crlf_bytes(tmp_path: Path) -> None:
    target = tmp_path / "windows.txt"
    original = codecs.BOM_UTF8 + b"one\r\ntwo\r\n"
    target.write_bytes(original)
    workspace = Workspace(tmp_path)
    workspace.read_file("windows.txt")

    with pytest.raises(WorkspaceError) as wrong_newline:
        workspace.edit_file("windows.txt", "one\ntwo", "one\nchanged")
    assert error_kind(wrong_newline) == "match_not_found"
    assert target.read_bytes() == original

    workspace.edit_file("windows.txt", "two", "changed")
    assert target.read_bytes() == codecs.BOM_UTF8 + b"one\r\nchanged\r\n"


def test_edit_rejects_oversized_result_and_requires_reread_after_success(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.txt"
    target.write_text("ab", encoding="utf-8")
    workspace = Workspace(tmp_path, max_file_bytes=3)
    workspace.read_file("a.txt")

    with pytest.raises(WorkspaceError) as large:
        workspace.edit_file("a.txt", "ab", "abcd")
    assert error_kind(large) == "file_too_large"
    assert target.read_bytes() == b"ab"

    workspace.edit_file("a.txt", "ab", "abc")
    with pytest.raises(WorkspaceError) as unread:
        workspace.edit_file("a.txt", "abc", "ab")
    assert error_kind(unread) == "read_required"
    assert target.read_bytes() == b"abc"


def test_edit_rejects_existing_sensitive_file_without_changing_bytes(
    tmp_path: Path,
) -> None:
    target = tmp_path / ".env"
    target.write_bytes(b"EXAMPLE=value")
    workspace = Workspace(tmp_path)
    workspace.read_file(".env")

    with pytest.raises(WorkspaceError) as caught:
        workspace.edit_file(".env", "value", "changed")

    assert error_kind(caught) == "protected_path"
    assert target.read_bytes() == b"EXAMPLE=value"


def temporary_siblings(root: Path, name: str) -> list[Path]:
    return sorted(root.glob(f".{name}.*.tmp"))


def test_replace_failure_preserves_existing_file_and_cleans_temp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"old")
    workspace = Workspace(tmp_path)
    workspace.read_file("a.txt")
    replace_calls = 0

    def fail_replace(source: Path, destination: Path) -> None:
        nonlocal replace_calls
        replace_calls += 1
        raise OSError("injected replace failure")

    monkeypatch.setattr("coding_agent.workspace.os.replace", fail_replace)
    with pytest.raises(WorkspaceError) as caught:
        workspace.write_file("a.txt", "new", overwrite=True)

    assert error_kind(caught) == "write_failed"
    assert replace_calls == 1
    assert target.read_bytes() == b"old"
    assert temporary_siblings(tmp_path, "a.txt") == []


def test_replace_failure_does_not_leave_partial_new_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_replace(source: Path, destination: Path) -> None:
        raise OSError("no replace")

    monkeypatch.setattr("coding_agent.workspace.os.replace", fail_replace)
    with pytest.raises(WorkspaceError) as caught:
        Workspace(tmp_path).edit_file("missing.txt", "a", "b")
    assert error_kind(caught) == "not_found"

    with pytest.raises(WorkspaceError) as write_caught:
        Workspace(tmp_path).write_file("new.txt", "complete content")
    assert error_kind(write_caught) == "write_failed"
    assert not (tmp_path / "new.txt").exists()
    assert temporary_siblings(tmp_path, "new.txt") == []
