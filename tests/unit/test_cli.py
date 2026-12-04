import asyncio
import io
import json
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, Self

import pytest

from coding_agent import cli
from coding_agent.agent import AgentResult
from coding_agent.errors import StepLimitExceeded
from coding_agent.executor import CommandResult, ShellExecutor
from coding_agent.messages import ModelRequest, ModelResponse, ToolCall
from coding_agent.review import GitDiffResult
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


def tool_names(root: Path, allow_shell: bool, allow_write: bool) -> list[str]:
    registry = cli.build_tools(
        executor=ShellExecutor(workspace=root),
        workspace=Workspace(root),
        allow_shell=allow_shell,
        allow_write=allow_write,
    )
    return [tool.name for tool in registry.definitions]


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


def test_shell_is_opt_in_and_read_tools_are_always_available(tmp_path: Path) -> None:
    assert tool_names(tmp_path, allow_shell=False, allow_write=False) == [
        "list_files",
        "read_file",
        "search_text",
    ]
    assert tool_names(tmp_path, allow_shell=True, allow_write=False) == [
        "list_files",
        "read_file",
        "search_text",
        "shell",
        "finish",
    ]


@pytest.mark.parametrize(
    ("allow_write", "allow_shell", "expected"),
    [
        (False, False, ["list_files", "read_file", "search_text"]),
        (
            False,
            True,
            ["list_files", "read_file", "search_text", "shell", "finish"],
        ),
        (
            True,
            False,
            ["list_files", "read_file", "search_text", "write_file", "edit_file"],
        ),
        (
            True,
            True,
            [
                "list_files",
                "read_file",
                "search_text",
                "write_file",
                "edit_file",
                "shell",
                "finish",
            ],
        ),
    ],
)
def test_write_and_shell_have_independent_opt_ins(
    tmp_path: Path,
    allow_write: bool,
    allow_shell: bool,
    expected: list[str],
) -> None:
    assert (
        tool_names(tmp_path, allow_write=allow_write, allow_shell=allow_shell)
        == expected
    )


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
        allow_shell=True,
        allow_write=False,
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
        allow_shell=True,
        allow_write=False,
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
    assert list((user_data_dir() / "sessions").glob("*.jsonl.lock")) == []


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
        ]
    )

    assert exit_code == 0
    assert len(created) == 1
    assert created[0].config.max_steps == 3
    assert created[0].config.max_seconds == 45.0
    assert created[0].config.command_timeout == 7.0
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
    assert list((user_data_dir() / "sessions").glob("*.jsonl.lock")) == []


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
            allow_shell=True,
            allow_write=False,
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
    assert list(sessions_dir.glob("*.jsonl.lock")) == []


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
    assert list((user_data_dir() / "sessions").glob("*.jsonl.lock")) == []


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
    assert list(sessions_dir.glob("*.jsonl.lock")) == []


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
    assert list(sessions_dir.glob("*.jsonl.lock")) == []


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
    assert list((user_data_dir() / "sessions").glob("*.jsonl.lock")) == []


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
    assert list((user_data_dir() / "sessions").glob("*.jsonl.lock")) == []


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
    assert list((user_data_dir() / "sessions").glob("*.jsonl.lock")) == []
