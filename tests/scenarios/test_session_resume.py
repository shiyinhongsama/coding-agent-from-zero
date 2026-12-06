import json
import os
import subprocess
import sys
from pathlib import Path

from coding_agent.session_lock import SessionLock

PROGRAM = r"""
import asyncio
import json
import sys
from pathlib import Path

from coding_agent.agent import Agent, AgentConfig
from coding_agent.messages import ModelResponse
from coding_agent.sessions import JsonlSessionStore
from coding_agent.tools import ToolRegistry


class OneResponseModel:
    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(content=self.answer, model=request.model)


async def main():
    data_dir = Path(sys.argv[1])
    workspace = Path(sys.argv[2])
    mode = sys.argv[3]
    task = sys.argv[4]
    answer = sys.argv[5]
    target = sys.argv[6]
    store = JsonlSessionStore(data_dir)
    if mode == "create":
        session = store.create(workspace)
    elif mode == "resume":
        session = store.resume_latest(workspace)
    elif mode == "fork":
        session = store.fork_latest(workspace, target)
    elif mode == "switch":
        session = store.switch_latest(workspace, target)
    else:
        raise ValueError(f"未知模式: {mode}")
    model = OneResponseModel(answer)
    with session:
        agent = Agent(
            model=model,
            tools=ToolRegistry(),
            environment="test",
            config=AgentConfig(model="fake-model"),
            session=session,
        )
        await agent.run(task)
    print(json.dumps({
        "messages": [
            {"role": message.role, "content": message.content}
            for message in model.requests[0].messages
        ],
        "active_event_id": session.active_event_id,
    }, ensure_ascii=False))


asyncio.run(main())
"""


def run_process(
    *,
    data_dir: Path,
    workspace: Path,
    mode: str,
    task: str,
    answer: str,
    target: str = "",
) -> subprocess.CompletedProcess[str]:
    command = [sys.executable]
    if sys.flags.no_site:
        command.append("-S")
    command.extend(
        ["-c", PROGRAM, str(data_dir), str(workspace), mode, task, answer, target]
    )
    env = os.environ.copy()
    env["CODING_AGENT_DATA_DIR"] = str(data_dir)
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


def session_file(data_dir: Path) -> Path:
    sessions_dir = data_dir / "sessions"
    paths = list(sessions_dir.glob("*.jsonl"))
    assert len(paths) == 1
    for lock_path in sessions_dir.glob("*.lock"):
        lock = SessionLock(lock_path)
        lock.acquire()
        lock.release()
    return paths[0]


def session_records(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_session_resumes_across_two_operating_system_processes(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    data_dir = tmp_path / "data"
    first = run_process(
        data_dir=data_dir,
        workspace=workspace,
        mode="create",
        task="第一次任务",
        answer="第一次回答",
    )
    assert first.returncode == 0, first.stdout + first.stderr
    first_bytes = session_file(data_dir).read_bytes()

    second = run_process(
        data_dir=data_dir,
        workspace=workspace,
        mode="resume",
        task="第二次任务",
        answer="第二次回答",
    )
    assert second.returncode == 0, second.stdout + second.stderr
    path = session_file(data_dir)
    assert path.read_bytes().startswith(first_bytes)
    request = json.loads(second.stdout)
    messages = request["messages"]
    assert [message["role"] for message in messages] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert [message["content"] for message in messages[1:]] == [
        "第一次任务",
        "第一次回答",
        "第二次任务",
    ]


def test_session_fork_and_switch_across_three_operating_system_processes(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    data_dir = tmp_path / "data"

    first = run_process(
        data_dir=data_dir,
        workspace=workspace,
        mode="create",
        task="主线任务",
        answer="主线回答",
    )
    assert first.returncode == 0, first.stdout + first.stderr
    path = session_file(data_dir)
    first_bytes = path.read_bytes()
    first_records = session_records(path)
    fork_target = next(
        item["event_id"]
        for item in first_records
        if item["kind"] == "message" and item["payload"]["role"] == "user"
    )
    main_leaf = next(
        item["event_id"] for item in first_records if item["kind"] == "run_completed"
    )
    assert json.loads(first.stdout)["active_event_id"] == main_leaf

    second = run_process(
        data_dir=data_dir,
        workspace=workspace,
        mode="fork",
        target=fork_target,
        task="旁支任务",
        answer="旁支回答",
    )
    assert second.returncode == 0, second.stdout + second.stderr
    assert session_file(data_dir) == path
    second_bytes = path.read_bytes()
    assert second_bytes.startswith(first_bytes)
    assert len(second_bytes) > len(first_bytes)
    second_messages = json.loads(second.stdout)["messages"]
    assert [message["role"] for message in second_messages] == [
        "system",
        "user",
        "user",
    ]
    assert [message["content"] for message in second_messages[1:]] == [
        "主线任务",
        "旁支任务",
    ]
    assert all("主线回答" not in message["content"] for message in second_messages)

    third = run_process(
        data_dir=data_dir,
        workspace=workspace,
        mode="switch",
        target=main_leaf,
        task="主线继续",
        answer="主线完成",
    )
    assert third.returncode == 0, third.stdout + third.stderr
    assert session_file(data_dir) == path
    final_bytes = path.read_bytes()
    assert final_bytes.startswith(second_bytes)
    assert len(final_bytes) > len(second_bytes)
    third_messages = json.loads(third.stdout)["messages"]
    assert [message["role"] for message in third_messages] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert [message["content"] for message in third_messages[1:]] == [
        "主线任务",
        "主线回答",
        "主线继续",
    ]
    assert all(
        content not in message["content"]
        for message in third_messages
        for content in ("旁支任务", "旁支回答")
    )
    final_records = session_records(path)
    assert [
        item["payload"]["reason"]
        for item in final_records
        if item["kind"] == "branch_selected"
    ] == [
        "fork",
        "switch",
    ]
