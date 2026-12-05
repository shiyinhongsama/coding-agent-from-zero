import asyncio
import json

import pytest

from coding_agent.messages import ToolCall
from coding_agent.permissions import (
    ApprovalResponse,
    ApprovalService,
    Decision,
    PermissionOutcome,
    PermissionPolicy,
    PermissionRule,
    ToolAccess,
)
from coding_agent.tools import (
    ToolContext,
    ToolDefinition,
    ToolRegistry,
    ToolResult,
)


def definition(access: ToolAccess = ToolAccess.SHELL) -> ToolDefinition:
    return ToolDefinition(
        name="shell",
        description="Run a command",
        access=access,
        parameters={
            "type": "object",
            "properties": {"command": {"type": "string", "minLength": 1}},
            "required": ["command"],
            "additionalProperties": False,
        },
    )


def allow_tool(tool: str) -> ApprovalService:
    return ApprovalService(
        PermissionPolicy(rules=(PermissionRule(tool=tool, effect=Decision.ALLOW),))
    )


def allowed_registry() -> ToolRegistry:
    return ToolRegistry(approvals=allow_tool("shell"))


def context() -> ToolContext:
    return ToolContext(timeout=5.0)


def dispatch(registry: ToolRegistry, call: ToolCall) -> ToolResult:
    return asyncio.run(registry.dispatch(call, context=context()))


def test_registry_defines_and_dispatches_valid_call() -> None:
    registry = allowed_registry()
    observed: list[tuple[dict[str, object], float]] = []

    def handler(arguments: dict[str, object], context: ToolContext) -> ToolResult:
        observed.append((arguments, context.timeout))
        return ToolResult(content="ok")

    registry.register(definition(), handler)
    result = dispatch(
        registry,
        ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
    )

    assert result == ToolResult(content="ok")
    assert observed == [({"command": "pwd"}, 5.0)]
    assert registry.definitions == (definition(),)


def test_duplicate_tool_name_is_rejected() -> None:
    registry = ToolRegistry()
    registry.register(definition(), lambda arguments, context: ToolResult("first"))
    with pytest.raises(ValueError, match="重复"):
        registry.register(definition(), lambda arguments, context: ToolResult("second"))


def test_invalid_schema_is_rejected_at_registration() -> None:
    registry = ToolRegistry()
    invalid = ToolDefinition(
        name="bad",
        description="bad",
        parameters={"type": 42},
        access=ToolAccess.READ,
    )
    with pytest.raises(ValueError, match="Schema"):
        registry.register(invalid, lambda arguments, context: ToolResult("never"))


@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        ("missing", "{}", "未知工具"),
        ("shell", "not-json", "JSON"),
        ("shell", "[]", "对象"),
        ("shell", "{}", "command"),
        ("shell", '{"command":1}', "string"),
        ("shell", '{"command":"pwd","extra":true}', "extra"),
    ],
)
def test_invalid_call_never_runs_handler(
    name: str, arguments: str, message: str
) -> None:
    registry = allowed_registry()
    calls: list[dict[str, object]] = []
    registry.register(
        definition(),
        lambda arguments, context: calls.append(arguments) or ToolResult("unexpected"),
    )

    result = dispatch(
        registry,
        ToolCall(id="call-1", name=name, arguments=arguments),
    )

    assert result.is_error is True
    assert message in result.content
    assert calls == []


def test_invalid_call_does_not_request_permission() -> None:
    class ExplodingApprovals:
        async def authorize(self, request):
            raise AssertionError("参数无效时不得请求权限")

    registry = ToolRegistry(approvals=ExplodingApprovals())
    calls = []
    registry.register(
        definition(),
        lambda arguments, context: calls.append(arguments) or ToolResult("unexpected"),
    )

    result = dispatch(
        registry,
        ToolCall(id="call-1", name="shell", arguments="{}"),
    )

    assert json.loads(result.content)["error"]["type"] == "invalid_arguments"
    assert calls == []


def test_permission_denial_never_runs_handler() -> None:
    registry = ToolRegistry()
    calls = []
    audits = []
    registry.register(
        definition(),
        lambda arguments, context: calls.append(arguments) or ToolResult("unexpected"),
    )

    result = asyncio.run(
        registry.dispatch(
            ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
            context=ToolContext(timeout=5.0, permission_observer=audits.append),
        )
    )

    assert result.is_error is True
    assert json.loads(result.content)["error"]["type"] == "permission_denied"
    assert calls == []
    assert [audit.outcome for audit in audits] == [PermissionOutcome.DENIED]


def test_error_content_is_json_for_consistent_tool_feedback() -> None:
    registry = allowed_registry()
    registry.register(definition(), lambda arguments, context: ToolResult("unused"))
    result = dispatch(
        registry,
        ToolCall(id="call-1", name="shell", arguments="{}"),
    )
    payload = json.loads(result.content)
    assert payload["error"]["type"] == "invalid_arguments"
    assert "command" in payload["error"]["message"]


def test_terminal_result_must_be_non_empty_and_successful() -> None:
    assert ToolResult(content="done", final_answer="完成").final_answer == "完成"

    with pytest.raises(ValueError, match="final_answer"):
        ToolResult(content="bad", final_answer="  ")

    with pytest.raises(ValueError, match="错误"):
        ToolResult(content="bad", is_error=True, final_answer="不能终止")


def test_registry_awaits_async_handler_and_propagates_cancellation() -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        cleaned = asyncio.Event()
        registry = allowed_registry()

        async def handler(
            arguments: dict[str, object],
            context: ToolContext,
        ) -> ToolResult:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()
            return ToolResult(content="unreachable")

        registry.register(definition(), handler)
        task = asyncio.create_task(
            registry.dispatch(
                ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
                context=context(),
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned.is_set()

    asyncio.run(scenario())


def test_registry_dispatch_is_awaitable_for_sync_handler() -> None:
    registry = allowed_registry()
    registry.register(
        definition(),
        lambda arguments, context: ToolResult(content="sync-ok"),
    )

    result = dispatch(
        registry,
        ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
    )

    assert result == ToolResult(content="sync-ok")


@pytest.mark.parametrize(
    ("handler", "expected_outcome", "error_type"),
    [
        (None, PermissionOutcome.UNAVAILABLE, "approval_unavailable"),
    ],
)
def test_ask_without_interface_returns_structured_error(
    handler, expected_outcome, error_type
) -> None:
    registry = ToolRegistry(approvals=ApprovalService(PermissionPolicy(), handler))
    calls = []
    audits = []
    registry.register(
        definition(),
        lambda arguments, context: calls.append(arguments) or ToolResult("unexpected"),
    )

    result = asyncio.run(
        registry.dispatch(
            ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
            context=ToolContext(timeout=5.0, permission_observer=audits.append),
        )
    )

    assert json.loads(result.content)["error"]["type"] == error_type
    assert calls == []
    assert [audit.outcome for audit in audits] == [expected_outcome]


def test_user_rejection_returns_structured_error_without_running_handler() -> None:
    class RejectingHandler:
        async def request(self, request):
            return ApprovalResponse(approved=False, feedback="请换一种方案")

    registry = ToolRegistry(
        approvals=ApprovalService(PermissionPolicy(), RejectingHandler())
    )
    calls = []
    audits = []
    registry.register(
        definition(),
        lambda arguments, context: calls.append(arguments) or ToolResult("unexpected"),
    )

    result = asyncio.run(
        registry.dispatch(
            ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
            context=ToolContext(timeout=5.0, permission_observer=audits.append),
        )
    )

    assert json.loads(result.content)["error"]["type"] == "approval_rejected"
    assert "请换一种方案" in result.content
    assert calls == []
    assert [audit.outcome for audit in audits] == [PermissionOutcome.REJECTED]


def test_cancelling_approval_audits_cancellation_without_tool_result() -> None:
    async def scenario() -> None:
        started = asyncio.Event()

        class BlockingHandler:
            async def request(self, request):
                started.set()
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

        registry = ToolRegistry(
            approvals=ApprovalService(PermissionPolicy(), BlockingHandler())
        )
        calls = []
        audits = []
        registry.register(
            definition(),
            lambda arguments, context: (
                calls.append(arguments) or ToolResult("unexpected")
            ),
        )
        task = asyncio.create_task(
            registry.dispatch(
                ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
                context=ToolContext(timeout=5.0, permission_observer=audits.append),
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task
        assert calls == []
        assert [audit.outcome for audit in audits] == [PermissionOutcome.CANCELLED]

    asyncio.run(scenario())


def test_permission_observer_failure_prevents_tool_execution() -> None:
    registry = allowed_registry()
    calls = []
    registry.register(
        definition(),
        lambda arguments, context: calls.append(arguments) or ToolResult("unexpected"),
    )

    def broken_observer(audit) -> None:
        raise RuntimeError("observer failed")

    with pytest.raises(RuntimeError, match="observer failed"):
        asyncio.run(
            registry.dispatch(
                ToolCall(id="call-1", name="shell", arguments='{"command":"pwd"}'),
                context=ToolContext(
                    timeout=5.0,
                    permission_observer=broken_observer,
                ),
            )
        )
    assert calls == []
