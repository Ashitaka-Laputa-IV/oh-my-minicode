import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from acp.exceptions import RequestError
from langchain_acp import AcpSessionContext, FileSessionStore

from oh_my_minicode.acp_server import AcpSessionStore


def _session(workspace: Path, **kwargs) -> AcpSessionContext:
    now = datetime.now(timezone.utc)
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
