import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

from coding_agent.messages import ToolCall
from coding_agent.permissions import (
    ApprovalService,
    PermissionAudit,
    PermissionMode,
    PermissionOutcome,
    PermissionPolicy,
    PermissionRequest,
    ToolAccess,
)


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    parameters: Mapping[str, Any]
    access: ToolAccess


@dataclass(frozen=True, slots=True)
class ToolResult:
    content: str
    is_error: bool = False
    final_answer: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.content, str):
            raise TypeError("工具结果 content 必须是字符串")
        if self.final_answer is not None and not self.final_answer.strip():
            raise ValueError("final_answer 不能为空")
        if self.is_error and self.final_answer is not None:
            raise ValueError("错误工具结果不能同时结束 Agent")


@dataclass(frozen=True, slots=True)
class ToolContext:
    timeout: float
    permission_observer: Callable[[PermissionAudit], None] | None = None

    def __post_init__(self) -> None:
        if self.timeout <= 0:
            raise ValueError("工具 timeout 必须大于 0")


ToolHandler = Callable[
    [dict[str, Any], ToolContext],
    ToolResult | Awaitable[ToolResult],
]


class ToolRegistry:
    def __init__(self, *, approvals: ApprovalService | None = None) -> None:
        self._definitions: dict[str, ToolDefinition] = {}
        self._handlers: dict[str, ToolHandler] = {}
        self._validators: dict[str, Draft202012Validator] = {}
        self._approvals = approvals or ApprovalService(
            PermissionPolicy(mode=PermissionMode.READ_ONLY)
        )

    @property
    def definitions(self) -> tuple[ToolDefinition, ...]:
        return tuple(self._definitions.values())

    def register(self, definition: ToolDefinition, handler: ToolHandler) -> None:
        if not definition.name.strip():
            raise ValueError("工具 name 不能为空")
        if not definition.description.strip():
            raise ValueError("工具 description 不能为空")
        if definition.name in self._definitions:
            raise ValueError(f"工具名称重复: {definition.name}")
        try:
            Draft202012Validator.check_schema(dict(definition.parameters))
        except SchemaError as exc:
            raise ValueError(f"工具 JSON Schema 无效: {definition.name}") from exc
        self._definitions[definition.name] = definition
        self._handlers[definition.name] = handler
        self._validators[definition.name] = Draft202012Validator(definition.parameters)

    async def dispatch(self, call: ToolCall, *, context: ToolContext) -> ToolResult:
        definition = self._definitions.get(call.name)
        if definition is None:
            return self._error("unknown_tool", f"未知工具: {call.name}")
        try:
            arguments = json.loads(call.arguments)
        except json.JSONDecodeError as exc:
            return self._error("invalid_json", f"工具参数不是有效 JSON: {exc.msg}")
        if not isinstance(arguments, dict):
            return self._error("invalid_arguments", "工具参数顶层必须是 JSON 对象")
        try:
            self._validators[call.name].validate(arguments)
        except ValidationError as exc:
            return self._error("invalid_arguments", exc.message)

        try:
            authorization = await self._approvals.authorize(
                PermissionRequest(
                    call_id=call.id,
                    tool_name=call.name,
                    access=definition.access,
                    arguments=arguments,
                )
            )
        except asyncio.CancelledError:
            if context.permission_observer is not None:
                context.permission_observer(
                    PermissionAudit(
                        call_id=call.id,
                        outcome=PermissionOutcome.CANCELLED,
                        reason="审批等待已取消",
                    )
                )
            raise
        if context.permission_observer is not None:
            context.permission_observer(
                PermissionAudit(
                    call_id=call.id,
                    outcome=authorization.outcome,
                    reason=authorization.reason,
                )
            )
        if not authorization.allowed:
            error_type = {
                PermissionOutcome.DENIED: "permission_denied",
                PermissionOutcome.REJECTED: "approval_rejected",
                PermissionOutcome.UNAVAILABLE: "approval_unavailable",
            }[authorization.outcome]
            return self._error(error_type, authorization.reason)

        result = self._handlers[call.name](arguments, context)
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, ToolResult):
            raise TypeError("工具 handler 必须返回 ToolResult 或 awaitable ToolResult")
        return result

    @staticmethod
    def _error(error_type: str, message: str) -> ToolResult:
        content = json.dumps(
            {"error": {"type": error_type, "message": message}},
            ensure_ascii=False,
        )
        return ToolResult(content=content, is_error=True)
