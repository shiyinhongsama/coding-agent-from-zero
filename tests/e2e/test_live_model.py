import os

import httpx
import pytest

from coding_agent.messages import Message, ModelRequest
from coding_agent.model import OpenAICompatibleModel

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("CODING_AGENT_RUN_LIVE_TESTS") != "1",
        reason="设置 CODING_AGENT_RUN_LIVE_TESTS=1 后才访问真实模型",
    ),
]


def test_live_model_returns_normalized_content() -> None:
    api_key = os.environ.get("OPENAI_API_KEY")
    model_name = os.environ.get("OPENAI_MODEL")
    assert api_key, "live 测试需要 OPENAI_API_KEY"
    assert model_name, "live 测试需要 OPENAI_MODEL"
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1/")

    with httpx.Client(
        base_url=base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=60.0,
    ) as client:
        model = OpenAICompatibleModel(client=client, max_retries=1)
        response = model.complete(
            ModelRequest(
                messages=(Message(role="user", content="Reply with OK."),),
                model=model_name,
                max_tokens=16,
            )
        )

    assert response.content.strip()
    assert response.model
