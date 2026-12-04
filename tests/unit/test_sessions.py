import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from coding_agent.errors import (
    SessionError,
    SessionFormatError,
    SessionLockError,
    SessionNotFoundError,
    SessionRecoveryError,
)
from coding_agent.events import RunCancelled, RunCompleted, RunFailed, RunStarted
from coding_agent.messages import Message
from coding_agent.sessions import JsonlSessionStore, SessionWriter, user_data_dir


def fixed_time() -> datetime:
    return datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def store_for(tmp_path: Path, ids: list[str]) -> JsonlSessionStore:
    values = iter(ids)
    return JsonlSessionStore(
        tmp_path / "data",
        id_factory=lambda: next(values),
        clock=fixed_time,
    )


def start_and_finish(writer: SessionWriter) -> None:
    writer.append_event(
        RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
    )
    writer.append_message(
        Message(role="user", content="任务"), run_id="run-1", turn_id="turn-1"
    )
    writer.append_event(
        RunCompleted(
            run_id="run-1", turn_id="turn-1", sequence=2, answer="完成", steps=1
        )
    )


def test_platform_data_directories_and_override(tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert user_data_dir(environ={}, platform="win32", home=home) == (
        home / "AppData" / "Local" / "coding-agent"
    )
    assert (
        user_data_dir(
            environ={"LOCALAPPDATA": str(tmp_path / "local")},
            platform="win32",
            home=home,
        )
        == tmp_path / "local" / "coding-agent"
    )
    assert user_data_dir(environ={}, platform="darwin", home=home) == (
        home / "Library" / "Application Support" / "coding-agent"
    )
    assert user_data_dir(environ={}, platform="linux", home=home) == (
        home / ".local" / "share" / "coding-agent"
    )
    assert (
        user_data_dir(
            environ={"XDG_DATA_HOME": str(tmp_path / "xdg")},
            platform="linux",
            home=home,
        )
        == tmp_path / "xdg" / "coding-agent"
    )
    override = tmp_path / "portable"
    assert (
        user_data_dir(
            environ={"CODING_AGENT_DATA_DIR": str(override)},
            platform="linux",
            home=home,
        )
        == override
    )


def test_append_only_records_form_a_linear_parent_chain(tmp_path: Path) -> None:
    store = store_for(
        tmp_path, ["session-1", "event-1", "event-2", "event-3", "event-4"]
    )
    with store.create(tmp_path) as writer:
        start_and_finish(writer)
        path = writer.path

    first_bytes = path.read_bytes()
    assert first_bytes.endswith(b"\n")
    records = [json.loads(line) for line in first_bytes.decode("utf-8").splitlines()]
    assert len(records) == 4
    assert [item["parent_id"] for item in records] == [
        None,
        "event-1",
        "event-2",
        "event-3",
    ]
    assert records[0]["timestamp"] == "2026-12-04T12:00:00+00:00"
    assert "任务" in first_bytes.decode("utf-8")
    with store.resume_latest(tmp_path) as restored:
        assert restored.messages == (Message(role="user", content="任务"),)
        assert len(restored.records) == 4
    assert path.read_bytes() == first_bytes


def test_second_writer_is_rejected_and_close_releases_lock(tmp_path: Path) -> None:
    store = store_for(tmp_path, ["session-1", "event-1"])
    writer = store.create(tmp_path)
    try:
        with pytest.raises(SessionLockError, match="写入者"):
            store.resume_latest(tmp_path)
    finally:
        writer.close()
        writer.close()

    with store.resume_latest(tmp_path) as restored:
        assert restored.session_id == "session-1"
        assert restored.messages == ()
    assert not Path(str(writer.path) + ".lock").exists()
    with pytest.raises(SessionError, match="关闭"):
        writer.append_message(
            Message(role="user", content="late"), run_id="run-1", turn_id="turn-1"
        )


def test_unfinished_run_is_not_auto_resumed(tmp_path: Path) -> None:
    store = store_for(tmp_path, ["session-1", "event-1", "event-2"])
    with store.create(tmp_path) as writer:
        writer.append_event(
            RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
        )
    with pytest.raises(SessionRecoveryError, match="未完成"):
        store.resume_latest(tmp_path)
    assert not Path(str(writer.path) + ".lock").exists()


def test_cancelled_run_is_not_auto_resumed(tmp_path: Path) -> None:
    store = store_for(tmp_path, ["session-1", "event-1", "event-2", "event-3"])
    with store.create(tmp_path) as writer:
        writer.append_event(
            RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
        )
        writer.append_event(
            RunCancelled(run_id="run-1", turn_id="turn-1", sequence=2, step=1)
        )
    with pytest.raises(SessionRecoveryError, match="正常完成"):
        store.resume_latest(tmp_path)


def test_failed_run_is_not_auto_resumed(tmp_path: Path) -> None:
    store = store_for(tmp_path, ["session-1", "event-1", "event-2", "event-3"])
    with store.create(tmp_path) as writer:
        writer.append_event(
            RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
        )
        writer.append_event(
            RunFailed(
                run_id="run-1",
                turn_id="turn-1",
                sequence=2,
                error_type="ModelError",
                message="offline",
            )
        )
    with pytest.raises(SessionRecoveryError, match="正常完成"):
        store.resume_latest(tmp_path)


def test_latest_session_is_scoped_to_normalized_workspace(tmp_path: Path) -> None:
    first_root = tmp_path / "first"
    other_root = tmp_path / "other"
    first_root.mkdir()
    other_root.mkdir()
    older_store = store_for(tmp_path, ["session-a", "event-a"])
    with older_store.create(first_root) as writer:
        older_path = writer.path
    newer_store = store_for(tmp_path, ["session-b", "event-b"])
    with newer_store.create(first_root) as writer:
        newer_path = writer.path
    other_store = store_for(tmp_path, ["session-c", "event-c"])
    with other_store.create(other_root) as writer:
        other_path = writer.path

    os.utime(older_path, ns=(1_000_000_000, 1_000_000_000))
    os.utime(newer_path, ns=(2_000_000_000, 2_000_000_000))
    os.utime(other_path, ns=(3_000_000_000, 3_000_000_000))
    with newer_store.resume_latest(first_root) as restored:
        assert restored.session_id == "session-b"

    os.utime(older_path, ns=(4_000_000_000, 4_000_000_000))
    os.utime(newer_path, ns=(4_000_000_000, 4_000_000_000))
    with newer_store.resume_latest(first_root) as restored:
        assert restored.session_id == "session-b"
    with pytest.raises(SessionNotFoundError):
        newer_store.resume_latest(first_root / "missing")


def test_missing_match_has_explicit_error(tmp_path: Path) -> None:
    store = store_for(tmp_path, [])
    with pytest.raises(SessionNotFoundError, match="当前工作区"):
        store.resume_latest(tmp_path)


def test_broken_parent_chain_is_not_silently_accepted(tmp_path: Path) -> None:
    store = store_for(
        tmp_path, ["session-1", "event-1", "event-2", "event-3", "event-4"]
    )
    with store.create(tmp_path) as writer:
        start_and_finish(writer)
        path = writer.path
    lines = path.read_text(encoding="utf-8").splitlines()
    last = json.loads(lines[-1])
    last["parent_id"] = "missing-parent"
    lines[-1] = json.dumps(last, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(SessionFormatError, match="parent_id"):
        store.resume_latest(tmp_path)
    assert not Path(str(path) + ".lock").exists()


def test_system_messages_are_not_persisted(tmp_path: Path) -> None:
    store = store_for(tmp_path, ["session-1", "event-1", "event-2"])
    with store.create(tmp_path) as writer:
        with pytest.raises(ValueError, match="system"):
            writer.append_message(
                Message(role="system", content="环境"),
                run_id="run-1",
                turn_id="turn-1",
            )
        assert len(writer.records) == 1


def test_failed_append_does_not_advance_in_memory_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = store_for(tmp_path, ["session-1", "event-1", "event-2"])
    with store.create(tmp_path) as writer:

        def fail_fsync(_: int) -> None:
            raise OSError("disk unavailable")

        monkeypatch.setattr("coding_agent.sessions.os.fsync", fail_fsync)
        with pytest.raises(OSError, match="disk unavailable"):
            writer.append_message(
                Message(role="user", content="任务"),
                run_id="run-1",
                turn_id="turn-1",
            )
        assert len(writer.records) == 1
        assert writer.records[-1].event_id == "event-1"
        assert writer.messages == ()
