import json
import os
import subprocess
import sys
from pathlib import Path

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
    resume = sys.argv[3] == "resume"
    task = sys.argv[4]
    answer = sys.argv[5]
    store = JsonlSessionStore(data_dir)
    session = store.resume_latest(workspace) if resume else store.create(workspace)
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
        ]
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
) -> subprocess.CompletedProcess[str]:
    command = [sys.executable]
    if sys.flags.no_site:
        command.append("-S")
    command.extend(["-c", PROGRAM, str(data_dir), str(workspace), mode, task, answer])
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

    second = run_process(
        data_dir=data_dir,
        workspace=workspace,
        mode="resume",
        task="第二次任务",
        answer="第二次回答",
    )
    assert second.returncode == 0, second.stdout + second.stderr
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

    sessions_dir = data_dir / "sessions"
    assert len(list(sessions_dir.glob("*.jsonl"))) == 1
    assert list(sessions_dir.glob("*.lock")) == []
