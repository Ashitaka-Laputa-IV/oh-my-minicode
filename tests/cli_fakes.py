from contextlib import contextmanager
from pathlib import Path

import pytest

from oh_my_minicode import cli
from oh_my_minicode.config import (
    ENV_API_KEY_ENV,
    ENV_MODEL,
    ENV_RECURSION_LIMIT,
    ENV_REQUEST_TIMEOUT,
    Settings,
)
from oh_my_minicode.permission import PermissionMode


class _FakeSaver:
    def __init__(self, recorded: dict[str, object]) -> None:
        self.recorded = recorded

    def delete_thread(self, thread_id: str) -> None:
        self.recorded["deleted_thread"] = thread_id


class FakeRuntime:
    def __init__(
        self,
        *,
        final: str = "final",
        error: Exception | None = None,
        progress: str = "tool: execute finished\n",
        interactive: bool = False,
    ) -> None:
        self.final = final
        self.error = error
        self.progress = progress
        self.interactive = interactive
        self.recorded: dict[str, object] = {}
        self.saver = _FakeSaver(self.recorded)
        self.recorded["saver"] = self.saver

    def __getitem__(self, key: str) -> object:
        return self.recorded[key]

    def __contains__(self, key: str) -> bool:
        return key in self.recorded

    def __setitem__(self, key: str, value: object) -> None:
        self.recorded[key] = value

    def is_interactive(self) -> bool:
        return self.interactive

    def load_mcp_tools(self, path: Path):
        self.recorded["mcp_path"] = path
        return self.recorded.get("mcp_tools", [])

    def build_model(
        self,
        api_key: str,
        session: str,
        settings: Settings | None = None,
    ):
        self.recorded["api_key"] = api_key
        self.recorded["session"] = session
        self.recorded["settings"] = settings
        return "model"

    @contextmanager
    def build_checkpointer(self, path: Path, session: str):
        self.recorded["path"] = path
        self.recorded["checkpointer_session"] = session
        yield self.saver

    def build_agent(
        self,
        model: object,
        path: Path,
        checkpointer: object = None,
        extra_tools: object = None,
        permission: PermissionMode = PermissionMode.STANDARD,
        interaction: str = "oneshot",
    ):
        self.recorded["agent_path"] = path
        self.recorded["checkpointer"] = checkpointer
        self.recorded["extra_tools"] = extra_tools
        self.recorded["permission"] = permission
        self.recorded["interaction"] = interaction
        return "agent"

    def run(
        self,
        agent: object,
        task: str,
        config: dict,
        redactions=(),
        decide=None,
        show_actions=True,
        console=None,
        approval_console=None,
    ) -> str:
        self.recorded["task"] = task
        self.recorded["config"] = config
        self.recorded["redactions"] = redactions
        self.recorded["decide"] = decide
        self.recorded["show_actions"] = show_actions
        self.recorded["console"] = console
        self.recorded["approval_console"] = approval_console
        if self.error is not None:
            raise self.error
        print(self.progress, end="")
        return self.final


def make_runtime(
    monkeypatch: pytest.MonkeyPatch,
    *,
    final: str = "final",
    error: Exception | None = None,
    progress: str = "tool: execute finished\n",
    interactive: bool = False,
) -> FakeRuntime:
    for name in (
        ENV_MODEL,
        ENV_API_KEY_ENV,
        ENV_REQUEST_TIMEOUT,
        ENV_RECURSION_LIMIT,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    return FakeRuntime(
        final=final,
        error=error,
        progress=progress,
        interactive=interactive,
    )


def run_cli(runtime: FakeRuntime, argv: list[str]) -> int:
    return cli.main(argv, runtime=runtime)
