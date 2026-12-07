from __future__ import annotations

import os
import sys
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from coding_agent.context_budget import ModelView
from coding_agent.errors import (
    SessionError,
    SessionFormatError,
    SessionNotFoundError,
    SessionRecoveryError,
)
from coding_agent.events import AgentEvent, RunInterrupted, ToolCallInterrupted
from coding_agent.messages import Message
from coding_agent.recovery import (
    RecoveryReport,
    diagnostic_message,
    inspect_active_run,
    plan_recovery,
)
from coding_agent.session_lock import SessionLock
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

    def model_view(self) -> ModelView: ...

    def append_message(
        self, message: Message, *, run_id: str, turn_id: str
    ) -> None: ...

    def append_event(self, event: AgentEvent) -> None: ...


class SessionWriter(SessionSink):
    def __init__(
        self,
        *,
        session_id: str,
        workspace: Path,
        path: Path,
        id_factory: Callable[[], str],
        clock: Callable[[], datetime],
        lock: SessionLock,
        records: tuple[SessionRecord, ...] = (),
        tree: SessionTree | None = None,
        recovery_report: RecoveryReport | None = None,
    ) -> None:
        self.session_id = session_id
        self.workspace = workspace
        self.path = path
        self._id_factory = id_factory
        self._clock = clock
        self._lock = lock
        self._records = list(records)
        self._tree = SessionTree(records) if tree is None else tree
        self._recovery_report = recovery_report
        self._closed = False

    @property
    def active_event_id(self) -> str:
        return self._tree.active_event_id

    @property
    def messages(self) -> tuple[Message, ...]:
        return self._tree.messages

    def model_view(self) -> ModelView:
        return self._tree.model_view()

    @property
    def records(self) -> tuple[SessionRecord, ...]:
        return tuple(self._records)

    @property
    def recovery_report(self) -> RecoveryReport | None:
        return self._recovery_report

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
        try:
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as exc:
            raise SessionError(f"会话写盘失败: {self.path}") from exc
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
        lock = SessionLock(Path(f"{path}.lock"))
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

    @staticmethod
    def _parse_line(path: Path, line_number: int, raw_line: bytes) -> SessionRecord:
        if not raw_line.endswith(b"\n"):
            raise SessionFormatError(
                f"会话 {path} 第 {line_number} 行未以换行结束，可能发生截断"
            )
        if not raw_line.strip():
            raise SessionFormatError(f"会话 {path} 第 {line_number} 行为空白记录")
        try:
            line = raw_line.decode("utf-8")
            return record_from_json(line)
        except UnicodeError as exc:
            raise SessionFormatError(
                f"会话 {path} 第 {line_number} 行不是合法 UTF-8"
            ) from exc
        except SessionFormatError as exc:
            raise SessionFormatError(
                f"会话 {path} 第 {line_number} 行 JSON 或信封无效: {exc}"
            ) from exc

    def _read_header(self, path: Path) -> SessionRecord:
        try:
            with path.open("rb") as stream:
                raw_line = stream.readline()
        except OSError as exc:
            raise SessionFormatError(f"无法读取会话版本头 {path}: {exc}") from exc
        header = self._parse_line(path, 1, raw_line)
        if header.kind != "session_header" or header.parent_id is not None:
            raise SessionFormatError(f"会话首行必须是版本头: {path}")
        workspace = header.payload.get("workspace")
        if not isinstance(workspace, str) or not workspace.strip():
            raise SessionFormatError(f"会话版本头缺少 workspace: {path}")
        return header

    def _load(self, path: Path) -> tuple[tuple[SessionRecord, ...], SessionTree]:
        records: list[SessionRecord] = []
        with path.open("rb") as stream:
            for line_number, raw_line in enumerate(stream, start=1):
                records.append(self._parse_line(path, line_number, raw_line))
        if not records or records[0].kind != "session_header":
            raise SessionFormatError(f"会话首行必须是版本头: {path}")
        header = records[0]
        workspace = header.payload.get("workspace")
        if not isinstance(workspace, str) or not workspace.strip():
            raise SessionFormatError(f"会话版本头缺少 workspace: {path}")

        tree = SessionTree()
        for index, record in enumerate(records):
            try:
                if index and record.kind not in {
                    "message",
                    "branch_selected",
                    "session_header",
                }:
                    event_from_record(record)
                tree.validate_append(record)
                tree.commit(record)
            except SessionFormatError as exc:
                raise SessionFormatError(
                    f"会话 {path} 第 {index + 1} 行结构无效: {exc}"
                ) from exc
        return tuple(records), tree

    @staticmethod
    def _validate_resumable(tree: SessionTree) -> None:
        inspection = inspect_active_run(tree)
        if inspection.state in {"empty", "completed"} or (
            inspection.state == "selected"
            and tree.active_path
            and tree.active_path[-1].kind == "run_completed"
        ):
            return
        if inspection.state == "unfinished":
            raise SessionRecoveryError("会话包含未完成的 Run；请使用 --recover")
        raise SessionRecoveryError(
            "本章只自动恢复最后正常完成的会话；异常或选择边界请使用 --recover"
        )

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
        lock = SessionLock(Path(f"{path}.lock"))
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

    def recover_latest(self, workspace: Path) -> SessionWriter:
        writer = self._open_latest(workspace, require_resumable=False)
        try:
            plan = plan_recovery(writer._tree, session_id=writer.session_id)
            if plan.actions or plan.append_run_interrupted:
                assert plan.report.run_id is not None
                assert plan.turn_id is not None
            run_id = plan.report.run_id
            turn_id = plan.turn_id
            sequence = plan.next_sequence
            for action in plan.actions:
                if action.needs_marker:
                    assert run_id is not None and turn_id is not None
                    writer.append_event(
                        ToolCallInterrupted(
                            run_id=run_id,
                            turn_id=turn_id,
                            sequence=sequence,
                            step=action.call.step,
                            call_id=action.call.call_id,
                            reason="恢复时发现工具结果未完整持久化",
                        )
                    )
                    sequence += 1
                if action.needs_message:
                    assert run_id is not None and turn_id is not None
                    writer.append_message(
                        diagnostic_message(action),
                        run_id=run_id,
                        turn_id=turn_id,
                    )
            if plan.append_run_interrupted:
                assert run_id is not None and turn_id is not None
                writer.append_event(
                    RunInterrupted(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=sequence,
                        step=plan.active_step,
                        reason="恢复时发现未完成 Run",
                    )
                )
            writer._recovery_report = plan.report
        except BaseException:
            writer.close()
            raise
        return writer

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
