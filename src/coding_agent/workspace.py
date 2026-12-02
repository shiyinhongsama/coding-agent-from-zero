import codecs
import hashlib
import os
import shutil
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath


@dataclass(frozen=True, slots=True)
class DirectoryListing:
    path: str
    content: str
    entries: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class FilePage:
    path: str
    content: str
    start_line: int
    end_line: int
    total_lines: int
    truncated: bool
    next_start_line: int | None


@dataclass(frozen=True, slots=True)
class SearchResult:
    path: str
    query: str
    content: str
    matches: int
    files_searched: int
    skipped_files: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class FileWriteResult:
    path: str
    operation: str
    bytes_written: int


@dataclass(frozen=True, slots=True)
class FileEditResult:
    path: str
    replacements: int
    bytes_written: int


@dataclass(frozen=True, slots=True)
class _FileSnapshot:
    data: bytes
    text: str
    had_bom: bool
    digest: bytes


class WorkspaceError(Exception):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class Workspace:
    def __init__(
        self,
        root: Path,
        *,
        max_file_bytes: int = 256 * 1024,
        max_content_chars: int = 12000,
        max_search_files: int = 1000,
    ) -> None:
        resolved = root.expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"工作区不存在或不是目录: {resolved}")
        if min(max_file_bytes, max_content_chars, max_search_files) <= 0:
            raise ValueError("Workspace 限制必须大于 0")
        self._root = resolved
        self._max_file_bytes = max_file_bytes
        self._max_content_chars = max_content_chars
        self._max_search_files = max_search_files
        self._read_digests: dict[Path, bytes] = {}

    def resolve(self, path: str) -> Path:
        if not path.strip() or "\0" in path:
            raise WorkspaceError("invalid_path", "路径不能为空或包含 NUL")
        windows = PureWindowsPath(path)
        if windows.drive or windows.root or PurePosixPath(path).is_absolute():
            raise WorkspaceError("path_escape", f"只允许 Workspace 相对路径: {path}")
        try:
            candidate = (self._root / Path(path)).resolve()
            candidate.relative_to(self._root)
        except ValueError as exc:
            raise WorkspaceError("path_escape", f"路径逃逸 Workspace: {path}") from exc
        except (OSError, RuntimeError) as exc:
            raise WorkspaceError("invalid_path", f"无法解析路径: {path}") from exc
        return candidate

    def list_files(self, path: str = ".", *, limit: int = 200) -> DirectoryListing:
        if not 1 <= limit <= 500:
            raise ValueError("limit 必须在 1 到 500 之间")
        directory = self.resolve(path)
        if not directory.exists():
            raise WorkspaceError("not_found", f"路径不存在: {path}")
        if not directory.is_dir():
            raise WorkspaceError("not_a_directory", f"不是目录: {path}")
        try:
            content, count, truncated = self._bounded_lines(
                self._walk_entries(directory), limit=limit
            )
        except OSError as exc:
            raise WorkspaceError("read_failed", f"无法列出目录: {path}") from exc
        return DirectoryListing(self._relative(directory), content, count, truncated)

    def read_file(
        self,
        path: str,
        *,
        start_line: int = 1,
        line_count: int = 200,
    ) -> FilePage:
        if start_line < 1:
            raise ValueError("start_line 必须大于等于 1")
        if not 1 <= line_count <= 2000:
            raise ValueError("line_count 必须在 1 到 2000 之间")
        file_path = self.resolve(path)
        snapshot = self._read_snapshot(file_path)
        lines = snapshot.text.splitlines()
        numbered = (
            f"{line_number}\t{line}"
            for line_number, line in enumerate(
                lines[start_line - 1 :], start=start_line
            )
        )
        content, returned, truncated = self._bounded_lines(numbered, limit=line_count)
        end_line = start_line + returned - 1
        next_start_line = end_line + 1 if truncated and end_line < len(lines) else None
        page = FilePage(
            path=self._relative(file_path),
            content=content,
            start_line=start_line,
            end_line=end_line,
            total_lines=len(lines),
            truncated=truncated,
            next_start_line=next_start_line,
        )
        if page.start_line == 1 and not page.truncated:
            self._read_digests[file_path] = snapshot.digest
        return page

    def write_file(
        self,
        path: str,
        content: str,
        *,
        overwrite: bool = False,
    ) -> FileWriteResult:
        target = self.resolve(path)
        self._assert_mutable_path(target)
        existed = target.exists()
        if existed:
            if not target.is_file():
                raise WorkspaceError(
                    "not_a_file", f"不是文件: {self._relative(target)}"
                )
            if not overwrite:
                raise WorkspaceError(
                    "overwrite_required",
                    f"覆盖已有文件必须显式设置 overwrite=true: {path}",
                )
            self._assert_current_read(target, self._read_snapshot(target))
        else:
            if not target.parent.exists():
                raise WorkspaceError("parent_not_found", f"父目录不存在: {path}")
            if not target.parent.is_dir():
                raise WorkspaceError("not_a_directory", f"父路径不是目录: {path}")

        data = content.encode("utf-8")
        if len(data) > self._max_file_bytes:
            raise WorkspaceError(
                "file_too_large", f"写入内容超过 {self._max_file_bytes} 字节"
            )
        self._atomic_write(target, data)
        self._read_digests.pop(target, None)
        return FileWriteResult(
            path=self._relative(target),
            operation="overwritten" if existed else "created",
            bytes_written=len(data),
        )

    def edit_file(
        self,
        path: str,
        old_text: str,
        new_text: str,
    ) -> FileEditResult:
        if not old_text:
            raise WorkspaceError("invalid_edit", "old_text 不能为空")
        if old_text == new_text:
            raise WorkspaceError("invalid_edit", "old_text 与 new_text 不能相同")

        target = self.resolve(path)
        self._assert_mutable_path(target)
        snapshot = self._read_snapshot(target)
        self._assert_current_read(target, snapshot)

        first = snapshot.text.find(old_text)
        if first < 0:
            raise WorkspaceError("match_not_found", f"找不到精确 old_text: {path}")
        if snapshot.text.find(old_text, first + 1) >= 0:
            raise WorkspaceError(
                "match_not_unique", f"old_text 匹配不唯一，请增加上下文: {path}"
            )

        updated = (
            snapshot.text[:first] + new_text + snapshot.text[first + len(old_text) :]
        )
        encoded = updated.encode("utf-8")
        data = codecs.BOM_UTF8 + encoded if snapshot.had_bom else encoded
        if len(data) > self._max_file_bytes:
            raise WorkspaceError(
                "file_too_large", f"编辑结果超过 {self._max_file_bytes} 字节"
            )

        self._atomic_write(target, data)
        self._read_digests.pop(target, None)
        return FileEditResult(
            path=self._relative(target), replacements=1, bytes_written=len(data)
        )

    def search_text(
        self,
        query: str,
        path: str = ".",
        *,
        max_results: int = 200,
    ) -> SearchResult:
        if not query:
            raise ValueError("query 不能为空")
        if not 1 <= max_results <= 500:
            raise ValueError("max_results 必须在 1 到 500 之间")
        search_path = self.resolve(path)
        if (
            search_path.exists()
            and not search_path.is_dir()
            and not search_path.is_file()
        ):
            raise WorkspaceError("read_failed", f"无法搜索路径: {path}")
        candidates = (
            self._walk_files(search_path)
            if search_path.is_dir()
            else iter((search_path,))
        )
        matches: list[str] = []
        visited = 0
        files_searched = 0
        skipped_files = 0
        truncated = False
        try:
            for file_path in candidates:
                if visited >= self._max_search_files:
                    truncated = True
                    break
                visited += 1
                try:
                    text = self._read_text(file_path)
                except WorkspaceError as exc:
                    if exc.kind not in {"file_too_large", "invalid_encoding"}:
                        raise
                    skipped_files += 1
                    continue
                files_searched += 1
                relative = self._relative(file_path)
                for line_number, line in enumerate(text.splitlines(), start=1):
                    if query not in line:
                        continue
                    if len(matches) >= max_results:
                        truncated = True
                        break
                    matches.append(f"{relative}:{line_number}:{line}")
                if truncated:
                    break
        except OSError as exc:
            raise WorkspaceError("read_failed", f"无法搜索路径: {path}") from exc
        content, returned, content_truncated = self._bounded_lines(
            matches, limit=max_results
        )
        return SearchResult(
            path=self._relative(search_path),
            query=query,
            content=content,
            matches=returned,
            files_searched=files_searched,
            skipped_files=skipped_files,
            truncated=truncated or content_truncated,
        )

    def _assert_mutable_path(self, path: Path) -> None:
        relative = path.relative_to(self._root)
        for part in relative.parts:
            if part.casefold() == ".git":
                raise WorkspaceError(
                    "protected_path", f"禁止修改 Git 控制路径: {relative}"
                )
        name = relative.name.casefold()
        private_names = {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
        private_suffixes = {".pem", ".key", ".p12", ".pfx"}
        is_env = name == ".env" or (name.startswith(".env.") and name != ".env.example")
        if name in private_names or is_env or Path(name).suffix in private_suffixes:
            raise WorkspaceError("protected_path", f"禁止修改敏感文件: {relative}")

    def _assert_current_read(self, path: Path, snapshot: _FileSnapshot) -> None:
        expected = self._read_digests.get(path)
        if expected is None:
            raise WorkspaceError(
                "read_required", f"修改前必须完整读取文件: {self._relative(path)}"
            )
        if snapshot.digest != expected:
            raise WorkspaceError(
                "file_changed",
                f"文件在读取后已变化，请重新读取: {self._relative(path)}",
            )

    def _atomic_write(self, target: Path, data: bytes) -> None:
        temporary: Path | None = None
        failure: OSError | None = None
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
            )
            temporary = Path(temporary_name)
            with os.fdopen(descriptor, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            if target.exists():
                shutil.copymode(target, temporary)
            os.replace(temporary, target)
            temporary = None
        except OSError as exc:
            failure = exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    if failure is None:
                        failure = exc
        if failure is not None:
            raise WorkspaceError(
                "write_failed", f"无法安全写入文件: {self._relative(target)}"
            ) from failure

    def _walk_files(self, directory: Path) -> Iterable[Path]:
        children = sorted(
            directory.iterdir(), key=lambda child: (child.name.casefold(), child.name)
        )
        for child in children:
            if child.is_symlink():
                continue
            if child.is_dir():
                yield from self._walk_files(child)
            elif child.is_file():
                yield child

    def _read_bytes(self, path: Path) -> bytes:
        if not path.exists():
            raise WorkspaceError("not_found", f"路径不存在: {self._relative(path)}")
        if not path.is_file():
            raise WorkspaceError("not_a_file", f"不是文件: {self._relative(path)}")
        try:
            with path.open("rb") as file:
                data = file.read(self._max_file_bytes + 1)
        except FileNotFoundError as exc:
            raise WorkspaceError(
                "not_found", f"路径不存在: {self._relative(path)}"
            ) from exc
        except OSError as exc:
            raise WorkspaceError(
                "read_failed", f"无法读取文件: {self._relative(path)}"
            ) from exc
        if len(data) > self._max_file_bytes:
            raise WorkspaceError(
                "file_too_large",
                f"文件超过 {self._max_file_bytes} 字节: {self._relative(path)}",
            )
        return data

    def _read_snapshot(self, path: Path) -> _FileSnapshot:
        data = self._read_bytes(path)
        try:
            text = data.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError as exc:
            raise WorkspaceError(
                "invalid_encoding", f"文件不是有效 UTF-8: {self._relative(path)}"
            ) from exc
        return _FileSnapshot(
            data=data,
            text=text,
            had_bom=data.startswith(codecs.BOM_UTF8),
            digest=hashlib.sha256(data).digest(),
        )

    def _read_text(self, path: Path) -> str:
        return self._read_snapshot(path).text

    def _walk_entries(self, directory: Path) -> Iterable[str]:
        children = sorted(
            directory.iterdir(), key=lambda child: (child.name.casefold(), child.name)
        )
        for child in children:
            if child.is_symlink():
                continue
            relative = self._relative(child)
            if child.is_dir():
                yield f"{relative}/"
                yield from self._walk_entries(child)
            elif child.is_file():
                yield relative

    def _bounded_lines(
        self, lines: Iterable[str], *, limit: int
    ) -> tuple[str, int, bool]:
        selected: list[str] = []
        char_count = 0
        truncated = False
        for line in lines:
            if len(selected) >= limit:
                truncated = True
                break
            separator = 1 if selected else 0
            available = self._max_content_chars - char_count - separator
            if len(line) > available:
                if available > 0:
                    selected.append(line[:available])
                truncated = True
                break
            selected.append(line)
            char_count += separator + len(line)
        return "\n".join(selected), len(selected), truncated

    def _relative(self, path: Path) -> str:
        return path.relative_to(self._root).as_posix()
