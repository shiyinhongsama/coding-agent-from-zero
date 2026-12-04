from __future__ import annotations

import os
import sys
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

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
    decode_message,
    encode_message,
    event_from_record,
    event_to_payload,
    record_from_json,
    record_to_json,
)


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
        messages: tuple[Message, ...] = (),
    ) -> None:
        self.session_id = session_id
        self.workspace = workspace
        self.path = path
        self._id_factory = id_factory
        self._clock = clock
        self._lock = lock
        self._records = list(records)
        self._messages = list(messages)
        self._parent_id = records[-1].event_id if records else None
        self._closed = False

    @property
    def messages(self) -> tuple[Message, ...]:
        return tuple(self._messages)

    @property
    def records(self) -> tuple[SessionRecord, ...]:
        return tuple(self._records)

    def _record(
        self,
        *,
        kind: str,
        payload: dict[str, object],
        run_id: str,
        turn_id: str,
    ) -> SessionRecord:
        if self._closed:
            raise SessionError("会话 Writer 已关闭")
        return SessionRecord(
            format_version=FORMAT_VERSION,
            session_id=self.session_id,
            event_id=self._id_factory(),
            parent_id=self._parent_id,
            run_id=run_id,
            turn_id=turn_id,
            timestamp=self._clock().astimezone(UTC).isoformat(),
            kind=kind,
            payload=payload,
        )

    def _append(self, record: SessionRecord) -> None:
        if self._closed:
            raise SessionError("会话 Writer 已关闭")
        line = record_to_json(record) + "\n"
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
        self._records.append(record)
        self._parent_id = record.event_id

    def append_message(self, message: Message, *, run_id: str, turn_id: str) -> None:
        if message.role == "system":
            raise ValueError("system 消息不持久化")
        record = self._record(
            kind="message",
            payload=encode_message(message),
            run_id=run_id,
            turn_id=turn_id,
        )
        self._append(record)
        self._messages.append(decode_message(encode_message(message)))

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

    def _load(
        self, path: Path
    ) -> tuple[tuple[SessionRecord, ...], tuple[Message, ...]]:
        with path.open(encoding="utf-8") as stream:
            records = tuple(record_from_json(line) for line in stream if line.strip())
        if not records or records[0].kind != "session_header":
            raise SessionFormatError("会话首行必须是版本头")
        header = records[0]
        if header.parent_id is not None:
            raise SessionFormatError("版本头 parent_id 必须为 null")
        if header.run_id is not None or header.turn_id is not None:
            raise SessionFormatError("版本头不能包含 run_id 或 turn_id")
        workspace = header.payload.get("workspace")
        if not isinstance(workspace, str) or not workspace.strip():
            raise SessionFormatError("会话版本头缺少 workspace")

        session_id = header.session_id
        seen: set[str] = set()
        previous_id: str | None = None
        messages: list[Message] = []
        active_run: str | None = None
        last_terminal: str | None = None
        for index, record in enumerate(records):
            if record.session_id != session_id or record.event_id in seen:
                raise SessionFormatError("会话 ID 不一致或 event_id 重复")
            if record.parent_id != previous_id:
                raise SessionFormatError("会话 parent_id 线性链断裂")
            if index and (not record.run_id or not record.turn_id):
                raise SessionFormatError("非版本头必须包含 run_id 和 turn_id")
            seen.add(record.event_id)
            previous_id = record.event_id
            if index == 0:
                continue
            if record.kind == "message":
                messages.append(decode_message(record.payload))
                continue

            event = event_from_record(record)
            if isinstance(event, RunStarted):
                if active_run is not None:
                    raise SessionFormatError("会话包含嵌套 Run")
                active_run = event.run_id
            elif isinstance(event, RunCompleted | RunFailed | RunCancelled):
                if active_run != event.run_id:
                    raise SessionFormatError("运行终态与活动 Run 不匹配")
                active_run = None
                last_terminal = record.kind

        if active_run is not None:
            raise SessionRecoveryError("会话包含未完成的 Run")
        if last_terminal in {"run_failed", "run_cancelled"}:
            raise SessionRecoveryError("本章只自动恢复最后正常完成的会话")
        return records, tuple(messages)

    def resume_latest(self, workspace: Path) -> SessionWriter:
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
            records, messages = self._load(path)
        except BaseException:
            lock.release()
            raise
        return SessionWriter(
            session_id=session_id,
            workspace=resolved_workspace,
            path=path,
            id_factory=self._id_factory,
            clock=self._clock,
            lock=lock,
            records=records,
            messages=messages,
        )
