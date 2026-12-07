import json
from dataclasses import dataclass

from coding_agent.context_budget import (
    ContextBudget,
    ModelView,
    compaction_message,
    estimate_messages,
    estimate_request,
    validate_complete_tool_exchanges,
)
from coding_agent.errors import CompactionError
from coding_agent.events import CompactionReason
from coding_agent.messages import Message, ModelRequest, Usage
from coding_agent.model import Model
from coding_agent.tools import ToolDefinition

_SUMMARY_SYSTEM = """你是编码任务的上下文压缩器。只整理输入中已有事实。
依次保留：当前目标、约束与用户决策、已完成工作、关键文件／函数／命令、
验证结果与未验证事项、下一步、关键错误。保留精确路径和符号名，不编造结果。
"""
_TOOL_HEAD_CHARS = 1000
_TOOL_TAIL_CHARS = 1000


@dataclass(frozen=True, slots=True)
class CompactionPlan:
    summary: str
    first_kept_message_event_id: str
    reason: CompactionReason
    estimated_before: int
    estimated_after: int
    summary_usage: Usage | None


def select_cut(
    view: ModelView,
    *,
    current_user_event_id: str,
    keep_recent_tokens: int,
) -> int:
    try:
        current_index = view.origins.index(current_user_event_id)
    except ValueError as exc:
        raise CompactionError("当前用户任务不在模型视图中") from exc
    validate_complete_tool_exchanges(view.messages)
    for cut in range(1, current_index + 1):
        origin = view.origins[cut]
        retained = view.messages[cut:]
        if origin.startswith("compaction:") or retained[0].role not in {
            "user",
            "assistant",
        }:
            continue
        try:
            validate_complete_tool_exchanges(retained)
        except ValueError:
            continue
        if estimate_messages(retained) <= keep_recent_tokens:
            return cut
    raise CompactionError("没有满足保留目标的安全压缩切点")


def _elide_tool_content(content: str) -> str:
    marker_budget = 80
    if len(content) <= _TOOL_HEAD_CHARS + _TOOL_TAIL_CHARS + marker_budget:
        return content
    omitted = len(content) - _TOOL_HEAD_CHARS - _TOOL_TAIL_CHARS
    marker = f"\n[摘要输入省略 {omitted} 个字符；原始工具结果未修改]\n"
    return content[:_TOOL_HEAD_CHARS] + marker + content[-_TOOL_TAIL_CHARS:]


def serialize_summary_source(messages: tuple[Message, ...]) -> str:
    payload = []
    for message in messages:
        content = (
            _elide_tool_content(message.content)
            if message.role == "tool"
            else message.content
        )
        payload.append(
            {
                "role": message.role,
                "content": content,
                "tool_call_id": message.tool_call_id,
                "tool_calls": [
                    {"id": call.id, "name": call.name, "arguments": call.arguments}
                    for call in message.tool_calls
                ],
            }
        )
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


class Compactor:
    def __init__(
        self,
        *,
        model: Model,
        model_name: str,
        task_max_tokens: int,
        task_system: str,
        task_tools: tuple[ToolDefinition, ...],
        budget: ContextBudget,
    ) -> None:
        budget.validate_for_output(task_max_tokens)
        self._model = model
        self._model_name = model_name
        self._task_max_tokens = task_max_tokens
        self._task_system = task_system
        self._task_tools = task_tools
        self._budget = budget

    async def compact(
        self,
        view: ModelView,
        *,
        current_user_event_id: str,
        reason: CompactionReason,
    ) -> CompactionPlan:
        cut = select_cut(
            view,
            current_user_event_id=current_user_event_id,
            keep_recent_tokens=self._budget.keep_recent_tokens,
        )
        before = estimate_request(self._task_system, view.messages, self._task_tools)
        source = serialize_summary_source(view.messages[:cut])
        summary_messages = (Message(role="user", content=source),)
        summary_input = estimate_request(_SUMMARY_SYSTEM, summary_messages, ())
        if (
            summary_input
            + self._budget.summary_max_tokens
            + self._budget.safety_margin_tokens
            > self._budget.context_window_tokens
        ):
            raise CompactionError("摘要请求自身超过上下文窗口")
        response = await self._model.complete(
            ModelRequest(
                messages=(
                    Message(role="system", content=_SUMMARY_SYSTEM),
                    *summary_messages,
                ),
                model=self._model_name,
                max_tokens=self._budget.summary_max_tokens,
                tools=(),
            )
        )
        if response.stop_reason == "length":
            raise CompactionError("摘要响应被 length 截断")
        if response.tool_calls:
            raise CompactionError("摘要响应不得包含工具调用")
        summary = response.content.strip()
        if not summary:
            raise CompactionError("摘要响应不能为空")
        projected = (compaction_message(summary), *view.messages[cut:])
        validate_complete_tool_exchanges(projected)
        after = estimate_request(self._task_system, projected, self._task_tools)
        if after > self._budget.input_budget(self._task_max_tokens):
            raise CompactionError("压缩后仍超过输入预算")
        if before - after < self._budget.minimum_savings_tokens:
            raise CompactionError("压缩收益低于 minimum_savings_tokens")
        return CompactionPlan(
            summary=summary,
            first_kept_message_event_id=view.origins[cut],
            reason=reason,
            estimated_before=before,
            estimated_after=after,
            summary_usage=response.usage,
        )
