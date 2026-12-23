"""权限运行模式与 read-only 工具门禁。"""

from collections.abc import Awaitable, Callable, Iterable
from enum import StrEnum
from typing import Any

from langchain.agents.middleware import AgentMiddleware, TracePolicy
from langchain.agents.middleware.types import omit_payload
from langchain.messages import ToolMessage
from langchain.tools.tool_node import ToolCallRequest
from langgraph.types import Command

READ_ONLY_REASON = "read-only 模式拒绝：当前只允许只读文件工具。"


class PermissionMode(StrEnum):
    """已实现的运行档位；unattended 留待后续独立实现。"""

    READ_ONLY = "read-only"
    STANDARD = "standard"
    TRUSTED_AUTO = "trusted-auto"


class ReadOnlyMiddleware(AgentMiddleware):
    """拒绝 shell、文件变更和外部工具，其余工具直接放行。"""

    trace_policy = TracePolicy(process_inputs=omit_payload)

    def __init__(self, extra_tool_names: Iterable[str] = ()) -> None:
        super().__init__()
        self.extra_tool_names = frozenset(extra_tool_names)
        self.denied_tools = self.extra_tool_names | {
            "execute",
            "write_file",
            "edit_file",
            "delete",
        }

    def _rejection(self, request: ToolCallRequest) -> ToolMessage | None:
        name = request.tool_call["name"]
        if name not in self.denied_tools:
            return None
        return ToolMessage(
            content=READ_ONLY_REASON,
            name=name,
            tool_call_id=request.tool_call["id"],
            status="error",
        )

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        if (rejection := self._rejection(request)) is not None:
            return rejection
        return handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        if (rejection := self._rejection(request)) is not None:
            return rejection
        return await handler(request)
