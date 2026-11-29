import pytest

from coding_agent.errors import ActionParseError
from coding_agent.protocol import parse_action


def test_plain_text_is_final_answer() -> None:
    action = parse_action("这是最终回答。\n\n```python\nprint('ok')\n```")

    assert action.kind == "final"
    assert "print('ok')" in action.content


def test_single_bash_block_is_command() -> None:
    action = parse_action("先查看目录。\n\n```bash\npwd\nls\n```")

    assert action.kind == "command"
    assert action.content == "pwd\nls"


def test_crlf_bash_block_is_supported() -> None:
    action = parse_action("```bash\r\necho ok\r\n```")

    assert action.kind == "command"
    assert action.content == "echo ok"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "空响应"),
        ("```bash\n\n```", "空命令"),
        ("```bash\npwd", "未闭合"),
        ("```bash\npwd\n```\n```bash\nls\n```", "多个"),
    ],
)
def test_invalid_action_is_rejected(content: str, message: str) -> None:
    with pytest.raises(ActionParseError, match=message):
        parse_action(content)
