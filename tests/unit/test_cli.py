import io
import json
from pathlib import Path

import pytest

from coding_agent import cli
from coding_agent.agent import AgentResult
from coding_agent.errors import StepLimitExceeded
from coding_agent.executor import CommandResult, ShellExecutor
from coding_agent.messages import ModelRequest, ModelResponse, ToolCall
from coding_agent.review import GitDiffResult
from coding_agent.tools import ToolContext
from coding_agent.workspace import Workspace


class FinalModel:
    def complete(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(content="CLI 完成", model=request.model)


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
    registry: object,
    name: str,
    arguments: dict[str, object],
) -> object:
    return registry.dispatch(
        ToolCall(id=f"{name}-call", name=name, arguments=json.dumps(arguments)),
        context=ToolContext(timeout=5.0),
    )


def test_cli_records_failed_shell_result_for_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = ShellExecutor(workspace=tmp_path)
    monkeypatch.setattr(
        executor,
        "execute",
        lambda command, timeout: CommandResult(
            exit_code=1, stdout="", stderr="failed", timed_out=False
        ),
    )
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
    monkeypatch.setattr(
        executor,
        "execute",
        lambda command, timeout: CommandResult(
            exit_code=0, stdout="passed", stderr="", timed_out=False
        ),
    )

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
    monkeypatch.setattr(
        cli.Agent,
        "run",
        lambda self, task: (_ for _ in ()).throw(
            StepLimitExceeded("已达到最大步数限制: 8 步")
        ),
    )

    exit_code = cli.main(["--prompt", "任务", "--allow-shell"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert "最大步数" in captured.err
    assert "test-key" not in captured.err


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
        def __init__(self, *, model, tools, environment, config) -> None:
            self.model = model
            self.tools = tools
            self.environment = environment
            self.config = config
            created.append(self)

        def run(self, task: str) -> AgentResult:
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
