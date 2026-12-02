from pathlib import Path

import pytest

from coding_agent.workspace import DirectoryListing, Workspace, WorkspaceError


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
