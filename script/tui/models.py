from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

RESERVED_FLAGS = ("--path", "--session", "--task", "--help")


class ValidationError(ValueError):
    pass


@dataclass
class Session:
    id: str
    name: str
    extra_args: list[str] = field(default_factory=list)
    blocked: bool = False


@dataclass
class Project:
    id: str
    path: str
    sessions: list[Session] = field(default_factory=list)
    extra_args: list[str] = field(default_factory=list)
    collapsed: bool = False


@dataclass
class TuiState:
    version: int = 1
    projects: list[Project] = field(default_factory=list)
    last_project_id: str | None = None
    last_session_id: str | None = None


def new_id() -> str:
    return uuid.uuid4().hex


def validate_session_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise ValidationError("Session name is required.")
    if len(name) > 100:
        raise ValidationError("Session name must be 100 characters or fewer.")
    if any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise ValidationError("Session name cannot contain control characters.")
    return name


def validate_extra_args(tokens: list[str]) -> list[str]:
    for token in tokens:
        if not token:
            raise ValidationError("Extra argument cannot be empty.")
        if token == "--":
            raise ValidationError("The '--' separator is reserved.")
        if token.startswith("-h"):
            raise ValidationError(f"'{token}' is reserved by omn.")
        if token.startswith("--"):
            option = token.split("=", 1)[0]
            if any(reserved.startswith(option) for reserved in RESERVED_FLAGS):
                raise ValidationError(f"'{token}' would override a core argument.")
    return list(tokens)


def parse_extra_args(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def normalize_project_path(raw: str, data_root: Path) -> Path:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValidationError("Project path must be absolute.")
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise ValidationError(f"Cannot resolve project path: {exc}") from exc
    if not resolved.is_dir():
        raise ValidationError(f"Project path is not a directory: {resolved}")
    root = data_root.resolve()
    if resolved == root or root.is_relative_to(resolved) or resolved.is_relative_to(root):
        raise ValidationError("Project path cannot contain or sit inside the TUI data directory.")
    return resolved


def project_path_key(path: Path | str) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def project_labels(projects: list[Project]) -> dict[str, str]:
    labels: dict[str, str] = {}
    counts: dict[str, int] = {}
    for project in projects:
        name = Path(project.path).name or project.path
        counts[name] = counts.get(name, 0) + 1
    for project in projects:
        path = Path(project.path)
        name = path.name or project.path
        if counts[name] == 1:
            labels[project.id] = name
            continue
        for depth in range(2, len(path.parts) + 1):
            candidate = " — ".join(path.parts[-depth:])
            matches = sum(
                1
                for other in projects
                if " — ".join(Path(other.path).parts[-depth:]) == candidate
            )
            if matches == 1:
                labels[project.id] = candidate
                break
        else:
            labels[project.id] = str(path)
    return labels


def find_project(state: TuiState, project_id: str | None) -> Project | None:
    if project_id is None:
        return None
    return next((project for project in state.projects if project.id == project_id), None)


def find_session(project: Project, session_id: str | None) -> Session | None:
    if session_id is None:
        return None
    return next((session for session in project.sessions if session.id == session_id), None)
