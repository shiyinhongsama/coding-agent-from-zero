from collections.abc import Iterable
from pathlib import Path

import pytest

from coding_agent.messages import ModelRequest, ModelResponse


@pytest.fixture(autouse=True)
def isolate_user_data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CODING_AGENT_DATA_DIR", str(tmp_path / "user-data"))


class FakeModel:
    def __init__(self, responses: Iterable[ModelResponse | Exception]) -> None:
        self._responses = list(responses)
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("FakeModel 没有剩余响应")
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response
