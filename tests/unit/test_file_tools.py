import asyncio
import json
from pathlib import Path

import pytest

from coding_agent.file_tools import register_file_tools
from coding_agent.messages import ToolCall
from coding_agent.permissions import (
    ApprovalService,
    Decision,
    PermissionMode,
    PermissionPolicy,
    PermissionRule,
    ToolAccess,
)
from coding_agent.tools import ToolContext, ToolRegistry
from coding_agent.workspace import Workspace


def registry_for(root: Path, *, allow_write: bool = False) -> ToolRegistry:
    rules = (
        (
            PermissionRule(tool="write_file", effect=Decision.ALLOW),
            PermissionRule(tool="edit_file", effect=Decision.ALLOW),
        )
        if allow_write
        else ()
    )
    mode = PermissionMode.SUPERVISED if allow_write else PermissionMode.READ_ONLY
    registry = ToolRegistry(
        approvals=ApprovalService(PermissionPolicy(mode, rules=rules))
    )
    register_file_tools(registry, Workspace(root))
    return registry


def dispatch(registry: ToolRegistry, name: str, arguments: str):
    return asyncio.run(
        registry.dispatch(
            ToolCall(id="call-1", name=name, arguments=arguments),
            context=ToolContext(timeout=1.0),
        )
    )


def test_file_tools_are_registered_with_bounded_schemas(tmp_path: Path) -> None:
    definitions = registry_for(tmp_path).definitions
    assert [item.name for item in definitions] == [
        "list_files",
        "read_file",
        "search_text",
        "write_file",
        "edit_file",
    ]
    assert [item.access for item in definitions] == [
        ToolAccess.READ,
        ToolAccess.READ,
        ToolAccess.READ,
        ToolAccess.WRITE,
        ToolAccess.WRITE,
    ]
    assert all(item.parameters["additionalProperties"] is False for item in definitions)
    assert definitions[0].parameters["properties"]["limit"]["maximum"] == 500
    assert definitions[1].parameters["properties"]["start_line"]["minimum"] == 1
    assert definitions[2].parameters["required"] == ["query"]


def test_empty_file_and_no_matches_are_successful_json(tmp_path: Path) -> None:
    (tmp_path / "empty.txt").write_bytes(b"")
    registry = registry_for(tmp_path)

    empty = dispatch(registry, "read_file", '{"path":"empty.txt"}')
    no_match = dispatch(registry, "search_text", '{"query":"missing"}')

    assert empty.is_error is False
    assert json.loads(empty.content)["type"] == "file_content"
    assert json.loads(empty.content)["content"] == ""
    assert no_match.is_error is False
    assert json.loads(no_match.content)["matches"] == 0


def test_domain_error_and_empty_result_are_distinguishable(tmp_path: Path) -> None:
    registry = registry_for(tmp_path)
    missing = dispatch(registry, "read_file", '{"path":"missing.txt"}')
    escape = dispatch(registry, "read_file", '{"path":"../secret.txt"}')

    assert missing.is_error is True
    assert json.loads(missing.content)["error"]["type"] == "not_found"
    assert escape.is_error is True
    assert json.loads(escape.content)["error"]["type"] == "path_escape"


def test_schema_rejects_before_workspace_handler(tmp_path: Path) -> None:
    registry = ToolRegistry()

    class NoCallsWorkspace:
        def read_file(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("非法参数不应进入 Workspace")

    register_file_tools(registry, NoCallsWorkspace())  # type: ignore[arg-type]
    result = dispatch(registry, "read_file", '{"path":"a.txt","start_line":0}')

    assert result.is_error is True
    assert json.loads(result.content)["error"]["type"] == "invalid_arguments"


def test_read_only_calls_do_not_change_workspace(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    registry = registry_for(tmp_path)

    dispatch(registry, "list_files", "{}")
    dispatch(registry, "read_file", '{"path":"a.txt"}')
    dispatch(registry, "search_text", '{"query":"alpha"}')

    after = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert after == before


def test_programming_errors_are_not_converted_to_tool_feedback(tmp_path: Path) -> None:
    registry = ToolRegistry()

    class BrokenWorkspace:
        def list_files(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("programming bug")

        def read_file(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("programming bug")

        def search_text(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("programming bug")

    register_file_tools(registry, BrokenWorkspace())  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="programming bug"):
        dispatch(registry, "list_files", "{}")


def test_write_tools_are_visible_but_still_require_permission(tmp_path: Path) -> None:
    read_only = registry_for(tmp_path)
    assert [item.name for item in read_only.definitions] == [
        "list_files",
        "read_file",
        "search_text",
        "write_file",
        "edit_file",
    ]
    denied = dispatch(
        read_only,
        "write_file",
        '{"path":"blocked.txt","content":"不应写入"}',
    )
    assert json.loads(denied.content)["error"]["type"] == "permission_denied"
    assert not (tmp_path / "blocked.txt").exists()

    definitions = registry_for(tmp_path, allow_write=True).definitions
    write = definitions[3].parameters
    edit = definitions[4].parameters
    assert write["required"] == ["path", "content"]
    assert write["properties"]["overwrite"]["default"] is False
    assert write["additionalProperties"] is False
    assert edit["required"] == ["path", "old_text", "new_text"]
    assert edit["properties"]["old_text"]["minLength"] == 1
    assert edit["additionalProperties"] is False


def test_write_and_edit_return_structured_json(tmp_path: Path) -> None:
    registry = registry_for(tmp_path, allow_write=True)
    created = dispatch(
        registry,
        "write_file",
        json.dumps({"path": "a.txt", "content": "alpha beta"}),
    )
    read = dispatch(registry, "read_file", '{"path":"a.txt"}')
    edited = dispatch(
        registry,
        "edit_file",
        json.dumps({"path": "a.txt", "old_text": "alpha", "new_text": "A"}),
    )

    assert created.is_error is False
    assert json.loads(created.content) == {
        "type": "file_written",
        "path": "a.txt",
        "operation": "created",
        "bytes_written": 10,
    }
    assert read.is_error is False
    assert json.loads(edited.content) == {
        "type": "file_edited",
        "path": "a.txt",
        "replacements": 1,
        "bytes_written": 6,
    }
    assert (tmp_path / "a.txt").read_bytes() == b"A beta"


def test_failed_mutations_are_json_and_preserve_bytes(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"alpha alpha")
    registry = registry_for(tmp_path, allow_write=True)

    unread = dispatch(
        registry,
        "write_file",
        '{"path":"a.txt","content":"new","overwrite":true}',
    )
    assert unread.is_error is True
    assert json.loads(unread.content)["error"]["type"] == "read_required"
    assert target.read_bytes() == b"alpha alpha"

    dispatch(registry, "read_file", '{"path":"a.txt"}')
    ambiguous = dispatch(
        registry,
        "edit_file",
        '{"path":"a.txt","old_text":"alpha","new_text":"x"}',
    )
    assert ambiguous.is_error is True
    assert json.loads(ambiguous.content)["error"]["type"] == "match_not_unique"
    assert target.read_bytes() == b"alpha alpha"


def test_invalid_write_schema_never_reaches_workspace(tmp_path: Path) -> None:
    registry = ToolRegistry(approvals=ApprovalService(PermissionPolicy()))

    class NoCallsWorkspace:
        def write_file(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("非法参数不应进入 Workspace")

        def edit_file(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("非法参数不应进入 Workspace")

    register_file_tools(registry, NoCallsWorkspace())  # type: ignore[arg-type]
    extra = dispatch(registry, "write_file", '{"path":"a","content":"x","force":true}')
    empty = dispatch(registry, "edit_file", '{"path":"a","old_text":"","new_text":"x"}')

    assert json.loads(extra.content)["error"]["type"] == "invalid_arguments"
    assert json.loads(empty.content)["error"]["type"] == "invalid_arguments"


def test_mutation_programming_errors_are_not_tool_feedback(tmp_path: Path) -> None:
    registry = ToolRegistry(
        approvals=ApprovalService(
            PermissionPolicy(
                rules=(
                    PermissionRule(tool="write_file", effect=Decision.ALLOW),
                    PermissionRule(tool="edit_file", effect=Decision.ALLOW),
                )
            )
        )
    )

    class BrokenWorkspace:
        def write_file(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("write bug")

        def edit_file(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("edit bug")

    register_file_tools(registry, BrokenWorkspace())  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="write bug"):
        dispatch(registry, "write_file", '{"path":"a","content":"x"}')
    with pytest.raises(RuntimeError, match="edit bug"):
        dispatch(registry, "edit_file", '{"path":"a","old_text":"a","new_text":"b"}')
