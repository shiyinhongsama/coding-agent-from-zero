from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from coding_agent.errors import ConfigurationError


class PermissionMode(StrEnum):
    READ_ONLY = "read-only"
    SUPERVISED = "supervised"
    AUTONOMOUS = "autonomous"


class ToolAccess(StrEnum):
    READ = "read"
    WRITE = "write"
    SHELL = "shell"


class Decision(StrEnum):
    DENY = "deny"
    ASK = "ask"
    ALLOW = "allow"


@dataclass(frozen=True, slots=True)
class PermissionRule:
    tool: str
    effect: Decision
    command: str | None = None

    def __post_init__(self) -> None:
        if not self.tool.strip():
            raise ValueError("权限规则 tool 不能为空")
        if self.command is not None:
            if self.tool != "shell":
                raise ValueError("command 只允许用于 shell 规则")
            if not self.command.strip():
                raise ValueError("shell 规则 command 不能为空")

    def matches(self, request: PermissionRequest) -> bool:
        if self.tool not in {"*", request.tool_name}:
            return False
        return self.command is None or request.arguments.get("command") == self.command


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    call_id: str
    tool_name: str
    access: ToolAccess
    arguments: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    decision: Decision
    reason: str


_DANGEROUS_MARKERS = (
    "rm -rf",
    "sudo ",
    "remove-item",
    "git reset --hard",
    "git clean",
    "mkfs",
    "shutdown",
    "reboot",
    "format ",
)


def _has_dangerous_marker(command: str) -> bool:
    normalized = " ".join(command.casefold().split())
    return any(marker in normalized for marker in _DANGEROUS_MARKERS)


class PermissionPolicy:
    def __init__(
        self,
        mode: PermissionMode = PermissionMode.SUPERVISED,
        *,
        rules: Iterable[PermissionRule] = (),
        trusted: bool = False,
    ) -> None:
        self._mode = PermissionMode(mode)
        self._rules = tuple(rules)
        if self._mode is PermissionMode.AUTONOMOUS:
            if not trusted:
                raise ConfigurationError("autonomous 需要显式信任当前工作区")
            if any(
                rule.effect is Decision.ALLOW
                and rule.tool in {"*", "shell"}
                and rule.command is None
                for rule in self._rules
            ):
                raise ConfigurationError(
                    "autonomous 的 Shell allow 必须限定精确 command；"
                    "tool='*' 不允许隐式放开 Shell"
                )

    def evaluate(self, request: PermissionRequest) -> PolicyDecision:
        matching = tuple(rule for rule in self._rules if rule.matches(request))
        if matching:
            for decision in (Decision.DENY, Decision.ASK, Decision.ALLOW):
                if any(rule.effect is decision for rule in matching):
                    selected = decision
                    break
            decision = selected
            reason = f"rule:{decision.value}"
        else:
            decision = self._default(request.access)
            reason = f"mode:{self._mode.value}"
        if (
            self._mode is PermissionMode.READ_ONLY
            and request.access is not ToolAccess.READ
        ):
            return PolicyDecision(Decision.DENY, "mode:read-only")
        if (
            self._mode is PermissionMode.AUTONOMOUS
            and request.access is ToolAccess.SHELL
            and decision is Decision.ALLOW
        ):
            exact_allow = any(
                rule.effect is Decision.ALLOW and rule.command is not None
                for rule in matching
            )
            if not exact_allow or _has_dangerous_marker(
                str(request.arguments["command"])
            ):
                return PolicyDecision(
                    Decision.DENY, "autonomous:shell-not-explicitly-safe"
                )
        return PolicyDecision(decision, reason)

    def _default(self, access: ToolAccess) -> Decision:
        if self._mode is PermissionMode.READ_ONLY:
            return Decision.ALLOW if access is ToolAccess.READ else Decision.DENY
        if self._mode is PermissionMode.SUPERVISED:
            return Decision.ALLOW if access is ToolAccess.READ else Decision.ASK
        if access is ToolAccess.SHELL:
            return Decision.DENY
        return Decision.ALLOW


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    call_id: str
    tool_name: str
    summary: str


@dataclass(frozen=True, slots=True)
class ApprovalResponse:
    approved: bool
    feedback: str = ""


class ApprovalHandler(Protocol):
    async def request(self, request: ApprovalRequest) -> ApprovalResponse: ...


class PermissionOutcome(StrEnum):
    ALLOWED = "allowed"
    APPROVED = "approved"
    DENIED = "denied"
    REJECTED = "rejected"
    UNAVAILABLE = "approval_unavailable"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Authorization:
    outcome: PermissionOutcome
    reason: str

    @property
    def allowed(self) -> bool:
        return self.outcome in {PermissionOutcome.ALLOWED, PermissionOutcome.APPROVED}


@dataclass(frozen=True, slots=True)
class PermissionAudit:
    call_id: str
    outcome: PermissionOutcome
    reason: str


def _summary(request: PermissionRequest) -> str:
    if request.access is ToolAccess.SHELL:
        return f"{request.tool_name}: {request.arguments['command']}"
    path = request.arguments.get("path")
    return request.tool_name if path is None else f"{request.tool_name}: {path}"


class ApprovalService:
    def __init__(
        self,
        policy: PermissionPolicy,
        handler: ApprovalHandler | None = None,
    ) -> None:
        self._policy = policy
        self._handler = handler

    async def authorize(self, request: PermissionRequest) -> Authorization:
        selected = self._policy.evaluate(request)
        if selected.decision is Decision.ALLOW:
            return Authorization(PermissionOutcome.ALLOWED, selected.reason)
        if selected.decision is Decision.DENY:
            return Authorization(PermissionOutcome.DENIED, selected.reason)
        if self._handler is None:
            return Authorization(PermissionOutcome.UNAVAILABLE, "当前没有可用审批界面")
        response = await self._handler.request(
            ApprovalRequest(
                call_id=request.call_id,
                tool_name=request.tool_name,
                summary=_summary(request),
            )
        )
        if response.approved:
            return Authorization(PermissionOutcome.APPROVED, "用户批准本次调用")
        return Authorization(
            PermissionOutcome.REJECTED,
            response.feedback.strip() or "用户拒绝本次调用",
        )
