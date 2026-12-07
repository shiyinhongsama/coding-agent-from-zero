import asyncio
import io
import json
import sys
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, Self

import pytest

from coding_agent import cli
from coding_agent.agent import AgentResult
from coding_agent.errors import StepLimitExceeded
from coding_agent.executor import CommandResult, ShellExecutor
from coding_agent.messages import ModelRequest, ModelResponse, ToolCall
from coding_agent.permissions import (
    ApprovalService,
    Decision,
    PermissionMode,
    PermissionPolicy,
    PermissionRule,
)
from coding_agent.review import GitDiffResult
from coding_agent.session_lock import SessionLock
from coding_agent.sessions import user_data_dir
from coding_agent.tools import ToolContext, ToolRegistry, ToolResult
from coding_agent.workspace import Workspace


class FinalModel:
    async def complete(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(content="CLI 完成", model=request.model)


class ClosableClient:
    def __init__(self) -> None:
        self.closed = False

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exception: object) -> None:
        self.closed = True


def set_model_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1/")


def assert_session_locks_released() -> None:
    for path in (user_data_dir() / "sessions").glob("*.jsonl.lock"):
        lock = SessionLock(path)
        lock.acquire()
        lock.release()


def cli_approvals(*, allow_shell: bool, allow_write: bool) -> ApprovalService:
    rules = []
    if allow_write:
        rules.extend(
            PermissionRule(tool=name, effect=Decision.ALLOW)
            for name in ("write_file", "edit_file")
        )
    if allow_shell:
        rules.append(PermissionRule(tool="shell", effect=Decision.ALLOW))
    return ApprovalService(PermissionPolicy(rules=tuple(rules)))


def test_help_supports_legacy_windows_console_encoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = io.BytesIO()
    stdout = io.TextIOWrapper(output, encoding="cp1252")
    monkeypatch.setattr(cli.sys, "stdout", stdout)

    with pytest.raises(SystemExit) as caught:
        cli.main(["--help"])

    assert caught.value.code == 0
    stdout.flush()
    assert "编码 Agent" in output.getvalue().decode("utf-8")


def test_shell_requires_explicit_opt_in(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_MODEL", "test-model")

    exit_code = cli.main(["--prompt", "读取仓库"])

    assert exit_code == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_allow_write_does_not_allow_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    async def unexpected_execute(command: str, *, timeout: float) -> CommandResult:
        raise AssertionError("allow_write 不得执行 Shell")

    monkeypatch.setattr(executor, "execute", unexpected_execute)
    registry = cli.build_tools(
        executor=executor,
        workspace=Workspace(tmp_path),
        approvals=cli_approvals(allow_write=True, allow_shell=False),
    )

    written = dispatch_tool(registry, "write_file", {"path": "a.txt", "content": "a"})
    shell = dispatch_tool(registry, "shell", {"command": "pwd"})

    assert written.is_error is False
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "a"
    assert json.loads(shell.content)["error"]["type"] == "approval_unavailable"


def test_allow_shell_does_not_allow_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    async def successful_execute(command: str, *, timeout: float) -> CommandResult:
        return CommandResult(exit_code=0, stdout="ok", stderr="", timed_out=False)

    monkeypatch.setattr(executor, "execute", successful_execute)
    registry = cli.build_tools(
        executor=executor,
        workspace=Workspace(tmp_path),
        approvals=cli_approvals(allow_write=False, allow_shell=True),
    )

    shell = dispatch_tool(registry, "shell", {"command": "pwd"})
    written = dispatch_tool(registry, "write_file", {"path": "b.txt", "content": "b"})

    assert shell.is_error is False
    assert json.loads(written.content)["error"]["type"] == "approval_unavailable"
    assert not (tmp_path / "b.txt").exists()


def dispatch_tool(
    registry: ToolRegistry,
    name: str,
    arguments: dict[str, object],
) -> ToolResult:
    return asyncio.run(
        registry.dispatch(
            ToolCall(id=f"{name}-call", name=name, arguments=json.dumps(arguments)),
            context=ToolContext(timeout=5.0),
        )
    )


def test_cli_records_failed_shell_result_for_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    async def failed_execute(command: str, *, timeout: float) -> CommandResult:
        return CommandResult(exit_code=1, stdout="", stderr="failed", timed_out=False)

    monkeypatch.setattr(executor, "execute", failed_execute)
    registry = cli.build_tools(
        executor=executor,
        workspace=Workspace(tmp_path),
        approvals=cli_approvals(allow_shell=True, allow_write=False),
    )

    shell_result = dispatch_tool(registry, "shell", {"command": "pytest -q"})
    finish_result = dispatch_tool(
        registry,
        "finish",
        {"summary": "修复", "verification_command": "pytest -q"},
    )

    assert shell_result.is_error is True
    assert json.loads(finish_result.content)["error"]["type"] == "verification_failed"


def test_cli_records_successful_shell_result_and_finishes_with_real_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = ShellExecutor(workspace=tmp_path)

    async def successful_execute(command: str, *, timeout: float) -> CommandResult:
        return CommandResult(exit_code=0, stdout="passed", stderr="", timed_out=False)

    monkeypatch.setattr(executor, "execute", successful_execute)

    class StubDiffProvider:
        def collect(self) -> GitDiffResult:
            return GitDiffResult(
                content="+    return a / b\n", truncated=False, total_chars=18
            )

    monkeypatch.setattr(
        cli, "GitDiffProvider", lambda workspace: StubDiffProvider(), raising=False
    )
    registry = cli.build_tools(
        executor=executor,
        workspace=Workspace(tmp_path),
        approvals=cli_approvals(allow_shell=True, allow_write=False),
    )

    missing = dispatch_tool(
        registry,
        "finish",
        {"summary": "修复", "verification_command": "pytest -q"},
    )
    dispatch_tool(registry, "shell", {"command": "pytest -q"})
    finished = dispatch_tool(
        registry,
        "finish",
        {"summary": "修复", "verification_command": "pytest -q"},
    )

    assert json.loads(missing.content)["error"]["type"] == "verification_required"
    assert finished.final_answer == finished.content
    assert json.loads(finished.content)["verification"]["exit_code"] == 0


def test_missing_api_key_is_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_MODEL", "test-model")

    exit_code = cli.main(["--prompt", "回答", "--allow-shell"])

    assert exit_code == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_missing_model_is_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_MODEL", raising=False)

    exit_code = cli.main(["--prompt", "回答", "--allow-shell"])

    assert exit_code == 2
    assert "OPENAI_MODEL" in capsys.readouterr().err


def test_blank_prompt_is_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)

    exit_code = cli.main(["--prompt", "   ", "--allow-shell"])

    assert exit_code == 2
    assert "--prompt 不能为空" in capsys.readouterr().err


def test_cli_prints_only_final_answer_to_stdout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: FinalModel(),
    )

    exit_code = cli.main(["--prompt", "直接回答，不执行命令"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == "CLI 完成\n"
    assert captured.err == ""
    assert client.closed is True


def test_runtime_error_uses_stderr_and_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: FinalModel(),
    )

    async def fail_run(self: cli.Agent, task: str) -> AgentResult:
        raise StepLimitExceeded("已达到最大步数限制: 8 步")

    monkeypatch.setattr(cli.Agent, "run", fail_run)

    exit_code = cli.main(["--prompt", "任务", "--allow-shell"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert "最大步数" in captured.err
    assert "test-key" not in captured.err
    assert_session_locks_released()


def test_nonpositive_budget_is_rejected_by_parser(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(
            [
                "--prompt",
                "任务",
                "--allow-shell",
                "--max-steps",
                "0",
            ]
        )

    assert caught.value.code == 2
    assert "必须大于 0" in capsys.readouterr().err


def test_cli_passes_budget_overrides_and_current_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: FinalModel(),
    )
    created = []

    class RecordingAgent:
        def __init__(self, *, model, tools, environment, config, session) -> None:
            self.model = model
            self.tools = tools
            self.environment = environment
            self.config = config
            self.session = session
            created.append(self)

        async def run(self, task: str) -> AgentResult:
            self.task = task
            return AgentResult(answer="参数完成", steps=1, messages=())

    monkeypatch.setattr(cli, "Agent", RecordingAgent)

    exit_code = cli.main(
        [
            "--prompt",
            "检查参数",
            "--allow-shell",
            "--allow-write",
            "--max-steps",
            "3",
            "--max-seconds",
            "45",
            "--command-timeout",
            "7",
            "--context-window-tokens",
            "16000",
        ]
    )

    assert exit_code == 0
    assert len(created) == 1
    assert created[0].config.max_steps == 3
    assert created[0].config.max_seconds == 45.0
    assert created[0].config.command_timeout == 7.0
    assert created[0].config.context_budget is not None
    assert created[0].config.context_budget.context_window_tokens == 16000
    assert created[0].task == "检查参数"
    assert created[0].session.messages == ()
    assert str(Path.cwd().resolve()) in created[0].environment
    assert [tool.name for tool in created[0].tools.definitions] == [
        "list_files",
        "read_file",
        "search_text",
        "write_file",
        "edit_file",
        "shell",
        "finish",
    ]
    schema = created[0].tools.definitions[-2].parameters
    assert schema["required"] == ["command"]


def test_ctrl_c_returns_130_after_agent_and_client_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)

    class BlockingAgent:
        started: asyncio.Event
        cleaned: asyncio.Event

        def __init__(self, *, model, tools, environment, config, session) -> None:
            self.session = session

        async def run(self, task: str) -> AgentResult:
            type(self).started.set()
            try:
                await asyncio.Event().wait()
            finally:
                type(self).cleaned.set()
            raise AssertionError("unreachable")

    monkeypatch.setattr(cli, "Agent", BlockingAgent)
    real_asyncio_run = asyncio.run

    def interrupting_run(coroutine: Coroutine[Any, Any, int]) -> int:
        async def interrupt() -> None:
            BlockingAgent.started = asyncio.Event()
            BlockingAgent.cleaned = asyncio.Event()
            task = asyncio.create_task(coroutine)
            await asyncio.wait_for(BlockingAgent.started.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert BlockingAgent.cleaned.is_set()

        real_asyncio_run(interrupt())
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.asyncio, "run", interrupting_run)

    exit_code = cli.main(["--prompt", "等待取消", "--allow-shell"])
    captured = capsys.readouterr()

    assert exit_code == 130
    assert BlockingAgent.cleaned.is_set()
    assert client.closed is True
    assert captured.out == ""
    assert "已取消" in captured.err
    assert_session_locks_released()


def test_cancelled_shell_is_not_recorded_as_finish_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        executor = ShellExecutor(workspace=tmp_path)

        async def blocking_execute(
            command: str,
            *,
            timeout: float,
        ) -> CommandResult:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        monkeypatch.setattr(executor, "execute", blocking_execute)
        registry = cli.build_tools(
            executor=executor,
            workspace=Workspace(tmp_path),
            approvals=cli_approvals(allow_shell=True, allow_write=False),
        )
        task = asyncio.create_task(
            registry.dispatch(
                ToolCall(
                    id="shell-cancel",
                    name="shell",
                    arguments='{"command":"pytest -q"}',
                ),
                context=ToolContext(timeout=5.0),
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        finish_result = await registry.dispatch(
            ToolCall(
                id="finish-after-cancel",
                name="finish",
                arguments=json.dumps(
                    {"summary": "不应完成", "verification_command": "pytest -q"}
                ),
            ),
            context=ToolContext(timeout=5.0),
        )
        error = json.loads(finish_result.content)["error"]
        assert error["type"] == "verification_required"

    asyncio.run(scenario())


def test_cli_resume_restores_recent_workspace_history(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    requests: list[ModelRequest] = []

    class RecordingModel:
        def __init__(self, answer: str) -> None:
            self.answer = answer

        async def complete(self, request: ModelRequest) -> ModelResponse:
            requests.append(request)
            return ModelResponse(content=self.answer, model=request.model)

    answers = iter(["第一次完成", "第二次完成"])
    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: RecordingModel(next(answers)),
    )

    assert cli.main(["--prompt", "第一次任务"]) == 0
    first_output = capsys.readouterr()
    assert first_output.out == "第一次完成\n"
    assert first_output.err == ""
    assert cli.main(["--prompt", "第二次任务", "--resume"]) == 0
    second_output = capsys.readouterr()
    assert second_output.out == "第二次完成\n"
    assert second_output.err == ""
    assert [message.content for message in requests[1].messages[1:]] == [
        "第一次任务",
        "第一次完成",
        "第二次任务",
    ]
    sessions_dir = user_data_dir() / "sessions"
    assert len(list(sessions_dir.glob("*.jsonl"))) == 1
    assert_session_locks_released()


def test_cli_resume_without_session_returns_one(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)

    exit_code = cli.main(["--prompt", "继续任务", "--resume"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert "当前工作区" in captured.err
    assert "test-key" not in captured.err


def test_cli_resume_rejects_last_failed_run_without_calling_model(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from coding_agent.errors import ModelError

    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    created = []

    class FailingModel:
        def __init__(self) -> None:
            created.append(self)

        async def complete(self, request: ModelRequest) -> ModelResponse:
            raise ModelError("offline")

    monkeypatch.setattr(cli, "OpenAICompatibleModel", lambda *, client: FailingModel())

    assert cli.main(["--prompt", "第一次任务"]) == 1
    first = capsys.readouterr()
    assert "offline" in first.err
    assert cli.main(["--prompt", "第二次任务", "--resume"]) == 1
    second = capsys.readouterr()
    assert "正常完成" in second.err
    assert len(created) == 1
    assert_session_locks_released()


def test_cli_without_resume_creates_distinct_sessions(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(cli, "OpenAICompatibleModel", lambda *, client: FinalModel())

    assert cli.main(["--prompt", "第一个独立任务"]) == 0
    assert cli.main(["--prompt", "第二个独立任务"]) == 0
    capsys.readouterr()
    sessions_dir = user_data_dir() / "sessions"
    assert len(list(sessions_dir.glob("*.jsonl"))) == 2
    assert_session_locks_released()


def test_configuration_error_does_not_create_empty_session(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_MODEL", "test-model")

    assert cli.main(["--prompt", "任务"]) == 2
    capsys.readouterr()
    assert not (user_data_dir() / "sessions").exists()


def install_recording_models(
    monkeypatch: pytest.MonkeyPatch, answers: list[str]
) -> list[ModelRequest]:
    requests: list[ModelRequest] = []
    remaining = iter(answers)

    class RecordingModel:
        def __init__(self, answer: str) -> None:
            self.answer = answer

        async def complete(self, request: ModelRequest) -> ModelResponse:
            requests.append(request)
            return ModelResponse(content=self.answer, model=request.model)

    monkeypatch.setattr(
        cli,
        "OpenAICompatibleModel",
        lambda *, client: RecordingModel(next(remaining)),
    )
    return requests


def session_records() -> list[dict[str, object]]:
    path = next((user_data_dir() / "sessions").glob("*.jsonl"))
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_cli_fork_and_switch_restore_only_selected_branch(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    requests = install_recording_models(
        monkeypatch, ["主线回答", "旁支回答", "切换完成"]
    )

    assert cli.main(["--prompt", "主线任务"]) == 0
    assert capsys.readouterr().out == "主线回答\n"
    first_records = session_records()
    fork_target = next(
        item["event_id"]
        for item in first_records
        if item["kind"] == "message" and item["payload"]["role"] == "user"
    )
    main_leaf = next(
        item["event_id"] for item in first_records if item["kind"] == "run_completed"
    )

    assert cli.main(["--prompt", "旁支任务", "--fork", fork_target]) == 0
    assert capsys.readouterr().out == "旁支回答\n"
    assert cli.main(["--prompt", "切换任务", "--switch", main_leaf]) == 0
    assert capsys.readouterr().out == "切换完成\n"

    assert [message.content for message in requests[1].messages[1:]] == [
        "主线任务",
        "旁支任务",
    ]
    assert [message.content for message in requests[2].messages[1:]] == [
        "主线任务",
        "主线回答",
        "切换任务",
    ]
    assert "旁支任务" not in [message.content for message in requests[2].messages]
    sessions_dir = user_data_dir() / "sessions"
    assert len(list(sessions_dir.glob("*.jsonl"))) == 1
    assert_session_locks_released()


@pytest.mark.parametrize(
    "arguments",
    [
        ["--resume", "--fork", "event-1"],
        ["--fork", "event-1", "--switch", "event-2"],
        ["--resume", "--switch", "event-2"],
    ],
)
def test_cli_session_selection_options_are_mutually_exclusive(
    arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["--prompt", "任务", *arguments])

    assert caught.value.code == 2
    assert "not allowed" in capsys.readouterr().err


@pytest.mark.parametrize("option", ["--fork", "--switch"])
def test_cli_blank_event_id_is_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    option: str,
) -> None:
    set_model_environment(monkeypatch)

    assert cli.main(["--prompt", "任务", option, "  "]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "EVENT_ID 不能为空" in captured.err
    assert not (user_data_dir() / "sessions").exists()


def test_cli_unknown_fork_target_returns_one_without_calling_model(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    requests = install_recording_models(monkeypatch, ["第一次回答"])
    assert cli.main(["--prompt", "第一次任务"]) == 0
    capsys.readouterr()
    path = next((user_data_dir() / "sessions").glob("*.jsonl"))
    original = path.read_bytes()

    assert cli.main(["--prompt", "第二次任务", "--fork", "missing"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "节点" in captured.err
    assert "test-key" not in captured.err
    assert len(requests) == 1
    assert path.read_bytes() == original
    assert_session_locks_released()


def test_cli_switch_rejects_non_leaf_without_changing_session(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    requests = install_recording_models(monkeypatch, ["第一次回答"])
    assert cli.main(["--prompt", "第一次任务"]) == 0
    capsys.readouterr()
    records = session_records()
    non_leaf = next(
        item["event_id"]
        for item in records
        if item["kind"] == "message" and item["payload"]["role"] == "user"
    )
    path = next((user_data_dir() / "sessions").glob("*.jsonl"))
    original = path.read_bytes()

    assert cli.main(["--prompt", "切换", "--switch", non_leaf]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "叶" in captured.err
    assert len(requests) == 1
    assert path.read_bytes() == original
    assert_session_locks_released()


def test_cli_explicit_fork_can_leave_failed_active_branch(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from coding_agent.errors import ModelError

    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    outcomes = iter(
        [ModelError("offline"), ModelResponse(content="分叉完成", model="test-model")]
    )
    requests: list[ModelRequest] = []

    class FailThenRespondModel:
        async def complete(self, request: ModelRequest) -> ModelResponse:
            requests.append(request)
            outcome = next(outcomes)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    monkeypatch.setattr(
        cli, "OpenAICompatibleModel", lambda *, client: FailThenRespondModel()
    )
    assert cli.main(["--prompt", "失败任务"]) == 1
    assert "offline" in capsys.readouterr().err
    fork_target = next(
        item["event_id"]
        for item in session_records()
        if item["kind"] == "message" and item["payload"]["role"] == "user"
    )

    assert cli.main(["--prompt", "恢复任务", "--fork", fork_target]) == 0
    captured = capsys.readouterr()
    assert captured.out == "分叉完成\n"
    assert captured.err == ""
    assert [message.content for message in requests[1].messages[1:]] == [
        "失败任务",
        "恢复任务",
    ]
    assert_session_locks_released()


def test_all_builtin_tools_are_visible_under_read_only(tmp_path: Path) -> None:
    approvals = ApprovalService(PermissionPolicy(PermissionMode.READ_ONLY))
    registry = cli.build_tools(
        executor=ShellExecutor(workspace=tmp_path),
        workspace=Workspace(tmp_path),
        approvals=approvals,
    )

    assert [tool.name for tool in registry.definitions] == [
        "list_files",
        "read_file",
        "search_text",
        "write_file",
        "edit_file",
        "shell",
        "finish",
    ]


def test_permission_mode_defaults_to_supervised() -> None:
    args = cli.build_parser().parse_args(["--prompt", "任务"])

    assert args.permission_mode == "supervised"
    assert args.trust_workspace is False


def test_autonomous_requires_current_invocation_trust(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    set_model_environment(monkeypatch)

    exit_code = cli.main(["--prompt", "修改代码", "--permission-mode", "autonomous"])

    assert exit_code == 2
    assert "信任" in capsys.readouterr().err
    assert not (user_data_dir() / "sessions").exists()


@pytest.mark.parametrize("option", ["--allow-write", "--allow-shell"])
def test_read_only_rejects_conflicting_legacy_allow_flags(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    option: str,
) -> None:
    set_model_environment(monkeypatch)

    exit_code = cli.main(
        ["--prompt", "修改代码", "--permission-mode", "read-only", option]
    )

    assert exit_code == 2
    assert "read-only" in capsys.readouterr().err
    assert not (user_data_dir() / "sessions").exists()


def test_autonomous_rejects_legacy_wildcard_shell_allow(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    set_model_environment(monkeypatch)

    exit_code = cli.main(
        [
            "--prompt",
            "修改代码",
            "--permission-mode",
            "autonomous",
            "--trust-workspace",
            "--allow-shell",
        ]
    )

    assert exit_code == 2
    assert "精确 command" in capsys.readouterr().err
    assert not (user_data_dir() / "sessions").exists()


def test_terminal_approval_writes_prompt_only_to_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from coding_agent.permissions import ApprovalRequest

    monkeypatch.setattr("builtins.input", lambda: " YES ")
    response = asyncio.run(
        cli.TerminalApprovalHandler().request(
            ApprovalRequest(
                call_id="write-1", tool_name="write_file", summary="write_file: a.txt"
            )
        )
    )
    captured = capsys.readouterr()

    assert response.approved is True
    assert captured.out == ""
    assert "write_file: a.txt" in captured.err


def test_terminal_approval_eof_is_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from coding_agent.permissions import ApprovalRequest

    def eof() -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    response = asyncio.run(
        cli.TerminalApprovalHandler().request(
            ApprovalRequest(call_id="write-1", tool_name="write_file", summary="write")
        )
    )

    assert response.approved is False
    assert response.feedback == "审批输入不可用"


class WriteThenFinalModel:
    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if len(self.requests) == 1:
            return ModelResponse(
                content="",
                model=request.model,
                tool_calls=(
                    ToolCall(
                        id="write-1",
                        name="write_file",
                        arguments=json.dumps({"path": "created.txt", "content": "new"}),
                    ),
                ),
            )
        return ModelResponse(content="处理完成", model=request.model)


def install_write_then_final_model(
    monkeypatch: pytest.MonkeyPatch,
) -> WriteThenFinalModel:
    model = WriteThenFinalModel()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: ClosableClient())
    monkeypatch.setattr(cli, "OpenAICompatibleModel", lambda *, client: model)
    return model


def test_non_interactive_supervised_write_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.chdir(tmp_path)
    model = install_write_then_final_model(monkeypatch)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: False)

    def unexpected_input() -> str:
        raise AssertionError("非交互运行不得读取键盘")

    monkeypatch.setattr("builtins.input", unexpected_input)

    exit_code = cli.main(["--prompt", "创建文件"])
    captured = capsys.readouterr()

    assert exit_code == 0, captured.err
    assert captured.out == "处理完成\n"
    assert captured.err == ""
    assert not (tmp_path / "created.txt").exists()
    feedback = model.requests[1].messages[-1].content
    assert json.loads(feedback)["error"]["type"] == "approval_unavailable"


def test_interactive_approval_executes_once_without_polluting_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.chdir(tmp_path)
    model = install_write_then_final_model(monkeypatch)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: True)
    answers = iter(["y"])
    monkeypatch.setattr("builtins.input", lambda: next(answers))

    exit_code = cli.main(["--prompt", "创建文件"])
    captured = capsys.readouterr()

    assert exit_code == 0, captured.err
    assert captured.out == "处理完成\n"
    assert "write_file: created.txt" in captured.err
    assert "new" not in captured.err
    assert (tmp_path / "created.txt").read_text(encoding="utf-8") == "new"
    assert json.loads(model.requests[1].messages[-1].content)["type"] == "file_written"


def test_invalid_trusted_project_config_precedes_session_creation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.chdir(tmp_path)
    config = tmp_path / ".coding-agent" / "permissions.toml"
    config.parent.mkdir()
    config.write_text("not valid TOML [", encoding="utf-8")

    exit_code = cli.main(["--prompt", "任务", "--trust-workspace"])

    assert exit_code == 2
    assert "permissions.toml" in capsys.readouterr().err
    assert not (user_data_dir() / "sessions").exists()


def test_executor_defaults_to_local() -> None:
    args = cli.build_parser().parse_args(["--prompt", "任务"])

    assert args.executor == "local"
    assert args.docker_image == "python:3.12-alpine"


def test_create_executor_selects_docker(tmp_path: Path) -> None:
    executor = cli.create_executor(
        backend="docker",
        workspace=tmp_path,
        docker_image="python:3.12-alpine",
    )

    assert isinstance(executor, cli.DockerExecutor)
    assert "backend=docker" in executor.description
    assert "network=none" in executor.description


def test_non_interactive_autonomous_rejects_local_before_session(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: False)

    exit_code = cli.main(
        [
            "--prompt",
            "任务",
            "--permission-mode",
            "autonomous",
            "--trust-workspace",
            "--executor",
            "local",
        ]
    )

    assert exit_code == 2
    assert "docker" in capsys.readouterr().err
    assert not (user_data_dir() / "sessions").exists()


def test_interactive_autonomous_keeps_local_executor_compatible(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(cli, "OpenAICompatibleModel", lambda *, client: FinalModel())
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: True)

    exit_code = cli.main(
        [
            "--prompt",
            "直接回答",
            "--permission-mode",
            "autonomous",
            "--trust-workspace",
            "--executor",
            "local",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == "CLI 完成\n"
    assert captured.err == ""


def test_recover_cli_prints_safe_diagnostics_and_only_answer_to_stdout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from coding_agent.events import RunStarted, StepStarted, ToolCallStarted
    from coding_agent.messages import Message
    from coding_agent.sessions import JsonlSessionStore

    set_model_environment(monkeypatch)
    client = ClosableClient()
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda **kwargs: client)
    requests: list[ModelRequest] = []

    class RecoveryModel:
        async def complete(self, request: ModelRequest) -> ModelResponse:
            requests.append(request)
            return ModelResponse(content="恢复后的回答", model=request.model)

    monkeypatch.setattr(cli, "OpenAICompatibleModel", lambda *, client: RecoveryModel())
    store = JsonlSessionStore(user_data_dir())
    root = Path.cwd().resolve()
    secret_call = ToolCall(
        id="call-recover",
        name="write_file",
        arguments='{"path":"secret-argument","content":"secret-argument"}',
    )
    with store.create(root) as writer:
        writer.append_event(
            RunStarted(run_id="run-old", turn_id="turn-old", sequence=1, task="旧任务")
        )
        writer.append_event(
            StepStarted(run_id="run-old", turn_id="turn-old", sequence=2, step=1)
        )
        writer.append_message(
            Message(role="assistant", content="", tool_calls=(secret_call,)),
            run_id="run-old",
            turn_id="turn-old",
        )
        writer.append_event(
            ToolCallStarted(
                run_id="run-old",
                turn_id="turn-old",
                sequence=3,
                step=1,
                call=secret_call,
            )
        )

    recover_calls: list[Path] = []
    original_recover = cli.JsonlSessionStore.recover_latest

    def record_recover(self: cli.JsonlSessionStore, workspace: Path):
        recover_calls.append(workspace)
        return original_recover(self, workspace)

    def unexpected_create(self: cli.JsonlSessionStore, workspace: Path):
        raise AssertionError("--recover 不得创建新会话")

    def unexpected_resume(self: cli.JsonlSessionStore, workspace: Path):
        raise AssertionError("--recover 不得走普通 resume")

    monkeypatch.setattr(cli.JsonlSessionStore, "recover_latest", record_recover)
    monkeypatch.setattr(cli.JsonlSessionStore, "create", unexpected_create)
    monkeypatch.setattr(cli.JsonlSessionStore, "resume_latest", unexpected_resume)

    exit_code = cli.main(["--prompt", "恢复后的新任务", "--recover"])
    captured = capsys.readouterr()

    assert exit_code == 0, captured.err
    assert recover_calls == [root]
    assert "--recover" in cli.build_parser().format_help()
    assert "run-old" in captured.err
    assert "call-recover" in captured.err
    assert "write_file" in captured.err
    assert "secret-argument" not in captured.err
    assert captured.out.strip() == "恢复后的回答"
    diagnostic = requests[0].messages[-2]
    assert diagnostic.role == "tool"
    assert diagnostic.tool_call_id == "call-recover"
    assert json.loads(diagnostic.content)["error"]["type"] == "tool_interrupted"


@pytest.mark.parametrize(
    "option",
    [
        ["--resume"],
        ["--fork", "event-1"],
        ["--switch", "event-1"],
    ],
)
def test_recover_is_mutually_exclusive_with_other_session_options(
    option: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["--prompt", "任务", "--recover", *option])

    assert caught.value.code == 2
    assert "not allowed" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("stdin_tty", "stdout_tty", "stderr_tty"),
    [
        (False, True, True),
        (True, False, True),
        (True, True, False),
        (False, False, False),
    ],
)
def test_no_prompt_requires_all_terminal_streams(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stdin_tty: bool,
    stdout_tty: bool,
    stderr_tty: bool,
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin_tty)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout_tty)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: stderr_tty)

    assert cli.main([]) == 2
    assert "--prompt" in capsys.readouterr().err


def test_full_tty_without_prompt_dispatches_to_repl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    calls = []

    async def repl(args):
        calls.append(args)
        return 0

    monkeypatch.setattr(cli, "_run_repl", repl)
    assert cli.main([]) == 0
    assert len(calls) == 1
    assert calls[0].prompt is None


def test_prompt_uses_single_mode_even_on_full_tty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    single_calls = []
    repl_calls = []

    async def single(args):
        single_calls.append(args.prompt)
        return 0

    async def repl(args):
        repl_calls.append(args)
        return 0

    monkeypatch.setattr(cli, "_run_single", single)
    monkeypatch.setattr(cli, "_run_repl", repl)
    assert cli.main(["--prompt", "/help"]) == 0
    assert single_calls == ["/help"]
    assert repl_calls == []


def test_repl_factory_rebuilds_session_components_and_reuses_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coding_agent.events import EventDispatcher
    from coding_agent.sessions import JsonlSessionStore

    set_model_environment(monkeypatch)
    monkeypatch.chdir(tmp_path)
    client = ClosableClient()
    client_calls = []

    def make_client(**kwargs):
        client_calls.append(kwargs)
        return client

    monkeypatch.setattr(cli.httpx, "AsyncClient", make_client)
    shared_model = FinalModel()
    model_calls = []

    def make_model(*, client):
        model_calls.append(client)
        return shared_model

    monkeypatch.setattr(cli, "OpenAICompatibleModel", make_model)

    workspaces = []
    real_workspace = cli.Workspace

    def make_workspace(root):
        workspace = real_workspace(root)
        workspaces.append(workspace)
        return workspace

    monkeypatch.setattr(cli, "Workspace", make_workspace)
    executors = []
    real_create_executor = cli.create_executor

    def recording_executor(**kwargs):
        executor = real_create_executor(**kwargs)
        executors.append(executor)
        return executor

    monkeypatch.setattr(cli, "create_executor", recording_executor)
    registries = []
    real_build_tools = cli.build_tools

    def recording_build_tools(**kwargs):
        registry = real_build_tools(**kwargs)
        registries.append(registry)
        return registry

    monkeypatch.setattr(cli, "build_tools", recording_build_tools)
    approvals = []
    real_approval_service = cli.ApprovalService

    def recording_approvals(*args, **kwargs):
        service = real_approval_service(*args, **kwargs)
        approvals.append(service)
        return service

    monkeypatch.setattr(cli, "ApprovalService", recording_approvals)
    journals = []
    real_journal = cli.CommandJournal

    def recording_journal():
        journal = real_journal()
        journals.append(journal)
        return journal

    monkeypatch.setattr(cli, "CommandJournal", recording_journal)
    finishes = []
    real_finish = cli.FinishTool

    def recording_finish(**kwargs):
        finish = real_finish(**kwargs)
        finishes.append(finish)
        return finish

    monkeypatch.setattr(cli, "FinishTool", recording_finish)

    agents = []
    agent_writers = []

    class RecordingAgent:
        def __init__(self, *, model, tools, environment, config, events, session):
            self.model = model
            self.tools = tools
            self.environment = environment
            self.config = config
            self.events = events
            self.session = session
            agents.append(self)
            agent_writers.append(session)

    monkeypatch.setattr(cli, "Agent", RecordingAgent)
    factory_calls = []

    class FakeTerminal:
        def __init__(self, **kwargs):
            self.factory = kwargs["agent_factory"]

        async def run(self, initial):
            second = JsonlSessionStore(user_data_dir()).create(tmp_path)
            with initial, second:
                for writer in (initial, second):
                    events = EventDispatcher()
                    approval = cli.TerminalApprovalHandler()
                    factory_calls.append((writer, events, approval))
                    self.factory(writer, events, approval)
            return 0

    monkeypatch.setattr(cli, "Terminal", FakeTerminal)
    args = cli.build_parser().parse_args(["--context-window-tokens", "16000"])
    assert asyncio.run(cli._run_repl(args)) == 0

    assert len(client_calls) == 1
    assert client.closed is True
    assert model_calls == [client]
    assert len(factory_calls) == 2
    assert len(agents) == 2
    assert all(agent.model is shared_model for agent in agents)
    assert all(agent.config.context_budget is not None for agent in agents)
    assert all(
        agent.config.context_budget.context_window_tokens == 16000 for agent in agents
    )
    assert len(workspaces) == 3
    assert workspaces[-1] is not workspaces[-2]
    for values in (executors, registries, approvals, journals, finishes, agents):
        assert len(values) == 2
        assert values[0] is not values[1]
    assert factory_calls[0][1] is not factory_calls[1][1]
    assert factory_calls[0][2] is not factory_calls[1][2]
    assert agent_writers[0] is factory_calls[0][0]
    assert agent_writers[1] is factory_calls[1][0]
    assert agents[0].session is not factory_calls[1][0]


def test_help_mentions_repl_conditions_and_command_help() -> None:
    help_text = cli.build_parser().format_help()

    assert "stdin/stdout/stderr" in help_text
    assert "/help" in help_text


def test_context_window_argument_is_optional() -> None:
    disabled = cli.build_parser().parse_args(["--prompt", "任务"])
    enabled = cli.build_parser().parse_args(
        ["--prompt", "任务", "--context-window-tokens", "16000"]
    )

    assert cli.context_budget_from_args(disabled) is None
    enabled_budget = cli.context_budget_from_args(enabled)
    assert enabled_budget is not None
    assert enabled_budget.context_window_tokens == 16000
