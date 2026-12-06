from __future__ import annotations

from pathlib import Path

from textual.app import App, ComposeResult
from textual.widgets import Input, Static, TextArea

from script.tui.models import Project, Session, TuiState
from script.tui.screens import AddProjectScreen, EditExtrasScreen


class Host(App):
    def __init__(self, screen) -> None:
        super().__init__()
        self.screen_to_push = screen
        self.result = "not-set"

    def compose(self) -> ComposeResult:
        yield Static("host")

    def on_mount(self) -> None:
        self.push_screen(self.screen_to_push, self._done)

    def _done(self, result) -> None:
        self.result = result


async def test_add_project_rejects_duplicate(tmp_path: Path) -> None:
    existing = tmp_path / "project"
    existing.mkdir()
    state = TuiState(
        projects=[
            Project(
                id="p1",
                path=str(existing),
                sessions=[Session(id="s1", name="default")],
            )
        ]
    )
    screen = AddProjectScreen(tmp_path / "state", state)
    app = Host(screen)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#path", Input).value = str(existing)
        await pilot.click("#dialog-add")
        await pilot.pause()
        assert app.result == "not-set"
        assert app.screen.query_one("#error", Static).render().plain


async def test_edit_extras_rejects_reserved(tmp_path: Path) -> None:
    screen = EditExtrasScreen("Extra args", [])
    app = Host(screen)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#args", TextArea).text = "--session=other"
        await pilot.pause()
        await pilot.click("#dialog-save")
        await pilot.pause(0.1)
        assert app.result == "not-set"
        assert app.screen.query_one("#error", Static).render().plain
        app.screen.query_one("#args", TextArea).text = "--model\nhy4-flash"
        await pilot.pause()
        await pilot.click("#dialog-save")
        await pilot.pause(0.1)
        assert app.result == ["--model", "hy4-flash"]
