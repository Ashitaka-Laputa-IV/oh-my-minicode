"""把 .omn/mcp.json 里的 HTTP MCP server 转成同步工具。"""

import asyncio
import json
import re
import threading
import warnings
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

from oh_my_minicode.paths import OMN_DIR_NAME

# deepagents 内置工具名；新增内置工具时同步，避免 MCP 工具覆盖。
_RESERVED = frozenset(
    "compact_conversation delete edit_file execute glob grep ls read_file "  # noqa: SIM905
    "task write_file write_todos".split()
)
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
        adapter = _adapter({"mcpServers": {server: {**config, "transport": "http"}}})
        for tool in await adapter.list_tools():
            name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}_{tool.name}")
            if len(name) > 64 or name in seen or name in _RESERVED:
                raise RuntimeError(f"MCP 工具名冲突或过长：{name}")
            seen.add(name)
            tools.append(tool.model_copy(update={"name": name}))
    return tools


def load_mcp_tools(workspace: Path) -> list[BaseTool]:
    """读取 .omn/mcp.json 并返回同步 MCP 工具；没有配置时返回空列表。"""
    path = workspace / OMN_DIR_NAME / "mcp.json"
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
