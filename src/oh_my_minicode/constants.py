"""共享工具名和运行时数值常量。"""

GATED_TOOLS = ("execute", "write_file", "edit_file", "delete")
# deepagents 内置工具名；新增内置工具时同步，避免 MCP 工具覆盖。
BUILTIN_TOOL_NAMES = frozenset(
    {
        "compact_conversation",
        "delete",
        "edit_file",
        "execute",
        "glob",
        "grep",
        "ls",
        "read_file",
        "task",
        "write_file",
        "write_todos",
    }
)

EXECUTE_TIMEOUT_SECONDS = 120
EXECUTE_MAX_OUTPUT_BYTES = 100_000
