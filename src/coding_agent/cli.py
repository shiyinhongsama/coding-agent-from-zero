import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from coding_agent.agent import Agent, AgentConfig
from coding_agent.completion import CommandJournal, FinishTool
from coding_agent.context_budget import ContextBudget
from coding_agent.docker_executor import DockerExecutor
from coding_agent.errors import AgentError, ConfigurationError
from coding_agent.events import EventDispatcher
from coding_agent.executor import Executor, ShellExecutor, format_observation
from coding_agent.file_tools import register_file_tools
from coding_agent.model import OpenAICompatibleModel
from coding_agent.permissions import (
    ApprovalHandler,
    ApprovalRequest,
    ApprovalResponse,
    ApprovalService,
    Decision,
    PermissionMode,
    PermissionPolicy,
    PermissionRule,
    ToolAccess,
)
from coding_agent.project_permissions import load_project_permission_rules
from coding_agent.recovery import RecoveryReport
from coding_agent.review import GitDiffProvider
from coding_agent.sessions import JsonlSessionStore, SessionWriter, user_data_dir
from coding_agent.terminal import Terminal, TerminalStatus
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


def create_executor(
    *,
    backend: str,
    workspace: Path,
    docker_image: str,
) -> Executor:
    if backend == "local":
        return ShellExecutor(workspace=workspace)
    if backend == "docker":
        return DockerExecutor(workspace=workspace, image=docker_image)
    raise ConfigurationError(f"未知 Executor 后端: {backend}")


def build_tools(
    *,
    executor: Executor,
    workspace: Workspace,
    approvals: ApprovalService,
) -> ToolRegistry:
    registry = ToolRegistry(approvals=approvals)
    register_file_tools(registry, workspace)

    journal = CommandJournal()

    async def shell(arguments: dict[str, object], context: ToolContext) -> ToolResult:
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
                "在当前工作区执行一条 Shell 命令；"
                "具体 Shell 与隔离边界由 Executor 环境说明给出。"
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
            access=ToolAccess.SHELL,
        ),
        shell,
    )
    finish = FinishTool(
        journal=journal,
        diff_provider=GitDiffProvider(workspace),
    )
    registry.register(finish.definition, finish)
    return registry


class TerminalApprovalHandler:
    """面向当前单次 CLI 的审批界面；Core 不依赖终端。"""

    async def request(self, request: ApprovalRequest) -> ApprovalResponse:
        print("需要批准工具调用：", file=sys.stderr)
        print(request.summary, file=sys.stderr)
        print("输入 y 或 yes 批准，其他输入拒绝。", file=sys.stderr)
        try:
            answer = input()
        except EOFError:
            return ApprovalResponse(approved=False, feedback="审批输入不可用")
        approved = answer.strip().casefold() in {"y", "yes"}
        return ApprovalResponse(
            approved=approved,
            feedback="" if approved else "用户拒绝本次调用",
        )


def print_recovery_report(report: RecoveryReport, *, stream=sys.stderr) -> None:
    if report.previous_state == "selected":
        print(
            f"会话 {report.session_id} 已选择历史节点；可直接开始新 Run。",
            file=stream,
        )
        return
    print(
        f"会话 {report.session_id} 的旧 Run {report.run_id} "
        f"状态为 {report.previous_state}；仅追加诊断，未重放旧工具。",
        file=stream,
    )
    groups = (
        ("已中断", report.interrupted_calls),
        ("未开始", report.not_started_calls),
        ("结果事件缺失", report.result_event_missing_calls),
    )
    for label, calls in groups:
        for call in calls:
            print(
                f"- {label}: {call.name} call_id={call.call_id} step={call.step}",
                file=stream,
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coding-agent",
        description=("M3：统一权限的编码 Agent；默认逐次审批写入与 Shell，均不是沙箱"),
    )
    parser.add_argument(
        "--prompt",
        help=(
            "要完成的任务；省略且 stdin/stdout/stderr 均为 TTY 时进入交互终端，"
            "输入 /help 查看五个命令"
        ),
    )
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
    session_group.add_argument(
        "--recover",
        action="store_true",
        help="显式恢复当前工作区最近异常会话，不重放旧工具，再运行新提示",
    )
    parser.add_argument(
        "--permission-mode",
        choices=[mode.value for mode in PermissionMode],
        default=PermissionMode.SUPERVISED.value,
        help="权限模式：read-only、supervised（默认）或 autonomous",
    )
    parser.add_argument(
        "--trust-workspace",
        action="store_true",
        help="仅本次信任 resolved 当前工作区，并允许读取其项目权限规则",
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
    parser.add_argument(
        "--executor",
        choices=("local", "docker"),
        default="local",
        help="Shell 后端：local（默认）或 docker",
    )
    parser.add_argument(
        "--docker-image",
        default="python:3.12-alpine",
        help="Docker 后端使用的已拉取 Linux 镜像；不会自动拉取",
    )
    parser.add_argument("--max-steps", type=positive_int, default=8)
    parser.add_argument("--max-seconds", type=positive_float, default=120.0)
    parser.add_argument("--command-timeout", type=positive_float, default=20.0)
    parser.add_argument("--model-timeout", type=positive_float, default=60.0)
    parser.add_argument(
        "--context-window-tokens",
        type=positive_int,
        default=None,
        help="显式设置模型上下文窗口并启用自动压缩；默认不猜测模型窗口",
    )
    return parser


def context_budget_from_args(args: argparse.Namespace) -> ContextBudget | None:
    if args.context_window_tokens is None:
        return None
    return ContextBudget(context_window_tokens=args.context_window_tokens)


async def _run(args: argparse.Namespace) -> int:
    if args.prompt is not None:
        return await _run_single(args)
    if not (sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()):
        raise ConfigurationError("无 --prompt 时需要 stdin/stdout/stderr 均为交互终端")
    return await _run_repl(args)


async def _run_single(args: argparse.Namespace) -> int:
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
        context_budget=context_budget_from_args(args),
    )
    root = Path.cwd().resolve()
    workspace = Workspace(root)
    trusted = bool(args.trust_workspace)
    mode = PermissionMode(args.permission_mode)
    if mode is PermissionMode.READ_ONLY and (args.allow_write or args.allow_shell):
        raise ConfigurationError("read-only 不能与 --allow-write 或 --allow-shell 同用")

    rules = list(load_project_permission_rules(workspace, trusted=trusted))
    if args.allow_write:
        rules.extend(
            PermissionRule(tool=name, effect=Decision.ALLOW)
            for name in ("write_file", "edit_file")
        )
    if args.allow_shell:
        rules.append(PermissionRule(tool="shell", effect=Decision.ALLOW))
    policy = PermissionPolicy(mode, rules=tuple(rules), trusted=trusted)
    interactive = sys.stdin.isatty() and sys.stderr.isatty()
    if (
        mode is PermissionMode.AUTONOMOUS
        and not interactive
        and args.executor != "docker"
    ):
        raise ConfigurationError(
            "非交互 autonomous 必须使用 --executor docker 或等价外部沙箱"
        )
    handler = TerminalApprovalHandler() if interactive else None
    approvals = ApprovalService(policy, handler)
    executor = create_executor(
        backend=args.executor,
        workspace=root,
        docker_image=args.docker_image,
    )
    tools = build_tools(executor=executor, workspace=workspace, approvals=approvals)

    store = JsonlSessionStore(user_data_dir())
    if args.fork is not None:
        session = store.fork_latest(root, args.fork)
    elif args.switch is not None:
        session = store.switch_latest(root, args.switch)
    elif args.recover:
        session = store.recover_latest(root)
    elif args.resume:
        session = store.resume_latest(root)
    else:
        session = store.create(root)
    if session.recovery_report is not None:
        print_recovery_report(session.recovery_report, stream=sys.stderr)
    with session:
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


async def _run_repl(args: argparse.Namespace) -> int:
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
        context_budget=context_budget_from_args(args),
    )
    root = Path.cwd().resolve()
    trusted = bool(args.trust_workspace)
    mode = PermissionMode(args.permission_mode)
    if mode is PermissionMode.READ_ONLY and (args.allow_write or args.allow_shell):
        raise ConfigurationError("read-only 不能与 --allow-write 或 --allow-shell 同用")

    workspace = Workspace(root)
    rules = list(load_project_permission_rules(workspace, trusted=trusted))
    if args.allow_write:
        rules.extend(
            PermissionRule(tool=name, effect=Decision.ALLOW)
            for name in ("write_file", "edit_file")
        )
    if args.allow_shell:
        rules.append(PermissionRule(tool="shell", effect=Decision.ALLOW))
    policy = PermissionPolicy(mode, rules=tuple(rules), trusted=trusted)
    interactive = sys.stdin.isatty() and sys.stderr.isatty()
    if (
        mode is PermissionMode.AUTONOMOUS
        and not interactive
        and args.executor != "docker"
    ):
        raise ConfigurationError(
            "非交互 autonomous 必须使用 --executor docker 或等价外部沙箱"
        )

    store = JsonlSessionStore(user_data_dir())
    if args.fork is not None:
        session = store.fork_latest(root, args.fork)
    elif args.switch is not None:
        session = store.switch_latest(root, args.switch)
    elif args.recover:
        session = store.recover_latest(root)
    elif args.resume:
        session = store.resume_latest(root)
    else:
        session = store.create(root)
    if session.recovery_report is not None:
        print_recovery_report(session.recovery_report, stream=sys.stdout)

    with session:
        async with httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=args.model_timeout,
        ) as client:
            model = OpenAICompatibleModel(client=client)

            def agent_factory(
                writer: SessionWriter,
                events: EventDispatcher,
                approval_handler: ApprovalHandler,
            ) -> Agent:
                session_workspace = Workspace(root)
                executor = create_executor(
                    backend=args.executor,
                    workspace=root,
                    docker_image=args.docker_image,
                )
                approvals = ApprovalService(policy, approval_handler)
                tools = build_tools(
                    executor=executor,
                    workspace=session_workspace,
                    approvals=approvals,
                )
                return Agent(
                    model=model,
                    tools=tools,
                    environment=executor.description,
                    config=config,
                    events=events,
                    session=writer,
                )

            terminal = Terminal(
                store=store,
                workspace=root,
                agent_factory=agent_factory,
                status=TerminalStatus(
                    model=model_name,
                    permission_mode=mode.value,
                    executor=args.executor,
                    workspace=root,
                ),
                read_line=input,
                output=sys.stdout,
            )
            return await terminal.run(session)
