import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from langchain_core.messages import ToolMessage

from oh_my_minicode.middleware import ShellPolicyMiddleware


def _request(
    name: str = "execute",
    command: str = "echo ok",
    call_id: str = "c1",
) -> Any:
    return SimpleNamespace(
        tool_call={"name": name, "args": {"command": command}, "id": call_id}
    )


def _handler(request: Any) -> ToolMessage:
    return ToolMessage(
        content="ran",
        name=request.tool_call["name"],
        tool_call_id=request.tool_call["id"],
    )


def test_denied_command_never_reaches_handler(tmp_path: Path):
    middleware = ShellPolicyMiddleware(tmp_path)
    called = False

    def handler(request: Any) -> ToolMessage:
        nonlocal called
        called = True
        return _handler(request)

    result = middleware.wrap_tool_call(_request(command="rm -rf /"), handler)

    assert not called
    assert isinstance(result, ToolMessage)
    assert result.status == "error"
    assert result.name == "execute"
    assert result.tool_call_id == "c1"
    assert "策略拒绝" in result.content


def test_allowed_command_reaches_handler(tmp_path: Path):
    middleware = ShellPolicyMiddleware(tmp_path)

    result = middleware.wrap_tool_call(_request(), _handler)

    assert isinstance(result, ToolMessage)
    assert result.content == "ran"
    assert result.status == "success"


def test_non_execute_tool_is_untouched(tmp_path: Path):
    middleware = ShellPolicyMiddleware(tmp_path)

    result = middleware.wrap_tool_call(
        _request(name="read_file", command="rm -rf /"), _handler
    )

    assert isinstance(result, ToolMessage)
    assert result.content == "ran"


def test_async_denied_and_allowed(tmp_path: Path):
    middleware = ShellPolicyMiddleware(tmp_path)

    async def handler(request: Any) -> ToolMessage:
        return _handler(request)

    denied = asyncio.run(
        middleware.awrap_tool_call(_request(command="rm -rf /"), handler)
    )
    allowed = asyncio.run(middleware.awrap_tool_call(_request(), handler))

    assert denied.status == "error"
    assert "策略拒绝" in denied.content
    assert allowed.status == "success"
    assert allowed.content == "ran"


def test_workspace_root_is_passed_to_policy(tmp_path: Path, monkeypatch):
    middleware = ShellPolicyMiddleware(tmp_path)
    seen: list[tuple[str, Path]] = []

    def capture(command: str, cwd: Path) -> str:
        seen.append((command, cwd))
        return "策略拒绝：test"

    monkeypatch.setattr("oh_my_minicode.middleware.check_command", capture)

    middleware.wrap_tool_call(_request(command="echo ok"), _handler)

    assert seen == [("echo ok", tmp_path)]


def test_denial_text_does_not_echo_command(tmp_path: Path):
    middleware = ShellPolicyMiddleware(tmp_path)

    result = middleware.wrap_tool_call(
        _request(command="rm -rf / # sk-live-secret"), _handler
    )

    assert result.status == "error"
    assert "sk-live-secret" not in result.content
