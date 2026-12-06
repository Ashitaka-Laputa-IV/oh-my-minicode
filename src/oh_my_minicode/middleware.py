"""Shell policy middleware, modelled on Deep Agents' allow-list middleware."""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from langchain.agents.middleware import AgentMiddleware, TracePolicy
from langchain.agents.middleware.types import omit_payload
from langchain.messages import ToolMessage
from langchain.tools.tool_node import ToolCallRequest
from langgraph.types import Command

from oh_my_minicode.policy import check_command


class ShellPolicyMiddleware(AgentMiddleware):
    """Reject high-risk `execute` calls with an error tool result.

    The check runs before the shell tool, so a denied command never reaches the
    backend. Returning a `ToolMessage(status="error")` matches the official
    `ShellAllowListMiddleware` pattern: the graph continues and the model sees
    the reason directly.
    """

    trace_policy = TracePolicy(process_inputs=omit_payload)
    """Keep command text out of middleware trace inputs."""

    def __init__(self, cwd: Path) -> None:
        super().__init__()
        self.cwd = cwd

    def _rejection(self, request: ToolCallRequest) -> ToolMessage | None:
        if request.tool_call["name"] != "execute":
            return None
        args = request.tool_call.get("args") or {}
        command = args.get("command", "")
        reason = check_command(command, self.cwd)
        if reason is None:
            return None
        return ToolMessage(
            content=reason,
            name="execute",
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
