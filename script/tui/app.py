from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Header, Input, Static, Tree
from textual.worker import Worker

from .models import (
    Project,
    Session,
    TuiState,
    ValidationError,
    find_project,
    find_session,
    new_id,
    project_labels,
    validate_extra_args,
)
from .runner import Runner, RunRequest, SubprocessRunner
from .screens import (
    AddProjectScreen,
    AddSessionScreen,
    ConfirmScreen,
    EditExtrasScreen,
    NewProject,
    QuitConfirmScreen,
    RecoveryScreen,
)
from .store import StateCorruptError, StateStore, StateVersionError, default_state_root
from .widgets import SessionPane


@dataclass(frozen=True)
class ProjectRef:
    project_id: str


@dataclass(frozen=True)
class SessionRef:
    project_id: str
    session_id: str


class OmnTuiApp(App):
    CSS_PATH = "app.tcss"
    TITLE = "omn"
    AUTO_FOCUS = "#filter"

    def __init__(
        self,
        *,
        state_root: Path | None = None,
        runner_factory: Callable[[], Runner] | None = None,
        repo_root: Path | None = None,
        validate_paths: bool = True,
    ) -> None:
        super().__init__()
        self.state_root = Path(state_root) if state_root else default_state_root()
        self.repo_root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
        self.runner_factory = runner_factory or (
            lambda: SubprocessRunner(self.repo_root)
        )
        self.validate_paths = validate_paths
        self.store = StateStore(self.state_root)
        self.state = TuiState()
        self.selected_project_id: str | None = None
        self.selected_session_id: str | None = None
        self._labels: dict[str, str] = {}
        self._session_nodes: dict[str, Tree.Node] = {}
        self._project_nodes: dict[str, Tree.Node] = {}
        self._missing: set[str] = set()
        self._status: dict[str, str] = {}
        self._drafts: dict[str, str] = {}
        self._stale: set[str] = set()
        self._active_runs: set[str] = set()
        self._run_workers: dict[str, Worker] = {}
        self._quitting = False
        self._syncing_tree = False
        self._highlight_timer = None
        self._filter_timer = None

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            with Vertical(id="sidebar"):
                yield Input(placeholder="Filter projects and sessions", id="filter")
                with Vertical(id="toolbar"):
                    with Horizontal(classes="toolbar-row"):
                        yield Button("+ Project", id="add-project")
                        yield Button("+ Session", id="add-session")
                    with Horizontal(classes="toolbar-row"):
                        yield Button("Edit args", id="edit-args")
                        yield Button("Delete", id="delete")
                yield Tree("sessions", id="tree")
            with Vertical(id="main"):
                yield Static("", id="banner", classes="banner")
                yield SessionPane()

    async def on_mount(self) -> None:
        try:
            self.state = self.store.load()
        except StateCorruptError as exc:
            self.push_screen(
                RecoveryScreen(
                    f"{exc}\nThe file was left untouched at {self.store.state_path}.",
                    allow_fresh=True,
                ),
                self._recovery_done,
            )
            return
        except StateVersionError as exc:
            self.push_screen(
                RecoveryScreen(
                    f"{exc}\nThis TUI will not overwrite a newer state file.",
                    allow_fresh=False,
                ),
                self._recovery_done,
            )
            return
        self._after_state_loaded()

    def _after_state_loaded(self) -> None:
        self._labels = project_labels(self.state.projects)
        for project in self.state.projects:
            for session in project.sessions:
                key = self._key(project.id, session.id)
                self.store.reconcile_session(project, session)
                self._status[key] = self.store.last_status(project, session) or "idle"
                if self._status[key] == "interrupted":
                    self._stale.add(key)
        self._rebuild_tree()
        self._check_key()
        if self.validate_paths:
            asyncio.create_task(self._validate_paths())

    def _recovery_done(self, choice: str | None) -> None:
        if choice == "fresh":
            try:
                self.store.backup_corrupt()
                self.state = TuiState()
                self.store.save(self.state)
            except OSError as exc:
                self.notify(f"Could not start fresh: {exc}", severity="error")
                self.exit()
                return
            self._after_state_loaded()
        else:
            self.exit()

    def _key(self, project_id: str, session_id: str) -> str:
        return f"{project_id}:{session_id}"

    def _selected(self) -> tuple[Project, Session] | None:
        project = find_project(self.state, self.selected_project_id)
        if project is None:
            return None
        session = find_session(project, self.selected_session_id)
        if session is None:
            return None
        return project, session

    def _project_label(self, project: Project) -> Text:
        label = self._labels.get(project.id, Path(project.path).name or project.path)
        text = Text.assemble(Text(label, style="bold"), Text(f" ({len(project.sessions)})", style="dim"))
        running = sum(
            1
            for session in project.sessions
            if self._status.get(self._key(project.id, session.id)) in {"starting", "running", "canceling"}
        )
        if running:
            text.append(Text(f" · {running} running", style="yellow"))
        if project.id in self._missing:
            text.append(Text(" ⚠", style="red"))
        return text

    def _session_label(self, project: Project, session: Session) -> Text:
        status = self._status.get(self._key(project.id, session.id), "idle")
        colors = {
            "starting": "yellow",
            "running": "yellow",
            "canceling": "yellow",
            "succeeded": "green",
            "failed": "red",
            "rejected": "red",
            "cannot_start": "red",
            "interrupted": "dark_orange",
            "canceled": "grey50",
            "idle": "grey50",
        }
        marker = "●" if status != "idle" else "○"
        text = Text.assemble(Text(f"{marker} ", style=colors.get(status, "grey50")), Text(session.name))
        if self._key(project.id, session.id) in self._stale:
            text.append(Text(" ⚠", style="red"))
        return text

    def _rebuild_tree(self) -> None:
        tree = self.query_one("#tree", Tree)
        query = self.query_one("#filter", Input).value.strip().casefold()
        self._syncing_tree = True
        tree.clear()
        self._session_nodes.clear()
        self._project_nodes.clear()
        for project in self.state.projects:
            label = self._labels.get(project.id, Path(project.path).name or project.path)
            project_match = not query or query in label.casefold() or query in project.path.casefold()
            sessions = [
                session
                for session in project.sessions
                if project_match or query in session.name.casefold()
            ]
            if query and not project_match and not sessions:
                continue
            node = tree.root.add(
                self._project_label(project),
                data=ProjectRef(project.id),
                expand=bool(query) or not project.collapsed,
            )
            self._project_nodes[project.id] = node
            for session in sessions:
                leaf = node.add_leaf(
                    self._session_label(project, session),
                    data=SessionRef(project.id, session.id),
                )
                self._session_nodes[self._key(project.id, session.id)] = leaf
        tree.root.expand()
        target = self._selected()
        if target is not None:
            project, session = target
            node = self._session_nodes.get(self._key(project.id, session.id))
            if node is not None:
                tree.select_node(node)
            self._display_session(project, session)
        elif self.selected_project_id and find_project(self.state, self.selected_project_id):
            node = self._project_nodes.get(self.selected_project_id)
            if node is not None:
                tree.select_node(node)
            pane = self.query_one(SessionPane)
            project = find_project(self.state, self.selected_project_id)
            if project is not None:
                pane.query_one("#session-header", Static).update(f"{project.path}\nNo session selected")
                pane.clear_log()
                pane.set_status("idle")
                pane.set_warning("Add or select a session.")
                pane.set_controls(send=False, cancel=False, confirm=False)
        else:
            first = self._first_session()
            if first is not None:
                project, session = first
                node = self._session_nodes.get(self._key(project.id, session.id))
                if node is not None:
                    tree.select_node(node)
                self._display_session(project, session)
            else:
                self._clear_pane()
        self._syncing_tree = False
        self._update_toolbar()

    def _first_session(self) -> tuple[Project, Session] | None:
        for project in self.state.projects:
            if project.sessions:
                return project, project.sessions[0]
        return None

    def _clear_pane(self) -> None:
        pane = self.query_one(SessionPane)
        self.selected_project_id = None
        self.selected_session_id = None
        message = (
            "No projects. Use + Project to add one."
            if not self.state.projects
            else "Select a session"
        )
        pane.query_one("#session-header", Static).update(message)
        pane.clear_log()
        pane.set_status("idle")
        pane.set_warning("")
        pane.set_controls(send=False, cancel=False, confirm=False)

    def _display_session(self, project: Project, session: Session) -> None:
        pane = self.query_one(SessionPane)
        key = self._key(project.id, session.id)
        status = self._status.get(key, "idle")
        pane.set_session(project, session, project.path, status)
        pane.clear_log()
        pane.replay(self.store.read_tail(project, session))
        pane.set_draft(self._drafts.get(key, ""))
        self._update_pane_state()

    def _open_session(self, project: Project, session: Session) -> None:
        if self.selected_project_id and self.selected_session_id:
            old = self._key(self.selected_project_id, self.selected_session_id)
            if old != self._key(project.id, session.id):
                self._drafts[old] = self.query_one(SessionPane).get_draft()
        self.selected_project_id = project.id
        self.selected_session_id = session.id
        self.state.last_project_id = project.id
        self.state.last_session_id = session.id
        self._save_state()
        self._display_session(project, session)
        self._update_toolbar()

    def _update_pane_state(self) -> None:
        selected = self._selected()
        pane = self.query_one(SessionPane)
        if selected is None:
            pane.set_controls(send=False, cancel=False, confirm=False)
            return
        project, session = selected
        key = self._key(project.id, session.id)
        status = self._status.get(key, "idle")
        running = key in self._active_runs
        stale = key in self._stale
        missing = project.id in self._missing
        key_present = bool(os.environ.get("OPENCODE_GO_API_KEY"))
        warnings: list[str] = []
        if stale:
            warnings.append("Previous run may still be running. Confirm it stopped before running.")
        if running:
            warnings.append("This session is already running.")
        if missing:
            warnings.append("Project path is missing or is not a directory.")
        if not key_present:
            warnings.append("OPENCODE_GO_API_KEY is not set. Set it and restart the TUI.")
        warning = " ".join(warnings)
        pane.set_status(status)
        pane.set_warning(warning, show_confirm=stale)
        pane.set_controls(
            send=not running and not stale and not missing and key_present,
            cancel=running,
            confirm=stale,
        )

    def _check_key(self) -> None:
        banner = self.query_one("#banner", Static)
        if os.environ.get("OPENCODE_GO_API_KEY"):
            banner.display = False
            banner.update("")
        else:
            banner.display = True
            banner.update("OPENCODE_GO_API_KEY is not set. Runs are disabled until it is set.")

    def _update_toolbar(self) -> None:
        has_project = find_project(self.state, self.selected_project_id) is not None
        self.query_one("#add-session", Button).disabled = not has_project
        self.query_one("#edit-args", Button).disabled = not has_project
        self.query_one("#delete", Button).disabled = not has_project

    def _refresh_labels(self) -> None:
        for project in self.state.projects:
            node = self._project_nodes.get(project.id)
            if node is not None:
                node.set_label(self._project_label(project))
            for session in project.sessions:
                leaf = self._session_nodes.get(self._key(project.id, session.id))
                if leaf is not None:
                    leaf.set_label(self._session_label(project, session))

    def _set_status(self, project: Project, session: Session, status: str) -> None:
        key = self._key(project.id, session.id)
        self._status[key] = status
        self._refresh_labels()
        if self._selected() == (project, session):
            pane = self.query_one(SessionPane)
            pane.set_status(status)
            self._update_pane_state()

    async def _validate_paths(self) -> None:
        for project in self.state.projects:
            exists = await asyncio.to_thread(Path(project.path).is_dir)
            if exists:
                self._missing.discard(project.id)
            else:
                self._missing.add(project.id)
        self._refresh_labels()
        self._update_pane_state()

    def _save_state(self) -> None:
        try:
            self.store.save(self.state)
        except OSError as exc:
            self.notify(f"Could not save state: {exc}", severity="error")

    def _start_run(self) -> None:
        selected = self._selected()
        if selected is None:
            self.notify("Select a session first.")
            return
        project, session = selected
        key = self._key(project.id, session.id)
        pane = self.query_one(SessionPane)
        if key in self._active_runs:
            self.notify("This session is already running.")
            return
        if key in self._stale:
            self.notify("Confirm the previous run stopped first.")
            return
        if project.id in self._missing:
            self.notify("Project path is missing.")
            return
        if not os.environ.get("OPENCODE_GO_API_KEY"):
            self.notify("OPENCODE_GO_API_KEY is not set.")
            return
        task = pane.task.text.strip()
        if not task:
            self.notify("Task is empty.")
            return
        if len(task) > 16000:
            self.notify("Task is too long for the command line.")
            return
        try:
            validate_extra_args([*project.extra_args, *session.extra_args])
        except ValidationError as exc:
            self.notify(str(exc), severity="error")
            return
        request = RunRequest(
            project_path=Path(project.path),
            session=session.name,
            task=task,
            project_extra=tuple(project.extra_args),
            session_extra=tuple(session.extra_args),
        )
        run_id = new_id()
        try:
            self.store.append_event(project, session, {"run_id": run_id, "type": "start", "task": task})
        except OSError as exc:
            self.notify(f"Could not write transcript: {exc}", severity="error")
            return
        pane.task.text = ""
        self._drafts[key] = ""
        self._active_runs.add(key)
        self._set_status(project, session, "starting")
        pane.append("meta", f"▶ {task}")
        worker = self.run_worker(
            self._run_session(key, project, session, request, run_id),
            group=f"session:{key}",
            exclusive=True,
            exit_on_error=False,
        )
        self._run_workers[key] = worker

    async def _run_session(
        self,
        key: str,
        project: Project,
        session: Session,
        request: RunRequest,
        run_id: str,
    ) -> None:
        runner = self.runner_factory()
        finished = False
        try:
            async for event in runner.run(request):
                if event.kind == "started":
                    self._set_status(project, session, "running")
                elif event.kind in {"stdout", "stderr"}:
                    self._append_line(project, session, run_id, event.kind, event.text)
                elif event.kind == "cannot_start":
                    self._finish_run(project, session, run_id, "cannot_start", None, event.text)
                    finished = True
                    return
                elif event.kind == "kill_unconfirmed":
                    self.notify(event.text or "Could not confirm the process stopped.", severity="warning")
                elif event.kind == "exit":
                    code = event.exit_code
                    if code == 0:
                        status = "succeeded"
                    elif code == 2:
                        status = "rejected"
                    else:
                        status = "failed"
                    self._finish_run(project, session, run_id, status, code, "")
                    finished = True
                    return
        except asyncio.CancelledError:
            confirmed = await runner.cancel()
            status = "interrupted" if self._quitting else "canceled"
            self._finish_run(project, session, run_id, status, None, "")
            if not confirmed:
                self._stale.add(key)
                self.notify("Could not confirm the process stopped.", severity="warning")
            finished = True
            raise
        except Exception as exc:  # noqa: BLE001 - UI boundary reports run failure
            self._finish_run(project, session, run_id, "failed", None, str(exc))
            finished = True
        finally:
            if not finished:
                self._finish_run(project, session, run_id, "failed", None, "run ended without a status")
            self._active_runs.discard(key)
            self._run_workers.pop(key, None)
            self._refresh_labels()
            if self._selected() == (project, session):
                self._update_pane_state()

    def _append_line(
        self,
        project: Project,
        session: Session,
        run_id: str,
        kind: str,
        text: str,
    ) -> None:
        try:
            self.store.append_event(
                project,
                session,
                {"run_id": run_id, "type": kind, "text": text},
            )
        except OSError as exc:
            self.notify(f"Could not write transcript: {exc}", severity="error")
        if self._selected() == (project, session):
            self.query_one(SessionPane).append(kind, text)

    def _finish_run(
        self,
        project: Project,
        session: Session,
        run_id: str,
        status: str,
        exit_code: int | None,
        text: str,
    ) -> None:
        try:
            self.store.append_event(
                project,
                session,
                {
                    "run_id": run_id,
                    "type": "exit",
                    "status": status,
                    "exit_code": exit_code,
                    "text": text,
                },
            )
        except OSError as exc:
            self.notify(f"Could not write transcript: {exc}", severity="error")
        self._set_status(project, session, status)
        if self._selected() == (project, session):
            pane = self.query_one(SessionPane)
            suffix = f" ({exit_code})" if exit_code is not None else ""
            pane.append("meta", f"■ {status}{suffix}")
            if text:
                pane.append("stderr", text)

    def _cancel_run(self) -> None:
        selected = self._selected()
        if selected is None:
            return
        project, session = selected
        key = self._key(project.id, session.id)
        if key not in self._active_runs:
            return
        self._set_status(project, session, "canceling")
        worker = self._run_workers.get(key)
        if worker is not None:
            worker.cancel()

    def _confirm_stopped(self) -> None:
        selected = self._selected()
        if selected is None:
            return
        project, session = selected
        self._stale.discard(self._key(project.id, session.id))
        self._refresh_labels()
        self._update_pane_state()

    def action_quit(self) -> None:
        if self._active_runs:
            self.push_screen(QuitConfirmScreen(len(self._active_runs)), self._quit_confirmed)
            return
        self.exit()

    def _quit_confirmed(self, confirmed: bool | None) -> None:
        if not confirmed:
            return
        self._quitting = True
        self.run_worker(self._shutdown(), exclusive=False, exit_on_error=False)

    async def _shutdown(self) -> None:
        workers = list(self._run_workers.values())
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*(worker.wait() for worker in workers), return_exceptions=True)
        self.exit()

    async def on_unmount(self) -> None:
        workers = list(self._run_workers.values())
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*(worker.wait() for worker in workers), return_exceptions=True)

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted) -> None:
        if self._syncing_tree:
            return
        project, session = self._ref_target(event.node.data)
        if project is None or session is None:
            return
        if self._highlight_timer is not None:
            self._highlight_timer.stop()
        self._highlight_timer = self.set_timer(
            0.15,
            lambda: self._open_session(project, session),
        )

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        if self._syncing_tree:
            return
        data = event.node.data
        if isinstance(data, ProjectRef):
            project = find_project(self.state, data.project_id)
            if project is not None:
                if self.selected_session_id is not None:
                    old = self._key(self.selected_project_id or "", self.selected_session_id)
                    self._drafts[old] = self.query_one(SessionPane).get_draft()
                self.selected_project_id = project.id
                self.selected_session_id = None
                self._save_state()
                self._rebuild_tree()
            return
        project, session = self._ref_target(data)
        if project is not None and session is not None:
            if self._highlight_timer is not None:
                self._highlight_timer.stop()
            self._open_session(project, session)

    def on_tree_node_expanded(self, event: Tree.NodeExpanded) -> None:
        if self._syncing_tree or not isinstance(event.node.data, ProjectRef):
            return
        project = find_project(self.state, event.node.data.project_id)
        if project is not None and project.collapsed:
            project.collapsed = False
            self._save_state()

    def on_tree_node_collapsed(self, event: Tree.NodeCollapsed) -> None:
        if self._syncing_tree or not isinstance(event.node.data, ProjectRef):
            return
        project = find_project(self.state, event.node.data.project_id)
        if project is not None and not project.collapsed:
            project.collapsed = True
            self._save_state()

    def _ref_target(self, data: object) -> tuple[Project | None, Session | None]:
        if not isinstance(data, SessionRef):
            return None, None
        project = find_project(self.state, data.project_id)
        if project is None:
            return None, None
        return project, find_session(project, data.session_id)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "filter":
            return
        if self._filter_timer is not None:
            self._filter_timer.stop()
        self._filter_timer = self.set_timer(0.15, self._rebuild_tree)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "add-project":
            self.push_screen(
                AddProjectScreen(self.state_root, self.state),
                self._project_added,
            )
        elif button_id == "add-session":
            project = find_project(self.state, self.selected_project_id)
            if project is not None:
                self.push_screen(AddSessionScreen(project), lambda name: self._session_added(project, name))
        elif button_id == "edit-args":
            self._edit_extras()
        elif button_id == "delete":
            self._delete_selected()
        elif button_id == "send":
            self._start_run()
        elif button_id == "cancel":
            self._cancel_run()
        elif button_id == "confirm-stopped":
            self._confirm_stopped()

    def _project_added(self, result: NewProject | None) -> None:
        if result is None:
            return
        session = Session(id=new_id(), name=result.session)
        project = Project(id=new_id(), path=str(result.path), sessions=[session])
        self.state.projects.append(project)
        self._labels = project_labels(self.state.projects)
        self._status[self._key(project.id, session.id)] = "idle"
        self._save_state()
        self._rebuild_tree()
        self.selected_project_id = project.id
        self.selected_session_id = session.id
        self._display_session(project, session)

    def _session_added(self, project: Project, name: str | None) -> None:
        if name is None:
            return
        session = Session(id=new_id(), name=name)
        project.sessions.append(session)
        self._status[self._key(project.id, session.id)] = "idle"
        self._save_state()
        self._rebuild_tree()
        self.selected_project_id = project.id
        self.selected_session_id = session.id
        self._display_session(project, session)

    def _edit_extras(self) -> None:
        selected = self._selected()
        if selected is not None:
            project, session = selected
            self.push_screen(
                EditExtrasScreen(f"Extra args for {session.name}", session.extra_args),
                lambda values: self._set_session_extras(project, session, values),
            )
            return
        project = find_project(self.state, self.selected_project_id)
        if project is not None:
            self.push_screen(
                EditExtrasScreen(f"Extra args for {Path(project.path).name}", project.extra_args),
                lambda values: self._set_project_extras(project, values),
            )

    def _set_project_extras(self, project: Project, values: list[str] | None) -> None:
        if values is None:
            return
        project.extra_args = values
        self._save_state()

    def _set_session_extras(
        self,
        project: Project,
        session: Session,
        values: list[str] | None,
    ) -> None:
        if values is None:
            return
        session.extra_args = values
        self._save_state()

    def _delete_selected(self) -> None:
        selected = self._selected()
        if selected is not None:
            project, session = selected
            key = self._key(project.id, session.id)
            if key in self._active_runs:
                self.notify("Cancel the run before removing the session.")
                return
            self.push_screen(
                ConfirmScreen(
                    f"Remove session {session.name}? TUI transcript is deleted. "
                    f"{Path(project.path) / '.omn'} remains."
                ),
                lambda confirmed: self._delete_session(project, session, confirmed),
            )
            return
        project = find_project(self.state, self.selected_project_id)
        if project is None:
            return
        if any(self._key(project.id, session.id) in self._active_runs for session in project.sessions):
            self.notify("Cancel the run before removing the project.")
            return
        self.push_screen(
            ConfirmScreen(
                f"Remove project {Path(project.path).name} and its {len(project.sessions)} session(s)? "
                f"TUI transcripts are deleted. {Path(project.path) / '.omn'} remains."
            ),
            lambda confirmed: self._delete_project(project, confirmed),
        )

    def _delete_session(self, project: Project, session: Session, confirmed: bool | None) -> None:
        if not confirmed:
            return
        project.sessions = [item for item in project.sessions if item.id != session.id]
        self.store.delete_session_log(project, session)
        key = self._key(project.id, session.id)
        self._status.pop(key, None)
        self._drafts.pop(key, None)
        self._stale.discard(key)
        if self.selected_session_id == session.id:
            self.selected_session_id = project.sessions[0].id if project.sessions else None
        self.state.last_project_id = self.selected_project_id
        self.state.last_session_id = self.selected_session_id
        self._save_state()
        self._rebuild_tree()

    def _delete_project(self, project: Project, confirmed: bool | None) -> None:
        if not confirmed:
            return
        self.state.projects = [item for item in self.state.projects if item.id != project.id]
        self.store.delete_project_logs(project)
        for session in project.sessions:
            key = self._key(project.id, session.id)
            self._status.pop(key, None)
            self._drafts.pop(key, None)
            self._stale.discard(key)
        self.selected_project_id = None
        self.selected_session_id = None
        self.state.last_project_id = None
        self.state.last_session_id = None
        self._labels = project_labels(self.state.projects)
        self._save_state()
        self._rebuild_tree()
