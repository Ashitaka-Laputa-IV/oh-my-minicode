"""Shell 策略与文件敏感路径策略中间件，按 Deep Agents 官方中间件的形状实现。"""

import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from deepagents.backends.utils import validate_path
from langchain.agents.middleware import AgentMiddleware, TracePolicy
from langchain.agents.middleware.types import omit_payload
from langchain.messages import ToolMessage
from langchain.tools.tool_node import ToolCallRequest
from langgraph.types import Command

from oh_my_minicode.policy import check_command
from oh_my_minicode.sensitive import is_sensitive_path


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


_FS_POLICY_TOOLS = frozenset({"read_file", "write_file", "edit_file", "delete"})


def _resolved_virtual_path(root: Path, normalized: str) -> str | None:
    """返回经符号链接解析后仍位于工作区内的虚拟路径；越界或解析失败返回 None。"""
    try:
        resolved = (root / normalized.lstrip("/")).resolve()
    except (OSError, RuntimeError):
        return None
    try:
        relative = resolved.relative_to(root)
    except ValueError:
        return None
    return f"/{relative.as_posix()}"


def _path_is_sensitive(root: Path, normalized: str) -> bool:
    """请求路径或其符号链接目标命中敏感路径定义时返回 True。"""
    if is_sensitive_path(normalized):
        return True
    resolved = _resolved_virtual_path(root, normalized)
    return resolved is not None and is_sensitive_path(resolved)


def _delete_hits_sensitive(root: Path, normalized: str) -> bool:
    """删除目标本身或其真实子树包含敏感路径时返回 True。

    不能用根锚定的敏感路径通配 write 规则代替：那会过度拒绝普通目录删除。
    这里解析实际删除目标并扫描子树；解析或扫描失败一律拒绝。
    """
    if normalized == "/" or _path_is_sensitive(root, normalized):
        return True
    # 删除会跟随符号链接落到真实目标，因此按解析后的目标检查。
    try:
        target = (root / normalized.lstrip("/")).resolve()
        relative = target.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return True
    if relative == Path("."):
        # 解析后等于工作区根，等同于删除根目录。
        return True
    if is_sensitive_path(f"/{relative.as_posix()}"):
        return True
    try:
        if not target.is_dir():
            return False
    except OSError:
        return True
    # 递归检查待删子树；followlinks=False 与 rmtree 不跟随子树内链接的行为一致。
    try:
        for directory, dirnames, filenames in os.walk(target, followlinks=False):
            for name in (*dirnames, *filenames):
                entry = Path(directory) / name
                try:
                    entry_relative = entry.relative_to(root).as_posix()
                except ValueError:
                    return True
                if is_sensitive_path(f"/{entry_relative}"):
                    return True
    except OSError:
        return True
    return False


class FilesystemPolicyMiddleware(AgentMiddleware):
    """拒绝 read_file/write_file/edit_file/delete 访问工作区内的敏感路径。

    删除单独检查目标子树，避免敏感路径的嵌套通配规则误伤普通目录删除。
    """

    trace_policy = TracePolicy(process_inputs=omit_payload)
    """避免文件路径或内容进入中间件 trace 输入。"""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = root.resolve()

    def _rejection(self, request: ToolCallRequest) -> ToolMessage | None:
        """命中敏感路径时返回拒绝消息；工具不适用、路径非法或未命中时返回 None。"""
        name = request.tool_call["name"]
        if name not in _FS_POLICY_TOOLS:
            return None
        args = request.tool_call.get("args") or {}
        path = args.get("file_path")
        if not isinstance(path, str):
            return None
        try:
            normalized = validate_path(path)
        except ValueError:
            return None
        if name == "delete":
            denied = _delete_hits_sensitive(self.root, normalized)
            operation = "write"
        else:
            denied = _path_is_sensitive(self.root, normalized)
            operation = "read" if name == "read_file" else "write"
        if not denied:
            return None
        return ToolMessage(
            content=f"Error: permission denied for {operation} on {normalized}",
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
