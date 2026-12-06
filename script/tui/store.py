from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

from .models import Project, Session, TuiState

SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class StateError(Exception):
    pass


class StateCorruptError(StateError):
    pass


class StateVersionError(StateError):
    pass


class InstanceLockError(StateError):
    pass


def default_state_root() -> Path:
    return Path.home() / ".oh-my-minicode" / "tui"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _chmod(path: Path, mode: int) -> None:
    if os.name == "posix":
        try:
            path.chmod(mode)
        except OSError:
            pass


class InstanceLock:
    def __init__(self, root: Path) -> None:
        self.path = Path(root) / "instance.lock"
        self._file = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _chmod(self.path.parent, 0o700)
        self._file = self.path.open("a+b")
        _chmod(self.path, 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                if self._file.read(1) == b"":
                    self._file.write(b"\0")
                    self._file.flush()
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            self._file = None
            return False
        return True

    def release(self) -> None:
        if self._file is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self._file.close()
            self._file = None


class StateStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.state_path = self.root / "state.json"
        self.logs_root = self.root / "logs"

    def ensure_root(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        _chmod(self.root, 0o700)

    def load(self) -> TuiState:
        if not self.state_path.exists():
            return TuiState()
        _chmod(self.state_path, 0o600)
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StateCorruptError(str(exc)) from exc
        if not isinstance(data, dict):
            raise StateCorruptError("state root must be an object")
        version = data.get("version", 1)
        if version != 1:
            raise StateVersionError(f"Unsupported state version: {version}")
        project_items = data.get("projects", [])
        if not isinstance(project_items, list):
            raise StateCorruptError("state projects must be a list")
        projects: list[Project] = []
        project_ids: set[str] = set()
        session_ids: set[str] = set()
        for item in project_items:
            if not isinstance(item, dict):
                raise StateCorruptError("state project entry must be an object")
            project_id = item.get("id")
            project_path = item.get("path")
            if not isinstance(project_id, str) or not SAFE_ID.fullmatch(project_id):
                raise StateCorruptError("state project id is invalid")
            if project_id in project_ids:
                raise StateCorruptError("state project id is duplicated")
            project_ids.add(project_id)
            if (
                not isinstance(project_path, str)
                or not project_path
                or not Path(project_path).is_absolute()
            ):
                raise StateCorruptError("state project path is invalid")
            project_extra = item.get("extra_args", [])
            if not isinstance(project_extra, list) or not all(
                isinstance(value, str) for value in project_extra
            ):
                raise StateCorruptError("state project extra_args is invalid")
            session_items = item.get("sessions", [])
            if not isinstance(session_items, list):
                raise StateCorruptError("state sessions must be a list")
            sessions: list[Session] = []
            session_names: set[str] = set()
            for session in session_items:
                if not isinstance(session, dict):
                    raise StateCorruptError("state session entry must be an object")
                session_id = session.get("id")
                session_name = session.get("name")
                session_extra = session.get("extra_args", [])
                if not isinstance(session_id, str) or not SAFE_ID.fullmatch(session_id):
                    raise StateCorruptError("state session id is invalid")
                if session_id in session_ids:
                    raise StateCorruptError("state session id is duplicated")
                session_ids.add(session_id)
                if not isinstance(session_name, str) or not session_name:
                    raise StateCorruptError("state session name is invalid")
                folded = session_name.casefold()
                if folded in session_names:
                    raise StateCorruptError("state session name is duplicated")
                session_names.add(folded)
                if not isinstance(session_extra, list) or not all(
                    isinstance(value, str) for value in session_extra
                ):
                    raise StateCorruptError("state session extra_args is invalid")
                sessions.append(
                    Session(
                        id=session_id,
                        name=session_name,
                        extra_args=session_extra,
                        blocked=bool(session.get("blocked", False)),
                    )
                )
            projects.append(
                Project(
                    id=project_id,
                    path=project_path,
                    sessions=sessions,
                    extra_args=project_extra,
                    collapsed=bool(item.get("collapsed", False)),
                )
            )
        last_project_id = data.get("last_project_id")
        last_session_id = data.get("last_session_id")
        if last_project_id is not None and not isinstance(last_project_id, str):
            raise StateCorruptError("state last_project_id is invalid")
        if last_session_id is not None and not isinstance(last_session_id, str):
            raise StateCorruptError("state last_session_id is invalid")
        return TuiState(
            version=1,
            projects=projects,
            last_project_id=last_project_id,
            last_session_id=last_session_id,
        )

    def save(self, state: TuiState) -> None:
        self.ensure_root()
        payload = {
            "version": 1,
            "projects": [
                {
                    "id": project.id,
                    "path": project.path,
                    "extra_args": project.extra_args,
                    "collapsed": project.collapsed,
                    "sessions": [
                        {
                            "id": session.id,
                            "name": session.name,
                            "extra_args": session.extra_args,
                            "blocked": session.blocked,
                        }
                        for session in project.sessions
                    ],
                }
                for project in state.projects
            ],
            "last_project_id": state.last_project_id,
            "last_session_id": state.last_session_id,
        }
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                dir=self.root,
                encoding="utf-8",
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            _chmod(temp_path, 0o600)
            os.replace(temp_path, self.state_path)
        except OSError:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise

    def backup_corrupt(self) -> Path:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        target = self.root / f"state.json.corrupt-{stamp}"
        if self.state_path.exists():
            os.replace(self.state_path, target)
        return target

    def acquire_lock(self) -> InstanceLock:
        self.ensure_root()
        return InstanceLock(self.root)

    def transcript_path(self, project: Project, session: Session) -> Path:
        return self.logs_root / project.id / f"{session.id}.jsonl"

    def _ensure_log_dir(self, project: Project) -> Path:
        directory = self.logs_root / project.id
        directory.mkdir(parents=True, exist_ok=True)
        _chmod(directory, 0o700)
        return directory

    def append_event(self, project: Project, session: Session, event: dict) -> None:
        self._ensure_log_dir(project)
        path = self.transcript_path(project, session)
        if path.exists() and path.stat().st_size:
            with path.open("rb") as reader:
                reader.seek(-1, 2)
                if reader.read(1) != b"\n":
                    with path.open("ab") as writer:
                        writer.write(b"\n")
        record = {"ts": _now(), **event}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
        _chmod(path, 0o600)

    def read_tail(self, project: Project, session: Session, limit: int = 2000) -> list[dict]:
        path = self.transcript_path(project, session)
        if not path.exists():
            return []
        _chmod(path, 0o600)
        lines: deque[dict] = deque(maxlen=limit)
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    lines.append(event)
        return list(lines)

    def reconcile_session(self, project: Project, session: Session) -> int:
        path = self.transcript_path(project, session)
        if not path.exists():
            return 0
        _chmod(path, 0o600)
        active: dict[str, dict] = {}
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                run_id = str(event.get("run_id", ""))
                if event.get("type") == "start":
                    active[run_id] = event
                elif event.get("type") == "exit":
                    active.pop(run_id, None)
        for run_id in list(active):
            self.append_event(
                project,
                session,
                {
                    "run_id": run_id,
                    "type": "exit",
                    "status": "interrupted",
                    "exit_code": None,
                    "text": "previous run interrupted",
                },
            )
        return len(active)

    def last_status(self, project: Project, session: Session) -> str | None:
        events = self.read_tail(project, session, limit=1)
        if not events:
            return None
        event = events[-1]
        if event.get("type") == "start":
            return "interrupted"
        if event.get("type") == "exit":
            return event.get("status")
        return None

    def delete_session_log(self, project: Project, session: Session) -> None:
        path = self.transcript_path(project, session)
        path.unlink(missing_ok=True)

    def delete_project_logs(self, project: Project) -> None:
        shutil.rmtree(self.logs_root / project.id, ignore_errors=True)
