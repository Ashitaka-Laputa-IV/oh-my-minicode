import asyncio
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from acp.exceptions import RequestError
from acp.schema import TextContentBlock
from acp_fakes import RecordingClient
from agent_fakes import FakeModel, _final, _tool_call
from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from oh_my_minicode import acp_server
from oh_my_minicode.acp_server import (
    OmnAcpServer,
    _workspace_lock,
    build_acp_server,
    serve,
)
from oh_my_minicode.config import Settings
from oh_my_minicode.permission import PermissionMode


def _message_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return str(content)


def _server(
    tmp_path: Path,
    saver: Any,
    model: Any,
    *,
    extra_tools: Any = (),
    permission: PermissionMode = PermissionMode.STANDARD,
) -> OmnAcpServer:
    return build_acp_server(
        tmp_path,
        "key",
        saver,
        model_factory=lambda: model,
        extra_tools=extra_tools,
        permission=permission,
    )


def test_initialize_disables_image_and_advertises_load(tmp_path: Path):
    server = build_acp_server(tmp_path, "key", object())

    response = asyncio.run(server.initialize(1))

    capabilities = response.agent_capabilities
    assert capabilities is not None
    assert capabilities.load_session is True
    assert capabilities.prompt_capabilities is not None
    assert capabilities.prompt_capabilities.image is False
    assert capabilities.prompt_capabilities.embedded_context is True


def test_new_session_rejects_relative_cwd(tmp_path: Path):
    server = build_acp_server(tmp_path, "key", object())

    with pytest.raises(RequestError):
        asyncio.run(server.new_session(cwd="."))


def test_new_session_rejects_other_workspace(tmp_path: Path):
    (tmp_path / "other").mkdir()
    server = build_acp_server(tmp_path, "key", object())

    with pytest.raises(RequestError):
        asyncio.run(server.new_session(cwd=str(tmp_path / "other")))


def test_build_acp_server_sets_model_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    seen: list[tuple[str, str, Settings | None]] = []
    settings = Settings(model="opencode_go/acp-model", request_timeout=9.5)

    def fake_build_model(
        api_key: str,
        session: str,
        settings: Settings | None = None,
    ) -> FakeModel:
        seen.append((api_key, session, settings))
        return FakeModel(responses=[_final()])

    monkeypatch.setattr(acp_server, "build_model", fake_build_model)

    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            server = build_acp_server(tmp_path, "key", saver, settings=settings)
            await server.new_session(cwd=str(tmp_path))

    asyncio.run(scenario())

    assert seen == [("key", f"acp:{tmp_path.resolve()}", settings)]


def test_new_session_ignores_acp_extras(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            agent = _server(tmp_path, saver, FakeModel(responses=[_final()]))
            session = await agent.new_session(
                cwd=str(tmp_path),
                additional_directories=[str(tmp_path / "extra")],
                mcp_servers=[object()],
            )
            assert session.session_id

    asyncio.run(scenario())


def test_load_session_rejects_other_workspace(tmp_path: Path):
    (tmp_path / "other").mkdir()
    server = build_acp_server(tmp_path, "key", object())

    with pytest.raises(RequestError):
        asyncio.run(
            server.load_session(cwd=str(tmp_path / "other"), session_id="missing")
        )


def test_prompt_streams_final_text(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            server = _server(tmp_path, saver, FakeModel(responses=[_final("acp-done")]))
            client = RecordingClient()
            server.on_connect(client)
            session = await server.new_session(cwd=str(tmp_path))

            response = await server.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="hi")],
            )

            assert response.stop_reason == "end_turn"
            assert "acp-done" in "".join(client.text_updates())

    asyncio.run(scenario())


def test_execute_permission_allows_command(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            agent = _server(
                tmp_path,
                saver,
                FakeModel(
                    responses=[
                        _tool_call(
                            "execute",
                            {"command": "python -c \"open('ran.txt','w').write('hi')\""},
                            "c1",
                        ),
                        _final("done"),
                    ]
                ),
            )
            client = RecordingClient()
            client.queue_permission("approve")
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))

            response = await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="run")],
            )

            assert response.stop_reason == "end_turn"
            assert "approve" in client.permission_requests[0][1]
            assert "reject" in client.permission_requests[0][1]
            assert (tmp_path / "ran.txt").read_text(encoding="utf-8") == "hi"

    asyncio.run(scenario())


def test_write_permission_reject_has_no_side_effect(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            agent = _server(
                tmp_path,
                saver,
                FakeModel(
                    responses=[
                        _tool_call(
                            "write_file",
                            {"file_path": "/marker.txt", "content": "x"},
                            "c1",
                        ),
                        _final("done"),
                    ]
                ),
            )
            client = RecordingClient()
            client.queue_permission("reject")
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))

            response = await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="write")],
            )

            assert response.stop_reason == "end_turn"
            assert not (tmp_path / "marker.txt").exists()
            assert client.permission_requests

    asyncio.run(scenario())


def test_read_only_acp_denies_write_without_permission_card(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            agent = _server(
                tmp_path,
                saver,
                FakeModel(
                    responses=[
                        _tool_call(
                            "write_file",
                            {"file_path": "/marker.txt", "content": "x"},
                            "c1",
                        ),
                        _final("done"),
                    ]
                ),
                permission=PermissionMode.READ_ONLY,
            )
            client = RecordingClient()
            client.queue_permission("approve_always")
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))

            response = await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="write")],
            )

            assert response.stop_reason == "end_turn"
            assert not (tmp_path / "marker.txt").exists()
            assert client.permission_requests == []

    asyncio.run(scenario())


def test_batch_permission_mixed_decisions(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "execute",
                        "args": {
                            "command": (
                                "python -c \"open('batch-ran.txt','w').write('ok')\""
                            )
                        },
                        "id": "c1",
                        "type": "tool_call",
                    },
                    {
                        "name": "write_file",
                        "args": {"file_path": "/batch.txt", "content": "x"},
                        "id": "c2",
                        "type": "tool_call",
                    },
                ],
            )
            agent = _server(
                tmp_path,
                saver,
                FakeModel(responses=[message, _final("done")]),
            )
            client = RecordingClient()
            client.queue_permission("approve")
            client.queue_permission("reject")
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))

            response = await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="batch")],
            )

            assert response.stop_reason == "end_turn"
            assert len(client.permission_requests) == 2
            assert (tmp_path / "batch-ran.txt").read_text(encoding="utf-8") == "ok"
            assert not (tmp_path / "batch.txt").exists()

    asyncio.run(scenario())


def test_execute_approve_always_reuses_exact_command(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            command = "python -c \"open('always.txt','w').write('ok')\""
            other = "python -c \"open('other.txt','w').write('ok')\""
            model = FakeModel(
                responses=[
                    _tool_call("execute", {"command": command}, "c1"),
                    _final("one"),
                    _tool_call("execute", {"command": command}, "c2"),
                    _final("two"),
                    _tool_call("execute", {"command": other}, "c3"),
                    _final("three"),
                ]
            )
            agent = _server(tmp_path, saver, model)
            client = RecordingClient()
            client.queue_permission("approve_always")
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))

            await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="one")],
            )
            await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="two")],
            )
            client.queue_permission("approve")
            await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="three")],
            )

            assert len(client.permission_requests) == 2
            assert (tmp_path / "always.txt").read_text(encoding="utf-8") == "ok"
            assert (tmp_path / "other.txt").read_text(encoding="utf-8") == "ok"

    asyncio.run(scenario())


def test_load_restores_model_context(tmp_path: Path):
    async def first() -> str:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            agent = _server(tmp_path, saver, FakeModel(responses=[_final("one")]))
            client = RecordingClient()
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))
            await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="first")],
            )
            return session.session_id

    session_id = asyncio.run(first())

    async def second() -> FakeModel:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            model = FakeModel(responses=[_final("two")])
            agent = _server(tmp_path, saver, model)
            client = RecordingClient()
            agent.on_connect(client)
            loaded = await agent.load_session(cwd=str(tmp_path), session_id=session_id)
            assert loaded is not None
            replayed = [
                getattr(getattr(update, "content", None), "text", "")
                for _, update in client.updates
                if getattr(update, "session_update", None)
                in {"user_message_chunk", "agent_message_chunk"}
            ]
            assert any("first" in text for text in replayed)
            assert any("one" in text for text in replayed)
            await agent.prompt(
                session_id=session_id,
                prompt=[TextContentBlock(type="text", text="second")],
            )
            return model

    model = asyncio.run(second())
    assert any("first" in _message_text(message) for message in model.seen_messages[0])


def test_load_session_unknown_id(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            agent = _server(tmp_path, saver, FakeModel(responses=[_final()]))
            with pytest.raises(RequestError):
                await agent.load_session(cwd=str(tmp_path), session_id="missing")

    asyncio.run(scenario())


def test_new_session_accepts_resolved_equivalent_cwd(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            agent = _server(tmp_path, saver, FakeModel(responses=[_final()]))
            session = await agent.new_session(cwd=str(tmp_path / "nested" / ".."))
            loaded = await agent.load_session(
                cwd=str(tmp_path),
                session_id=session.session_id,
            )
            assert loaded is not None

    asyncio.run(scenario())


def test_serve_runs_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    calls: list[Any] = []

    async def fake_run_agent(server: Any) -> None:
        calls.append(server)

    monkeypatch.setattr(acp_server, "run_agent", fake_run_agent)

    code = asyncio.run(serve(tmp_path, "key"))

    assert code == 0
    assert len(calls) == 1
    assert isinstance(calls[0], OmnAcpServer)
    assert capsys.readouterr().out == ""


def test_serve_forwards_extra_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    seen: list[Any] = []

    def fake_build_acp_server(*_args: Any, **kwargs: Any) -> object:
        seen.append(kwargs.get("extra_tools"))
        return object()

    async def fake_run_agent(_server: Any) -> None:
        return None

    monkeypatch.setattr(acp_server, "build_acp_server", fake_build_acp_server)
    monkeypatch.setattr(acp_server, "run_agent", fake_run_agent)

    asyncio.run(serve(tmp_path, "key", ["mcp-tool"]))

    assert seen == [["mcp-tool"]]


def test_serve_forwards_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    seen: list[Settings | None] = []
    settings = Settings(model="opencode_go/acp-model")

    def fake_build_acp_server(*_args: Any, **kwargs: Any) -> object:
        seen.append(kwargs.get("settings"))
        return object()

    async def fake_run_agent(_server: Any) -> None:
        return None

    monkeypatch.setattr(acp_server, "build_acp_server", fake_build_acp_server)
    monkeypatch.setattr(acp_server, "run_agent", fake_run_agent)

    asyncio.run(serve(tmp_path, "key", settings=settings))

    assert seen == [settings]


def test_build_acp_server_forwards_extra_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from langchain_core.tools import StructuredTool

    from oh_my_minicode.agent import build_agent as real_build_agent

    tool = StructuredTool.from_function(
        lambda: "ok",
        name="mcp-tool",
        description="test tool",
    )
    seen: list[Any] = []

    def recording_build_agent(*args: Any, **kwargs: Any) -> object:
        seen.append(kwargs)
        return real_build_agent(*args, **kwargs)

    monkeypatch.setattr(acp_server, "build_agent", recording_build_agent)

    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            server = build_acp_server(
                tmp_path,
                "key",
                saver,
                model_factory=lambda: FakeModel(responses=[_final()]),
                extra_tools=[tool],
            )
            await server.new_session(cwd=str(tmp_path))

    asyncio.run(scenario())

    assert len(seen) == 1
    assert seen[0]["extra_tools"] == [tool]
    assert seen[0]["interaction"] == "acp"
    assert seen[0]["can_approve"] is True


def test_serve_rejects_linked_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / ".omn").mkdir()
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "acp.sqlite")

    with pytest.raises(RuntimeError, match="linked ACP path"):
        asyncio.run(serve(tmp_path, "key"))


def test_serve_rejects_linked_database_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    (tmp_path / ".omn").mkdir()
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "acp.sqlite-wal")

    with pytest.raises(RuntimeError, match="linked ACP path"):
        asyncio.run(serve(tmp_path, "key"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions only")
def test_serve_restricts_artifact_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    async def fake_run_agent(_server: Any) -> None:
        return None

    monkeypatch.setattr(acp_server, "run_agent", fake_run_agent)

    asyncio.run(serve(tmp_path, "key"))

    assert stat.S_IMODE((tmp_path / ".omn").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / ".omn" / "acp.sqlite").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / ".omn" / "acp.lock").stat().st_mode) == 0o600


def test_workspace_lock_rejects_concurrent_and_isolates_workspaces(tmp_path: Path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()

    with _workspace_lock(first):
        with pytest.raises(RuntimeError, match="already running"), _workspace_lock(first):
            pass
        with _workspace_lock(second):
            pass

    with _workspace_lock(first):
        pass


def test_serve_rejects_locked_workspace_without_touching_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    omn_dir = tmp_path / ".omn"
    omn_dir.mkdir()
    database = omn_dir / "acp.sqlite"
    database.write_bytes(b"existing-checkpoint")
    calls: list[Any] = []

    async def fake_run_agent(server: Any) -> None:
        calls.append(server)

    monkeypatch.setattr(acp_server, "run_agent", fake_run_agent)

    with _workspace_lock(tmp_path), pytest.raises(RuntimeError, match="already running"):
        asyncio.run(serve(tmp_path, "key"))

    assert calls == []
    assert database.read_bytes() == b"existing-checkpoint"
    assert (omn_dir / "acp-sessions").exists() is False


_LOCK_CHILD = """
import os
import sys
from pathlib import Path

from oh_my_minicode.acp_server import _workspace_lock

with _workspace_lock(Path(sys.argv[1])):
    print("locked", flush=True)
    sys.stdin.readline()
    if sys.argv[2] == "crash":
        os._exit(1)
"""


def _spawn_lock_child(tmp_path: Path, mode: str) -> subprocess.Popen[str]:
    env = os.environ.copy()
    src = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.Popen(
        [sys.executable, "-c", _LOCK_CHILD, str(tmp_path), mode],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def _wait_for_child_lock(proc: subprocess.Popen[str]) -> None:
    assert proc.stdout is not None
    line = proc.stdout.readline()
    if line.strip() != "locked":
        _, err = proc.communicate(timeout=10)
        pytest.fail(f"child failed to acquire lock: {line!r} {err!r}")


def _stop_child(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=10)


def test_workspace_lock_blocks_other_process_until_normal_release(tmp_path: Path):
    proc = _spawn_lock_child(tmp_path, "hold")
    try:
        _wait_for_child_lock(proc)
        with pytest.raises(RuntimeError, match="already running"), _workspace_lock(tmp_path):
            pass
        assert proc.stdin is not None
        proc.stdin.write("\n")
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        _stop_child(proc)

    with _workspace_lock(tmp_path):
        pass


def test_workspace_lock_released_after_child_crash(tmp_path: Path):
    proc = _spawn_lock_child(tmp_path, "crash")
    try:
        _wait_for_child_lock(proc)
        with pytest.raises(RuntimeError, match="already running"), _workspace_lock(tmp_path):
            pass
        assert proc.stdin is not None
        proc.stdin.write("\n")
        proc.stdin.close()
        assert proc.wait(timeout=10) == 1
    finally:
        _stop_child(proc)

    with _workspace_lock(tmp_path):
        pass
