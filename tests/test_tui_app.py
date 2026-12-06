from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Input, RichLog, Static, TextArea, Tree

from script.tui.app import OmnTuiApp
from script.tui.models import Project, Session, TuiState
from script.tui.runner import RunEvent, RunRequest
from script.tui.screens import ConfirmScreen, RecoveryScreen
from script.tui.store import StateStore
from script.tui.widgets import SessionPane


class FakeRunner:
    def __init__(
        self,
        events: list[RunEvent],
        gate: asyncio.Event | None = None,
        cancel_result: bool = True,
    ) -> None:
        self.events = events
        self.gate = gate
        self.request: RunRequest | None = None
        self.cancelled = False
        self.cancel_result = cancel_result

    async def run(self, request: RunRequest):
        self.request = request
        for event in self.events:
            if self.gate is not None and event.kind == "wait":
                await self.gate.wait()
            elif event.kind == "wait":
                continue
            else:
                yield event

    async def cancel(self) -> bool:
        self.cancelled = True
        if self.gate is not None:
            self.gate.set()
        return self.cancel_result


class Factory:
    def __init__(self, events: list[RunEvent], gate: asyncio.Event | None = None) -> None:
        self.events = events
        self.gate = gate
        self.runners: list[FakeRunner] = []

    def __call__(self) -> FakeRunner:
        runner = FakeRunner(self.events, self.gate)
        self.runners.append(runner)
        return runner


def seed(tmp_path: Path, *, two_projects: bool = False) -> tuple[Path, Path, TuiState]:
    state_root = tmp_path / "state"
    first = tmp_path / "alpha"
    first.mkdir()
    state = TuiState(
        projects=[
            Project(
                id="p1",
                path=str(first),
                sessions=[Session(id="s1", name="default"), Session(id="s2", name="fix")],
            )
        ]
    )
    if two_projects:
        second = tmp_path / "beta"
        second.mkdir()
        state.projects.append(
            Project(id="p2", path=str(second), sessions=[Session(id="s3", name="beta")])
        )
    StateStore(state_root).save(state)
    return state_root, first, state


async def wait_for(pilot, predicate, timeout: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await pilot.pause(0.02)
    raise AssertionError("condition not reached")


async def test_app_loads_tree_and_selects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.selected_project_id == "p1"
        assert app.selected_session_id == "s1"
        tree = app.query_one("#tree", Tree)
        assert tree.root.children


async def test_tree_cursor_tracks_selected_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        cursor = app.query_one("#tree", Tree).cursor_node
        assert cursor is not None
        assert getattr(cursor.data, "session_id", None) == "s1"


async def test_send_streams_and_finishes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    factory = Factory(
        [
            RunEvent("started"),
            RunEvent("stderr", "working"),
            RunEvent("stdout", "answer"),
            RunEvent("exit", exit_code=0),
        ]
    )
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=factory,
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        pane.task.text = "do it"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "succeeded")
        assert factory.runners[0].request is not None
        log = app.query_one(RichLog)
        text = " ".join(str(line.text) for line in log.lines)
        assert "working" in text
        assert "answer" in text
        assert pane.task.text == ""


async def test_cancel_marks_canceled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    gate = asyncio.Event()
    factory = Factory([RunEvent("started"), RunEvent("wait"), RunEvent("exit", exit_code=0)], gate)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=factory,
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.query_one(SessionPane).task.text = "long task"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "running")
        await pilot.click("#cancel")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "canceled")
        assert factory.runners[0].cancelled is True


async def test_dialog_cancel_does_not_cancel_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    gate = asyncio.Event()
    factory = Factory([RunEvent("started"), RunEvent("wait"), RunEvent("exit", exit_code=0)], gate)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=factory,
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        pane.task.text = "work"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "running")
        app.push_screen(ConfirmScreen("Cancel this dialog only"))
        await pilot.pause()
        await pilot.click("#dialog-cancel")
        await pilot.pause()
        assert app._status.get("p1:s1") == "running"
        assert factory.runners[0].cancelled is False


async def test_filter_preserves_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        pane.task.text = "draft"
        await pilot.pause()
        filter_input = app.query_one("#filter", Input)
        filter_input.focus()
        await pilot.press(*"fix")
        await pilot.pause(0.3)
        assert pane.task.text == "draft"
        project = app.state.projects[0]
        app._open_session(project, project.sessions[0])
        await pilot.pause()
        assert pane.task.text == "draft"


async def test_drafts_are_per_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, state = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        project = state.projects[0]
        pane = app.query_one(SessionPane)
        pane.task.text = "first draft"
        app._open_session(project, project.sessions[1])
        await pilot.pause()
        pane.task.text = "second draft"
        app._open_session(project, project.sessions[0])
        await pilot.pause()
        assert pane.task.text == "first draft"


async def test_filter_no_matches_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        filter_input = app.query_one("#filter", Input)
        filter_input.focus()
        await pilot.press(*"zzz")
        await pilot.pause(0.3)
        assert app._session_nodes == {}
        tree = app.query_one("#tree", Tree)
        assert any("No matches" in str(child.label) for child in tree.root.children)


async def test_project_selection_does_not_rebuild_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        calls = 0
        original = app._rebuild_tree

        def counted():
            nonlocal calls
            calls += 1
            original()

        monkeypatch.setattr(app, "_rebuild_tree", counted)
        tree = app.query_one("#tree", Tree)
        tree.select_node(tree.root.children[0])
        await pilot.pause(0.4)
        assert calls <= 2
        assert app.selected_project_id == "p1"


async def test_collapse_state_persists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        tree = app.query_one("#tree", Tree)
        node = tree.root.children[0]
        node.collapse()
        await pilot.pause()
        assert app.state.projects[0].collapsed is True
        node.expand()
        await pilot.pause()
        assert app.state.projects[0].collapsed is False


async def test_filter_narrows_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path, two_projects=True)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        filter_input = app.query_one("#filter", Input)
        filter_input.focus()
        await pilot.press(*"beta")
        await pilot.pause(0.3)
        assert "p2:s3" in app._session_nodes


async def test_stale_block_survives_restart_until_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, state = seed(tmp_path)
    store = StateStore(state_root)
    store.append_event(
        state.projects[0],
        state.projects[0].sessions[0],
        {"run_id": "r1", "type": "start", "task": "old"},
    )
    first = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with first.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert "p1:s1" in first._stale
    assert store.load().projects[0].sessions[0].blocked is True

    second = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with second.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert "p1:s1" in second._stale
        await pilot.click("#confirm-stopped")
        await pilot.pause()
        assert store.load().projects[0].sessions[0].blocked is False

    third = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with third.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert "p1:s1" not in third._stale


async def test_last_selection_is_restored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, state = seed(tmp_path)
    state.last_project_id = "p1"
    state.last_session_id = "s2"
    StateStore(state_root).save(state)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.selected_session_id == "s2"


async def test_project_context_keeps_open_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app._project_context = True
        app._rebuild_tree()
        await pilot.pause()
        assert app.selected_session_id == "s1"
        assert app.query_one(SessionPane).send_button.disabled is True


async def test_cannot_start_restores_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([RunEvent("cannot_start", "missing omn")]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        pane.task.text = "keep me"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "cannot_start")
        assert pane.task.text == "keep me"


async def test_quit_interrupts_active_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from script.tui.screens import QuitConfirmScreen

    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    gate = asyncio.Event()
    factory = Factory([RunEvent("started"), RunEvent("wait"), RunEvent("exit", exit_code=0)], gate)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=factory,
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        pane.task.text = "work"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "running")
        app.action_quit()
        await pilot.pause()
        assert isinstance(app.screen, QuitConfirmScreen)
        await pilot.click("#dialog-confirm")
        await pilot.pause(0.3)
        assert factory.runners[0].cancelled is True
        assert app._status.get("p1:s1") == "interrupted"


async def test_real_runner_cancel_through_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from script.tui.runner import SubprocessRunner

    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    code = "import time\nprint('ready', flush=True)\ntime.sleep(30)\n"
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=lambda: SubprocessRunner(
            tmp_path,
            lambda request: [sys.executable, "-u", "-c", code],
        ),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        pane.task.text = "sleep"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "running")
        await pilot.click("#cancel")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "canceled")
        assert "p1:s1" not in app._active_runs


async def test_duplicate_session_dialog_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.click("#add-session")
        await pilot.pause()
        app.screen.query_one("#name", Input).value = "DEFAULT"
        await pilot.click("#dialog-add")
        await pilot.pause()
        assert len(app.state.projects[0].sessions) == 2
        assert app.screen.__class__.__name__ == "AddSessionScreen"


async def test_empty_stdout_shows_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([RunEvent("started"), RunEvent("exit", exit_code=0)]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        pane.task.text = "quiet"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "succeeded")
        assert "completed without output" in " ".join(
            str(line.text) for line in app.query_one(RichLog).lines
        )


async def test_save_failure_keeps_banner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()

        def fail(state):
            raise OSError("disk full")

        monkeypatch.setattr(app.store, "save", fail)
        app._save_state()
        await pilot.pause()
        banner = app.query_one("#banner", Static)
        assert banner.display is True
        assert "disk full" in banner.render().plain


async def test_bracket_session_name_renders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root = tmp_path / "state"
    project_path = tmp_path / "alpha"
    project_path.mkdir()
    StateStore(state_root).save(
        TuiState(
            projects=[
                Project(
                    id="p1",
                    path=str(project_path),
                    sessions=[Session(id="s1", name="x[/b]")],
                )
            ]
        )
    )
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        tree = app.query_one("#tree", Tree)
        labels = [str(child.label) for child in tree.root.children[0].children]
        assert any("x[/b]" in label for label in labels)
        header = app.query_one(SessionPane).query_one("#session-header", Static)
        assert "x[/b]" in header.render().plain


async def test_narrow_layout_keeps_controls_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        assert pane.send_button.region.width > 0
        assert pane.cancel_button.region.width > 0
        assert pane.task.region.height > 0
        assert app.query_one("#tree", Tree).region.width > 0


async def test_corrupt_state_starts_fresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    store.ensure_root()
    store.state_path.write_text("{bad", encoding="utf-8")
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, RecoveryScreen)
        await pilot.click("#dialog-fresh")
        await pilot.pause()
        assert app.state.projects == []


class GatedFactory:
    def __init__(self, count: int) -> None:
        self.count = count
        self.gates: list[asyncio.Event] = []
        self.runners: list[FakeRunner] = []

    def __call__(self) -> FakeRunner:
        gate = asyncio.Event()
        self.gates.append(gate)
        runner = FakeRunner(
            [RunEvent("started"), RunEvent("wait"), RunEvent("exit", exit_code=0)],
            gate,
        )
        self.runners.append(runner)
        return runner


async def test_same_project_sessions_run_concurrently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, state = seed(tmp_path)
    factory = GatedFactory(2)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=factory,
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        project = state.projects[0]
        pane = app.query_one(SessionPane)
        pane.task.text = "first"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "running")
        app._open_session(project, project.sessions[1])
        await pilot.pause()
        pane.task.text = "second"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s2") == "running")
        assert len(factory.runners) == 2
        factory.gates[0].set()
        factory.gates[1].set()
        await wait_for(
            pilot,
            lambda: app._status.get("p1:s1") == "succeeded"
            and app._status.get("p1:s2") == "succeeded",
        )


async def test_missing_key_disables_send(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        assert pane.send_button.disabled is True
        assert "OPENCODE_GO_API_KEY" in pane.query_one("#warning", Static).render().plain


async def test_stale_run_blocks_until_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, state = seed(tmp_path)
    store = StateStore(state_root)
    project = state.projects[0]
    session = project.sessions[0]
    store.append_event(project, session, {"run_id": "r1", "type": "start", "task": "old"})
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        assert app._status["p1:s1"] == "interrupted"
        pane.task.text = "next"
        await pilot.pause()
        assert pane.send_button.disabled is True
        assert pane.confirm_button.display is True
        await pilot.click("#confirm-stopped")
        await pilot.pause()
        assert pane.send_button.disabled is False


async def test_remove_project_keeps_omn_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, project_path, _ = seed(tmp_path)
    omn = project_path / ".omn"
    omn.mkdir()
    sentinel = omn / "keep"
    sentinel.write_text("keep", encoding="utf-8")
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.selected_session_id = None
        app._rebuild_tree()
        await pilot.pause()
        app._delete_selected()
        await pilot.pause()
        await pilot.click("#dialog-confirm")
        await pilot.pause()
        assert app.state.projects == []
        assert sentinel.exists()


async def test_add_project_and_session_dialogs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root = tmp_path / "state"
    new_project = tmp_path / "new-project"
    new_project.mkdir()
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.click("#add-project")
        await pilot.pause()
        app.screen.query_one("#path", Input).value = str(new_project)
        await pilot.click("#dialog-add")
        await pilot.pause()
        assert len(app.state.projects) == 1
        project = app.state.projects[0]
        await pilot.click("#add-session")
        await pilot.pause()
        app.screen.query_one("#name", Input).value = "second"
        await pilot.click("#dialog-add")
        await pilot.pause()
        assert [session.name for session in project.sessions] == ["default", "second"]


async def test_edit_extras_dialog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.click("#edit-args")
        await pilot.pause()
        screen = app.screen
        assert screen.__class__.__name__ == "EditExtrasScreen"
        screen.query_one("#args", TextArea).text = "--model\nhy4-flash"
        assert screen.query_one("#args", TextArea).text == "--model\nhy4-flash"
        await pilot.click("#dialog-save")
        await pilot.pause()
        assert app.state.projects[0].sessions[0].extra_args == ["--model", "hy4-flash"]


async def test_exit_two_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    factory = Factory([RunEvent("started"), RunEvent("exit", exit_code=2)])
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=factory,
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.query_one(SessionPane).task.text = "bad setup"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "rejected")


async def test_overlong_task_does_not_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    factory = Factory([RunEvent("exit", exit_code=0)])
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=factory,
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.query_one(SessionPane).task.text = "x" * 16001
        await pilot.click("#send")
        await pilot.pause()
        assert factory.runners == []


async def test_unconfirmed_kill_blocks_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root, _, _ = seed(tmp_path)
    gate = asyncio.Event()
    runner = FakeRunner(
        [RunEvent("started"), RunEvent("wait"), RunEvent("exit", exit_code=0)],
        gate,
        cancel_result=False,
    )
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=lambda: runner,
        repo_root=tmp_path,
        validate_paths=False,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pane = app.query_one(SessionPane)
        pane.task.text = "long"
        await pilot.pause()
        await pilot.click("#send")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "running")
        await pilot.click("#cancel")
        await wait_for(pilot, lambda: app._status.get("p1:s1") == "kill_unconfirmed")
        assert "p1:s1" in app._stale
        assert pane.confirm_button.display is True


async def test_missing_path_reenables_after_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root = tmp_path / "state"
    missing = tmp_path / "missing"
    StateStore(state_root).save(
        TuiState(
            projects=[
                Project(
                    id="p1",
                    path=str(missing),
                    sessions=[Session(id="s1", name="default")],
                )
            ]
        )
    )
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=True,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(pilot, lambda: "p1" in app._missing)
        missing.mkdir()
        project = app.state.projects[0]
        app._open_session(project, project.sessions[0])
        pane = app.query_one(SessionPane)
        pane.task.text = "retry"
        await pilot.pause()
        assert pane.send_button.disabled is False


async def test_missing_path_disables_send(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    state_root = tmp_path / "state"
    missing = tmp_path / "missing"
    StateStore(state_root).save(
        TuiState(
            projects=[
                Project(
                    id="p1",
                    path=str(missing),
                    sessions=[Session(id="s1", name="default")],
                )
            ]
        )
    )
    app = OmnTuiApp(
        state_root=state_root,
        runner_factory=Factory([]),
        repo_root=tmp_path,
        validate_paths=True,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(pilot, lambda: "p1" in app._missing)
        pane = app.query_one(SessionPane)
        assert pane.send_button.disabled is True
        assert "missing" in pane.query_one("#warning", Static).render().plain.casefold()


def test_main_module_is_importable() -> None:
    from script.tui.__main__ import main

    assert callable(main)


def test_main_refuses_second_instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import script.tui.__main__ as entry

    monkeypatch.setattr(entry, "default_state_root", lambda: tmp_path / "state")
    lock = entry.InstanceLock(tmp_path / "state")
    assert lock.acquire() is True
    try:
        assert entry.main() == 1
    finally:
        lock.release()
