from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from script.tui.models import (
    Project,
    Session,
    TuiState,
    ValidationError,
    normalize_project_path,
    project_labels,
    validate_extra_args,
    validate_session_name,
)
from script.tui.store import (
    InstanceLock,
    StateCorruptError,
    StateStore,
    StateVersionError,
)


def make_state(tmp_path: Path) -> TuiState:
    project = Project(
        id="p1",
        path=str(tmp_path / "alpha"),
        extra_args=["--model", "hy4-flash"],
        sessions=[
            Session(id="s1", name="default"),
            Session(id="s2", name="修复", extra_args=["--verbose"]),
        ],
    )
    other = Project(id="p2", path=str(tmp_path / "beta"), collapsed=True)
    return TuiState(projects=[project, other], last_project_id="p1", last_session_id="s2")


def test_state_roundtrip(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state")
    state = make_state(tmp_path)
    store.save(state)
    loaded = store.load()
    assert loaded.version == 1
    assert [project.id for project in loaded.projects] == ["p1", "p2"]
    assert loaded.projects[0].sessions[1].name == "修复"
    assert loaded.projects[0].extra_args == ["--model", "hy4-flash"]
    assert loaded.projects[1].collapsed is True
    assert loaded.last_session_id == "s2"


def test_missing_state_is_empty(tmp_path: Path) -> None:
    state = StateStore(tmp_path / "missing").load()
    assert state.projects == []


def test_corrupt_state_is_preserved(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state")
    store.ensure_root()
    store.state_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(StateCorruptError):
        store.load()
    backup = store.backup_corrupt()
    assert backup.exists()
    assert not store.state_path.exists()


def test_unknown_version_refuses(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state")
    store.ensure_root()
    store.state_path.write_text(json.dumps({"version": 2, "projects": []}), encoding="utf-8")
    with pytest.raises(StateVersionError):
        store.load()
    assert store.state_path.exists()


def test_duplicate_state_ids_are_corrupt(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state")
    store.ensure_root()
    payload = {
        "version": 1,
        "projects": [
            {
                "id": "p1",
                "path": str(tmp_path / "alpha"),
                "sessions": [
                    {"id": "s1", "name": "default"},
                    {"id": "s1", "name": "other"},
                ],
            }
        ],
    }
    store.state_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(StateCorruptError):
        store.load()


def test_wrong_shaped_state_is_corrupt(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state")
    store.ensure_root()
    for payload in ("[]", "null", '{"projects": "x"}', '{"projects": [{"id": "../x"}]}'):
        store.state_path.write_text(payload, encoding="utf-8")
        with pytest.raises(StateCorruptError):
            store.load()


def test_invalid_utf8_state_is_corrupt(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state")
    store.ensure_root()
    store.state_path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(StateCorruptError):
        store.load()


def test_truncated_log_line_does_not_swallow_exit(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state")
    project = Project(id="p1", path=str(tmp_path / "alpha"))
    session = Session(id="s1", name="default")
    project.sessions.append(session)
    store.append_event(project, session, {"run_id": "r1", "type": "start", "task": "x"})
    path = store.transcript_path(project, session)
    with path.open("ab") as handle:
        handle.write(b'{"run_id": "r1", "type": "stdout"')
    store.append_event(
        project,
        session,
        {"run_id": "r1", "type": "exit", "status": "interrupted", "exit_code": None},
    )
    assert store.reconcile_session(project, session) == 0
    assert store.last_status(project, session) == "interrupted"


def test_project_and_session_validation(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        validate_session_name("")
    with pytest.raises(ValidationError):
        validate_session_name("bad\nname")
    with pytest.raises(ValidationError):
        normalize_project_path("relative/path", tmp_path / "data")
    data_root = tmp_path / "data"
    data_root.mkdir()
    with pytest.raises(ValidationError):
        normalize_project_path(str(data_root), data_root)
    with pytest.raises(ValidationError):
        normalize_project_path(str(data_root.parent), data_root)
    with pytest.raises(ValidationError):
        normalize_project_path(str(data_root / "inside"), data_root)


def test_project_labels_disambiguate(tmp_path: Path) -> None:
    first = Project(id="a", path=str(tmp_path / "work" / "app"))
    second = Project(id="b", path=str(tmp_path / "side" / "app"))
    labels = project_labels([first, second])
    assert labels["a"] != labels["b"]
    assert "app" in labels["a"]

    deep_first = Project(id="c", path=str(tmp_path / "one" / "shared" / "app"))
    deep_second = Project(id="d", path=str(tmp_path / "two" / "shared" / "app"))
    deep_labels = project_labels([deep_first, deep_second])
    assert deep_labels["c"] != deep_labels["d"]


def test_extra_args_reject_reserved_and_abbreviations() -> None:
    for token in ["--path", "--session=x", "--ta=other", "--hel", "-h", "-help", "--"]:
        with pytest.raises(ValidationError):
            validate_extra_args([token])
    assert validate_extra_args(["--model", "hy4-flash"]) == ["--model", "hy4-flash"]


def test_transcript_tail_reconciles_full_log(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state")
    state = make_state(tmp_path)
    project = state.projects[0]
    session = project.sessions[0]
    store.append_event(project, session, {"run_id": "r1", "type": "start", "task": "hello"})
    for index in range(50):
        store.append_event(project, session, {"run_id": "r1", "type": "stdout", "text": str(index)})
    tail = store.read_tail(project, session, limit=5)
    assert len(tail) == 5
    assert store.reconcile_session(project, session) == 1
    assert store.reconcile_session(project, session) == 0
    assert store.last_status(project, session) == "interrupted"
    assert any(event.get("type") == "exit" for event in store.read_tail(project, session, limit=100))


def test_removing_project_logs_leaves_omn_history(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state")
    project = Project(id="p1", path=str(tmp_path / "alpha"))
    omn = Path(project.path) / ".omn"
    omn.mkdir(parents=True)
    sentinel = omn / "keep"
    sentinel.write_text("keep", encoding="utf-8")
    session = Session(id="s1", name="default")
    project.sessions.append(session)
    store.append_event(project, session, {"run_id": "r1", "type": "start", "task": "x"})
    assert store.transcript_path(project, session).exists()
    store.delete_project_logs(project)
    assert not (store.logs_root / project.id).exists()
    assert sentinel.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_posix_permissions(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state")
    project = Project(id="p1", path=str(tmp_path / "alpha"))
    session = Session(id="s1", name="default")
    project.sessions.append(session)
    store.append_event(project, session, {"run_id": "r1", "type": "start", "task": "x"})
    store.save(TuiState(projects=[project]))
    assert (store.root.stat().st_mode & 0o777) == 0o700
    assert (store.state_path.stat().st_mode & 0o777) == 0o600
    assert (store.transcript_path(project, session).stat().st_mode & 0o777) == 0o600
    store.state_path.chmod(0o644)
    store.transcript_path(project, session).chmod(0o644)
    store.load()
    store.read_tail(project, session)
    assert (store.state_path.stat().st_mode & 0o777) == 0o600
    assert (store.transcript_path(project, session).stat().st_mode & 0o777) == 0o600


def test_instance_lock(tmp_path: Path) -> None:
    root = tmp_path / "state"
    first = InstanceLock(root)
    second = InstanceLock(root)
    assert first.acquire() is True
    assert second.acquire() is False
    first.release()
    assert second.acquire() is True
    second.release()
