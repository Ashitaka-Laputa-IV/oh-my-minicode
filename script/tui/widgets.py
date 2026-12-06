from __future__ import annotations

from collections.abc import Iterable

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, RichLog, Static, TextArea

from .models import Project, Session


class TaskInput(TextArea):
    def __init__(self) -> None:
        super().__init__(id="task")


class SessionPane(Vertical):
    def __init__(self) -> None:
        super().__init__(id="pane")

    def compose(self) -> ComposeResult:
        yield Static("Select a session", id="session-header", markup=False)
        yield Static("", id="warning", classes="warning", markup=False)
        yield Button("Confirm stopped", id="confirm-stopped", classes="warning-button")
        yield RichLog(id="log", max_lines=5000, markup=False, auto_scroll=True)
        yield TaskInput()
        with Horizontal(id="composer-actions"):
            yield Button("Send", id="send", variant="primary")
            yield Button("Cancel", id="cancel", variant="error")
            yield Static("", id="status", markup=False)

    @property
    def task(self) -> TaskInput:
        return self.query_one("#task", TaskInput)

    @property
    def send_button(self) -> Button:
        return self.query_one("#send", Button)

    @property
    def cancel_button(self) -> Button:
        return self.query_one("#cancel", Button)

    @property
    def confirm_button(self) -> Button:
        return self.query_one("#confirm-stopped", Button)

    @property
    def log(self) -> RichLog:
        return self.query_one("#log", RichLog)

    def set_session(self, project: Project, session: Session, path: str, status: str) -> None:
        self.query_one("#session-header", Static).update(
            f"{project.path}\n{session.name}  [{status}]"
        )
        self.query_one("#status", Static).update(status)

    def set_status(self, status: str) -> None:
        self.query_one("#status", Static).update(status)

    def set_warning(self, message: str, show_confirm: bool = False) -> None:
        warning = self.query_one("#warning", Static)
        warning.update(message)
        warning.display = bool(message)
        self.confirm_button.display = show_confirm

    def set_controls(self, *, send: bool, cancel: bool, confirm: bool) -> None:
        self.send_button.disabled = not send
        self.cancel_button.disabled = not cancel
        self.confirm_button.display = confirm

    def get_draft(self) -> str:
        return self.task.text

    def set_draft(self, value: str) -> None:
        self.task.text = value

    def clear_log(self) -> None:
        self.log.clear()

    def append(self, kind: str, text: str) -> None:
        style = "dim" if kind == "stderr" else "bold" if kind == "meta" else ""
        content = Text(text, style=style)
        scroll_end = getattr(self.log, "is_vertical_scroll_end", True)
        self.log.write(content, scroll_end=scroll_end)

    def replay(self, events: Iterable[dict]) -> None:
        self.clear_log()
        events = list(events)
        if not events:
            self.append("meta", "No runs yet. Enter a task and press Send.")
            return
        for event in events:
            event_type = event.get("type")
            if event_type == "start":
                task = event.get("task", "")
                if task:
                    self.append("meta", f"▶ {task}")
            elif event_type in {"stdout", "stderr"}:
                self.append(event_type, str(event.get("text", "")))
            elif event_type == "exit":
                status = event.get("status", "finished")
                code = event.get("exit_code")
                suffix = f" ({code})" if code is not None else ""
                self.append("meta", f"■ {status}{suffix}")
