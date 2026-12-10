import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from acp.exceptions import RequestError
from agent_fakes import FakeModel, _final
from langchain_acp import (
    AcpSessionContext,
    AdapterConfig,
    FactoryGraphSource,
    FileSessionStore,
)
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from oh_my_minicode import acp_server
from oh_my_minicode.acp_server import (
    AcpSessionStore,
    OmnAcpAgent,
    build_acp_agent,
    serve,
)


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


def test_delete_session_failure_keeps_session(tmp_path: Path):
    store, _ = _store(tmp_path)
    store.save(_session(tmp_path))
    agent = _agent(tmp_path, _RecordingSaver(RuntimeError("boom")), store)

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(agent.delete_session("session-1"))

    assert store.get("session-1") is not None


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


def test_serve_runs_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[Any] = []

    async def fake_run_agent(agent: Any) -> None:
        calls.append(agent)

    monkeypatch.setattr(acp_server, "run_agent", fake_run_agent)

    code = asyncio.run(serve(tmp_path, "key"))

    assert code == 0
    assert len(calls) == 1
    assert isinstance(calls[0], OmnAcpAgent)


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
