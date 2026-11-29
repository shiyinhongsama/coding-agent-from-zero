import re
from dataclasses import dataclass
from typing import Literal

from coding_agent.errors import ActionParseError

_BASH_OPEN = re.compile(r"(?im)^```bash[^\S\r\n]*\r?\n")
_BASH_BLOCK = re.compile(r"(?ms)^```bash[^\S\r\n]*\r?\n(.*?)^```[^\S\r\n]*$")


@dataclass(frozen=True, slots=True)
class Action:
    kind: Literal["command", "final"]
    content: str


def parse_action(content: str) -> Action:
    openings = list(_BASH_OPEN.finditer(content))
    blocks = list(_BASH_BLOCK.finditer(content))

    if not openings:
        answer = content.strip()
        if not answer:
            raise ActionParseError("空响应不是最终回答")
        return Action(kind="final", content=answer)

    if len(openings) > 1 or len(blocks) > 1:
        raise ActionParseError("一次响应不能包含多个 Bash 动作")
    if len(blocks) != 1:
        raise ActionParseError("Bash 动作未闭合或格式无效")

    command = blocks[0].group(1).strip()
    if not command:
        raise ActionParseError("Bash 动作包含空命令")
    return Action(kind="command", content=command)
