"""A deliberately minimal coding agent, without the project harness."""

import os
import re
import subprocess

import httpx

# 用正则提取模型回复中的第一个 bash 代码块。
COMMAND_PATTERN = re.compile(r"```bash\s*\n(.*?)```", re.DOTALL)
SYSTEM_PROMPT = """你是编码智能体。需要执行命令时，只输出一个 bash 代码块：
```bash
命令
```
任务完成时，直接用普通文本回答，不要再输出 bash 代码块。"""


def main() -> None:
    # 兼容服务使用“Base URL + /chat/completions”作为请求地址。
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")

    # 消息历史会随每轮交互增长，并在下次请求时完整发送给模型。
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": input("任务：")},
    ]

    # 限制最多 8 轮，避免模型与命令执行形成无限循环。
    for _ in range(8):
        # 把当前完整历史发给模型，请求下一条助手消息。
        response = httpx.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={"model": os.environ["OPENAI_MODEL"], "messages": messages},
            timeout=60,
        )
        response.raise_for_status()

        # 本示例只读取第一个候选回复中的文本内容。
        content = response.json()["choices"][0]["message"]["content"]
        print(f"\n{content}")
        messages.append({"role": "assistant", "content": content})

        # 没有 bash 代码块时，把这条回复视为最终答案并结束。
        match = COMMAND_PATTERN.search(content)
        if match is None:
            return

        command = match.group(1).strip()
        print(f"\n$ {command}")

        # Windows 与 Linux／macOS 使用不同的 Shell 启动方式。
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

        # 子进程继承其他环境变量，但不把模型 API Key 暴露给它。
        environment = os.environ.copy()
        environment.pop("OPENAI_API_KEY", None)

        # 捕获退出码、标准输出和标准错误，作为环境返回的观察结果。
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

        # 把观察结果写回消息历史，让模型据此决定下一步。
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
