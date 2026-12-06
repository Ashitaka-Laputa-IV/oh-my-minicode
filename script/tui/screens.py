from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, TextArea

from .models import (
    Project,
    TuiState,
    ValidationError,
    normalize_project_path,
    parse_extra_args,
    project_path_key,
    validate_extra_args,
    validate_session_name,
)


@dataclass(frozen=True)
class NewProject:
    path: Path
    session: str


class DialogScreen(ModalScreen):
    def compose(self) -> ComposeResult:
        raise NotImplementedError

    def show_error(self, message: str) -> None:
        self.query_one("#error", Static).update(message)


class AddProjectScreen(DialogScreen):
    def __init__(self, data_root: Path, state: TuiState) -> None:
        super().__init__()
        self.data_root = data_root
        self.state = state

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static("Add project", classes="dialog-title")
            yield Static(
                "Tasks run shell commands with your permissions and can read inherited "
                "environment variables. The first session may resume backend history "
                "this UI cannot display.",
                classes="dialog-note",
            )
            yield Input(placeholder="Absolute project path", id="path")
            yield Input(value="default", placeholder="First session", id="first-session")
            yield Static("", id="error", classes="error", markup=False)
            with Horizontal(classes="actions"):
                yield Button("Add", id="dialog-add", variant="primary")
                yield Button("Cancel", id="dialog-cancel")

    def on_mount(self) -> None:
        self.query_one("#path", Input).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "dialog-cancel":
            self.dismiss(None)
            return
        try:
            path = normalize_project_path(self.query_one("#path", Input).value, self.data_root)
            if any(project_path_key(project.path) == project_path_key(path) for project in self.state.projects):
                raise ValidationError("That project is already in the list.")
            session = validate_session_name(self.query_one("#first-session", Input).value)
        except ValidationError as exc:
            self.show_error(str(exc))
            return
        self.dismiss(NewProject(path, session))


class AddSessionScreen(DialogScreen):
    def __init__(self, project: Project) -> None:
        super().__init__()
        self.project = project

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static("Add session", classes="dialog-title")
            yield Static(
                "The name is the exact --session value and cannot be renamed. "
                "A matching backend session resumes history this UI cannot display.",
                classes="dialog-note",
            )
            yield Input(placeholder="Session name", id="name")
            yield Static("", id="error", classes="error", markup=False)
            with Horizontal(classes="actions"):
                yield Button("Add", id="dialog-add", variant="primary")
                yield Button("Cancel", id="dialog-cancel")

    def on_mount(self) -> None:
        self.query_one("#name", Input).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "dialog-cancel":
            self.dismiss(None)
            return
        try:
            name = validate_session_name(self.query_one("#name", Input).value)
            if any(session.name.casefold() == name.casefold() for session in self.project.sessions):
                raise ValidationError("That session already exists in this project.")
        except ValidationError as exc:
            self.show_error(str(exc))
            return
        self.dismiss(name)


class EditExtrasScreen(DialogScreen):
    def __init__(self, title: str, values: list[str]) -> None:
        super().__init__()
        self.title = title
        self.values = values

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(self.title, classes="dialog-title", markup=False)
            yield Static(
                "One argv token per line. Use --flag=value when a value starts with '-'.",
                classes="dialog-note",
            )
            yield TextArea("\n".join(self.values), id="args")
            yield Static("", id="error", classes="error", markup=False)
            with Horizontal(classes="actions"):
                yield Button("Save", id="dialog-save", variant="primary")
                yield Button("Cancel", id="dialog-cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "dialog-cancel":
            self.dismiss(None)
            return
        try:
            values = validate_extra_args(parse_extra_args(self.query_one("#args", TextArea).text))
        except ValidationError as exc:
            self.show_error(str(exc))
            return
        self.dismiss(values)


class ConfirmScreen(ModalScreen[bool]):
    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(self.message, classes="dialog-title", markup=False)
            with Horizontal(classes="actions"):
                yield Button("Confirm", id="dialog-confirm", variant="error")
                yield Button("Cancel", id="dialog-cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "dialog-confirm")


class RecoveryScreen(ModalScreen[str]):
    def __init__(self, message: str, allow_fresh: bool) -> None:
        super().__init__()
        self.message = message
        self.allow_fresh = allow_fresh

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static("State cannot be loaded", classes="dialog-title")
            yield Static(self.message, classes="dialog-note", markup=False)
            with Horizontal(classes="actions"):
                if self.allow_fresh:
                    yield Button("Start fresh", id="dialog-fresh", variant="primary")
                yield Button("Quit", id="dialog-quit")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss("fresh" if event.button.id == "dialog-fresh" else "quit")


class QuitConfirmScreen(ModalScreen[bool]):
    def __init__(self, count: int) -> None:
        super().__init__()
        self.count = count

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(f"{self.count} run(s) are active. Quit and interrupt them?", classes="dialog-title")
            with Horizontal(classes="actions"):
                yield Button("Quit", id="dialog-confirm", variant="error")
                yield Button("Stay", id="dialog-cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "dialog-confirm")
