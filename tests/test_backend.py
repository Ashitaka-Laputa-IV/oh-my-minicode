import asyncio
from pathlib import Path

import pytest

from oh_my_minicode.backend import PolicyBackend
from oh_my_minicode.policy import PolicyDenied


def test_denied_command_never_reaches_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    backend = PolicyBackend(root_dir=tmp_path, inherit_env=True)
    marker = tmp_path / "marker"

    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("subprocess.Popen must not be called")

    monkeypatch.setattr("deepagents.backends.local_shell.subprocess.Popen", fail)

    with pytest.raises(PolicyDenied):
        backend.execute(f"echo x > {marker} && rm -rf /")

    assert not marker.exists()


def test_allowed_command_runs(tmp_path: Path):
    backend = PolicyBackend(root_dir=tmp_path, inherit_env=True)

    result = backend.execute("python -c \"print('policy-ok')\"")

    assert result.exit_code == 0
    assert "policy-ok" in result.output


def test_timeout_is_preserved_for_allowed_and_denied_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    backend = PolicyBackend(root_dir=tmp_path, inherit_env=True)
    timeouts: list[int | None] = []
    original = type(backend)._execute

    def spy(self, command, *, timeout, cancellation_event=None):
        timeouts.append(timeout)
        return original(self, command, timeout=timeout, cancellation_event=cancellation_event)

    monkeypatch.setattr(type(backend), "_execute", spy)

    result = backend.execute("python -c \"print('policy-ok')\"", timeout=5)
    assert result.exit_code == 0
    assert timeouts == [5]

    with pytest.raises(PolicyDenied):
        backend.execute("rm -rf /", timeout=5)


def test_async_path_is_covered(tmp_path: Path):
    backend = PolicyBackend(root_dir=tmp_path, inherit_env=True)

    with pytest.raises(PolicyDenied):
        asyncio.run(backend.aexecute("rm -rf /"))

    result = asyncio.run(backend.aexecute("python -c \"print('policy-ok')\""))
    assert result.exit_code == 0
    assert "policy-ok" in result.output


def test_empty_whitespace_and_non_string_delegate(tmp_path: Path):
    backend = PolicyBackend(root_dir=tmp_path, inherit_env=True)

    assert backend.execute("").exit_code == 1
    assert backend.execute("   ").exit_code == 0
    assert backend.execute(None).exit_code == 1  # type: ignore[arg-type]


def test_internal_matcher_error_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    backend = PolicyBackend(root_dir=tmp_path, inherit_env=True)

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("oh_my_minicode.policy._check_segment", broken)

    with pytest.raises(PolicyDenied):
        backend.execute("echo ok")


def test_workspace_root_is_passed_to_policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    backend = PolicyBackend(root_dir=tmp_path, inherit_env=True)
    seen: list[tuple[str, Path]] = []

    def capture(command: str, cwd: Path) -> str:
        seen.append((command, cwd))
        return "策略拒绝：test"

    monkeypatch.setattr("oh_my_minicode.backend.check_command", capture)

    with pytest.raises(PolicyDenied):
        backend.execute("echo ok")

    assert seen == [("echo ok", backend.cwd)]


def test_denial_text_does_not_echo_command(tmp_path: Path):
    backend = PolicyBackend(root_dir=tmp_path, inherit_env=True)

    with pytest.raises(PolicyDenied) as exc:
        backend.execute("rm -rf / # sk-live-secret")

    assert "sk-live-secret" not in str(exc.value)


def test_policy_denied_is_value_error():
    assert issubclass(PolicyDenied, ValueError)
