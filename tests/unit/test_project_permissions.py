from pathlib import Path

import pytest

from coding_agent.errors import ConfigurationError
from coding_agent.project_permissions import load_project_permission_rules
from coding_agent.workspace import Workspace


def config_path(root: Path) -> Path:
    return root / ".coding-agent" / "permissions.toml"


def write_config(root: Path, content: str | bytes) -> Path:
    path = config_path(root)
    path.parent.mkdir()
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def test_untrusted_project_file_is_not_resolved_or_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace(tmp_path)

    def forbidden_resolve(path: str) -> Path:
        raise AssertionError("不受信任项目不得解析权限文件")

    monkeypatch.setattr(workspace, "resolve", forbidden_resolve)

    assert load_project_permission_rules(workspace, trusted=False) == ()


def test_trusted_project_loads_exact_rules(tmp_path: Path) -> None:
    write_config(
        tmp_path,
        """
[[rules]]
tool = "shell"
effect = "allow"
command = "python -m pytest -q"

[[rules]]
tool = "write_file"
effect = "ask"
""".strip(),
    )

    rules = load_project_permission_rules(Workspace(tmp_path), trusted=True)

    assert [(rule.tool, rule.effect.value, rule.command) for rule in rules] == [
        ("shell", "allow", "python -m pytest -q"),
        ("write_file", "ask", None),
    ]


def test_missing_trusted_project_file_returns_no_rules(tmp_path: Path) -> None:
    assert load_project_permission_rules(Workspace(tmp_path), trusted=True) == ()


@pytest.mark.parametrize(
    "content",
    [
        '[[rules]]\ntool = "shell"\neffect = "yes"\n',
        '[[rules]]\ntool = "shell"\n',
        '[[rules]]\neffect = "allow"\n',
        '[[rules]]\ntool = "shell"\neffect = "allow"\nunknown = true\n',
        'mode = "autonomous"\n',
        'rules = "allow"\n',
        '[[rules]]\ntool = 1\neffect = "allow"\n',
        '[[rules]]\ntool = "shell"\neffect = 1\n',
        '[[rules]]\ntool = "shell"\neffect = "allow"\ncommand = 1\n',
        '[[rules]]\ntool = "write_file"\neffect = "allow"\ncommand = "x"\n',
        '[[rules]]\ntool = "shell"\neffect = "allow"\ncommand = " "\n',
        '[[rules]]\ntool = " "\neffect = "allow"\n',
        '[[rules]\ntool = "shell"\n',
    ],
)
def test_invalid_trusted_config_fails_closed(tmp_path: Path, content: str) -> None:
    write_config(tmp_path, content)

    with pytest.raises(ConfigurationError, match="权限"):
        load_project_permission_rules(Workspace(tmp_path), trusted=True)


def test_invalid_utf8_fails_closed(tmp_path: Path) -> None:
    write_config(tmp_path, b"\xff\xfe")

    with pytest.raises(ConfigurationError, match="权限"):
        load_project_permission_rules(Workspace(tmp_path), trusted=True)


def test_oversized_config_fails_closed(tmp_path: Path) -> None:
    write_config(tmp_path, b"#" + b"x" * 65536)

    with pytest.raises(ConfigurationError, match="65536"):
        load_project_permission_rules(Workspace(tmp_path), trusted=True)


def test_non_file_config_fails_closed(tmp_path: Path) -> None:
    config_path(tmp_path).mkdir(parents=True)

    with pytest.raises(ConfigurationError, match="普通文件"):
        load_project_permission_rules(Workspace(tmp_path), trusted=True)


def test_symlink_config_is_rejected_before_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = write_config(tmp_path, "rules = []\n")
    original_is_symlink = Path.is_symlink

    def fake_is_symlink(path: Path) -> bool:
        if path == candidate:
            return True
        return original_is_symlink(path)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    with pytest.raises(ConfigurationError, match="符号链接"):
        load_project_permission_rules(Workspace(tmp_path), trusted=True)
