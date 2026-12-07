from __future__ import annotations

from collections.abc import Iterable

from coding_agent.context_budget import ModelView, compact_view
from coding_agent.errors import (
    SessionFormatError,
    SessionNotFoundError,
    SessionRecoveryError,
)
from coding_agent.events import CompactionRecorded
from coding_agent.messages import Message
from coding_agent.session_records import (
    SessionRecord,
    decode_message,
    event_from_record,
)

_CONTENT_KINDS = {
    "message",
    "compaction",
    "run_started",
    "step_started",
    "model_response_received",
    "tool_call_started",
    "tool_result_received",
    "tool_call_interrupted",
    "permission_checked",
    "run_completed",
    "run_failed",
    "run_cancelled",
    "run_interrupted",
}
_SELECTION_PAYLOAD_FIELDS = {"target_event_id", "reason"}


class SessionTree:
    """Validate an append-only record stream and project its active branch."""

    def __init__(self, records: Iterable[SessionRecord] = ()) -> None:
        self._seen_ids: set[str] = set()
        self._nodes: dict[str, SessionRecord] = {}
        self._children: dict[str, list[str]] = {}
        self._header: SessionRecord | None = None
        self._active_event_id: str | None = None
        self._active_path: tuple[SessionRecord, ...] = ()
        self._messages: tuple[Message, ...] = ()
        self._model_view = ModelView()
        self._run_reset_index: int | None = None
        for record in records:
            self.validate_append(record)
            self.commit(record)

    @property
    def active_event_id(self) -> str:
        if self._active_event_id is None:
            raise SessionFormatError("会话缺少版本头")
        return self._active_event_id

    @property
    def active_path(self) -> tuple[SessionRecord, ...]:
        return self._active_path

    @property
    def messages(self) -> tuple[Message, ...]:
        return self._messages

    def model_view(self) -> ModelView:
        return self._model_view

    @property
    def run_reset_index(self) -> int | None:
        """First path index where a post-selection Run may replace an old one."""
        return self._run_reset_index

    def path_to(self, event_id: str) -> tuple[SessionRecord, ...]:
        target = self.require_fork_target(event_id)
        path: list[SessionRecord] = []
        visited: set[str] = set()
        current: SessionRecord | None = target
        while current is not None and current.kind != "session_header":
            if current.event_id in visited:
                raise SessionFormatError("会话 parent_id 存在环")
            visited.add(current.event_id)
            path.append(current)
            current = (
                None
                if current.parent_id is None
                else self._nodes.get(current.parent_id)
            )
        if current is None or current.kind != "session_header":
            raise SessionFormatError("会话内容路径没有唯一版本头根")
        path.reverse()
        return tuple(path)

    def is_content_leaf(self, event_id: str) -> bool:
        target = self.require_fork_target(event_id)
        return not self._children.get(target.event_id)

    def require_fork_target(self, event_id: str) -> SessionRecord:
        target = self._nodes.get(event_id)
        if target is None:
            if event_id in self._seen_ids:
                raise SessionRecoveryError("分支目标必须是内容节点")
            raise SessionNotFoundError(f"会话内容节点不存在: {event_id}")
        if target.kind == "session_header":
            raise SessionRecoveryError("分支目标必须是版本头之后的内容节点")
        return target

    def require_switch_target(self, event_id: str) -> SessionRecord:
        target = self.require_fork_target(event_id)
        if not self.is_content_leaf(event_id):
            raise SessionRecoveryError("只能切换到已有内容叶节点")
        return target

    def validate_append(self, record: SessionRecord) -> None:
        self._validate_record(record)

    def commit(self, record: SessionRecord) -> None:
        self._validate_record(record)
        self._seen_ids.add(record.event_id)
        if record.kind == "session_header":
            self._header = record
            self._nodes[record.event_id] = record
            self._children[record.event_id] = []
            self._active_event_id = record.event_id
            return
        if record.kind == "branch_selected":
            target_id = record.payload["target_event_id"]
            if not isinstance(target_id, str):
                raise SessionFormatError("branch_selected 目标 ID 无效")
            self._active_event_id = target_id
            self._active_path = self.path_to(target_id)
            self._rebuild_projection()
            self._run_reset_index = len(self._active_path)
            return

        self._nodes[record.event_id] = record
        if record.parent_id is None:
            raise SessionFormatError("内容节点缺少 parent_id")
        self._children.setdefault(record.parent_id, []).append(record.event_id)
        self._active_event_id = record.event_id
        self._active_path += (record,)
        self._append_projection(record)

    def _validate_record(self, record: SessionRecord) -> None:
        if record.event_id in self._seen_ids:
            raise SessionFormatError(f"会话 event_id 重复: {record.event_id}")
        if self._header is None:
            if (
                record.kind != "session_header"
                or record.parent_id is not None
                or record.run_id is not None
                or record.turn_id is not None
            ):
                raise SessionFormatError("会话首行必须是 parent_id 为 null 的版本头")
            return

        if record.session_id != self._header.session_id:
            raise SessionFormatError("会话 ID 不一致")
        if record.kind == "session_header":
            raise SessionFormatError("会话只能有一个版本头根")
        if record.parent_id is None:
            raise SessionFormatError("会话不能有多个内容根")
        if record.parent_id != self.active_event_id:
            raise SessionFormatError("会话 parent_id 未连接当前活动节点")

        if record.kind == "branch_selected":
            self._validate_selection(record)
            return
        if record.kind not in _CONTENT_KINDS:
            raise SessionFormatError(f"未知会话记录类型: {record.kind}")
        if not record.run_id or not record.turn_id:
            raise SessionFormatError("内容记录必须包含 run_id 和 turn_id")
        if record.kind == "message":
            decode_message(record.payload)
        elif record.kind == "compaction":
            self._validate_compaction(record)

    def _validate_compaction(self, record: SessionRecord) -> None:
        event = event_from_record(record)
        if not isinstance(event, CompactionRecorded):
            raise SessionFormatError("compaction 记录解码失败")
        try:
            compact_view(
                self._model_view,
                summary=event.summary,
                first_kept_message_event_id=event.first_kept_message_event_id,
                compaction_event_id=record.event_id,
            )
        except ValueError as exc:
            raise SessionFormatError(f"压缩记录切点无效: {exc}") from exc

    def _append_projection(self, record: SessionRecord) -> None:
        if record.kind == "message":
            message = decode_message(record.payload)
            self._messages += (message,)
            self._model_view = self._model_view.append(message, record.event_id)
        elif record.kind == "compaction":
            event = event_from_record(record)
            if not isinstance(event, CompactionRecorded):
                raise SessionFormatError("compaction 记录解码失败")
            self._model_view = compact_view(
                self._model_view,
                summary=event.summary,
                first_kept_message_event_id=event.first_kept_message_event_id,
                compaction_event_id=record.event_id,
            )

    def _rebuild_projection(self) -> None:
        self._messages = ()
        self._model_view = ModelView()
        for item in self._active_path:
            self._append_projection(item)

    def _validate_selection(self, record: SessionRecord) -> None:
        if record.run_id is not None or record.turn_id is not None:
            raise SessionFormatError("branch_selected 不能包含 run_id 或 turn_id")
        if set(record.payload) != _SELECTION_PAYLOAD_FIELDS:
            raise SessionFormatError("branch_selected payload 字段无效")
        target_id = record.payload["target_event_id"]
        reason = record.payload["reason"]
        if not isinstance(target_id, str) or not target_id.strip():
            raise SessionFormatError("branch_selected payload 目标无效")
        if reason not in {"fork", "switch"}:
            raise SessionFormatError("branch_selected reason 无效")
        try:
            if reason == "fork":
                self.require_fork_target(target_id)
            else:
                self.require_switch_target(target_id)
        except (SessionNotFoundError, SessionRecoveryError) as exc:
            raise SessionFormatError(f"branch_selected 目标无效: {exc}") from exc
