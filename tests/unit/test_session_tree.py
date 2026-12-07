from dataclasses import replace
from datetime import UTC, datetime

import pytest

from coding_agent.errors import (
    SessionFormatError,
    SessionNotFoundError,
    SessionRecoveryError,
)
from coding_agent.messages import Message
from coding_agent.session_records import FORMAT_VERSION, SessionRecord, encode_message
from coding_agent.session_tree import SessionTree


def record(
    event_id: str,
    parent_id: str | None,
    kind: str = "message",
    payload: dict[str, object] | None = None,
) -> SessionRecord:
    if payload is None:
        payload = encode_message(Message(role="user", content=event_id))
    is_metadata = kind in {"session_header", "branch_selected"}
    return SessionRecord(
        format_version=FORMAT_VERSION,
        session_id="session-1",
        event_id=event_id,
        parent_id=parent_id,
        run_id=None if is_metadata else "run-1",
        turn_id=None if is_metadata else "turn-1",
        timestamp=datetime(2026, 12, 5, tzinfo=UTC).isoformat(),
        kind=kind,
        payload=payload,
    )


def header() -> SessionRecord:
    return record("header", None, "session_header", {"workspace": "/tmp/project"})


def user(event_id: str, parent_id: str | None) -> SessionRecord:
    return record(event_id, parent_id)


def selection(
    event_id: str,
    parent_id: str,
    target_event_id: str,
    reason: str = "fork",
) -> SessionRecord:
    return record(
        event_id,
        parent_id,
        kind="branch_selected",
        payload={"target_event_id": target_event_id, "reason": reason},
    )


def test_linear_records_keep_chapter_12_message_order() -> None:
    tree = SessionTree([header(), user("user-1", "header"), user("user-2", "user-1")])

    assert tree.active_event_id == "user-2"
    assert [item.event_id for item in tree.active_path] == ["user-1", "user-2"]
    assert [message.content for message in tree.messages] == ["user-1", "user-2"]
    assert tree.is_content_leaf("user-2")
    assert not tree.is_content_leaf("user-1")


def test_fork_from_non_leaf_excludes_other_branch_messages() -> None:
    tree = SessionTree(
        [
            header(),
            user("root-user", "header"),
            user("old-answer", "root-user"),
            selection("select-root", "old-answer", "root-user"),
            user("new-question", "root-user"),
        ]
    )

    assert tree.active_event_id == "new-question"
    assert [item.event_id for item in tree.active_path] == [
        "root-user",
        "new-question",
    ]
    assert [message.content for message in tree.messages] == [
        "root-user",
        "new-question",
    ]
    assert tree.is_content_leaf("old-answer")
    assert tree.is_content_leaf("new-question")
    assert all(item.kind != "branch_selected" for item in tree.active_path)


def test_switch_requires_existing_content_leaf() -> None:
    tree = SessionTree(
        [
            header(),
            user("root", "header"),
            user("old-leaf", "root"),
            selection("fork-root", "old-leaf", "root"),
            user("new-leaf", "root"),
        ]
    )

    assert tree.require_switch_target("old-leaf").event_id == "old-leaf"
    with pytest.raises(SessionRecoveryError, match="叶"):
        tree.require_switch_target("root")
    with pytest.raises(SessionNotFoundError, match="不存在"):
        tree.require_switch_target("missing")
    with pytest.raises(SessionRecoveryError, match="内容节点"):
        tree.require_fork_target("fork-root")
    with pytest.raises(SessionRecoveryError, match="内容节点"):
        tree.require_fork_target("header")


def test_selection_switches_back_to_old_leaf_without_entering_context() -> None:
    tree = SessionTree(
        [
            header(),
            user("root", "header"),
            user("old-leaf", "root"),
            selection("fork-root", "old-leaf", "root"),
            user("new-leaf", "root"),
            selection("switch-old", "new-leaf", "old-leaf", reason="switch"),
        ]
    )

    assert tree.active_event_id == "old-leaf"
    assert [message.content for message in tree.messages] == ["root", "old-leaf"]
    assert tree.is_content_leaf("new-leaf")


def test_unknown_metadata_target_and_non_leaf_switch_are_rejected() -> None:
    root = user("root", "header")
    with pytest.raises(SessionFormatError, match="目标"):
        SessionTree([header(), root, selection("bad", "root", "missing")])
    with pytest.raises(SessionFormatError, match="叶"):
        SessionTree(
            [
                header(),
                root,
                user("leaf", "root"),
                selection("bad-switch", "leaf", "root", reason="switch"),
            ]
        )


@pytest.mark.parametrize(
    ("records", "match"),
    [
        (
            [header(), user("same", "header"), user("same", "same")],
            "重复",
        ),
        (
            [
                header(),
                user("root", "header"),
                replace(user("next", "root"), session_id="other"),
            ],
            "ID",
        ),
        ([header(), user("orphan", "missing")], "parent_id"),
        ([header(), user("self", "self")], "parent_id"),
        ([header(), user("root", "header"), user("second-root", None)], "根"),
        (
            [
                header(),
                user("root", "header"),
                user("old", "root"),
                selection("fork", "old", "root"),
                user("bad", "old"),
            ],
            "parent_id",
        ),
        (
            [
                header(),
                user("root", "header"),
                user("old", "root"),
                selection("bad-source", "root", "old"),
            ],
            "parent_id",
        ),
        (
            [
                header(),
                user("root", "header"),
                replace(selection("bad", "root", "root"), run_id="run-1"),
            ],
            "run_id",
        ),
        (
            [
                header(),
                user("root", "header"),
                selection("bad", "root", "root", reason="other"),
            ],
            "reason",
        ),
        (
            [
                header(),
                user("root", "header"),
                record(
                    "bad",
                    "root",
                    "branch_selected",
                    {"target_event_id": "root"},
                ),
            ],
            "payload",
        ),
        (
            [
                header(),
                user("root", "header"),
                record(
                    "bad",
                    "root",
                    "branch_selected",
                    {"target_event_id": "root", "reason": "fork", "extra": True},
                ),
            ],
            "payload",
        ),
        (
            [header(), user("root", "header"), selection("bad", "root", "header")],
            "内容节点",
        ),
        (
            [
                header(),
                user("root", "header"),
                selection("metadata", "root", "root"),
                selection("bad", "root", "metadata"),
            ],
            "内容节点",
        ),
        (
            [header(), record("unknown", "header", "future_event", {})],
            "未知",
        ),
    ],
)
def test_invalid_graphs_are_rejected(records: list[SessionRecord], match: str) -> None:
    with pytest.raises(SessionFormatError, match=match):
        SessionTree(records)


def test_active_node_requires_a_header() -> None:
    with pytest.raises(SessionFormatError, match="版本头"):
        _ = SessionTree().active_event_id


def test_validate_append_does_not_mutate_tree() -> None:
    tree = SessionTree([header(), user("root", "header")])
    invalid = user("invalid", "missing")

    with pytest.raises(SessionFormatError, match="parent_id"):
        tree.validate_append(invalid)

    assert tree.active_event_id == "root"
    assert [message.content for message in tree.messages] == ["root"]


def test_interrupted_events_are_content_nodes() -> None:
    tool_interrupted = record(
        "tool-interrupted",
        "header",
        "tool_call_interrupted",
        {"sequence": 1, "step": 1, "call_id": "call-1", "reason": "中断"},
    )
    run_interrupted = record(
        "run-interrupted",
        "tool-interrupted",
        "run_interrupted",
        {"sequence": 2, "step": 1, "reason": "中断"},
    )

    tree = SessionTree([header(), tool_interrupted, run_interrupted])

    assert tree.active_event_id == "run-interrupted"
    assert tree.messages == ()


@pytest.mark.parametrize("kind", ["tool_call_interrupted", "run_interrupted"])
@pytest.mark.parametrize("field", ["run_id", "turn_id"])
def test_interrupted_content_requires_run_envelope(kind: str, field: str) -> None:
    payload = (
        {"sequence": 1, "step": 1, "call_id": "call-1", "reason": "中断"}
        if kind == "tool_call_interrupted"
        else {"sequence": 2, "step": 1, "reason": "中断"}
    )
    invalid = replace(record("invalid", "header", kind, payload), **{field: None})

    with pytest.raises(SessionFormatError, match="run_id 和 turn_id"):
        SessionTree([header(), invalid])


def compaction(
    event_id: str,
    parent_id: str,
    *,
    first_kept: str,
    summary: str = "旧上下文摘要",
) -> SessionRecord:
    from coding_agent.events import CompactionRecorded
    from coding_agent.session_records import event_to_payload

    kind, payload = event_to_payload(
        CompactionRecorded(
            run_id="run-1",
            turn_id="turn-1",
            sequence=20,
            step=1,
            summary=summary,
            first_kept_message_event_id=first_kept,
            reason="threshold",
            estimated_before=1000,
            estimated_after=300,
        )
    )
    return record(event_id, parent_id, kind, payload)


def test_tree_projects_compaction_without_changing_raw_messages() -> None:
    tree = SessionTree(
        [
            header(),
            user("old", "header"),
            user("current", "old"),
            compaction("compact-1", "current", first_kept="current"),
        ]
    )
    assert [message.content for message in tree.messages] == ["old", "current"]
    view = tree.model_view()
    assert view.compaction_event_id == "compact-1"
    assert view.origins == ("compaction:compact-1", "current")


def test_second_compaction_cannot_resurrect_covered_messages() -> None:
    records = [
        header(),
        user("old", "header"),
        user("middle", "old"),
        user("current", "middle"),
        compaction("compact-1", "current", first_kept="middle"),
        compaction("bad", "compact-1", first_kept="old"),
    ]
    with pytest.raises(SessionFormatError, match="当前模型视图"):
        SessionTree(records)


def test_fork_before_compaction_does_not_reuse_other_branch_summary() -> None:
    tree = SessionTree(
        [
            header(),
            user("old", "header"),
            user("current", "old"),
            compaction("compact-1", "current", first_kept="current"),
            selection("fork-old", "compact-1", "old"),
            user("new", "old"),
        ]
    )
    assert tree.model_view().compaction_event_id is None
    assert tree.model_view().origins == ("old", "new")
    assert [message.content for message in tree.messages] == ["old", "new"]
