import json
import os
import subprocess
import sys
from pathlib import Path

from coding_agent.sessions import JsonlSessionStore

PROGRAM = r"""
import asyncio
import json
import os
import sys
from pathlib import Path

from coding_agent.agent import Agent, AgentConfig
from coding_agent.cli import print_recovery_report
from coding_agent.messages import ModelResponse, ToolCall
from coding_agent.permissions import (
    ApprovalService,
    PermissionMode,
    PermissionPolicy,
    ToolAccess,
)
from coding_agent.sessions import JsonlSessionStore
from coding_agent.tools import ToolDefinition, ToolRegistry, ToolResult


class CrashModel:
    async def complete(self, request):
        return ModelResponse(
            content="",
            model=request.model,
            tool_calls=(
                ToolCall(
                    id="call-crash",
                    name="crash_after_write",
                    arguments='{"purpose":"side-effect"}',
                ),
            ),
        )


class RecoveryModel:
    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(content="恢复后的新回答", model=request.model)


async def main():
    data_dir = Path(sys.argv[1])
    workspace = Path(sys.argv[2])
    marker = Path(sys.argv[3])
    mode = sys.argv[4]
    store = JsonlSessionStore(data_dir)

    if mode == "resume":
        with store.resume_latest(workspace):
            pass
        print("普通恢复完成")
        return

    if mode == "recover":
        session = store.recover_latest(workspace)
        assert session.recovery_report is not None
        print_recovery_report(session.recovery_report, stream=sys.stderr)
        model = RecoveryModel()
        tools = ToolRegistry()
    else:
        session = store.create(workspace)
        model = CrashModel()

        def crash_after_write(arguments, context):
            with marker.open("a", encoding="utf-8") as stream:
                stream.write("called\n")
                stream.flush()
                os.fsync(stream.fileno())
            os._exit(17)

        approvals = ApprovalService(
            PermissionPolicy(PermissionMode.AUTONOMOUS, trusted=True)
        )
        tools = ToolRegistry(approvals=approvals)
        tools.register(
            ToolDefinition(
                name="crash_after_write",
                description="写入测试 marker 后强制终止当前临时进程",
                parameters={
                    "type": "object",
                    "properties": {"purpose": {"type": "string"}},
                    "required": ["purpose"],
                    "additionalProperties": False,
                },
                access=ToolAccess.WRITE,
            ),
            crash_after_write,
        )

    with session:
        agent = Agent(
            model=model,
            tools=tools,
            environment="test",
            config=AgentConfig(model="fake-model"),
            session=session,
        )
        result = await agent.run("崩溃任务" if mode == "crash" else "恢复后的新任务")

    diagnostics = []
    if mode == "recover":
        for message in model.requests[0].messages:
            if message.role != "tool":
                continue
            diagnostics.append(json.loads(message.content)["error"]["type"])
    print(
        json.dumps(
            {"answer": result.answer, "diagnostics": diagnostics},
            ensure_ascii=False,
        )
    )


asyncio.run(main())
"""


def run_process(
    *,
    data_dir: Path,
    workspace: Path,
    marker: Path,
    mode: str,
) -> subprocess.CompletedProcess[str]:
    command = [sys.executable]
    if sys.flags.no_site:
        command.append("-S")
    command.extend(["-c", PROGRAM, str(data_dir), str(workspace), str(marker), mode])
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        command,
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def session_records(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_crash_recovery_does_not_replay_side_effect(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    data_dir = tmp_path / "data"
    marker = workspace / "calls.txt"

    first = run_process(
        data_dir=data_dir, workspace=workspace, marker=marker, mode="crash"
    )
    assert first.returncode == 17, first.stdout + first.stderr
    assert marker.read_text(encoding="utf-8").splitlines() == ["called"]
    session_path = next((data_dir / "sessions").glob("*.jsonl"))
    raw = session_path.read_text(encoding="utf-8")
    assert '"kind":"tool_call_started"' in raw
    assert '"kind":"tool_result_received"' not in raw

    second = run_process(
        data_dir=data_dir, workspace=workspace, marker=marker, mode="recover"
    )
    assert second.returncode == 0, second.stdout + second.stderr
    assert "call-crash" in second.stderr
    assert "side-effect" not in second.stderr
    assert marker.read_text(encoding="utf-8").splitlines() == ["called"]
    second_output = json.loads(second.stdout)
    assert second_output == {
        "answer": "恢复后的新回答",
        "diagnostics": ["tool_interrupted"],
    }
    records = session_records(session_path)
    assert sum(r["kind"] == "tool_call_interrupted" for r in records) == 1
    assert sum(r["kind"] == "run_interrupted" for r in records) == 1
    assert sum(r["kind"] == "run_started" for r in records) == 2
    run_ids = [r["run_id"] for r in records if r["kind"] == "run_started"]
    assert len(set(run_ids)) == 2
    second_bytes = session_path.read_bytes()

    third = run_process(
        data_dir=data_dir, workspace=workspace, marker=marker, mode="resume"
    )
    assert third.returncode == 0, third.stdout + third.stderr
    assert session_path.read_bytes() == second_bytes
    assert marker.read_text(encoding="utf-8").splitlines() == ["called"]


COMPACTION_CRASH_PROGRAM = r"""
import json
import os
import sys
from pathlib import Path

from coding_agent.events import (
    CompactionRecorded,
    ModelResponseReceived,
    RunCompleted,
    RunStarted,
    StepStarted,
)
from coding_agent.messages import Message, ModelResponse
from coding_agent.sessions import JsonlSessionStore


data_dir = Path(sys.argv[1])
workspace = Path(sys.argv[2])
session = JsonlSessionStore(data_dir).create(workspace)
old_run = "old-run"
old_turn = "old-turn"
session.append_event(
    RunStarted(run_id=old_run, turn_id=old_turn, sequence=1, task="旧任务")
)
session.append_event(
    StepStarted(run_id=old_run, turn_id=old_turn, sequence=2, step=1)
)
session.append_message(
    Message(role="user", content="旧任务"), run_id=old_run, turn_id=old_turn
)
session.append_message(
    Message(role="assistant", content="旧回答"), run_id=old_run, turn_id=old_turn
)
session.append_event(
    ModelResponseReceived(
        run_id=old_run,
        turn_id=old_turn,
        sequence=3,
        step=1,
        response=ModelResponse(content="旧回答", model="fake-model"),
    )
)
session.append_event(
    RunCompleted(
        run_id=old_run, turn_id=old_turn, sequence=4, answer="旧回答", steps=1
    )
)

run_id = "compaction-run"
turn_id = "compaction-turn"
session.append_event(
    RunStarted(run_id=run_id, turn_id=turn_id, sequence=1, task="继续")
)
session.append_event(
    StepStarted(run_id=run_id, turn_id=turn_id, sequence=2, step=1)
)
session.append_message(
    Message(role="user", content="当前任务"), run_id=run_id, turn_id=turn_id
)
current_user_event_id = json.loads(
    session.path.read_text(encoding="utf-8").splitlines()[-1]
)["event_id"]
session.append_event(
    CompactionRecorded(
        run_id=run_id,
        turn_id=turn_id,
        sequence=3,
        step=1,
        summary="旧事实摘要",
        first_kept_message_event_id=current_user_event_id,
        reason="threshold",
        estimated_before=1000,
        estimated_after=300,
    )
)
os._exit(91)
"""


def run_compaction_crash(
    *, data_dir: Path, workspace: Path
) -> subprocess.CompletedProcess[str]:
    command = [sys.executable]
    if sys.flags.no_site:
        command.append("-S")
    command.extend(["-c", COMPACTION_CRASH_PROGRAM, str(data_dir), str(workspace)])
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        command,
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def test_recovery_preserves_persisted_compaction_without_recomputing(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    data_dir = tmp_path / "data"

    crashed = run_compaction_crash(data_dir=data_dir, workspace=workspace)
    assert crashed.returncode == 91, crashed.stdout + crashed.stderr
    session_path = next((data_dir / "sessions").glob("*.jsonl"))
    store = JsonlSessionStore(data_dir)

    with store.recover_latest(workspace) as recovered:
        assert recovered.recovery_report is not None
        view = recovered.model_view()
        assert view.compaction_event_id is not None
        assert "上下文压缩摘要" in view.messages[0].content
        assert "旧事实摘要" in view.messages[0].content
        assert view.messages[-1].content == "当前任务"
        assert all(message.content != "旧任务" for message in view.messages)
        assert any(message.content == "旧任务" for message in recovered.messages)
        assert any(message.content == "旧回答" for message in recovered.messages)
        assert all(
            "旧事实摘要" not in message.content for message in recovered.messages
        )
        records = session_records(session_path)
        assert sum(record["kind"] == "compaction" for record in records) == 1
        assert sum(record["kind"] == "run_interrupted" for record in records) == 1
        assert not any(record["kind"] == "tool_call_started" for record in records)

    with store.recover_latest(workspace) as recovered_again:
        assert recovered_again.model_view().compaction_event_id is not None
        records_after_second_recovery = session_records(session_path)
        assert (
            sum(
                record["kind"] == "compaction"
                for record in records_after_second_recovery
            )
            == 1
        )
        assert (
            sum(
                record["kind"] == "run_interrupted"
                for record in records_after_second_recovery
            )
            == 1
        )
