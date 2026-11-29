import copy
import re
import runpy
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "examples" / "ch01_minimal_agent.py"
CHAPTER = ROOT / "book" / "foundations" / "01-first-model-call.md"


class FakeResponse:
    def __init__(self, content: str) -> None:
        self._content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": self._content}}]}


def load_main() -> Any:
    return runpy.run_path(str(SCRIPT))["main"]


def test_minimal_agent_executes_command_and_returns_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fake-secret")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1/")
    monkeypatch.setattr("builtins.input", lambda _: "Inspect this project")
    payloads: list[dict[str, Any]] = []
    commands: list[dict[str, Any]] = []
    responses = iter(["```bash\npwd\n```", "这是一个 Python 项目。"])

    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        payloads.append(copy.deepcopy(kwargs["json"]))
        return FakeResponse(next(responses))

    def fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        commands.append({"argv": argv, **kwargs})
        return SimpleNamespace(returncode=0, stdout="C:\\demo\n", stderr="")

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(subprocess, "run", fake_run)

    load_main()()

    assert len(payloads) == 2
    assert payloads[0]["model"] == "test-model"
    observation = payloads[1]["messages"][-1]
    assert observation["role"] == "user"
    assert "exit_code: 0" in observation["content"]
    assert "C:\\demo" in observation["content"]
    assert len(commands) == 1
    assert commands[0]["argv"][-1] == "pwd"
    assert commands[0]["timeout"] == 60
    assert commands[0]["check"] is False
    assert "OPENAI_API_KEY" not in commands[0]["env"]


def test_minimal_agent_stops_at_eight_model_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fake-secret")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setattr("builtins.input", lambda _: "Loop")
    payloads: list[dict[str, Any]] = []

    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        payloads.append(copy.deepcopy(kwargs["json"]))
        return FakeResponse("```bash\npwd\n```")

    def fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(subprocess, "run", fake_run)

    load_main()()

    assert len(payloads) == 8


def test_chapter_embeds_the_exact_minimal_agent_source() -> None:
    section = CHAPTER.read_text(encoding="utf-8").split(
        "## 先跑起来：一个最小 Coding Agent", 1
    )[1]
    match = re.search(r"````python\n(.*?)````", section, re.DOTALL)
    assert match is not None
    assert match.group(1) == SCRIPT.read_text(encoding="utf-8")
