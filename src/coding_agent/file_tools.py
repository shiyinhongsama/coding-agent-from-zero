import json
from dataclasses import asdict

from coding_agent.permissions import ToolAccess
from coding_agent.tools import ToolContext, ToolDefinition, ToolRegistry, ToolResult
from coding_agent.workspace import (
    DirectoryListing,
    FileEditResult,
    FilePage,
    FileWriteResult,
    SearchResult,
    Workspace,
    WorkspaceError,
)

FileToolResult = (
    DirectoryListing | FilePage | SearchResult | FileWriteResult | FileEditResult
)


def register_file_tools(registry: ToolRegistry, workspace: Workspace) -> None:
    def success_result(result_type: str, result: FileToolResult) -> ToolResult:
        content = {"type": result_type, **asdict(result)}
        return ToolResult(content=json.dumps(content, ensure_ascii=False))

    def error_result(error_type: str, message: str) -> ToolResult:
        content = {"error": {"type": error_type, "message": message}}
        return ToolResult(
            content=json.dumps(content, ensure_ascii=False), is_error=True
        )

    def list_files(arguments: dict[str, object], _context: ToolContext) -> ToolResult:
        try:
            result = workspace.list_files(
                str(arguments.get("path", ".")),
                limit=int(arguments.get("limit", 200)),
            )
        except WorkspaceError as exc:
            return error_result(exc.kind, str(exc))
        return success_result("directory_listing", result)

    def read_file(arguments: dict[str, object], _context: ToolContext) -> ToolResult:
        try:
            result = workspace.read_file(
                str(arguments["path"]),
                start_line=int(arguments.get("start_line", 1)),
                line_count=int(arguments.get("line_count", 200)),
            )
        except WorkspaceError as exc:
            return error_result(exc.kind, str(exc))
        return success_result("file_content", result)

    def search_text(arguments: dict[str, object], _context: ToolContext) -> ToolResult:
        try:
            result = workspace.search_text(
                str(arguments["query"]),
                str(arguments.get("path", ".")),
                max_results=int(arguments.get("max_results", 200)),
            )
        except WorkspaceError as exc:
            return error_result(exc.kind, str(exc))
        return success_result("search_results", result)

    def write_file(arguments: dict[str, object], _context: ToolContext) -> ToolResult:
        try:
            result = workspace.write_file(
                str(arguments["path"]),
                str(arguments["content"]),
                overwrite=bool(arguments.get("overwrite", False)),
            )
        except WorkspaceError as exc:
            return error_result(exc.kind, str(exc))
        return success_result("file_written", result)

    def edit_file(arguments: dict[str, object], _context: ToolContext) -> ToolResult:
        try:
            result = workspace.edit_file(
                str(arguments["path"]),
                str(arguments["old_text"]),
                str(arguments["new_text"]),
            )
        except WorkspaceError as exc:
            return error_result(exc.kind, str(exc))
        return success_result("file_edited", result)

    registry.register(
        ToolDefinition(
            name="list_files",
            description=(
                "递归列出 Workspace 内的文件和目录；结果稳定且有数量与字符上限。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "default": ".",
                        "description": "Workspace 相对目录路径",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 500,
                        "default": 200,
                    },
                },
                "additionalProperties": False,
            },
            access=ToolAccess.READ,
        ),
        list_files,
    )
    registry.register(
        ToolDefinition(
            name="read_file",
            description="读取 Workspace 内的 UTF-8 文本文件，返回带行号的有界内容。",
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Workspace 相对文件路径",
                    },
                    "start_line": {
                        "type": "integer",
                        "minimum": 1,
                        "default": 1,
                    },
                    "line_count": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 2000,
                        "default": 200,
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            access=ToolAccess.READ,
        ),
        read_file,
    )
    registry.register(
        ToolDefinition(
            name="search_text",
            description=(
                "在 Workspace 内执行区分大小写的字面量文本搜索，不调用外部进程。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 1000,
                        "description": "要查找的非空字面量文本",
                    },
                    "path": {
                        "type": "string",
                        "default": ".",
                        "description": "Workspace 相对文件或目录路径",
                    },
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 500,
                        "default": 200,
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            access=ToolAccess.READ,
        ),
        search_text,
    )
    registry.register(
        ToolDefinition(
            name="write_file",
            description=(
                "在 Workspace 内创建或覆盖 UTF-8 文本文件；"
                "已有文件需完整读取并显式覆盖。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Workspace 相对文件路径",
                    },
                    "content": {
                        "type": "string",
                        "maxLength": 256 * 1024,
                        "description": "要写入的完整 UTF-8 文本内容",
                    },
                    "overwrite": {
                        "type": "boolean",
                        "default": False,
                        "description": "是否显式允许覆盖已完整读取的已有文件",
                    },
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            access=ToolAccess.WRITE,
        ),
        write_file,
    )
    registry.register(
        ToolDefinition(
            name="edit_file",
            description=(
                "修改 Workspace 内的 UTF-8 文本文件；修改前需完整读取，"
                "只替换唯一精确文本，不做模糊匹配。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Workspace 相对文件路径",
                    },
                    "old_text": {
                        "type": "string",
                        "minLength": 1,
                        "description": "必须精确且唯一匹配的原文本",
                    },
                    "new_text": {
                        "type": "string",
                        "maxLength": 256 * 1024,
                        "description": "用于替换唯一匹配的新文本",
                    },
                },
                "required": ["path", "old_text", "new_text"],
                "additionalProperties": False,
            },
            access=ToolAccess.WRITE,
        ),
        edit_file,
    )
