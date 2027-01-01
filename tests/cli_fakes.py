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


def install_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    final: str = "final",
    error: Exception | None = None,
    progress: str = "tool: execute finished\n",
    interactive: bool = False,
) -> dict[str, object]:
    recorded: dict[str, object] = {}
    for name in (
        ENV_MODEL,
        ENV_API_KEY_ENV,
        ENV_REQUEST_TIMEOUT,
        ENV_RECURSION_LIMIT,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    monkeypatch.setattr(cli, "_is_interactive", lambda: interactive)

    def fake_instrument(name: str):
        recorded.setdefault("instrument", []).append(name)
        return "handle"

    def fake_export(handle: object, path: Path, console: object = None):
        recorded.setdefault("export", []).append((handle, path))

    def fake_build_model(
        api_key: str,
        session: str,
        settings: Settings | None = None,
    ):
        recorded["api_key"] = api_key
        recorded["session"] = session
        recorded["settings"] = settings
        return "model"

    class FakeSaver:
        def delete_thread(self, thread_id: str) -> None:
            recorded["deleted_thread"] = thread_id

    saver = FakeSaver()
    recorded["saver"] = saver

    @contextmanager
    def fake_checkpointer(path: Path, session: str):
        recorded["path"] = path
        recorded["checkpointer_session"] = session
        yield saver

    def fake_build_agent(
        model: object,
        path: Path,
        checkpointer: object = None,
        extra_tools: object = None,
        permission: PermissionMode = PermissionMode.STANDARD,
        interaction: str = "oneshot",
    ):
        recorded["agent_path"] = path
        recorded["checkpointer"] = checkpointer
        recorded["extra_tools"] = extra_tools
        recorded["permission"] = permission
        recorded["interaction"] = interaction
        return "agent"

    def fake_load_mcp_tools(path: Path):
        recorded["mcp_path"] = path
        return recorded.get("mcp_tools", [])

    def fake_run(
        agent: object,
        task: str,
        config: dict,
        redactions=(),
        decide=None,
        show_actions=True,
        console=None,
        approval_console=None,
    ) -> str:
        recorded["task"] = task
        recorded["config"] = config
        recorded["redactions"] = redactions
        recorded["decide"] = decide
        recorded["show_actions"] = show_actions
        recorded["console"] = console
        recorded["approval_console"] = approval_console
        if error is not None:
            raise error
        print(progress, end="")
        return final

    monkeypatch.setattr(cli.tracekit, "instrument", fake_instrument)
    monkeypatch.setattr(cli, "_export_trace", fake_export)
    monkeypatch.setattr(cli, "build_model", fake_build_model)
    monkeypatch.setattr(cli, "build_checkpointer", fake_checkpointer)
    monkeypatch.setattr(cli, "build_agent", fake_build_agent)
    monkeypatch.setattr(cli, "load_mcp_tools", fake_load_mcp_tools)
    monkeypatch.setattr(cli, "run", fake_run)
    return recorded
