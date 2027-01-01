"""三种权限模式的统一决策表与拒绝执行中间件。"""

from collections.abc import Awaitable, Callable, Collection
from enum import StrEnum
from typing import Any

from langchain.agents.middleware import AgentMiddleware, TracePolicy
from langchain.agents.middleware.types import omit_payload
from langchain.messages import ToolMessage
from langchain.tools.tool_node import ToolCallRequest
from langgraph.types import Command

from oh_my_minicode.constants import GATED_TOOLS

PERMISSION_DENIED_REASON = (
    "权限模式拒绝：当前模式不允许这个工具调用，未执行。"
    "不要重试或换工具绕过；改用当前模式允许的方式，或向用户说明被阻塞的操作。"
)


class PermissionMode(StrEnum):
    """已实现的运行档位；unattended 留待后续独立实现。"""

    READ_ONLY = "read-only"
    STANDARD = "standard"
    TRUSTED_AUTO = "trusted-auto"


class PermissionDecision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


def decide_tool(
    permission: PermissionMode,
    tool_name: str,
    extra_tool_names: Collection[str] = (),
) -> PermissionDecision:
    """受控工具含内置副作用工具和额外工具（MCP），其余只读工具放行。"""
    controlled = tool_name in GATED_TOOLS or tool_name in extra_tool_names
    if permission is PermissionMode.TRUSTED_AUTO:
        return PermissionDecision.ALLOW
    if not controlled:
        return PermissionDecision.ALLOW
    if permission is PermissionMode.READ_ONLY:
        return PermissionDecision.DENY
    return PermissionDecision.ASK


def approval_gate(
    permission: PermissionMode = PermissionMode.STANDARD,
    extra_tool_names: Collection[str] = (),
) -> dict[str, dict[str, list[str]]]:
    """生成 deepagents 的 interrupt_on 配置：只有 ask 决策进入审批。"""
    return {
        name: {"allowed_decisions": ["approve", "reject"]}
        for name in (*GATED_TOOLS, *extra_tool_names)
        if decide_tool(permission, name, extra_tool_names) is PermissionDecision.ASK
    }


class PermissionMiddleware(AgentMiddleware):
    """执行统一决策中的 deny；ask 交给 deepagents 内置 HITL，allow 直接放行。"""

    trace_policy = TracePolicy(process_inputs=omit_payload)

    def __init__(
        self,
        permission: PermissionMode,
        extra_tool_names: Collection[str] = (),
    ) -> None:
        super().__init__()
        self.permission = permission
        self.extra_tool_names = frozenset(extra_tool_names)

    def _rejection(self, request: ToolCallRequest) -> ToolMessage | None:
        name = request.tool_call["name"]
        if (
            decide_tool(self.permission, name, self.extra_tool_names)
            is not PermissionDecision.DENY
        ):
            return None
        return ToolMessage(
            content=PERMISSION_DENIED_REASON,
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
