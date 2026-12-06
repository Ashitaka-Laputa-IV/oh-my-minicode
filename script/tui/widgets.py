from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, RichLog, Static, TextArea

from .models import Project, Session

ACCENT = "#8b5cf6"
PRIMARY = "#7699fe"
DIM = "#606060"
MUTED = "#808080"
SURFACE = "#141419"
STATUS_COLORS = {
    "starting": PRIMARY,
    "running": PRIMARY,
    "canceling": "#f5a742",
    "succeeded": "#9ee77a",
    "failed": "#ef6c6c",
    "rejected": "#ef6c6c",
    "cannot_start": "#ef6c6c",
    "interrupted": "#f5a742",
    "kill_unconfirmed": "#ef6c6c",
    "canceled": MUTED,
    "idle": DIM,
}


class TaskInput(TextArea):
    def __init__(self) -> None:
        super().__init__(
            id="task",
            placeholder="Ask anything...",
            highlight_cursor_line=False,
        )


class SessionPane(Vertical):
    def __init__(self) -> None:
        super().__init__(id="pane")
        self._header_title = ""

    def compose(self) -> ComposeResult:
        yield Static("Select a session", id="session-header", markup=False)
        yield Static("", id="warning", classes="warning", markup=False)
        yield Button("Confirm stopped", id="confirm-stopped", classes="warning-button")
        yield RichLog(
            id="log",
            max_lines=5000,
            markup=False,
            auto_scroll=True,
            wrap=True,
            min_width=1,
        )
        with Horizontal(id="composer"):
            yield Static("", id="composer-accent")
            with Vertical(id="composer-body"):
                yield TaskInput()
                with Horizontal(id="composer-actions"):
                    yield Button("Send", id="send", variant="primary")
                    yield Button("Cancel", id="cancel", variant="error")
        with Horizontal(id="footer"):
            yield Static("", id="footer-path", markup=False)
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

    def set_header(self, title: str, *, path: str = "") -> None:
        self._header_title = title
        self.query_one("#session-header", Static).update(
            Text(title, style="bold #f2f2f5")
        )
        self.query_one("#footer-path", Static).update(self._short_path(path))

    def _short_path(self, path: str) -> str:
        home = str(Path.home()).replace("\\", "/")
        shown = path.replace("\\", "/")
        if shown == home:
            return "~"
        if shown.startswith(home + "/"):
            tail = shown[len(home) + 1 :]
            parts = [part for part in tail.split("/") if part]
            return "~/" + (parts[-1] if len(parts) <= 1 else "…/" + parts[-1])
        parts = [part for part in shown.split("/") if part]
        if len(parts) > 2:
            return "…/" + parts[-1]
        return shown

    def set_session(self, project: Project, session: Session, path: str, status: str) -> None:
        self.set_header(session.name, path=path)
        self.set_status(status)

    def set_status(self, status: str) -> None:
        self.query_one("#status", Static).update(
            Text(f"● {status}", style=STATUS_COLORS.get(status, MUTED))
        )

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
        if kind == "meta" and text.startswith("▶"):
            if self.log.lines:
                self.log.write("")
            task = text[1:].strip()
            width = self.log.content_size.width or max(1, self.app.size.width - 40)
            pad = max(0, width - 4 - cell_len(task))
            content = Text.assemble(
                ("▌ ", ACCENT),
                (f" {task}", f"bold #ffffff on {SURFACE}"),
                (" " * pad, f"on {SURFACE}"),
            )
        elif kind == "meta" and text.startswith("■"):
            result, _, detail = text[2:].partition(" ")
            color = STATUS_COLORS.get(result, MUTED)
            content = Text.assemble(("■ ", color), (result, color), (f" {detail}", MUTED))
        elif kind in {"meta", "stderr"}:
            content = Text(text, style=MUTED)
        else:
            content = Text(text, style="#d0d0d0")
        scroll_end = getattr(self.log, "is_vertical_scroll_end", True)
        self.log.write(content, scroll_end=scroll_end)
        if kind == "meta" and text.startswith("▶"):
            self.log.write("", scroll_end=scroll_end)

    def replay(self, events: Iterable[dict]) -> None:
        self.clear_log()
        events = list(events)
        if not events:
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
