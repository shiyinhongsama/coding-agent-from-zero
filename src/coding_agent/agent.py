import asyncio
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from coding_agent.compaction import Compactor
from coding_agent.context_budget import (
    ContextBudget,
    ModelView,
    UsageBaseline,
    compact_view,
)
from coding_agent.errors import (
    CompactionError,
    ConsecutiveErrorLimitExceeded,
    ContextOverflowError,
    ModelResponseError,
    StepLimitExceeded,
    TimeLimitExceeded,
)
from coding_agent.events import (
    AgentEvent,
    CompactionReason,
    CompactionRecorded,
    EventDispatcher,
    ModelResponseReceived,
    ModelTextDelta,
    PermissionChecked,
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunStarted,
    StepStarted,
    ToolCallStarted,
    ToolResultReceived,
)
from coding_agent.messages import Message, ModelRequest, ModelResponse
from coding_agent.model import (
    Model,
    ModelStreamDone,
    ModelStreamText,
    StreamingModel,
)
from coding_agent.permissions import PermissionAudit
from coding_agent.sessions import SessionSink
from coding_agent.tools import ToolContext, ToolRegistry, ToolResult

_SYSTEM_PROMPT = """你是一个最小编码 Agent。通过已注册工具完成需要本机操作的任务。
任务完成时，直接给出最终文本；不要编造工具结果。
工作目录不是安全沙箱；只执行与用户任务直接相关、可读性明确的命令。
当前执行环境：{environment}
"""

_EMPTY_RESPONSE_FEEDBACK = """响应既没有工具调用，也没有最终回答。
请调用一个已注册工具，或直接给出非空最终回答。
"""


@dataclass(frozen=True, slots=True)
class AgentConfig:
    model: str
    max_tokens: int = 2048
    max_steps: int = 8
    max_seconds: float = 120.0
    command_timeout: float = 20.0
    max_consecutive_errors: int = 2
    context_budget: ContextBudget | None = None

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("model 不能为空")
        if self.max_tokens <= 0:
            raise ValueError("max_tokens 必须大于 0")
        if self.max_steps <= 0:
            raise ValueError("max_steps 必须大于 0")
        if self.max_seconds <= 0:
            raise ValueError("max_seconds 必须大于 0")
        if self.command_timeout <= 0:
            raise ValueError("command_timeout 必须大于 0")
        if self.max_consecutive_errors <= 0:
            raise ValueError("max_consecutive_errors 必须大于 0")
        if self.context_budget is not None:
            self.context_budget.validate_for_output(self.max_tokens)


@dataclass(frozen=True, slots=True)
class AgentResult:
    answer: str
    steps: int
    messages: tuple[Message, ...]


def _new_id() -> str:
    return uuid.uuid4().hex


class Agent:
    def __init__(
        self,
        *,
        model: Model,
        tools: ToolRegistry,
        environment: str,
        config: AgentConfig,
        clock: Callable[[], float] = time.monotonic,
        events: EventDispatcher | None = None,
        id_factory: Callable[[], str] = _new_id,
        session: SessionSink | None = None,
    ) -> None:
        self._model = model
        self._tools = tools
        self._environment = environment
        self._config = config
        self._clock = clock
        self._events = events
        self._id_factory = id_factory
        self._session = session

    async def run(self, task: str, *, stream: bool = False) -> AgentResult:
        if not task.strip():
            raise ValueError("task 不能为空")
        run_id = self._id_factory()
        turn_id = self._id_factory()
        sequence = 0
        publication_failed = False

        def next_sequence() -> int:
            nonlocal sequence
            sequence += 1
            return sequence

        def publish(event: AgentEvent) -> None:
            nonlocal publication_failed
            try:
                if self._session is not None:
                    self._session.append_event(event)
                if self._events is not None:
                    self._events.emit(event)
            except BaseException:
                publication_failed = True
                raise

        def publish_temporary(event: AgentEvent) -> None:
            if self._events is not None:
                self._events.emit(event)

        active_step: int | None = None
        try:
            publish(
                RunStarted(
                    run_id=run_id,
                    turn_id=turn_id,
                    sequence=next_sequence(),
                    task=task,
                )
            )
            started = self._clock()
            system_message = Message(
                role="system",
                content=_SYSTEM_PROMPT.format(environment=self._environment),
            )
            history = [] if self._session is None else list(self._session.messages)
            messages = [system_message, *history]
            view = ModelView() if self._session is None else self._session.model_view()
            local_origin = 0
            token_baseline = UsageBaseline()
            compactor = (
                None
                if self._config.context_budget is None
                else Compactor(
                    model=self._model,
                    model_name=self._config.model,
                    task_max_tokens=self._config.max_tokens,
                    task_system=system_message.content,
                    task_tools=self._tools.definitions,
                    budget=self._config.context_budget,
                )
            )

            def append_message(message: Message) -> None:
                nonlocal publication_failed, view, local_origin
                messages.append(message)
                if self._session is None:
                    local_origin += 1
                    view = view.append(message, f"local:{local_origin}")
                    return
                try:
                    self._session.append_message(
                        message, run_id=run_id, turn_id=turn_id
                    )
                    view = self._session.model_view()
                except BaseException:
                    publication_failed = True
                    raise

            append_message(Message(role="user", content=task))
            current_user_event_id = view.origins[-1]

            def current_request() -> ModelRequest:
                return ModelRequest(
                    messages=(system_message, *view.messages),
                    model=self._config.model,
                    max_tokens=self._config.max_tokens,
                    tools=self._tools.definitions,
                )

            async def compact_once(reason: CompactionReason, step: int) -> None:
                nonlocal view
                if compactor is None:
                    raise CompactionError("未配置上下文预算，不能压缩")
                plan = await compactor.compact(
                    view,
                    current_user_event_id=current_user_event_id,
                    reason=reason,
                )
                event = CompactionRecorded(
                    run_id=run_id,
                    turn_id=turn_id,
                    sequence=next_sequence(),
                    step=step,
                    summary=plan.summary,
                    first_kept_message_event_id=plan.first_kept_message_event_id,
                    reason=plan.reason,
                    estimated_before=plan.estimated_before,
                    estimated_after=plan.estimated_after,
                    summary_usage=plan.summary_usage,
                )
                if self._session is None:
                    publish(event)
                    view = compact_view(
                        view,
                        summary=plan.summary,
                        first_kept_message_event_id=plan.first_kept_message_event_id,
                        compaction_event_id=self._id_factory(),
                    )
                else:
                    publish(event)
                    view = self._session.model_view()
                token_baseline.invalidate()
                actual_after = token_baseline.estimate(
                    view,
                    system_prompt=system_message.content,
                    tools=self._tools.definitions,
                )
                if actual_after != plan.estimated_after:
                    raise CompactionError("持久化后的模型视图与压缩估算不一致")

            async def prepare_request(
                step: int,
            ) -> tuple[ModelRequest, ModelView, bool]:
                compacted = False
                if compactor is not None:
                    budget = self._config.context_budget
                    assert budget is not None
                    estimated = token_baseline.estimate(
                        view,
                        system_prompt=system_message.content,
                        tools=self._tools.definitions,
                    )
                    if estimated > budget.input_budget(self._config.max_tokens):
                        await compact_once("threshold", step)
                        compacted = True
                return current_request(), view, compacted

            async def complete_with_budget(
                request: ModelRequest,
                request_view: ModelView,
                compacted: bool,
                step: int,
            ) -> tuple[ModelResponse, ModelView]:
                try:
                    return await self._model.complete(request), request_view
                except ContextOverflowError:
                    if compactor is None or compacted:
                        raise
                await compact_once("overflow", step)
                return await self._model.complete(current_request()), view

            async def stream_once(
                request: ModelRequest,
                step: int,
                on_text: Callable[[str], None],
            ) -> ModelResponse:
                fragments: list[str] = []
                response: ModelResponse | None = None
                done = False
                async for item in self._model.stream(request):
                    if done:
                        raise ModelResponseError("最终流事件后仍有模型输出")
                    if isinstance(item, ModelStreamText):
                        fragments.append(item.text)
                        on_text(item.text)
                        continue
                    if not isinstance(item, ModelStreamDone):
                        raise ModelResponseError("未知模型流事件")
                    response = item.response
                    done = True
                if response is None:
                    raise ModelResponseError("模型流缺少最终响应")
                if "".join(fragments) != response.content:
                    raise ModelResponseError("流式文本与最终响应不一致")
                if response.stop_reason == "length" and response.tool_calls:
                    raise ModelResponseError("工具调用在 length 停止原因下可能已截断")
                return response

            async def stream_with_budget(
                request: ModelRequest,
                request_view: ModelView,
                compacted: bool,
                step: int,
            ) -> tuple[ModelResponse, ModelView]:
                emitted = False

                def publish_delta(text: str) -> None:
                    nonlocal emitted
                    emitted = True
                    publish_temporary(
                        ModelTextDelta(
                            run_id=run_id,
                            turn_id=turn_id,
                            sequence=next_sequence(),
                            step=step,
                            text=text,
                        )
                    )

                try:
                    return await stream_once(request, step, publish_delta), request_view
                except ContextOverflowError:
                    if emitted or compactor is None or compacted:
                        raise
                await compact_once("overflow", step)
                return await stream_once(current_request(), step, publish_delta), view

            steps = 0
            consecutive_errors = 0

            while True:
                if steps >= self._config.max_steps:
                    raise StepLimitExceeded(
                        f"已达到最大步数限制: {self._config.max_steps} 步"
                    )
                if self._remaining(started) <= 0:
                    raise TimeLimitExceeded("Agent 已达到总时间限制")

                active_step = steps + 1
                publish(
                    StepStarted(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=next_sequence(),
                        step=active_step,
                    )
                )
                (
                    model_request,
                    request_view,
                    compaction_attempted,
                ) = await prepare_request(active_step)
                response: ModelResponse
                if stream and isinstance(self._model, StreamingModel):
                    response, request_view = await stream_with_budget(
                        model_request, request_view, compaction_attempted, active_step
                    )
                else:
                    response, request_view = await complete_with_budget(
                        model_request, request_view, compaction_attempted, active_step
                    )
                token_baseline.record(
                    request_view,
                    response.usage,
                    system_prompt=system_message.content,
                    tools=self._tools.definitions,
                )
                steps += 1
                append_message(
                    Message(
                        role="assistant",
                        content=response.content,
                        tool_calls=response.tool_calls,
                    )
                )
                publish(
                    ModelResponseReceived(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=next_sequence(),
                        step=steps,
                        response=response,
                    )
                )

                if not response.tool_calls:
                    if response.content.strip():
                        active_step = None
                        publish(
                            RunCompleted(
                                run_id=run_id,
                                turn_id=turn_id,
                                sequence=next_sequence(),
                                answer=response.content,
                                steps=steps,
                            )
                        )
                        return AgentResult(
                            answer=response.content,
                            steps=steps,
                            messages=tuple(messages),
                        )
                    consecutive_errors += 1
                    if consecutive_errors >= self._config.max_consecutive_errors:
                        raise ConsecutiveErrorLimitExceeded("模型响应达到连续错误限制")
                    append_message(
                        Message(role="user", content=_EMPTY_RESPONSE_FEEDBACK)
                    )
                    active_step = None
                    continue

                def observe_permission(
                    audit: PermissionAudit, *, step: int = steps
                ) -> None:
                    publish(
                        PermissionChecked(
                            run_id=run_id,
                            turn_id=turn_id,
                            sequence=next_sequence(),
                            step=step,
                            call_id=audit.call_id,
                            outcome=audit.outcome,
                            reason=audit.reason,
                        )
                    )

                step_failed = False
                for call in response.tool_calls:
                    remaining = self._remaining(started)
                    if remaining <= 0:
                        raise TimeLimitExceeded("Agent 在工具执行前达到时间限制")
                    publish(
                        ToolCallStarted(
                            run_id=run_id,
                            turn_id=turn_id,
                            sequence=next_sequence(),
                            step=steps,
                            call=call,
                        )
                    )
                    result = await self._tools.dispatch(
                        call,
                        context=ToolContext(
                            timeout=min(self._config.command_timeout, remaining),
                            permission_observer=observe_permission,
                        ),
                    )
                    terminal = (
                        result.final_answer is not None
                        and len(response.tool_calls) == 1
                    )
                    if result.final_answer is not None and not terminal:
                        result = ToolResult(
                            content=json.dumps(
                                {
                                    "error": {
                                        "type": "invalid_finish",
                                        "message": (
                                            "完成工具必须独占一次模型响应；"
                                            "请先处理其他工具结果，再单独调用完成工具。"
                                        ),
                                    }
                                },
                                ensure_ascii=False,
                            ),
                            is_error=True,
                        )
                    append_message(
                        Message(
                            role="tool",
                            content=result.content,
                            tool_call_id=call.id,
                        )
                    )
                    publish(
                        ToolResultReceived(
                            run_id=run_id,
                            turn_id=turn_id,
                            sequence=next_sequence(),
                            step=steps,
                            call_id=call.id,
                            result=result,
                        )
                    )
                    if result.final_answer is not None and terminal:
                        final_answer = result.final_answer
                        active_step = None
                        publish(
                            RunCompleted(
                                run_id=run_id,
                                turn_id=turn_id,
                                sequence=next_sequence(),
                                answer=final_answer,
                                steps=steps,
                            )
                        )
                        return AgentResult(
                            answer=final_answer,
                            steps=steps,
                            messages=tuple(messages),
                        )
                    step_failed = step_failed or result.is_error

                if step_failed:
                    consecutive_errors += 1
                    if consecutive_errors >= self._config.max_consecutive_errors:
                        raise ConsecutiveErrorLimitExceeded(
                            "工具或响应达到连续错误限制"
                        )
                else:
                    consecutive_errors = 0
                active_step = None
        except asyncio.CancelledError:
            if not publication_failed:
                publish(
                    RunCancelled(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=next_sequence(),
                        step=active_step,
                    )
                )
            raise
        except Exception as exc:
            if not publication_failed:
                publish(
                    RunFailed(
                        run_id=run_id,
                        turn_id=turn_id,
                        sequence=next_sequence(),
                        error_type=type(exc).__name__,
                        message=str(exc),
                    )
                )
            raise

    def _remaining(self, started: float) -> float:
        elapsed = self._clock() - started
        return self._config.max_seconds - elapsed
