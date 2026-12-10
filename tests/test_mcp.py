import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool, ToolException
from pydantic import BaseModel

from oh_my_minicode import mcp
from oh_my_minicode.mcp import MCPSetupError, load_config, load_mcp_tools


class EchoArgs(BaseModel):
    text: str = ""


async def _echo(text: str = "") -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return [{"type": "text", "text": f"echo:{text}"}], {"echo": text}


async def _slow_echo(text: str = "") -> tuple[list[dict[str, Any]], None]:
    await asyncio.sleep(0.05)
    return [{"type": "text", "text": f"echo:{text}"}], None


async def _fail(text: str = "") -> tuple[list[dict[str, Any]], None]:
    raise ToolException("boom")


def _tool(
    name: str = "echo",
    *,
    coroutine: Any = _echo,
    handle_tool_error: Any = None,
) -> StructuredTool:
    return StructuredTool.from_function(
        coroutine=coroutine,
        name=name,
        description="echo",
        args_schema=EchoArgs,
        response_format="content_and_artifact",
        handle_tool_error=handle_tool_error,
    )


def _write_config(root: Path, payload: Any) -> None:
    config = root / ".omn" / "mcp.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        config.write_text(payload, encoding="utf-8")
    else:
        config.write_text(json.dumps(payload), encoding="utf-8")


def _write_bytes(root: Path, payload: bytes) -> None:
    config = root / ".omn" / "mcp.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_bytes(payload)


def _install_adapter(
    monkeypatch: pytest.MonkeyPatch,
    tools: list[StructuredTool],
) -> None:
    class FakeAdapter:
        def __init__(self, config: dict[str, Any]):
            pass

        async def list_tools(self):
            return list(tools)

    monkeypatch.setattr(mcp, "_adapter", FakeAdapter)


def test_missing_config_loads_no_tools(tmp_path: Path):
    assert load_mcp_tools(tmp_path) == []


def test_loads_prefixed_tool_and_preserves_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_config(
        tmp_path,
        {"mcpServers": {"srv": {"url": "http://localhost:1/mcp"}}},
    )
    _install_adapter(monkeypatch, [_tool()])

    tools = load_mcp_tools(tmp_path)

    assert [tool.name for tool in tools] == ["srv_echo"]
    result = tools[0].run({"text": "hi"}, tool_call_id="c1")
    assert isinstance(result, ToolMessage)
    assert result.content == [{"type": "text", "text": "echo:hi"}]
    assert result.artifact == {"echo": "hi"}
    assert result.status == "success"


def test_raw_dict_schema_is_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    schema = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }

    async def echo_dict(**kwargs: Any):
        return [{"type": "text", "text": str(kwargs["text"])}], None

    tool = StructuredTool.from_function(
        coroutine=echo_dict,
        name="echo",
        description="echo",
        args_schema=schema,
        response_format="content_and_artifact",
    )
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})
    _install_adapter(monkeypatch, [tool])

    tools = load_mcp_tools(tmp_path)

    assert tools[0].invoke({"text": "hi"}) == [{"type": "text", "text": "hi"}]


def test_tool_error_keeps_error_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})
    _install_adapter(monkeypatch, [_tool(handle_tool_error=True, coroutine=_fail)])

    tools = load_mcp_tools(tmp_path)

    result = tools[0].run({}, tool_call_id="c1")
    assert isinstance(result, ToolMessage)
    assert result.status == "error"
    assert result.content == "boom"


def test_parallel_calls_share_one_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})
    _install_adapter(monkeypatch, [_tool(coroutine=_slow_echo)])
    tools = load_mcp_tools(tmp_path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(tools[0].invoke, {"text": "x"}) for _ in range(2)]
        results = [future.result(timeout=5) for future in futures]

    assert results == [
        [{"type": "text", "text": "echo:x"}],
        [{"type": "text", "text": "echo:x"}],
    ]


def test_invalid_json_is_rejected(tmp_path: Path):
    _write_config(tmp_path, "{not json")

    with pytest.raises(MCPSetupError, match="无法读取"):
        load_mcp_tools(tmp_path)


def test_invalid_utf8_is_rejected(tmp_path: Path):
    _write_bytes(tmp_path, b"\xff")

    with pytest.raises(MCPSetupError, match="无法读取"):
        load_mcp_tools(tmp_path)


def test_utf8_bom_is_accepted(tmp_path: Path):
    payload = json.dumps({"mcpServers": {"srv": {"url": "http://x"}}}).encode()
    _write_bytes(tmp_path, b"\xef\xbb\xbf" + payload)

    assert set(load_config(tmp_path)) == {"srv"}


def test_non_object_config_is_rejected(tmp_path: Path):
    _write_config(tmp_path, "[]")

    with pytest.raises(MCPSetupError, match="JSON 对象"):
        load_mcp_tools(tmp_path)


def test_missing_servers_is_rejected(tmp_path: Path):
    _write_config(tmp_path, {"servers": {}})

    with pytest.raises(MCPSetupError, match="mcpServers"):
        load_mcp_tools(tmp_path)


def test_server_config_must_be_object(tmp_path: Path):
    _write_config(tmp_path, {"mcpServers": {"srv": "http://x"}})

    with pytest.raises(MCPSetupError, match="配置必须是对象"):
        load_mcp_tools(tmp_path)


def test_stdio_command_is_rejected(tmp_path: Path):
    _write_config(
        tmp_path,
        {"mcpServers": {"srv": {"command": "python", "args": ["server.py"]}}},
    )

    with pytest.raises(MCPSetupError, match="只支持 HTTP/HTTPS"):
        load_mcp_tools(tmp_path)


def test_missing_url_is_rejected(tmp_path: Path):
    _write_config(tmp_path, {"mcpServers": {"srv": {"headers": {}}}})

    with pytest.raises(MCPSetupError, match="必须提供 url"):
        load_mcp_tools(tmp_path)


@pytest.mark.parametrize("url", ["ftp://host/mcp", "host/mcp", "http://", "https://"])
def test_non_http_url_is_rejected(tmp_path: Path, url: str):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": url}}})

    with pytest.raises(MCPSetupError, match="必须是 http/https"):
        load_mcp_tools(tmp_path)


def test_malformed_url_is_rejected(tmp_path: Path):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://["}}})

    with pytest.raises(MCPSetupError, match="无法解析"):
        load_mcp_tools(tmp_path)


def test_sse_transport_is_rejected(tmp_path: Path):
    _write_config(
        tmp_path,
        {"mcpServers": {"srv": {"url": "http://x/sse", "transport": "sse"}}},
    )

    with pytest.raises(MCPSetupError, match="只支持 streamable HTTP"):
        load_mcp_tools(tmp_path)


def test_transport_defaults_to_streamable_http(tmp_path: Path):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x/sse"}}})

    assert load_config(tmp_path)["srv"]["transport"] == "http"


def test_invalid_server_name_is_rejected(tmp_path: Path):
    _write_config(tmp_path, {"mcpServers": {"bad name": {"url": "http://x"}}})

    with pytest.raises(MCPSetupError, match="server 名不合法"):
        load_mcp_tools(tmp_path)


def test_adapter_failure_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})

    class BrokenAdapter:
        def __init__(self, config: dict[str, Any]):
            pass

        async def list_tools(self):
            raise RuntimeError("no route")

    monkeypatch.setattr(mcp, "_adapter", BrokenAdapter)

    with pytest.raises(MCPSetupError, match="srv.*no route"):
        load_mcp_tools(tmp_path)


def test_unexpected_discovery_failure_is_wrapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})

    async def broken(servers: dict[str, Any]):
        raise RuntimeError("boom")

    monkeypatch.setattr(mcp, "_discover", broken)

    with pytest.raises(MCPSetupError, match="boom"):
        load_mcp_tools(tmp_path)


def test_duplicate_tool_names_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})
    _install_adapter(monkeypatch, [_tool("echo"), _tool("echo")])

    with pytest.raises(MCPSetupError, match="冲突"):
        load_mcp_tools(tmp_path)


def test_overlong_tool_name_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_config(tmp_path, {"mcpServers": {"srv": {"url": "http://x"}}})
    _install_adapter(monkeypatch, [_tool("x" * 100)])

    with pytest.raises(MCPSetupError, match="超过 64"):
        load_mcp_tools(tmp_path)


@pytest.mark.parametrize("name", ["", "   ", None])
def test_invalid_tool_name_is_rejected(name: Any):
    with pytest.raises(MCPSetupError, match="工具名不合法"):
        mcp._prefixed_name("srv", name)
