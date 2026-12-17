import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from langchain_core.tools import StructuredTool
from pydantic import BaseModel

from oh_my_minicode import constants, mcp
from oh_my_minicode.mcp import load_mcp_tools


class EchoArgs(BaseModel):
    text: str = ""


async def _echo(text: str = "") -> str:
    return f"echo:{text}"


async def _slow_echo(text: str = "") -> str:
    await asyncio.sleep(0.05)
    return f"echo:{text}"


def _tool(name: str = "echo", coroutine: Any = _echo) -> StructuredTool:
    return StructuredTool.from_function(
        coroutine=coroutine,
        name=name,
        description="echo",
        args_schema=EchoArgs,
    )


def _write_config(root: Path, payload: Any) -> None:
    config = root / ".omn" / "mcp.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        payload if isinstance(payload, str) else json.dumps(payload),
        encoding="utf-8",
    )


def _install_adapter(
    monkeypatch: pytest.MonkeyPatch,
    tools: list[StructuredTool],
    seen: list[dict[str, Any]] | None = None,
) -> None:
    class FakeAdapter:
        def __init__(self, config: dict[str, Any]):
            if seen is not None:
                seen.append(config)

        async def list_tools(self):
            return list(tools)

    monkeypatch.setattr(mcp, "_adapter", FakeAdapter)


def test_missing_config_loads_no_tools(tmp_path: Path):
    assert load_mcp_tools(tmp_path) == []


def test_loads_prefixed_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})
    _install_adapter(monkeypatch, [_tool()])

    tools = load_mcp_tools(tmp_path)

    assert [tool.name for tool in tools] == ["srv_echo"]
    assert tools[0].invoke({"text": "hi"}) == "echo:hi"


def test_concurrent_calls_complete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})
    _install_adapter(monkeypatch, [_tool(coroutine=_slow_echo)])
    tools = load_mcp_tools(tmp_path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(tools[0].invoke, {"text": "x"}) for _ in range(2)]
        assert [future.result(timeout=5) for future in futures] == [
            "echo:x",
            "echo:x",
        ]


def test_invalid_json_is_rejected(tmp_path: Path):
    _write_config(tmp_path, "{not json")

    with pytest.raises(RuntimeError, match="加载 MCP"):
        load_mcp_tools(tmp_path)


@pytest.mark.parametrize(
    "server",
    [
        {"command": "python", "args": ["server.py"]},
        {"url": "http://x", "args": []},
        {"url": "http://x", "transport": "sse"},
    ],
)
def test_non_url_config_is_rejected(tmp_path: Path, server: dict[str, Any]):
    _write_config(tmp_path, {"mcpServers": {"srv": server}})

    with pytest.raises(RuntimeError, match="只支持 url"):
        load_mcp_tools(tmp_path)


def test_non_object_server_is_rejected(tmp_path: Path):
    _write_config(tmp_path, {"mcpServers": {"srv": "http://x"}})

    with pytest.raises(RuntimeError, match="只支持 url"):
        load_mcp_tools(tmp_path)


def test_duplicate_tool_names_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})
    _install_adapter(monkeypatch, [_tool(), _tool()])

    with pytest.raises(RuntimeError, match="冲突"):
        load_mcp_tools(tmp_path)


def test_reserved_tool_names_are_shared_with_constants():
    assert mcp.RESERVED_TOOL_NAMES is constants.RESERVED_TOOL_NAMES


def test_tool_conflicting_with_reserved_name_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _write_config(tmp_path, {"mcpServers": {"read": {"url": "http://x"}}})
    _install_adapter(monkeypatch, [_tool("file")])

    with pytest.raises(RuntimeError, match="冲突"):
        load_mcp_tools(tmp_path)


def test_overlong_tool_name_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})
    _install_adapter(monkeypatch, [_tool("x" * 100)])

    with pytest.raises(RuntimeError, match="过长"):
        load_mcp_tools(tmp_path)


def test_adapter_failure_is_wrapped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})

    class BrokenAdapter:
        def __init__(self, config: dict[str, Any]):
            pass

        async def list_tools(self):
            raise RuntimeError("no route")

    monkeypatch.setattr(mcp, "_adapter", BrokenAdapter)

    with pytest.raises(RuntimeError, match="no route"):
        load_mcp_tools(tmp_path)


def test_http_transport_is_forced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})
    seen: list[dict[str, Any]] = []
    _install_adapter(monkeypatch, [_tool()], seen)

    load_mcp_tools(tmp_path)

    assert seen[0]["mcpServers"]["srv"]["transport"] == "http"
