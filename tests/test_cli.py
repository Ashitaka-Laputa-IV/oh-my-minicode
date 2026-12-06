import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from oh_my_minicode import cli
from oh_my_minicode.agent import NoFinalAnswerError


def _install_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    final: str = "final",
    error: Exception | None = None,
    progress: str = "tool: execute finished\n",
) -> dict[str, object]:
    recorded: dict[str, object] = {}
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")

    def fake_instrument(name: str):
        recorded.setdefault("instrument", []).append(name)
        return "handle"

    def fake_export(handle: object, path: Path):
        recorded.setdefault("export", []).append((handle, path))

    def fake_build_model(api_key: str, session: str):
        recorded["api_key"] = api_key
        recorded["session"] = session
        return "model"

    @contextmanager
    def fake_checkpointer(path: Path, session: str):
        recorded["path"] = path
        recorded["checkpointer_session"] = session
        yield "saver"

    def fake_build_agent(model: object, path: Path, checkpointer: object = None):
        recorded["agent_path"] = path
        recorded["checkpointer"] = checkpointer
        return "agent"

    def fake_run(agent: object, task: str, config: dict, err: object, redactions=()) -> str:
        recorded["task"] = task
        recorded["config"] = config
        recorded["redactions"] = redactions
        if error is not None:
            raise error
        err.write(progress)  # type: ignore[attr-defined]
        return final

    monkeypatch.setattr(cli.tracekit, "instrument", fake_instrument)
    monkeypatch.setattr(cli, "_export_trace", fake_export)
    monkeypatch.setattr(cli, "build_model", fake_build_model)
    monkeypatch.setattr(cli, "build_checkpointer", fake_checkpointer)
    monkeypatch.setattr(cli, "build_agent", fake_build_agent)
    monkeypatch.setattr(cli, "run", fake_run)
    return recorded


def test_main_writes_only_final_answer_to_stdout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    recorded = _install_stubs(monkeypatch)

    code = cli.main(["--path", str(tmp_path), "--session", "s", "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "final\n"
    assert "tool: execute finished" in captured.err
    assert "instrument" not in recorded
    assert "export" not in recorded


def test_main_passes_path_session_and_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    recorded = _install_stubs(monkeypatch)

    code = cli.main(
        ["--path", str(tmp_path), "--session", "custom", "--task", "hello", "--trace"]
    )

    assert code == 0
    assert recorded["path"] == tmp_path.resolve()
    assert recorded["session"] == "custom"
    assert recorded["task"] == "hello"
    assert recorded["config"] == {
        "configurable": {"thread_id": "custom"},
        "recursion_limit": 100,
    }
    assert recorded["redactions"] == ("dummy",)
    assert recorded["checkpointer"] == "saver"
    assert recorded["checkpointer_session"] == "custom"
    assert recorded["instrument"] == ["omn:custom"]
    assert recorded["export"] == [("handle", tmp_path.resolve())]


def test_export_trace_writes_to_omn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    calls: list[tuple] = []

    class Handle:
        def close(self, reason: str) -> None:
            calls.append(("close", reason))

    class Result:
        returncode = 0
        stdout = "VERIFIED\n"
        stderr = ""

    def fake_run(command: list[str], **kwargs: object) -> Result:
        calls.append(("run", command, kwargs))
        return Result()

    monkeypatch.setattr(cli, "_flush_trace", lambda: calls.append(("flush",)))
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    cli._export_trace(Handle(), tmp_path)

    assert calls[0] == ("flush",)
    assert calls[1] == ("close", "omn finished")
    _, command, kwargs = calls[2]
    assert command[:4] == [sys.executable, "-m", "tracekit", "last"]
    assert command[-2:] == ["-o", str(tmp_path / ".omn" / "last.tkb")]
    assert kwargs["capture_output"] is True
    assert "VERIFIED" in capsys.readouterr().err


def test_export_trace_failure_only_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    class Handle:
        def close(self, reason: str) -> None:
            pass

    class Result:
        returncode = 1
        stdout = ""
        stderr = "boom\n"

    monkeypatch.setattr(cli, "_flush_trace", lambda: None)
    monkeypatch.setattr(cli.subprocess, "run", lambda *args, **kwargs: Result())

    cli._export_trace(Handle(), tmp_path)

    err = capsys.readouterr().err
    assert "boom" in err
    assert "export failed" in err


def test_missing_task_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cli.main(["--path", str(tmp_path)])

    assert exc.value.code == 2


def test_missing_api_key_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    recorded = _install_stubs(monkeypatch)
    monkeypatch.delenv("OPENCODE_GO_API_KEY")

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "OPENCODE_GO_API_KEY" in captured.err
    assert "instrument" not in recorded
    assert "export" not in recorded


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
    for expected in ("--task", "--path", "--session", "--trace", "OPENCODE_GO_API_KEY", ".omn/", "shell"):
        assert expected in text


def test_agent_error_exits_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch, error=RuntimeError("boom"))

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "error: boom" in captured.err


def test_error_redacts_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch, error=RuntimeError("boom dummy"))

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert "dummy" not in captured.err
    assert "[redacted]" in captured.err


def test_missing_final_answer_exits_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch, error=NoFinalAnswerError("agent produced no final answer"))

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "final answer" in captured.err.lower()


def test_default_path_and_session(monkeypatch: pytest.MonkeyPatch):
    recorded = _install_stubs(monkeypatch)

    code = cli.main(["--task", "hello"])

    assert code == 0
    assert recorded["path"] == Path.cwd().resolve()
    assert recorded["session"] == "default"
    assert recorded["checkpointer_session"] == "default"
