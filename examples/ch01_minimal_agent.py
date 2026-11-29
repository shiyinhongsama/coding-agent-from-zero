"""A deliberately minimal coding agent, without the project harness."""

import os
import re
import subprocess

import httpx

COMMAND_PATTERN = re.compile(r"```bash\s*\n(.*?)```", re.DOTALL)
SYSTEM_PROMPT = """你是编码智能体。需要执行命令时，只输出一个 bash 代码块：
```bash
命令
```
任务完成时，直接用普通文本回答，不要再输出 bash 代码块。"""


def main() -> None:
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": input("任务：")},
    ]

    for _ in range(8):
        response = httpx.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={"model": os.environ["OPENAI_MODEL"], "messages": messages},
            timeout=60,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        print(f"\n{content}")
        messages.append({"role": "assistant", "content": content})

        match = COMMAND_PATTERN.search(content)
        if match is None:
            return

        command = match.group(1).strip()
        print(f"\n$ {command}")
        argv = (
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                command,
            ]
            if os.name == "nt"
            else ["/bin/sh", "-c", command]
        )
        environment = os.environ.copy()
        environment.pop("OPENAI_API_KEY", None)
        result = subprocess.run(
            argv,
            cwd=os.getcwd(),
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        messages.append(
            {
                "role": "user",
                "content": (
                    f"<observation>\nexit_code: {result.returncode}\n"
                    f"<stdout>\n{result.stdout}\n</stdout>\n"
                    f"<stderr>\n{result.stderr}\n</stderr>\n</observation>"
                ),
            }
        )

    print("已达到 8 轮上限，停止。")


if __name__ == "__main__":
    main()
