import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from acp.exceptions import RequestError
from acp.schema import TextContentBlock
from acp_fakes import RecordingClient
from agent_fakes import FakeModel, _final, _tool_call
from langchain_acp import (
    AcpSessionContext,
    AdapterConfig,
    FactoryGraphSource,
    FileSessionStore,
)
from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from oh_my_minicode import acp_server
from oh_my_minicode.acp_server import (
    AcpSessionStore,
    OmnAcpAgent,
    build_acp_agent,
    serve,
)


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


def _session(workspace: Path, **kwargs) -> AcpSessionContext:
    now = datetime.now(UTC)
    return AcpSessionContext(
        session_id=kwargs.pop("session_id", "session-1"),
        cwd=kwargs.pop("cwd", workspace),
        created_at=now,
        updated_at=now,
        **kwargs,
    )


def _store(tmp_path: Path) -> tuple[AcpSessionStore, Path]:
    root = tmp_path / ".omn" / "acp-sessions"
    store = AcpSessionStore(FileSessionStore(root), tmp_path)
    return store, root


def test_save_strips_mcp_descriptors(tmp_path: Path):
    store, root = _store(tmp_path)
    session = _session(
        tmp_path,
        mcp_servers=[
            {
                "type": "stdio",
                "name": "secret-server",
                "command": "secret",
                "env": [{"name": "TOKEN", "value": "super-secret"}],
            }
        ],
    )

    store.save(session)

    payload = json.loads((root / "session-1.json").read_text(encoding="utf-8"))
    assert payload["mcp_servers"] == []
    assert payload["additional_directories"] == []
    assert "super-secret" not in json.dumps(payload)


def test_save_rejects_relative_cwd(tmp_path: Path):
    store, root = _store(tmp_path)
    session = _session(tmp_path, cwd=Path("."))

    with pytest.raises(RequestError):
        store.save(session)

    assert not list(root.glob("*.json"))


def test_save_rejects_other_workspace(tmp_path: Path):
    store, root = _store(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    session = _session(tmp_path, cwd=other)

    with pytest.raises(RequestError):
        store.save(session)

    assert not list(root.glob("*.json"))


def test_save_rejects_additional_directories(tmp_path: Path):
    store, root = _store(tmp_path)
    session = _session(tmp_path, additional_directories=(tmp_path / "extra",))

    with pytest.raises(RequestError):
        store.save(session)

    assert not list(root.glob("*.json"))


def test_fork_rejects_additional_directories(tmp_path: Path):
    store, root = _store(tmp_path)
    session = _session(tmp_path)
    store.save(session)
    original = store.inner.get("session-1")
    assert original is not None
    original.additional_directories = (tmp_path / "extra",)
    store.inner.save(original)

    with pytest.raises(RequestError):
        store.fork("session-1", new_session_id="session-2", cwd=tmp_path)

    assert not (root / "session-2.json").exists()


def test_fork_rejects_other_cwd(tmp_path: Path):
    store, root = _store(tmp_path)
    store.save(_session(tmp_path))
    other = tmp_path / "other"
    other.mkdir()

    with pytest.raises(RequestError):
        store.fork("session-1", new_session_id="session-2", cwd=other)

    assert not (root / "session-2.json").exists()


def test_fork_strips_mcp_descriptors(tmp_path: Path):
    store, root = _store(tmp_path)
    session = _session(
        tmp_path,
        mcp_servers=[{"type": "stdio", "name": "server", "command": "x"}],
    )
    store.inner.save(session)

    forked = store.fork("session-1", new_session_id="session-2", cwd=tmp_path)

    assert forked is not None
    assert forked.mcp_servers == []
    payload = json.loads((root / "session-2.json").read_text(encoding="utf-8"))
    assert payload["mcp_servers"] == []


def test_delete_delegates(tmp_path: Path):
    store, _ = _store(tmp_path)
    store.save(_session(tmp_path))

    store.delete("session-1")

    assert store.get("session-1") is None


class _RecordingSaver:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[str] = []
        self.error = error

    async def adelete_thread(self, thread_id: str) -> None:
        self.calls.append(thread_id)
        if self.error is not None:
            raise self.error


def _agent(tmp_path: Path, saver: Any, store: AcpSessionStore) -> OmnAcpAgent:
    return OmnAcpAgent(
        FactoryGraphSource(lambda _session: None),
        config=AdapterConfig(session_store=store),
        saver=saver,
        workspace=tmp_path,
    )


def test_initialize_strips_unsupported_capabilities(tmp_path: Path):
    store, _ = _store(tmp_path)
    agent = _agent(tmp_path, _RecordingSaver(), store)

    response = asyncio.run(agent.initialize(1))

    capabilities = response.agent_capabilities
    assert capabilities is not None
    assert capabilities.mcp_capabilities is None
    assert capabilities.session_capabilities is not None
    assert capabilities.session_capabilities.additional_directories is None
    assert capabilities.session_capabilities.delete is not None
    assert capabilities.load_session is True


def test_build_acp_agent_uses_shared_saver_and_config(tmp_path: Path):
    store, _ = _store(tmp_path)

    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = build_acp_agent(
                tmp_path,
                "key",
                saver,
                store,
                model_factory=lambda _session_id: FakeModel(responses=[_final()]),
            )
            assert agent._config.session_store is store
            assert agent._config.agent_name == "omn"
            assert agent._config.approval_bridge is not None
            assert len(agent._config.projection_maps) == 1

            graph = await agent._graph_source.get_graph(_session(tmp_path))
            assert graph.checkpointer is saver
            assert "HumanInTheLoopMiddleware.after_model" in graph.get_graph().nodes

    asyncio.run(scenario())


def test_drain_on_interrupt_consumes_trailing_chunks():
    from oh_my_minicode.acp_server import _DrainOnInterruptGraph

    seen: list[dict[str, Any]] = []

    class FakeGraph:
        async def astream(self, *_args, **kwargs):
            seen.append(kwargs["config"])
            yield ("", "messages", "before")
            yield ("", "updates", {"__interrupt__": ("one",)})
            yield ("", "messages", "after")

    async def scenario() -> None:
        chunks = [
            chunk
            async for chunk in _DrainOnInterruptGraph(FakeGraph()).astream(
                config={"configurable": {"thread_id": "s"}}
            )
        ]
        assert [chunk[2] for chunk in chunks] == [
            "before",
            {"__interrupt__": ("one",)},
        ]

    asyncio.run(scenario())
    assert seen[0]["recursion_limit"] == 100


def test_ensure_omn_dir_rejects_resolved_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    outside = tmp_path.parent / "outside-omn"
    original = Path.resolve

    def fake_resolve(self: Path, *args: Any, **kwargs: Any) -> Path:
        if self.name == ".omn":
            return outside
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", fake_resolve)

    with pytest.raises(RuntimeError, match="escapes the workspace"):
        acp_server.ensure_omn_dir(tmp_path)

    assert not (tmp_path / ".omn" / ".gitignore").exists()


def test_build_acp_agent_caches_graph_per_session(tmp_path: Path):
    store, _ = _store(tmp_path)
    calls: list[str] = []

    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            def model_factory(session_id: str) -> FakeModel:
                calls.append(session_id)
                return FakeModel(responses=[_final()])

            agent = build_acp_agent(tmp_path, "key", saver, store, model_factory=model_factory)
            session = _session(tmp_path)

            first = await agent._graph_source.get_graph(session)
            second = await agent._graph_source.get_graph(session)

            assert first is second
            assert calls == ["session-1"]

            await agent._graph_source.close_session(session)
            assert not agent._graph_source._graphs
            third = await agent._graph_source.get_graph(session)
            assert third is not first
            assert calls == ["session-1", "session-1"]

    asyncio.run(scenario())


def test_build_acp_agent_uses_default_model_factory(tmp_path: Path):
    store, _ = _store(tmp_path)

    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = build_acp_agent(tmp_path, "key", saver, store)
            graph = await agent._graph_source.get_graph(_session(tmp_path))
            assert graph.checkpointer is saver

    asyncio.run(scenario())


def test_build_acp_agent_rejects_bad_sessions(tmp_path: Path):
    store, _ = _store(tmp_path)

    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = build_acp_agent(
                tmp_path,
                "key",
                saver,
                store,
                model_factory=lambda _session_id: FakeModel(responses=[_final()]),
            )
            other = tmp_path / "other"
            other.mkdir()
            with pytest.raises(RequestError):
                await agent._graph_source.get_graph(_session(tmp_path, cwd=other))
            with pytest.raises(RequestError):
                await agent._graph_source.get_graph(
                    _session(tmp_path, additional_directories=(tmp_path / "extra",))
                )

    asyncio.run(scenario())


def test_delete_session_clears_checkpoint_before_store(tmp_path: Path):
    store, _ = _store(tmp_path)
    store.save(_session(tmp_path))
    saver = _RecordingSaver()
    agent = _agent(tmp_path, saver, store)

    asyncio.run(agent.delete_session("session-1"))

    assert saver.calls == ["session-1"]
    assert store.get("session-1") is None


def test_delete_session_failure_removes_session_and_can_retry(tmp_path: Path):
    store, _ = _store(tmp_path)
    store.save(_session(tmp_path))
    agent = _agent(tmp_path, _RecordingSaver(RuntimeError("boom")), store)

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(agent.delete_session("session-1"))

    assert store.get("session-1") is None

    retry = _RecordingSaver()
    agent._saver = retry
    asyncio.run(agent.delete_session("session-1"))
    assert retry.calls == ["session-1"]


def test_fork_session_rejects_extra_directories_before_store(tmp_path: Path):
    store, root = _store(tmp_path)
    store.save(_session(tmp_path))
    agent = _agent(tmp_path, _RecordingSaver(), store)

    with pytest.raises(RequestError):
        asyncio.run(
            agent.fork_session(
                "session-1",
                str(tmp_path),
                additional_directories=[str(tmp_path / "extra")],
            )
        )

    assert not (root / "session-2.json").exists()


def test_serve_runs_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    calls: list[Any] = []

    async def fake_run_agent(agent: Any, **kwargs: Any) -> None:
        calls.append((agent, kwargs))

    monkeypatch.setattr(acp_server, "run_agent", fake_run_agent)

    code = asyncio.run(serve(tmp_path, "key"))

    assert code == 0
    assert len(calls) == 1
    assert isinstance(calls[0][0], OmnAcpAgent)
    assert calls[0][1] == {"use_unstable_protocol": True}
    assert capsys.readouterr().out == ""


def test_serve_rejects_linked_session_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    (tmp_path / ".omn").mkdir()
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: self.name == "acp-sessions",
    )

    with pytest.raises(RuntimeError, match="linked ACP path"):
        asyncio.run(serve(tmp_path, "key"))


def test_serve_rejects_linked_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    (tmp_path / ".omn").mkdir()
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: self.name == "acp.sqlite",
    )

    with pytest.raises(RuntimeError, match="linked ACP path"):
        asyncio.run(serve(tmp_path, "key"))


def test_serve_rejects_linked_database_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    (tmp_path / ".omn").mkdir()
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: self.name == "acp.sqlite-wal",
    )

    with pytest.raises(RuntimeError, match="linked ACP path"):
        asyncio.run(serve(tmp_path, "key"))


def _open_agent(tmp_path: Path, saver: AsyncSqliteSaver, model: Any) -> OmnAcpAgent:
    store, _ = _store(tmp_path)
    return build_acp_agent(
        tmp_path,
        "key",
        saver,
        store,
        model_factory=lambda _session_id: model,
    )


def test_acp_prompt_streams_final_text(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = _open_agent(tmp_path, saver, FakeModel(responses=[_final("acp-done")]))
            client = RecordingClient()
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))

            response = await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="hi")],
            )

            assert response.stop_reason == "end_turn"
            assert "acp-done" in "".join(client.text_updates())

    asyncio.run(scenario())


def test_acp_execute_permission_allows_command(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = _open_agent(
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
            client.queue_permission("allow_once")
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))

            response = await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="run")],
            )

            assert response.stop_reason == "end_turn"
            assert client.permission_requests[0][1] == ["allow_once", "reject_once"]
            assert (tmp_path / "ran.txt").read_text(encoding="utf-8") == "hi"

    asyncio.run(scenario())


def test_acp_write_permission_reject_has_no_side_effect(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = _open_agent(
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
            client.queue_permission("reject_once")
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


def test_acp_batch_permission_mixed_decisions(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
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
            agent = _open_agent(tmp_path, saver, FakeModel(responses=[message, _final("done")]))
            client = RecordingClient()
            client.queue_permission("allow_once")
            client.queue_permission("reject_once")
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


def test_acp_parallel_subagent_approvals_resume_by_id(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            store, _ = _store(tmp_path)
            two_tasks = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "task",
                        "args": {"description": "run one", "subagent_type": "general-purpose"},
                        "id": "t1",
                        "type": "tool_call",
                    },
                    {
                        "name": "task",
                        "args": {"description": "run two", "subagent_type": "general-purpose"},
                        "id": "t2",
                        "type": "tool_call",
                    },
                ],
            )
            model = FakeModel(
                responses=[
                    two_tasks,
                    _tool_call(
                        "execute",
                        {"command": "python -c \"open('one.txt','w').write('1')\""},
                        "c1",
                    ),
                    _tool_call(
                        "execute",
                        {"command": "python -c \"open('two.txt','w').write('2')\""},
                        "c2",
                    ),
                    _final("sub one done"),
                    _final("sub two done"),
                    _final("parent done"),
                ]
            )
            agent = build_acp_agent(
                tmp_path, "key", saver, store, model_factory=lambda _sid: model
            )
            client = RecordingClient()
            client.queue_permission("allow_once")
            client.queue_permission("allow_once")
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))

            with pytest.raises(RequestError):
                await agent.prompt(
                    session_id=session.session_id,
                    prompt=[TextContentBlock(type="text", text="go")],
                )

            assert not (tmp_path / "one.txt").exists()
            assert not (tmp_path / "two.txt").exists()

    asyncio.run(scenario())


def test_acp_load_restores_model_context(tmp_path: Path):
    async def first() -> str:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = _open_agent(tmp_path, saver, FakeModel(responses=[_final("one")]))
            client = RecordingClient()
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))
            await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="first")],
            )
            assert (
                await saver.aget_tuple({"configurable": {"thread_id": session.session_id}})
                is not None
            )
            return session.session_id

    session_id = asyncio.run(first())

    async def second() -> FakeModel:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            model = FakeModel(responses=[_final("two")])
            agent = _open_agent(tmp_path, saver, model)
            client = RecordingClient()
            agent.on_connect(client)
            loaded = await agent.load_session(cwd=str(tmp_path), session_id=session_id)
            assert loaded is not None
            assert (
                await saver.aget_tuple({"configurable": {"thread_id": session_id}})
                is not None
            )
            await agent.prompt(
                session_id=session_id,
                prompt=[TextContentBlock(type="text", text="second")],
            )
            return model

    model = asyncio.run(second())
    assert any("first" in _message_text(message) for message in model.seen_messages[0]), [
        str(message) for message in model.seen_messages[0]
    ]


def test_acp_delete_clears_session_and_checkpoint(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = _open_agent(tmp_path, saver, FakeModel(responses=[_final("one")]))
            client = RecordingClient()
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))
            await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="first")],
            )
            store = agent._config.session_store
            assert store.get(session.session_id) is not None

            await agent.delete_session(session.session_id)

            assert store.get(session.session_id) is None
            assert (
                await saver.aget_tuple({"configurable": {"thread_id": session.session_id}})
                is None
            )

    asyncio.run(scenario())


def test_acp_delete_never_prompted_session(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            await saver.setup()
            agent = _open_agent(tmp_path, saver, FakeModel(responses=[_final("one")]))
            client = RecordingClient()
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))

            await agent.delete_session(session.session_id)

            assert agent._config.session_store.get(session.session_id) is None

    asyncio.run(scenario())


def test_acp_close_keeps_session_and_checkpoint(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = _open_agent(tmp_path, saver, FakeModel(responses=[_final("one")]))
            client = RecordingClient()
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))
            await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="first")],
            )

            await agent.close_session(session.session_id)

            assert agent._config.session_store.get(session.session_id) is not None
            assert (
                await saver.aget_tuple({"configurable": {"thread_id": session.session_id}})
                is not None
            )

    asyncio.run(scenario())


def test_acp_fork_copies_checkpoint_and_delete_isolated(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = _open_agent(tmp_path, saver, FakeModel(responses=[_final("one")]))
            client = RecordingClient()
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))
            await agent.prompt(
                session_id=session.session_id,
                prompt=[TextContentBlock(type="text", text="first")],
            )

            forked = await agent.fork_session(session.session_id, cwd=str(tmp_path))
            assert forked.session_id != session.session_id
            assert (
                await saver.aget_tuple({"configurable": {"thread_id": forked.session_id}})
                is not None
            )

            await agent.delete_session(forked.session_id)
            assert (
                await saver.aget_tuple({"configurable": {"thread_id": forked.session_id}})
                is None
            )
            assert (
                await saver.aget_tuple({"configurable": {"thread_id": session.session_id}})
                is not None
            )

    asyncio.run(scenario())


def test_acp_list_and_resume_sessions(tmp_path: Path):
    async def scenario() -> None:
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "acp.sqlite")) as saver:
            agent = _open_agent(tmp_path, saver, FakeModel(responses=[_final("one")]))
            client = RecordingClient()
            agent.on_connect(client)
            session = await agent.new_session(cwd=str(tmp_path))

            listed = await agent.list_sessions(cwd=str(tmp_path))
            assert any(item.session_id == session.session_id for item in listed.sessions)

            resumed = await agent.resume_session(session.session_id, cwd=str(tmp_path))
            assert resumed is not None

    asyncio.run(scenario())
