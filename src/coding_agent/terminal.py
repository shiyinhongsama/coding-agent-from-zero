from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from coding_agent.agent import Agent
from coding_agent.errors import AgentError, SessionError
from coding_agent.events import (
    AgentEvent,
    EventDispatcher,
    ModelResponseReceived,
    ModelTextDelta,
    RunCancelled,
    RunCompleted,
    RunFailed,
    StepStarted,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.permissions import (
    ApprovalHandler,
    ApprovalRequest,
    ApprovalResponse,
)
from coding_agent.sessions import JsonlSessionStore, SessionWriter
from coding_agent.terminal_render import TerminalRenderer, safe_text, single_line

AgentFactory = Callable[
    [SessionWriter, EventDispatcher, ApprovalHandler],
    Agent,
]


@dataclass(frozen=True, slots=True)
class TerminalStatus:
    model: str
    permission_mode: str
    executor: str
    workspace: Path


class ReplApprovalHandler:
    def __init__(
        self,
        *,
        renderer: TerminalRenderer,
        read_line: Callable[[], str],
        output: TextIO,
        state_changed: Callable[[str], None],
    ) -> None:
        self._renderer = renderer
        self._read_line = read_line
        self._output = output
        self._state_changed = state_changed

    async def request(self, request: ApprovalRequest) -> ApprovalResponse:
        self._state_changed("waiting_approval")
        try:
            self._renderer.before_input()
            self._output.write("需要批准工具调用：\n")
            self._output.write(single_line(request.summary, 160) + "\n")
            self._output.write("输入 y 或 yes 批准，其他输入拒绝。\n")
            self._output.flush()
            try:
                answer = self._read_line()
            except EOFError:
                return ApprovalResponse(approved=False, feedback="审批输入不可用")
            except KeyboardInterrupt:
                raise asyncio.CancelledError from None
            approved = answer.strip().casefold() in {"y", "yes"}
            return ApprovalResponse(
                approved=approved,
                feedback="" if approved else "用户拒绝本次调用",
            )
        finally:
            self._state_changed("executing_tool")


@dataclass(slots=True)
class _ActiveSession:
    writer: SessionWriter
    agent: Agent
    events: EventDispatcher
    renderer: TerminalRenderer
    unsubscribers: tuple[Callable[[], None], ...]


class Terminal:
    _STATES = {
        "no_session",
        "idle",
        "waiting_model",
        "receiving_response",
        "waiting_approval",
        "executing_tool",
        "completed",
        "failed",
        "cancelled",
    }

    def __init__(
        self,
        *,
        store: JsonlSessionStore,
        workspace: Path,
        agent_factory: AgentFactory,
        status: TerminalStatus,
        read_line: Callable[[], str],
        output: TextIO,
    ) -> None:
        self._store = store
        self._workspace = workspace.expanduser().resolve()
        self._agent_factory = agent_factory
        self._status = status
        self._read_line = read_line
        self._output = output
        self._active: _ActiveSession | None = None
        self._state = "no_session"
        self._terminal_event_seen = False

    async def run(self, initial: SessionWriter) -> int:
        try:
            self._activate(initial)
        except BaseException:
            initial.close()
            raise
        try:
            while True:
                self._write_prompt()
                try:
                    line = self._read_line()
                except EOFError:
                    return 0
                except KeyboardInterrupt:
                    self._output.write("\n")
                    self._output.flush()
                    continue
                task = line.strip()
                if not task:
                    continue
                if task.startswith("/"):
                    if await self._command(task):
                        return 0
                    continue
                if self._active is None:
                    self._output.write("无活动会话；请先执行 /new 或 /resume。\n")
                    self._output.flush()
                    continue
                self._terminal_event_seen = False
                self._set_state("waiting_model")
                try:
                    await self._active.agent.run(task, stream=True)
                except asyncio.CancelledError:
                    if self._active is not None:
                        self._state = "idle"
                except (SessionError, OSError) as exc:
                    self._output.write(f"会话失败：{single_line(str(exc), 300)}\n")
                    self._output.flush()
                    self._close_active()
                except AgentError as exc:
                    self._state = "idle"
                    if not self._terminal_event_seen:
                        self._output.write(f"运行失败：{safe_text(str(exc))}\n")
                        self._output.flush()
        finally:
            self._close_active()

    def _activate(self, writer: SessionWriter) -> None:
        events = EventDispatcher()
        renderer = TerminalRenderer(self._output)
        approval = ReplApprovalHandler(
            renderer=renderer,
            read_line=self._read_line,
            output=self._output,
            state_changed=self._set_state,
        )
        agent = self._agent_factory(writer, events, approval)
        unsubscribers = (
            events.subscribe(renderer.handle),
            events.subscribe(self._observe),
        )
        self._active = _ActiveSession(
            writer=writer,
            agent=agent,
            events=events,
            renderer=renderer,
            unsubscribers=unsubscribers,
        )
        self._state = "idle"

    def _close_active(self) -> None:
        active = self._active
        self._active = None
        self._state = "no_session"
        if active is None:
            return
        try:
            for unsubscribe in active.unsubscribers:
                unsubscribe()
        finally:
            active.writer.close()

    def _set_state(self, state: str) -> None:
        if state not in self._STATES:
            raise ValueError(f"未知终端状态: {state}")
        self._state = state

    def _observe(self, event: AgentEvent) -> None:
        if isinstance(event, StepStarted):
            self._state = "waiting_model"
        elif isinstance(event, (ModelTextDelta, ModelResponseReceived)):
            self._state = "receiving_response"
        elif isinstance(event, (ToolCallStarted, ToolResultReceived)):
            self._state = "executing_tool"
        elif isinstance(event, RunCompleted):
            self._state = "completed"
            self._terminal_event_seen = True
        elif isinstance(event, RunFailed):
            self._state = "failed"
            self._terminal_event_seen = True
        elif isinstance(event, RunCancelled):
            self._state = "cancelled"
            self._terminal_event_seen = True

    async def _command(self, line: str) -> bool:
        command, _, arguments = line.partition(" ")
        if command not in {"/help", "/status", "/new", "/resume", "/exit"}:
            self._command_error("未知命令")
            return False
        if arguments.strip():
            self._command_error(f"{command} 不接受参数")
            return False
        if command == "/exit":
            return True
        if command == "/help":
            self._output.write(
                "可用命令：\n"
                "/help 显示帮助\n"
                "/status 显示模型、权限、执行器、工作区、会话和状态\n"
                "/new 关闭当前会话并创建新会话\n"
                "/resume 关闭当前会话并恢复最近正常完成的会话\n"
                "/exit 退出终端\n"
            )
        elif command == "/status":
            session_id = self._active.writer.session_id if self._active else "none"
            self._output.write(
                f"model: {self._status.model}\n"
                f"permission: {self._status.permission_mode}\n"
                f"executor: {self._status.executor}\n"
                f"workspace: {self._status.workspace}\n"
                f"session: {session_id}\n"
                f"state: {self._state}\n"
            )
        else:
            self._close_active()
            writer: SessionWriter | None = None
            try:
                if command == "/new":
                    writer = self._store.create(self._workspace)
                else:
                    writer = self._store.resume_latest(self._workspace)
                self._activate(writer)
            except Exception as exc:
                if writer is not None:
                    writer.close()
                self._output.write(f"无法切换会话：{single_line(str(exc), 300)}\n")
            self._output.flush()
        self._output.flush()
        return False

    def _command_error(self, message: str) -> None:
        self._output.write(f"命令错误：{message}\n")
        self._output.flush()

    def _write_prompt(self) -> None:
        if self._active is not None:
            self._active.renderer.before_input()
        prompt = (
            "coding-agent> "
            if self._active is not None
            else "coding-agent(no-session)> "
        )
        self._output.write(prompt)
        self._output.flush()
