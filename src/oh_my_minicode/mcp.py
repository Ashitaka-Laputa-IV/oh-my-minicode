"""把工作区 .omn/mcp.json 里的 HTTP MCP server 转成同步 LangChain 工具。"""

import asyncio
import json
import re
import threading
import warnings
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from langchain_core.tools import BaseTool, StructuredTool

MAX_TOOL_NAME = 64
_SERVER_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
_INVALID_TOOL_CHARS = re.compile(r"[^A-Za-z0-9_-]")
_RESERVED_TOOL_NAMES = frozenset(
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

_LOOP: asyncio.AbstractEventLoop | None = None
_LOOP_LOCK = threading.Lock()


class MCPSetupError(RuntimeError):
    """MCP 配置或连接在启动阶段失败。"""


def _run(coro: Any) -> Any:
    """在专用后台 loop 上执行 MCP 协程。

    发现和每次工具调用共用同一个 loop；同步工具在 ToolNode 的线程里调用，
    这里的 future.result() 只阻塞当前调用线程。
    """
    global _LOOP
    with _LOOP_LOCK:
        if _LOOP is None or _LOOP.is_closed():
            _LOOP = asyncio.new_event_loop()
            threading.Thread(
                target=_LOOP.run_forever,
                name="omn-mcp",
                daemon=True,
            ).start()
        loop = _LOOP
    return asyncio.run_coroutine_threadsafe(coro, loop).result()


def load_config(workspace: Path) -> dict[str, Any]:
    """读取并校验 mcpServers；没有配置文件时返回空映射。"""
    omn_dir = workspace / ".omn"
    path = workspace / ".omn/mcp.json"
    # 和 build_checkpointer 一致：符号链接可能把配置指向工作区外。
    if omn_dir.is_symlink() or (hasattr(omn_dir, "is_junction") and omn_dir.is_junction()):
        raise MCPSetupError(f"拒绝使用符号链接的 MCP 目录：{omn_dir}")
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise MCPSetupError(f"拒绝使用符号链接的 MCP 配置：{path}")
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MCPSetupError(f"无法读取 MCP 配置 {path}：{exc}") from exc
    if not isinstance(data, dict):
        raise MCPSetupError(f"MCP 配置 {path} 必须是 JSON 对象")
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        raise MCPSetupError(f"MCP 配置 {path} 缺少 mcpServers 对象")
    validated: dict[str, Any] = {}
    for name, server in servers.items():
        if not isinstance(name, str) or not _SERVER_NAME.fullmatch(name):
            raise MCPSetupError(f"MCP server 名不合法：{name!r}；只允许字母、数字、_ 和 -")
        if not isinstance(server, dict):
            raise MCPSetupError(f"MCP server {name!r} 的配置必须是对象")
        if "command" in server or "args" in server:
            raise MCPSetupError(f"MCP server {name!r} 只支持 HTTP/HTTPS，不支持 command/args")
        url = server.get("url")
        if not isinstance(url, str) or not url.strip():
            raise MCPSetupError(f"MCP server {name!r} 必须提供 url")
        try:
            parsed = urlsplit(url)
        except ValueError as exc:
            raise MCPSetupError(f"MCP server {name!r} 的 url 无法解析：{exc}") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise MCPSetupError(f"MCP server {name!r} 的 url 必须是 http/https")
        transport = server.get("transport")
        if transport not in {None, "http", "streamable-http"}:
            raise MCPSetupError(f"MCP server {name!r} 只支持 streamable HTTP")
        # 固定成 streamable HTTP，避免 FastMCP 从 /sse URL 推断出旧 SSE。
        validated[name] = {**server, "transport": transport or "http"}
    return validated


def load_mcp_tools(workspace: Path) -> list[BaseTool]:
    """加载工作区配置里的 MCP 工具；没有配置时返回空列表。"""
    try:
        servers = load_config(workspace)
    except MCPSetupError:
        raise
    except Exception as exc:
        raise MCPSetupError(f"加载 MCP 配置失败：{exc}") from exc
    if not servers:
        return []
    try:
        tools = _run(_discover(servers))
    except MCPSetupError:
        raise
    except Exception as exc:
        raise MCPSetupError(f"加载 MCP 工具失败：{exc}") from exc
    return [_sync_tool(tool) for tool in tools]


def _adapter(target: dict[str, Any]) -> Any:
    """延迟导入 fastmcp；没有 MCP 配置时不付这份启动成本。"""
    # langchain.mcp 仍是 beta 命名空间；抑制导入警告，CLI 输出保持干净。
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="`langchain.mcp` is in beta")
        from langchain.mcp import MCPAdapter

    return MCPAdapter(target)


async def _discover(servers: dict[str, Any]) -> list[BaseTool]:
    """逐个连接 MCP server、发现工具，并给工具名加 server 前缀以避免跨 server 冲突。"""
    discovered: list[BaseTool] = []
    seen: set[str] = set()
    for server, config in servers.items():
        try:
            adapter = _adapter({"mcpServers": {server: config}})
            server_tools = await adapter.list_tools()
        except Exception as exc:
            raise MCPSetupError(f"MCP server {server!r} 连接失败：{exc}") from exc
        for tool in server_tools:
            name = _prefixed_name(server, tool.name)
            if name in seen or name in _RESERVED_TOOL_NAMES:
                raise MCPSetupError(f"MCP 工具名冲突：{name}")
            seen.add(name)
            discovered.append(tool.model_copy(update={"name": name}))
    return discovered


def _prefixed_name(server: str, tool_name: Any) -> str:
    """拼出 `<server>_<tool>` 名称，把非法字符替换为 _ 并校验长度。"""
    if not isinstance(tool_name, str) or not tool_name.strip():
        raise MCPSetupError(f"MCP 工具名不合法：{tool_name!r}（来自 {server!r}）")
    name = _INVALID_TOOL_CHARS.sub("_", f"{server}_{tool_name}")
    if len(name) > MAX_TOOL_NAME:
        raise MCPSetupError(
            f"MCP 工具名超过 {MAX_TOOL_NAME} 字符：{name!r}（来自 {server!r}）"
        )
    return name


def _sync_tool(tool: BaseTool) -> BaseTool:
    """把异步 MCP 工具包成同步工具，保留参数 schema、内容和 artifact。"""
    coroutine = tool.coroutine
    if coroutine is None:
        raise MCPSetupError(f"MCP 工具 {tool.name!r} 没有异步实现")

    def call(**kwargs: Any) -> Any:
        return _run(coroutine(**kwargs))

    return StructuredTool(
        name=tool.name,
        description=tool.description,
        args_schema=tool.args_schema,
        func=call,
        # 直接跑内层 coroutine，保留 (content, artifact)；ToolException 仍交给
        # 内层的 handle_tool_error，由 LangChain 生成 status="error" 的结果。
        response_format="content_and_artifact",
        metadata=tool.metadata,
        handle_tool_error=tool.handle_tool_error,
    )
