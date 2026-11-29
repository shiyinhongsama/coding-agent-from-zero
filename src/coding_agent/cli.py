import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from coding_agent.agent import Agent, AgentConfig
from coding_agent.errors import AgentError, ConfigurationError
from coding_agent.executor import ShellExecutor
from coding_agent.model import OpenAICompatibleModel


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed


def positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coding-agent",
        description="M1：最小 Shell 编码 Agent（本机执行，不是沙箱）",
    )
    parser.add_argument("--prompt", required=True, help="要完成的任务")
    parser.add_argument(
        "--allow-shell",
        action="store_true",
        help="明确允许模型生成的命令以当前用户权限在本机执行",
    )
    parser.add_argument("--max-steps", type=positive_int, default=8)
    parser.add_argument("--max-seconds", type=positive_float, default=120.0)
    parser.add_argument("--command-timeout", type=positive_float, default=20.0)
    parser.add_argument("--model-timeout", type=positive_float, default=60.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.allow_shell:
        parser.error("M1 会执行模型生成的本机命令；确认风险后显式传入 --allow-shell")

    try:
        if not args.prompt.strip():
            raise ConfigurationError("--prompt 不能为空")
        api_key = os.environ.get("OPENAI_API_KEY")
        model_name = os.environ.get("OPENAI_MODEL")
        if not api_key:
            raise ConfigurationError("缺少环境变量 OPENAI_API_KEY")
        if not model_name:
            raise ConfigurationError("缺少环境变量 OPENAI_MODEL")
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1/")

        config = AgentConfig(
            model=model_name,
            max_steps=args.max_steps,
            max_seconds=args.max_seconds,
            command_timeout=args.command_timeout,
        )
        executor = ShellExecutor(workspace=Path.cwd())
        with httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=args.model_timeout,
        ) as client:
            model = OpenAICompatibleModel(client=client)
            agent = Agent(model=model, executor=executor, config=config)
            result = agent.run(args.prompt)
    except ConfigurationError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2
    except AgentError as exc:
        print(f"运行失败: {exc}", file=sys.stderr)
        return 1

    print(result.answer)
    return 0
