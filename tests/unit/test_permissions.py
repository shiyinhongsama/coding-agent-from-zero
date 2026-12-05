import asyncio

import pytest

from coding_agent.errors import ConfigurationError
from coding_agent.permissions import (
    ApprovalResponse,
    ApprovalService,
    Decision,
    PermissionMode,
    PermissionOutcome,
    PermissionPolicy,
    PermissionRequest,
    PermissionRule,
    ToolAccess,
)


def request(
    access: ToolAccess,
    *,
    tool: str = "write_file",
    command: str | None = None,
) -> PermissionRequest:
    arguments = {"command": command} if command is not None else {"path": "demo.py"}
    return PermissionRequest(
        call_id="call-1", tool_name=tool, access=access, arguments=arguments
    )


@pytest.mark.parametrize(
    ("mode", "access", "expected"),
    [
        (PermissionMode.READ_ONLY, ToolAccess.READ, Decision.ALLOW),
        (PermissionMode.READ_ONLY, ToolAccess.WRITE, Decision.DENY),
        (PermissionMode.SUPERVISED, ToolAccess.WRITE, Decision.ASK),
        (PermissionMode.SUPERVISED, ToolAccess.SHELL, Decision.ASK),
        (PermissionMode.AUTONOMOUS, ToolAccess.WRITE, Decision.ALLOW),
        (PermissionMode.AUTONOMOUS, ToolAccess.SHELL, Decision.DENY),
    ],
)
def test_mode_defaults(mode, access, expected) -> None:
    policy = PermissionPolicy(mode, trusted=mode is PermissionMode.AUTONOMOUS)
    result = policy.evaluate(
        request(
            access,
            tool="shell" if access is ToolAccess.SHELL else "write_file",
        )
    )
    assert result.decision is expected


def test_deny_outranks_ask_and_allow_regardless_of_rule_order() -> None:
    policy = PermissionPolicy(
        rules=(
            PermissionRule(tool="write_file", effect=Decision.ALLOW),
            PermissionRule(tool="*", effect=Decision.DENY),
            PermissionRule(tool="write_file", effect=Decision.ASK),
        )
    )
    result = policy.evaluate(request(ToolAccess.WRITE))
    assert result.decision is Decision.DENY
    assert result.reason == "rule:deny"


def test_read_only_cannot_be_elevated_by_allow_rule() -> None:
    policy = PermissionPolicy(
        PermissionMode.READ_ONLY,
        rules=(PermissionRule(tool="write_file", effect=Decision.ALLOW),),
    )
    assert policy.evaluate(request(ToolAccess.WRITE)).decision is Decision.DENY


def test_autonomous_shell_allows_only_the_exact_command_string() -> None:
    policy = PermissionPolicy(
        PermissionMode.AUTONOMOUS,
        trusted=True,
        rules=(
            PermissionRule(
                tool="shell",
                effect=Decision.ALLOW,
                command="python -m pytest -q",
            ),
        ),
    )

    exact = policy.evaluate(
        request(ToolAccess.SHELL, tool="shell", command="python -m pytest -q")
    )
    whitespace_changed = policy.evaluate(
        request(ToolAccess.SHELL, tool="shell", command="python  -m pytest -q")
    )
    case_changed = policy.evaluate(
        request(ToolAccess.SHELL, tool="shell", command="Python -m pytest -q")
    )

    assert exact.decision is Decision.ALLOW
    assert whitespace_changed.decision is Decision.DENY
    assert case_changed.decision is Decision.DENY


def test_autonomous_dangerous_command_fails_closed_despite_exact_allow() -> None:
    command = "git reset --hard"
    policy = PermissionPolicy(
        PermissionMode.AUTONOMOUS,
        trusted=True,
        rules=(PermissionRule(tool="shell", effect=Decision.ALLOW, command=command),),
    )

    result = policy.evaluate(request(ToolAccess.SHELL, tool="shell", command=command))

    assert result.decision is Decision.DENY
    assert result.reason == "autonomous:shell-not-explicitly-safe"


@pytest.mark.parametrize("tool", ["shell", "*"])
def test_autonomous_rejects_wildcard_shell_allow(tool: str) -> None:
    with pytest.raises(ConfigurationError, match="精确 command"):
        PermissionPolicy(
            PermissionMode.AUTONOMOUS,
            trusted=True,
            rules=(PermissionRule(tool=tool, effect=Decision.ALLOW),),
        )


def test_autonomous_requires_explicit_trust() -> None:
    with pytest.raises(ConfigurationError, match="信任"):
        PermissionPolicy(PermissionMode.AUTONOMOUS)


def test_command_is_only_valid_for_shell_rules() -> None:
    with pytest.raises(ValueError, match="只允许用于 shell"):
        PermissionRule(
            tool="write_file",
            effect=Decision.ALLOW,
            command="python -m pytest -q",
        )


class RecordingHandler:
    def __init__(self, approved: bool) -> None:
        self.approved = approved
        self.requests = []

    async def request(self, request):
        self.requests.append(request)
        return ApprovalResponse(approved=self.approved, feedback="请换一种方案")


def test_only_ask_calls_handler_and_rejection_is_structured() -> None:
    async def scenario() -> None:
        handler = RecordingHandler(approved=False)
        service = ApprovalService(
            PermissionPolicy(
                rules=(PermissionRule(tool="write_file", effect=Decision.ALLOW),)
            ),
            handler,
        )
        allowed = await service.authorize(request(ToolAccess.WRITE))
        assert allowed.outcome is PermissionOutcome.ALLOWED
        assert handler.requests == []

        asking = ApprovalService(PermissionPolicy(), handler)
        rejected = await asking.authorize(request(ToolAccess.WRITE))
        assert rejected.outcome is PermissionOutcome.REJECTED
        assert rejected.allowed is False
        assert rejected.reason == "请换一种方案"
        assert handler.requests[0].summary == "write_file: demo.py"

    asyncio.run(scenario())


def test_ask_without_handler_fails_closed() -> None:
    async def scenario() -> None:
        service = ApprovalService(PermissionPolicy())
        result = await service.authorize(request(ToolAccess.WRITE))
        assert result.outcome is PermissionOutcome.UNAVAILABLE
        assert result.allowed is False

    asyncio.run(scenario())


def test_approval_summary_omits_write_content_and_approval_allows() -> None:
    async def scenario() -> None:
        handler = RecordingHandler(approved=True)
        service = ApprovalService(PermissionPolicy(), handler)
        result = await service.authorize(
            PermissionRequest(
                call_id="call-write",
                tool_name="write_file",
                access=ToolAccess.WRITE,
                arguments={
                    "path": "demo.py",
                    "content": "secret file contents",
                    "old_text": "secret old text",
                    "new_text": "secret new text",
                },
            )
        )

        assert result.outcome is PermissionOutcome.APPROVED
        assert result.allowed is True
        approval = handler.requests[0]
        assert approval.summary == "write_file: demo.py"
        assert "secret" not in approval.summary
        assert not hasattr(approval, "arguments")

    asyncio.run(scenario())


def test_shell_approval_summary_contains_the_complete_command() -> None:
    async def scenario() -> None:
        handler = RecordingHandler(approved=False)
        service = ApprovalService(PermissionPolicy(), handler)
        command = "python -m pytest tests/unit/test_permissions.py -q"
        await service.authorize(
            request(ToolAccess.SHELL, tool="shell", command=command)
        )

        assert handler.requests[0].summary == f"shell: {command}"

    asyncio.run(scenario())
