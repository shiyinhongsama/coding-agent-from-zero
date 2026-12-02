import json
from pathlib import Path

import pytest

from coding_agent.file_tools import register_file_tools
from coding_agent.messages import ToolCall
from coding_agent.tools import ToolContext, ToolRegistry
from coding_agent.workspace import Workspace


def registry_for(root: Path) -> ToolRegistry:
    registry = ToolRegistry()
    register_file_tools(registry, Workspace(root))
    return registry


def dispatch(registry: ToolRegistry, name: str, arguments: str):
    return registry.dispatch(
        ToolCall(id="call-1", name=name, arguments=arguments),
        context=ToolContext(timeout=1.0),
    )


def test_file_tools_are_registered_with_bounded_schemas(tmp_path: Path) -> None:
    definitions = registry_for(tmp_path).definitions
    assert [item.name for item in definitions] == [
        "list_files",
        "read_file",
        "search_text",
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
