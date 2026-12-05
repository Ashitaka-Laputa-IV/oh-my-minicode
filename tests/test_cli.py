from contextlib import contextmanager
from pathlib import Path

import pytest

from oh_my_minicode import cli


def _install_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    final: str = "final",
    error: Exception | None = None,
    progress: str = "tool: execute finished\n",
) -> dict[str, object]:
    recorded: dict[str, object] = {}
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")

    def fake_build_model(api_key: str, session: str):
        recorded["api_key"] = api_key
        recorded["session"] = session
        return "model"

    @contextmanager
    def fake_checkpointer(path: Path):
        recorded["path"] = path
        yield "saver"

    def fake_build_agent(model: object, path: Path, checkpointer: object = None):
        recorded["agent_path"] = path
        recorded["checkpointer"] = checkpointer
        return "agent"

    def fake_run(agent: object, task: str, config: dict, err: object) -> str:
        recorded["task"] = task
        recorded["config"] = config
        if error is not None:
            raise error
        err.write(progress)  # type: ignore[attr-defined]
        return final

    monkeypatch.setattr(cli, "build_model", fake_build_model)
    monkeypatch.setattr(cli, "build_checkpointer", fake_checkpointer)
    monkeypatch.setattr(cli, "build_agent", fake_build_agent)
    monkeypatch.setattr(cli, "run", fake_run)
    return recorded


def test_main_writes_only_final_answer_to_stdout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch)

    code = cli.main(["--path", str(tmp_path), "--session", "s", "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "final\n"
    assert "tool: execute finished" in captured.err


def test_main_passes_path_session_and_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    recorded = _install_stubs(monkeypatch)

    code = cli.main(["--path", str(tmp_path), "--session", "custom", "--task", "hello"])

    assert code == 0
    assert recorded["path"] == tmp_path.resolve()
    assert recorded["session"] == "custom"
    assert recorded["task"] == "hello"
    assert recorded["config"] == {"configurable": {"thread_id": "custom"}}
    assert recorded["checkpointer"] == "saver"


def test_missing_task_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cli.main(["--path", str(tmp_path)])

    assert exc.value.code == 2


def test_missing_api_key_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch)
    monkeypatch.delenv("OPENCODE_GO_API_KEY")

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "OPENCODE_GO_API_KEY" in captured.err


def test_relative_path_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cli.main(["--path", ".", "--task", "hello"])

    assert exc.value.code == 2
    assert "absolute" in capsys.readouterr().err.lower()


def test_missing_directory_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _install_stubs(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cli.main(["--path", str(tmp_path / "missing"), "--task", "hello"])

    assert exc.value.code == 2


def test_help_lists_contract(monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])

    text = capsys.readouterr().out
    assert exc.value.code == 0
    for expected in ("--task", "--path", "--session", "OPENCODE_GO_API_KEY", "omn/", "shell"):
        assert expected in text


def test_agent_error_exits_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch, error=RuntimeError("boom"))

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "error: boom" in captured.err


def test_empty_final_answer_exits_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch, final="")

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "final answer" in captured.err.lower()


def test_failed_shell_command_does_not_change_exit_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch, progress="tool: execute finished\n")

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 0
    assert "success" not in captured.err.lower()
