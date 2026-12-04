import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from coding_agent.agent import Agent, AgentConfig
from coding_agent.completion import CommandJournal, FinishTool
from coding_agent.errors import AgentError, ConfigurationError
from coding_agent.executor import ShellExecutor, format_observation
from coding_agent.file_tools import register_file_tools
from coding_agent.model import OpenAICompatibleModel
from coding_agent.review import GitDiffProvider
from coding_agent.sessions import JsonlSessionStore, user_data_dir
from coding_agent.tools import ToolContext, ToolDefinition, ToolRegistry, ToolResult
from coding_agent.workspace import Workspace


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


def build_tools(
    *,
    executor: ShellExecutor,
    workspace: Workspace,
    allow_shell: bool,
    allow_write: bool,
) -> ToolRegistry:
    registry = ToolRegistry()
    register_file_tools(registry, workspace, allow_write=allow_write)

    if allow_shell:
        journal = CommandJournal()

        async def shell(
            arguments: dict[str, object], context: ToolContext
        ) -> ToolResult:
            command = str(arguments["command"])
            result = await executor.execute(command, timeout=context.timeout)
            journal.record(command, result)
            return ToolResult(
                content=format_observation(result),
                is_error=result.timed_out or result.exit_code != 0,
            )

        registry.register(
            ToolDefinition(
                name="shell",
                description=(
                    "在当前工作目录执行一条 Shell 命令；"
                    "Windows 使用 PowerShell，其他系统使用 /bin/sh。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {
                            "type": "string",
                            "minLength": 1,
                            "description": "要执行的完整命令",
                        }
                    },
                    "required": ["command"],
                    "additionalProperties": False,
                },
            ),
            shell,
        )
        finish = FinishTool(
            journal=journal,
            diff_provider=GitDiffProvider(workspace),
        )
        registry.register(finish.definition, finish)
    return registry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coding-agent",
        description=(
            "M2：默认只读的编码 Agent；写文件和 Shell 需分别显式授权，均不是沙箱"
        ),
    )
    parser.add_argument("--prompt", required=True, help="要完成的任务")
    session_group = parser.add_mutually_exclusive_group()
    session_group.add_argument(
        "--resume",
        action="store_true",
        help="恢复当前工作区最近修改且正常完成的会话，再运行新提示",
    )
    session_group.add_argument(
        "--fork",
        metavar="EVENT_ID",
        help="从当前工作区最近会话的任意历史内容节点分叉，再运行新提示",
    )
    session_group.add_argument(
        "--switch",
        metavar="EVENT_ID",
        help="切换到当前工作区最近会话的已有内容叶节点，再运行新提示",
    )
    parser.add_argument(
        "--allow-write",
        action="store_true",
        help="允许模型通过 write_file 和 edit_file 修改 Workspace 内的文本文件",
    )
    parser.add_argument(
        "--allow-shell",
        action="store_true",
        help="在文件工具之外，额外允许模型生成的命令以当前用户权限执行",
    )
    parser.add_argument("--max-steps", type=positive_int, default=8)
    parser.add_argument("--max-seconds", type=positive_float, default=120.0)
    parser.add_argument("--command-timeout", type=positive_float, default=20.0)
    parser.add_argument("--model-timeout", type=positive_float, default=60.0)
    return parser


async def _run(args: argparse.Namespace) -> int:
    if not args.prompt.strip():
        raise ConfigurationError("--prompt 不能为空")
    api_key = os.environ.get("OPENAI_API_KEY")
    model_name = os.environ.get("OPENAI_MODEL")
    if not api_key:
        raise ConfigurationError("缺少环境变量 OPENAI_API_KEY")
    if not model_name:
        raise ConfigurationError("缺少环境变量 OPENAI_MODEL")
    for option_value in (args.fork, args.switch):
        if option_value is not None and not option_value.strip():
            raise ConfigurationError("EVENT_ID 不能为空")
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1/")

    config = AgentConfig(
        model=model_name,
        max_steps=args.max_steps,
        max_seconds=args.max_seconds,
        command_timeout=args.command_timeout,
    )
    root = Path.cwd().resolve()
    store = JsonlSessionStore(user_data_dir())
    if args.fork is not None:
        session = store.fork_latest(root, args.fork)
    elif args.switch is not None:
        session = store.switch_latest(root, args.switch)
    elif args.resume:
        session = store.resume_latest(root)
    else:
        session = store.create(root)
    with session:
        executor = ShellExecutor(workspace=root)
        workspace = Workspace(root)
        tools = build_tools(
            executor=executor,
            workspace=workspace,
            allow_shell=args.allow_shell,
            allow_write=args.allow_write,
        )
        async with httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=args.model_timeout,
        ) as client:
            model = OpenAICompatibleModel(client=client)
            agent = Agent(
                model=model,
                tools=tools,
                environment=executor.description,
                config=config,
                session=session,
            )
            result = await agent.run(args.prompt)

    print(result.answer)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        print("已取消；受管进程清理流程已结束。", file=sys.stderr)
        return 130
    except ConfigurationError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2
    except AgentError as exc:
        print(f"运行失败: {exc}", file=sys.stderr)
        return 1
