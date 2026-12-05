import tomllib

from coding_agent.errors import ConfigurationError
from coding_agent.permissions import Decision, PermissionRule
from coding_agent.workspace import Workspace, WorkspaceError

_PROJECT_FILE = ".coding-agent/permissions.toml"
_MAX_CONFIG_BYTES = 64 * 1024


def load_project_permission_rules(
    workspace: Workspace,
    *,
    trusted: bool,
) -> tuple[PermissionRule, ...]:
    """只在本次显式信任后，有界读取当前工作区的权限规则。"""
    if not trusted:
        return ()

    try:
        root = workspace.resolve(".")
    except WorkspaceError as exc:
        raise ConfigurationError(f"无法解析项目权限文件: {_PROJECT_FILE}") from exc

    candidate = root / ".coding-agent" / "permissions.toml"
    try:
        # resolve() 会跟随最终符号链接，必须先检查未解析的候选路径。
        if candidate.is_symlink():
            raise ConfigurationError("项目权限文件不能是符号链接")
        path = workspace.resolve(_PROJECT_FILE)
        if not path.exists():
            return ()
        if not path.is_file():
            raise ConfigurationError("项目权限路径不是普通文件")
        with path.open("rb") as stream:
            data = stream.read(_MAX_CONFIG_BYTES + 1)
    except WorkspaceError as exc:
        raise ConfigurationError(f"无法解析项目权限文件: {_PROJECT_FILE}") from exc
    except OSError as exc:
        raise ConfigurationError(f"无法读取项目权限文件: {_PROJECT_FILE}") from exc

    if len(data) > _MAX_CONFIG_BYTES:
        raise ConfigurationError("项目权限文件超过 65536 字节")
    try:
        raw = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigurationError(f"项目权限文件无效: {_PROJECT_FILE}") from exc

    if set(raw) != {"rules"} or not isinstance(raw["rules"], list):
        raise ConfigurationError("项目权限文件只能包含 rules 数组")

    rules: list[PermissionRule] = []
    for item in raw["rules"]:
        if not isinstance(item, dict) or not {"tool", "effect"} <= set(item):
            raise ConfigurationError("项目权限规则必须包含 tool 和 effect")
        if set(item) - {"tool", "effect", "command"}:
            raise ConfigurationError("项目权限规则包含未知字段")
        if not isinstance(item["tool"], str) or not isinstance(item["effect"], str):
            raise ConfigurationError("项目权限规则 tool 和 effect 必须是字符串")
        if "command" in item and not isinstance(item["command"], str):
            raise ConfigurationError("项目权限规则 command 必须是字符串")
        try:
            rules.append(
                PermissionRule(
                    tool=item["tool"],
                    effect=Decision(item["effect"]),
                    command=item.get("command"),
                )
            )
        except ValueError as exc:
            raise ConfigurationError(f"项目权限规则无效: {exc}") from exc
    return tuple(rules)
