"""把 .omn/mcp.json 里的 HTTP MCP server 转成同步工具。"""

import asyncio
import json
import re
import threading
import warnings
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

from oh_my_minicode.constants import RESERVED_TOOL_NAMES
from oh_my_minicode.paths import mcp_config_path

MAX_TOOL_NAME_LENGTH = 64
MCP_TRANSPORT = "http"
# 同步桥共用的锁；MCP client 不能跨多个 asyncio.run 并发使用。
_LOCK = threading.Lock()


def _adapter(target: dict[str, Any]) -> Any:
    """延迟导入 langchain.mcp，避免没有配置时也加载 fastmcp。"""
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="`langchain.mcp` is in beta")
        from langchain.mcp import MCPAdapter

    return MCPAdapter(target)


async def _discover(servers: dict[str, Any]) -> list[BaseTool]:
    """连接每个 server，发现工具并加 `<server>_` 前缀；重名或过长直接失败。"""
    tools: list[BaseTool] = []
    seen: set[str] = set()
    for server, config in servers.items():
        adapter = _adapter(
            {"mcpServers": {server: {**config, "transport": MCP_TRANSPORT}}}
        )
        for tool in await adapter.list_tools():
            name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}_{tool.name}")
            if (
                len(name) > MAX_TOOL_NAME_LENGTH
                or name in seen
                or name in RESERVED_TOOL_NAMES
            ):
                raise RuntimeError(f"MCP 工具名冲突或过长：{name}")
            seen.add(name)
            tools.append(tool.model_copy(update={"name": name}))
    return tools


def load_mcp_tools(workspace: Path) -> list[BaseTool]:
    """读取 .omn/mcp.json 并返回同步 MCP 工具；没有配置时返回空列表。"""
    path = mcp_config_path(workspace)
    if not path.exists():
        return []
    try:
        servers = json.loads(path.read_text(encoding="utf-8-sig"))["mcpServers"]
        for name, config in servers.items():
            if not isinstance(config, dict) or set(config) & {
                "command",
                "args",
                "transport",
            }:
                raise RuntimeError(f"MCP server {name!r} 只支持 url")
        discovered = asyncio.run(_discover(servers))
    except Exception as exc:
        raise RuntimeError(f"加载 MCP 失败：{exc}") from exc

    def sync(tool: BaseTool) -> BaseTool:
        def call(**kwargs: Any) -> Any:
            with _LOCK:
                return asyncio.run(tool.ainvoke(kwargs))

        return StructuredTool(
            name=tool.name,
            description=tool.description,
            args_schema=tool.args_schema,
            func=call,
        )

    return [sync(tool) for tool in discovered]
