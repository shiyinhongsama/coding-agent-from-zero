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
from coding_agent.events import (
    CompactionRecorded,
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunStarted,
)
from coding_agent.messages import Message
from coding_agent.session_lock import SessionLock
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


def assert_lock_released(path: Path) -> None:
    lock = SessionLock(Path(f"{path}.lock"))
    lock.acquire()
    lock.release()
    assert lock.path.exists()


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
    assert_lock_released(writer.path)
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
    assert_lock_released(writer.path)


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
    assert_lock_released(path)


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
        with pytest.raises(SessionError, match="会话写盘失败"):
            writer.append_message(
                Message(role="user", content="任务"),
                run_id="run-1",
                turn_id="turn-1",
            )
        assert len(writer.records) == 1
        assert writer.records[-1].event_id == "event-1"
        assert writer.messages == ()


def complete_run(writer: SessionWriter, run_id: str, task: str) -> None:
    writer.append_event(
        RunStarted(run_id=run_id, turn_id=f"turn-{run_id}", sequence=1, task=task)
    )
    writer.append_message(
        Message(role="user", content=task),
        run_id=run_id,
        turn_id=f"turn-{run_id}",
    )
    writer.append_event(
        RunCompleted(
            run_id=run_id,
            turn_id=f"turn-{run_id}",
            sequence=2,
            answer=f"{task}完成",
            steps=1,
        )
    )


def test_fork_from_historical_message_preserves_original_bytes(
    tmp_path: Path,
) -> None:
    store = store_for(tmp_path, [f"event-{index}" for index in range(9)])
    with store.create(tmp_path) as writer:
        complete_run(writer, "run-1", "第一次任务")
        path = writer.path
    original = path.read_bytes()
    original_records = [
        json.loads(line) for line in original.decode("utf-8").splitlines()
    ]
    fork_target = next(
        item["event_id"]
        for item in original_records
        if item["kind"] == "message" and item["payload"]["role"] == "user"
    )
    original_active_id = original_records[-1]["event_id"]

    with store.fork_latest(tmp_path, fork_target) as forked:
        assert forked.active_event_id == fork_target
        assert [message.content for message in forked.messages] == ["第一次任务"]
        complete_run(forked, "run-2", "旁支任务")

    updated = path.read_bytes()
    assert updated.startswith(original)
    assert len(updated) > len(original)
    records = [json.loads(line) for line in updated.decode("utf-8").splitlines()]
    selection = records[len(original_records)]
    assert selection["kind"] == "branch_selected"
    assert selection["parent_id"] == original_active_id
    assert selection["payload"] == {
        "target_event_id": fork_target,
        "reason": "fork",
    }
    assert selection["run_id"] is None
    assert selection["turn_id"] is None
    assert records[len(original_records) + 1]["parent_id"] == fork_target

    with store.resume_latest(tmp_path) as restored:
        assert restored.active_event_id == "event-8"
        assert [message.content for message in restored.messages] == [
            "第一次任务",
            "旁支任务",
        ]
    assert path.read_bytes() == updated


def test_switch_back_to_old_leaf_survives_restart(tmp_path: Path) -> None:
    store = store_for(tmp_path, [f"event-{index}" for index in range(10)])
    with store.create(tmp_path) as writer:
        complete_run(writer, "run-1", "主线任务")
        path = writer.path
    with store.fork_latest(tmp_path, "event-3") as forked:
        complete_run(forked, "run-2", "旁支任务")
    before_switch = path.read_bytes()

    with store.switch_latest(tmp_path, "event-4") as switched:
        assert switched.active_event_id == "event-4"
        assert [message.content for message in switched.messages] == ["主线任务"]
        selection = switched.records[-1]
        assert selection.kind == "branch_selected"
        assert selection.payload == {
            "target_event_id": "event-4",
            "reason": "switch",
        }
    assert path.read_bytes().startswith(before_switch)

    with store.resume_latest(tmp_path) as restored:
        assert restored.active_event_id == "event-4"
        assert [message.content for message in restored.messages] == ["主线任务"]
        assert sum(record.kind == "message" for record in restored.records) == 2
    assert len(list((tmp_path / "data" / "sessions").glob("*.jsonl"))) == 1


def test_unknown_fork_target_does_not_append_or_leave_lock(tmp_path: Path) -> None:
    store = store_for(tmp_path, ["session-1", "event-1", "event-2"])
    with store.create(tmp_path) as writer:
        path = writer.path
    original = path.read_bytes()

    with pytest.raises(SessionNotFoundError, match="不存在"):
        store.fork_latest(tmp_path, "missing")

    assert path.read_bytes() == original
    assert_lock_released(path)


def test_switch_to_non_leaf_is_rejected_without_appending(tmp_path: Path) -> None:
    store = store_for(tmp_path, [f"event-{index}" for index in range(5)])
    with store.create(tmp_path) as writer:
        complete_run(writer, "run-1", "任务")
        path = writer.path
    original = path.read_bytes()

    with pytest.raises(SessionRecoveryError, match="叶"):
        store.switch_latest(tmp_path, "event-3")

    assert path.read_bytes() == original
    assert_lock_released(path)


@pytest.mark.parametrize("method_name", ["fork_latest", "switch_latest"])
def test_blank_selection_target_is_rejected(tmp_path: Path, method_name: str) -> None:
    store = store_for(tmp_path, ["session-1", "event-1"])
    with store.create(tmp_path) as writer:
        path = writer.path
    original = path.read_bytes()

    with pytest.raises(SessionNotFoundError, match="不能为空"):
        getattr(store, method_name)(tmp_path, "  ")

    assert path.read_bytes() == original
    assert_lock_released(path)


def test_explicit_fork_can_leave_failed_active_branch(tmp_path: Path) -> None:
    store = store_for(tmp_path, [f"event-{index}" for index in range(6)])
    with store.create(tmp_path) as writer:
        writer.append_event(
            RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
        )
        writer.append_message(
            Message(role="user", content="任务"), run_id="run-1", turn_id="turn-1"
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
        path = writer.path
    with pytest.raises(SessionRecoveryError, match="正常完成"):
        store.resume_latest(tmp_path)

    with store.fork_latest(tmp_path, "event-3") as forked:
        assert forked.active_event_id == "event-3"
        assert [message.content for message in forked.messages] == ["任务"]
    assert_lock_released(path)


def test_failed_selection_append_does_not_advance_active_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = store_for(tmp_path, [f"event-{index}" for index in range(7)])
    with store.create(tmp_path) as writer:
        complete_run(writer, "run-1", "任务")
        original_records = writer.records
        original_active = writer.active_event_id
        original_messages = writer.messages

        def fail_fsync(_: int) -> None:
            raise OSError("disk unavailable")

        monkeypatch.setattr("coding_agent.sessions.os.fsync", fail_fsync)
        with pytest.raises(SessionError, match="会话写盘失败"):
            writer.select("event-3", reason="fork")

        assert writer.records == original_records
        assert writer.active_event_id == original_active
        assert writer.messages == original_messages


@pytest.mark.parametrize(
    ("damage", "expected_fragment"),
    [
        ("blank", "空白"),
        ("json", "JSON"),
        ("utf8", "UTF-8"),
        ("no_newline", "换行"),
    ],
)
def test_damaged_jsonl_reports_path_and_line_without_modifying_bytes(
    tmp_path: Path, damage: str, expected_fragment: str
) -> None:
    store = store_for(
        tmp_path, ["session-1", "event-1", "event-2", "event-3", "event-4"]
    )
    with store.create(tmp_path) as writer:
        start_and_finish(writer)
        path = writer.path
    original = path.read_bytes()
    damaged = {
        "blank": original + b"\n",
        "json": original + b'{"format_version":\n',
        "utf8": original + b"\xff\n",
        "no_newline": original[:-1],
    }[damage]
    path.write_bytes(damaged)
    expected_line = len(original.splitlines()) if damage == "no_newline" else 5

    with pytest.raises(SessionFormatError) as caught:
        store.resume_latest(tmp_path)

    message = str(caught.value)
    assert str(path) in message
    assert f"第 {expected_line} 行" in message
    assert expected_fragment in message
    assert path.read_bytes() == damaged


def test_resume_error_suggests_explicit_recovery(tmp_path: Path) -> None:
    store = store_for(tmp_path, ["session-1", "event-1", "event-2"])
    with store.create(tmp_path) as writer:
        writer.append_event(
            RunStarted(run_id="run-1", turn_id="turn-1", sequence=1, task="任务")
        )

    with pytest.raises(SessionRecoveryError) as caught:
        store.resume_latest(tmp_path)

    assert "--recover" in str(caught.value)


def test_append_oserror_is_session_error_and_does_not_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = store_for(tmp_path, ["session-1", "event-1", "event-2"])
    writer = store.create(tmp_path)
    before = writer.records

    def fail_open(*args: object, **kwargs: object):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "open", fail_open)
    with pytest.raises(SessionError, match="会话写盘失败") as caught:
        writer.append_message(
            Message(role="user", content="not committed"),
            run_id="run-1",
            turn_id="turn-1",
        )
    assert isinstance(caught.value.__cause__, OSError)
    assert writer.records == before
    writer.close()


def test_compaction_appends_jsonl_without_rewriting_existing_bytes(
    tmp_path: Path,
) -> None:
    store = store_for(
        tmp_path,
        [
            "session-1",
            "event-header",
            "event-user-old",
            "event-user-current",
            "event-compact",
        ],
    )
    with store.create(tmp_path) as writer:
        writer.append_message(
            Message(role="user", content="旧任务"), run_id="run-1", turn_id="turn-1"
        )
        writer.append_message(
            Message(role="user", content="当前任务"), run_id="run-1", turn_id="turn-1"
        )
        before = writer.path.read_bytes()
        writer.append_event(
            CompactionRecorded(
                run_id="run-1",
                turn_id="turn-1",
                sequence=1,
                step=1,
                summary="旧任务摘要",
                first_kept_message_event_id="event-user-current",
                reason="threshold",
                estimated_before=1000,
                estimated_after=300,
            )
        )
        after = writer.path.read_bytes()
        assert after.startswith(before)
        appended = after[len(before) :]
        assert appended.count(b"\n") == 1
        assert b'"kind":"compaction"' in appended
        assert [message.content for message in writer.messages] == [
            "旧任务",
            "当前任务",
        ]
        assert writer.model_view().origins == (
            "compaction:event-compact",
            "event-user-current",
        )
