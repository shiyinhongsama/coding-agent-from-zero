from __future__ import annotations

import os
import sys
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from coding_agent.errors import (
    SessionError,
    SessionFormatError,
    SessionLockError,
    SessionNotFoundError,
    SessionRecoveryError,
)
from coding_agent.events import (
    AgentEvent,
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunStarted,
)
from coding_agent.messages import Message
from coding_agent.session_records import (
    FORMAT_VERSION,
    SessionRecord,
    encode_message,
    event_from_record,
    event_to_payload,
    record_from_json,
    record_to_json,
)
from coding_agent.session_tree import SessionTree


def _new_id() -> str:
    return uuid.uuid4().hex


def _utc_now() -> datetime:
    return datetime.now(UTC)


def user_data_dir(
    *,
    environ: Mapping[str, str] | None = None,
    platform: str | None = None,
    home: Path | None = None,
) -> Path:
    env = os.environ if environ is None else environ
    system = sys.platform if platform is None else platform
    home_dir = Path.home() if home is None else home
    override = env.get("CODING_AGENT_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if system == "win32":
        base = (
            Path(env["LOCALAPPDATA"])
            if env.get("LOCALAPPDATA")
            else home_dir / "AppData" / "Local"
        )
    elif system == "darwin":
        base = home_dir / "Library" / "Application Support"
    else:
        base = (
            Path(env["XDG_DATA_HOME"])
            if env.get("XDG_DATA_HOME")
            else home_dir / ".local" / "share"
        )
    return base / "coding-agent"


class SessionSink(Protocol):
    @property
    def messages(self) -> tuple[Message, ...]: ...

    def append_message(
        self, message: Message, *, run_id: str, turn_id: str
    ) -> None: ...

    def append_event(self, event: AgentEvent) -> None: ...


class _SessionLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._acquired = False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.path.open("x", encoding="utf-8") as stream:
                stream.write(f"pid={os.getpid()}\n")
        except FileExistsError as exc:
            raise SessionLockError(f"会话已有写入者或遗留锁: {self.path}") from exc
        except BaseException:
            self.path.unlink(missing_ok=True)
            raise
        self._acquired = True

    def release(self) -> None:
        if not self._acquired:
            return
        self._acquired = False
        self.path.unlink(missing_ok=True)


class SessionWriter(SessionSink):
    def __init__(
        self,
        *,
        session_id: str,
        workspace: Path,
        path: Path,
        id_factory: Callable[[], str],
        clock: Callable[[], datetime],
        lock: _SessionLock,
        records: tuple[SessionRecord, ...] = (),
        tree: SessionTree | None = None,
    ) -> None:
        self.session_id = session_id
        self.workspace = workspace
        self.path = path
        self._id_factory = id_factory
        self._clock = clock
        self._lock = lock
        self._records = list(records)
        self._tree = SessionTree(records) if tree is None else tree
        self._closed = False

    @property
    def active_event_id(self) -> str:
        return self._tree.active_event_id

    @property
    def messages(self) -> tuple[Message, ...]:
        return self._tree.messages

    @property
    def records(self) -> tuple[SessionRecord, ...]:
        return tuple(self._records)

    def _record(
        self,
        *,
        kind: str,
        payload: dict[str, object],
        run_id: str | None,
        turn_id: str | None,
    ) -> SessionRecord:
        if self._closed:
            raise SessionError("会话 Writer 已关闭")
        return SessionRecord(
            format_version=FORMAT_VERSION,
            session_id=self.session_id,
            event_id=self._id_factory(),
            parent_id=self.active_event_id,
            run_id=run_id,
            turn_id=turn_id,
            timestamp=self._clock().astimezone(UTC).isoformat(),
            kind=kind,
            payload=payload,
        )

    def _append(self, record: SessionRecord) -> None:
        if self._closed:
            raise SessionError("会话 Writer 已关闭")
        self._tree.validate_append(record)
        line = record_to_json(record) + "\n"
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
        self._tree.commit(record)
        self._records.append(record)

    def append_message(self, message: Message, *, run_id: str, turn_id: str) -> None:
        if message.role == "system":
            raise ValueError("system 消息不持久化")
        self._append(
            self._record(
                kind="message",
                payload=encode_message(message),
                run_id=run_id,
                turn_id=turn_id,
            )
        )

    def append_event(self, event: AgentEvent) -> None:
        kind, payload = event_to_payload(event)
        self._append(
            self._record(
                kind=kind,
                payload=payload,
                run_id=event.run_id,
                turn_id=event.turn_id,
            )
        )

    def select(self, event_id: str, *, reason: Literal["fork", "switch"]) -> None:
        if reason == "fork":
            self._tree.require_fork_target(event_id)
        else:
            self._tree.require_switch_target(event_id)
        self._append(
            self._record(
                kind="branch_selected",
                payload={"target_event_id": event_id, "reason": reason},
                run_id=None,
                turn_id=None,
            )
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._lock.release()

    def __enter__(self) -> SessionWriter:
        return self

    def __exit__(self, *exception: object) -> None:
        self.close()


class JsonlSessionStore:
    def __init__(
        self,
        data_dir: Path,
        *,
        id_factory: Callable[[], str] = _new_id,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.data_dir = data_dir.expanduser().resolve()
        self.sessions_dir = self.data_dir / "sessions"
        self._id_factory = id_factory
        self._clock = clock

    def create(self, workspace: Path) -> SessionWriter:
        resolved_workspace = workspace.expanduser().resolve()
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        session_id = self._id_factory()
        path = self.sessions_dir / f"{session_id}.jsonl"
        lock = _SessionLock(Path(f"{path}.lock"))
        lock.acquire()
        writer = SessionWriter(
            session_id=session_id,
            workspace=resolved_workspace,
            path=path,
            id_factory=self._id_factory,
            clock=self._clock,
            lock=lock,
        )
        try:
            with path.open("x", encoding="utf-8", newline="\n"):
                pass
            writer._append(
                SessionRecord(
                    format_version=FORMAT_VERSION,
                    session_id=session_id,
                    event_id=self._id_factory(),
                    parent_id=None,
                    run_id=None,
                    turn_id=None,
                    timestamp=self._clock().astimezone(UTC).isoformat(),
                    kind="session_header",
                    payload={"workspace": str(resolved_workspace)},
                )
            )
        except BaseException:
            writer.close()
            raise
        return writer

    def _read_header(self, path: Path) -> SessionRecord:
        try:
            with path.open(encoding="utf-8") as stream:
                line = stream.readline()
            header = record_from_json(line)
        except (OSError, UnicodeError, SessionFormatError) as exc:
            raise SessionFormatError(f"无法读取会话版本头 {path}: {exc}") from exc
        if header.kind != "session_header" or header.parent_id is not None:
            raise SessionFormatError(f"会话首行必须是版本头: {path}")
        workspace = header.payload.get("workspace")
        if not isinstance(workspace, str) or not workspace.strip():
            raise SessionFormatError(f"会话版本头缺少 workspace: {path}")
        return header

    def _load(self, path: Path) -> tuple[tuple[SessionRecord, ...], SessionTree]:
        with path.open(encoding="utf-8") as stream:
            records = tuple(record_from_json(line) for line in stream if line.strip())
        if not records or records[0].kind != "session_header":
            raise SessionFormatError("会话首行必须是版本头")
        header = records[0]
        workspace = header.payload.get("workspace")
        if not isinstance(workspace, str) or not workspace.strip():
            raise SessionFormatError("会话版本头缺少 workspace")

        tree = SessionTree()
        for index, record in enumerate(records):
            if index and record.kind not in {
                "message",
                "branch_selected",
                "session_header",
            }:
                event_from_record(record)
            tree.validate_append(record)
            tree.commit(record)
        return records, tree

    @staticmethod
    def _validate_resumable(tree: SessionTree) -> None:
        active_run: str | None = None
        last_terminal: str | None = None
        run_reset_index = tree.run_reset_index
        for index, record in enumerate(tree.active_path):
            if record.kind == "message":
                continue
            event = event_from_record(record)
            if isinstance(event, RunStarted):
                starts_after_selection = (
                    run_reset_index is not None and index >= run_reset_index
                )
                if active_run is not None and not starts_after_selection:
                    raise SessionFormatError("会话包含嵌套 Run")
                active_run = event.run_id
                if starts_after_selection:
                    run_reset_index = None
            elif isinstance(event, RunCompleted | RunFailed | RunCancelled):
                if active_run != event.run_id:
                    raise SessionFormatError("运行终态与活动 Run 不匹配")
                active_run = None
                last_terminal = record.kind

        if active_run is not None:
            raise SessionRecoveryError("会话包含未完成的 Run")
        if last_terminal in {"run_failed", "run_cancelled"}:
            raise SessionRecoveryError("本章只自动恢复最后正常完成的会话")

    def _open_latest(
        self, workspace: Path, *, require_resumable: bool
    ) -> SessionWriter:
        resolved_workspace = workspace.expanduser().resolve()
        candidates: list[tuple[int, str, Path]] = []
        for path in self.sessions_dir.glob("*.jsonl"):
            if not path.is_file():
                continue
            header = self._read_header(path)
            if Path(header.payload["workspace"]).resolve() != resolved_workspace:
                continue
            candidates.append((path.stat().st_mtime_ns, header.session_id, path))
        if not candidates:
            raise SessionNotFoundError("当前工作区没有可恢复会话")

        _, session_id, path = max(candidates, key=lambda item: (item[0], item[1]))
        lock = _SessionLock(Path(f"{path}.lock"))
        lock.acquire()
        try:
            records, tree = self._load(path)
            if require_resumable:
                self._validate_resumable(tree)
            writer = SessionWriter(
                session_id=session_id,
                workspace=resolved_workspace,
                path=path,
                id_factory=self._id_factory,
                clock=self._clock,
                lock=lock,
                records=records,
                tree=tree,
            )
        except BaseException:
            lock.release()
            raise
        return writer

    def resume_latest(self, workspace: Path) -> SessionWriter:
        return self._open_latest(workspace, require_resumable=True)

    def _select_latest(
        self,
        workspace: Path,
        event_id: str,
        *,
        reason: Literal["fork", "switch"],
    ) -> SessionWriter:
        target_id = event_id.strip()
        if not target_id:
            raise SessionNotFoundError("会话内容节点不能为空")
        writer = self._open_latest(workspace, require_resumable=False)
        try:
            writer.select(target_id, reason=reason)
        except BaseException:
            writer.close()
            raise
        return writer

    def fork_latest(self, workspace: Path, event_id: str) -> SessionWriter:
        return self._select_latest(workspace, event_id, reason="fork")

    def switch_latest(self, workspace: Path, event_id: str) -> SessionWriter:
        return self._select_latest(workspace, event_id, reason="switch")
