"""Shell 策略中间件，按 Deep Agents 官方 allow-list 中间件的形状实现。"""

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
    """在 `execute` 工具执行前拒绝高危命令，返回错误工具结果。

    检查发生在 shell 工具之前，被拒命令不会到达 backend。返回
    `ToolMessage(status="error")` 与官方 `ShellAllowListMiddleware` 一致：
    图继续运行，模型直接看到原因。
    """

    trace_policy = TracePolicy(process_inputs=omit_payload)
    """避免命令文本进入中间件 trace 输入。"""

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
