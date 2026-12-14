import io
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from oh_my_minicode import acp_server, cli
from oh_my_minicode.agent import (
    ApprovalAborted,
    InvalidApprovalRequestError,
    NoFinalAnswerError,
)


@pytest.fixture(autouse=True)
def _clean_model_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "OMN_MODEL",
        "OMN_REQUEST_TIMEOUT",
        "OPENCODE_GO_API_KEY",
        "OPENCODE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def _install_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    final: str = "final",
    error: Exception | None = None,
    progress: str = "tool: execute finished\n",
    interactive: bool = False,
) -> dict[str, object]:
    recorded: dict[str, object] = {}
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    monkeypatch.setattr(cli, "_is_interactive", lambda: interactive)

    def fake_instrument(name: str):
        recorded.setdefault("instrument", []).append(name)
        return "handle"

    def fake_export(handle: object, path: Path, console: object = None):
        recorded.setdefault("export", []).append((handle, path))

    def fake_build_model(session: str, settings: object = None):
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
    ):
        recorded["agent_path"] = path
        recorded["checkpointer"] = checkpointer
        recorded["extra_tools"] = extra_tools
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


def test_main_writes_progress_and_final(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    recorded = _install_stubs(monkeypatch)

    code = cli.main(["--path", str(tmp_path), "--session", "s", "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 0
    assert "tool: execute finished" in captured.out
    assert "final" in captured.out
    assert "instrument" not in recorded
    assert "export" not in recorded


def test_print_final_renders_markdown_on_terminal():
    buffer = io.StringIO()
    console = Console(file=buffer, force_terminal=True, width=80)

    cli._print_final("# Head", console)

    assert "Head" in buffer.getvalue()
    assert "# Head" not in buffer.getvalue()


def test_print_final_writes_raw_text_when_redirected():
    buffer = io.StringIO()
    console = cli._make_console(buffer)
    text = ("x" * 200) + "\t:rocket:"

    cli._print_final(text, console)

    assert buffer.getvalue() == text + "\n"


def test_print_final_escapes_terminal_control_characters():
    buffer = io.StringIO()
    console = Console(file=buffer, force_terminal=True, width=80)

    cli._print_final("hello\x1b[2Jworld\rnext", console)

    output = buffer.getvalue()
    assert "\x1b" not in output
    assert "\\x1b" in output
    assert "\\x0d" in output


@pytest.mark.parametrize("variable", ["FORCE_COLOR", "TTY_COMPATIBLE"])
def test_forced_terminal_env_does_not_mark_redirected_stream_as_terminal(
    variable: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv(variable, "1")
    buffer = io.StringIO()
    console = cli._make_console(buffer)

    assert console.is_terminal is False
    console.print("[red]x[/]", highlight=False)
    assert "\x1b[" not in buffer.getvalue()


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
    assert "dummy" in recorded["redactions"]
    assert recorded["settings"].model == "opencode_go/hy4-flash"
    assert recorded["settings"].request_timeout == 300
    assert recorded["decide"] is None
    assert recorded["show_actions"] is False
    assert recorded["console"] is not None
    assert recorded["checkpointer"] is recorded["saver"]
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
    err = capsys.readouterr().err
    assert "已导出并校验" in err
    assert str(tmp_path / ".omn" / "last.tkb") in err
    assert "VERIFIED" not in err


def test_trace_export_finishes_after_final_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    order: list[str] = []
    _install_stubs(monkeypatch)
    monkeypatch.setattr(
        cli,
        "_export_trace",
        lambda handle, path, console=None: order.append("export"),
    )
    monkeypatch.setattr(
        cli, "_print_final", lambda text, console: order.append("final")
    )

    code = cli.main(
        ["--path", str(tmp_path), "--task", "hello", "--trace"]
    )

    assert code == 0
    assert order == ["final", "export"]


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
    assert "导出失败" in err
    assert "tracekit last -o" in err
    assert "boom" not in err


def test_missing_task_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cli.main(["--path", str(tmp_path)])

    assert exc.value.code == 2


def test_missing_api_key_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    recorded = _install_stubs(monkeypatch)
    monkeypatch.delenv("OPENCODE_GO_API_KEY")
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "OPENCODE_GO_API_KEY" in captured.err
    assert "instrument" not in recorded
    assert "export" not in recorded


def test_model_env_overrides_are_passed_to_build_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    recorded = _install_stubs(monkeypatch)
    monkeypatch.setenv("OMN_MODEL", "anthropic/claude-sonnet-4-5")
    monkeypatch.setenv("OMN_REQUEST_TIMEOUT", "42")

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    settings = recorded["settings"]
    assert code == 0
    assert settings.model == "anthropic/claude-sonnet-4-5"
    assert settings.request_timeout == 42


def test_custom_model_does_not_require_opencode_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    recorded = _install_stubs(monkeypatch)
    monkeypatch.setenv("OMN_MODEL", "anthropic/claude-sonnet-4-5")
    monkeypatch.delenv("OPENCODE_GO_API_KEY")
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    assert code == 0
    assert recorded["settings"].model == "anthropic/claude-sonnet-4-5"


def test_agent_error_redacts_environment_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    secret = "sk-test-secret-value-123456"
    _install_stubs(monkeypatch, error=RuntimeError(f"Incorrect API key: {secret}"))
    monkeypatch.setenv("OPENAI_API_KEY", secret)

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    err = capsys.readouterr().err
    assert code == 1
    assert secret not in err
    assert "[redacted]" in err


def test_repl_error_redacts_environment_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    secret = "sk-test-secret-value-123456"
    _install_stubs(
        monkeypatch,
        interactive=True,
        error=RuntimeError(f"Incorrect API key: {secret}"),
    )
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    _feed_inputs(monkeypatch, "hello", "/exit")

    code = cli.main(["--path", str(tmp_path), "--session", "s", "-i"])

    err = capsys.readouterr().err
    assert code == 0
    assert secret not in err
    assert "[redacted]" in err


def test_invalid_timeout_exits_two_before_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    recorded = _install_stubs(monkeypatch)
    monkeypatch.setenv("OMN_REQUEST_TIMEOUT", "abc")

    code = cli.main(
        ["--path", str(tmp_path), "--task", "hello", "--trace"]
    )

    err = capsys.readouterr().err
    assert code == 2
    assert "OMN_REQUEST_TIMEOUT" in err
    assert "session" not in recorded
    assert "instrument" not in recorded
    assert "checkpointer_session" not in recorded
    assert not (tmp_path / ".omn").exists()


def test_help_lists_model_config_and_ignores_invalid_timeout(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    _install_stubs(monkeypatch)
    monkeypatch.setenv("OMN_REQUEST_TIMEOUT", "abc")

    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])

    text = capsys.readouterr().out
    assert exc.value.code == 0
    for expected in (
        "OMN_MODEL",
        "OMN_REQUEST_TIMEOUT",
        "OPENCODE_GO_API_KEY",
        "OPENCODE_API_KEY",
        "ANTHROPIC_API_KEY",
        "opencode_go/hy4-flash",
    ):
        assert expected in text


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
    for expected in (
        "--task",
        "-i",
        "--acp",
        "--path",
        "--session",
        "--trace",
        "--yes",
        "OPENCODE_GO_API_KEY",
        ".omn/",
        "shell",
        "审批",
        "策略",
    ):
        assert expected in text


def test_agent_error_exits_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch, error=RuntimeError("boom"))

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "error: boom" in captured.err


def test_long_error_stays_single_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    message = "x" * 200
    _install_stubs(monkeypatch, error=RuntimeError(message))

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    err = capsys.readouterr().err
    assert code == 1
    assert f"error: {message}" in err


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


def test_yes_flag_auto_approves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    recorded = _install_stubs(monkeypatch)

    code = cli.main(["--path", str(tmp_path), "--yes", "--task", "hello"])

    assert code == 0
    decide = recorded["decide"]
    assert callable(decide)
    assert decide({"name": "execute", "args": {}}) is True
    assert recorded["show_actions"] is False


class FakeInput:
    def __init__(self, value: str | None = None, error: Exception | None = None):
        self.value = value
        self.error = error

    def readline(self) -> str:
        if self.error is not None:
            raise self.error
        assert self.value is not None
        return self.value


class FakeTtyStream:
    def __init__(self, tty: bool):
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


def test_interactive_requires_stdin_and_stderr_tty(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(cli.sys, "stdin", FakeTtyStream(True))
    monkeypatch.setattr(cli.sys, "stderr", FakeTtyStream(False))
    assert cli._is_interactive() is False

    monkeypatch.setattr(cli.sys, "stderr", FakeTtyStream(True))
    assert cli._is_interactive() is True


def test_non_tty_has_no_decider(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli.sys, "stdin", FakeInput())
    console = cli._make_console(io.StringIO())
    decider = cli._make_decider(False, False, console)
    assert decider is None

    auto = cli._make_decider(True, False, console)
    assert auto is not None
    assert auto({"name": "execute", "args": {}}) is True


@pytest.mark.parametrize("answer", ["y\n", "yes\n", "Y\n", " yes \n"])
def test_tty_decider_accepts_yes(
    answer: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    monkeypatch.setattr(cli.sys, "stdin", FakeInput(answer))
    decider = cli._make_decider(False, True, cli._make_console(sys.stderr))
    assert decider is not None

    assert decider({"name": "execute", "args": {}}) is True
    captured = capsys.readouterr()
    assert "批准执行？[y/N]" in captured.err


@pytest.mark.parametrize("answer", ["\n", "n\n", "no\n", "all\n", "是\n"])
def test_tty_decider_rejects_other_answers(
    answer: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(cli.sys, "stdin", FakeInput(answer))
    decider = cli._make_decider(False, True, cli._make_console(sys.stderr))
    assert decider is not None

    assert decider({"name": "execute", "args": {}}) is False


def test_tty_decider_aborts_on_eof(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli.sys, "stdin", FakeInput(""))
    decider = cli._make_decider(False, True, cli._make_console(sys.stderr))
    assert decider is not None

    with pytest.raises(ApprovalAborted):
        decider({"name": "execute", "args": {}})


def test_tty_decider_aborts_on_ctrl_c(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli.sys, "stdin", FakeInput(error=KeyboardInterrupt()))
    decider = cli._make_decider(False, True, cli._make_console(sys.stderr))
    assert decider is not None

    with pytest.raises(ApprovalAborted):
        decider({"name": "execute", "args": {}})


def test_approval_abort_exits_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    _install_stubs(monkeypatch, error=ApprovalAborted("approval aborted"))

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "approval aborted" in captured.err


def test_non_tty_prints_startup_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    _install_stubs(monkeypatch, interactive=False)

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 0
    assert "非交互环境" in captured.err
    assert " --yes " in captured.err


def test_interactive_main_wires_decider_and_actions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    recorded = _install_stubs(monkeypatch, interactive=True)
    monkeypatch.setattr(cli.sys, "stdin", FakeInput("y\n"))

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    decide = recorded["decide"]
    assert code == 0
    assert callable(decide)
    assert decide({"name": "execute", "args": {}}) is True
    assert recorded["show_actions"] is True
    captured = capsys.readouterr()
    assert "final" in captured.out
    assert "批准执行？[y/N]" in captured.err


def test_keyboard_interrupt_exits_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    _install_stubs(monkeypatch, error=KeyboardInterrupt())

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "interrupted" in captured.err


def _feed_inputs(monkeypatch: pytest.MonkeyPatch, *values: str) -> None:
    pending = iter(values)

    def fake_input(self: Console, prompt: str = "", **kwargs: object) -> str:
        try:
            return next(pending)
        except StopIteration as exc:
            raise EOFError from exc

    monkeypatch.setattr(Console, "input", fake_input)


def _repl_consoles() -> tuple[Console, Console, io.StringIO, io.StringIO]:
    out_buffer = io.StringIO()
    err_buffer = io.StringIO()
    return (
        cli._make_console(out_buffer),
        cli._make_console(err_buffer),
        out_buffer,
        err_buffer,
    )


def test_repl_runs_turns_and_handles_commands(monkeypatch: pytest.MonkeyPatch):
    _feed_inputs(monkeypatch, "", "  hello  ", "/help", "/reset", "/exit")
    tasks: list[str] = []
    resets: list[str] = []
    output, error, out_buffer, err_buffer = _repl_consoles()

    def run_turn(task: str) -> str:
        tasks.append(task)
        return f"answer:{task}"

    code = cli._repl(run_turn, lambda: resets.append("reset"), output, error)

    assert code == 0
    assert tasks == ["hello"]
    assert resets == ["reset"]
    text = out_buffer.getvalue()
    assert "交互模式" in text
    assert "命令：" in text
    assert "已清空当前会话历史" in text
    assert "answer:hello" in text
    assert err_buffer.getvalue() == ""


def test_repl_quit_returns_zero(monkeypatch: pytest.MonkeyPatch):
    _feed_inputs(monkeypatch, "/quit")
    output, error, _, _ = _repl_consoles()

    code = cli._repl(lambda task: "answer", lambda: None, output, error)

    assert code == 0


def test_repl_eof_returns_zero(monkeypatch: pytest.MonkeyPatch):
    _feed_inputs(monkeypatch)
    output, error, _, _ = _repl_consoles()

    code = cli._repl(lambda task: "answer", lambda: None, output, error)

    assert code == 0


def test_repl_ctrl_c_at_prompt_returns_zero(monkeypatch: pytest.MonkeyPatch):
    def raise_interrupt(self: Console, prompt: str = "", **kwargs: object) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(Console, "input", raise_interrupt)
    output, error, _, _ = _repl_consoles()

    code = cli._repl(lambda task: "answer", lambda: None, output, error)

    assert code == 0


def test_repl_reset_failure_is_reported(monkeypatch: pytest.MonkeyPatch):
    _feed_inputs(monkeypatch, "/reset", "/exit")
    output, error, out_buffer, err_buffer = _repl_consoles()

    def reset() -> None:
        raise RuntimeError("locked")

    code = cli._repl(lambda task: "answer", reset, output, error)

    assert code == 0
    assert "已清空当前会话历史" not in out_buffer.getvalue()
    assert "重置会话失败" in err_buffer.getvalue()
    assert "locked" in err_buffer.getvalue()


def test_repl_interrupt_resets_and_continues(monkeypatch: pytest.MonkeyPatch):
    _feed_inputs(monkeypatch, "hello", "/exit")
    resets: list[str] = []
    output, error, _, err_buffer = _repl_consoles()

    def run_turn(task: str) -> str:
        raise KeyboardInterrupt

    code = cli._repl(run_turn, lambda: resets.append("reset"), output, error)

    assert code == 0
    assert resets == ["reset"]
    assert "已中断" in err_buffer.getvalue()
    assert "当前会话历史已清空" in err_buffer.getvalue()


def test_repl_interrupt_reports_when_reset_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    _feed_inputs(monkeypatch, "hello", "/exit")
    output, error, _, err_buffer = _repl_consoles()

    def run_turn(task: str) -> str:
        raise KeyboardInterrupt

    def reset() -> None:
        raise RuntimeError("locked")

    code = cli._repl(run_turn, reset, output, error)

    assert code == 0
    assert "已中断" in err_buffer.getvalue()
    assert "当前会话历史已清空" not in err_buffer.getvalue()
    assert "重置会话失败" in err_buffer.getvalue()


@pytest.mark.parametrize(
    "failure",
    [
        ApprovalAborted("approval aborted"),
        InvalidApprovalRequestError("bad payload"),
    ],
)
def test_repl_approval_error_resets_and_continues(
    failure: Exception,
    monkeypatch: pytest.MonkeyPatch,
):
    _feed_inputs(monkeypatch, "hello", "/exit")
    resets: list[str] = []
    output, error, _, err_buffer = _repl_consoles()

    def run_turn(task: str) -> str:
        raise failure

    code = cli._repl(run_turn, lambda: resets.append("reset"), output, error)

    assert code == 0
    assert resets == ["reset"]
    assert str(failure) in err_buffer.getvalue()
    assert "审批中止" in err_buffer.getvalue()


def test_repl_generic_error_keeps_history(monkeypatch: pytest.MonkeyPatch):
    _feed_inputs(monkeypatch, "hello", "/exit")
    resets: list[str] = []
    output, error, _, err_buffer = _repl_consoles()

    def run_turn(task: str) -> str:
        raise RuntimeError("boom")

    code = cli._repl(run_turn, lambda: resets.append("reset"), output, error)

    assert code == 0
    assert resets == []
    assert "boom" in err_buffer.getvalue()
    assert "本轮失败" in err_buffer.getvalue()


def test_interactive_flag_requires_tty(monkeypatch: pytest.MonkeyPatch):
    _install_stubs(monkeypatch, interactive=False)

    with pytest.raises(SystemExit) as exc:
        cli.main(["-i"])

    assert exc.value.code == 2


def test_interactive_flag_rejects_task(monkeypatch: pytest.MonkeyPatch):
    _install_stubs(monkeypatch, interactive=True)

    with pytest.raises(SystemExit) as exc:
        cli.main(["-i", "--task", "hello"])

    assert exc.value.code == 2


def test_interactive_main_runs_repl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    recorded = _install_stubs(monkeypatch, interactive=True)
    _feed_inputs(monkeypatch, "hello", "/reset", "/exit")

    code = cli.main(["--path", str(tmp_path), "--session", "s", "-i"])

    assert code == 0
    assert recorded["task"] == "hello"
    assert recorded["deleted_thread"] == "s"
    assert recorded["show_actions"] is True
    assert "final" in capsys.readouterr().out


def test_interactive_trace_exports_at_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    recorded = _install_stubs(monkeypatch, interactive=True)
    _feed_inputs(monkeypatch, "/exit")

    code = cli.main(["--path", str(tmp_path), "--session", "s", "-i", "--trace"])

    assert code == 0
    assert recorded["instrument"] == ["omn:s"]
    assert recorded["export"] == [("handle", tmp_path.resolve())]


def test_main_passes_mcp_tools_to_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    recorded = _install_stubs(monkeypatch)
    recorded["mcp_tools"] = ["mcp-tool"]

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    assert code == 0
    assert recorded["mcp_path"] == tmp_path.resolve()
    assert recorded["extra_tools"] == ["mcp-tool"]


def test_main_reports_mcp_setup_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    _install_stubs(monkeypatch)

    def broken(path: Path):
        raise RuntimeError("MCP 配置坏了")

    monkeypatch.setattr(cli, "load_mcp_tools", broken)

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    assert code == 2
    assert "MCP 配置坏了" in capsys.readouterr().err


def test_help_mentions_mcp_config(monkeypatch: pytest.MonkeyPatch, capsys):
    _install_stubs(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])

    assert exc.value.code == 0
    assert ".omn/mcp.json" in capsys.readouterr().out


def test_acp_is_mutually_exclusive_with_task_and_interactive(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")

    with pytest.raises(SystemExit) as exc:
        cli.main(["--acp", "--task", "hello"])
    assert exc.value.code == 2

    with pytest.raises(SystemExit) as exc:
        cli.main(["--acp", "-i"])
    assert exc.value.code == 2


def test_acp_rejects_yes_and_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")

    with pytest.raises(SystemExit) as exc:
        cli.main(["--acp", "--path", str(tmp_path), "--yes"])
    assert exc.value.code == 2

    with pytest.raises(SystemExit) as exc:
        cli.main(["--acp", "--path", str(tmp_path), "--trace"])
    assert exc.value.code == 2


def test_acp_requires_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)

    code = cli.main(["--acp", "--path", str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "OPENCODE_GO_API_KEY" in captured.err


def test_acp_rejects_relative_path(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")

    with pytest.raises(SystemExit) as exc:
        cli.main(["--acp", "--path", "."])
    assert exc.value.code == 2


def test_acp_dispatches_to_serve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    calls: list[tuple[Path, list[Any]]] = []

    async def fake_serve(path: Path, extra_tools: list[Any]) -> int:
        calls.append((path, extra_tools))
        return 0

    monkeypatch.setattr(acp_server, "serve", fake_serve)

    code = cli.main(["--acp", "--path", str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 0
    assert calls == [(tmp_path.resolve(), [])]
    assert captured.out == ""
    assert "非交互环境" not in captured.err


def test_acp_passes_mcp_tools_to_serve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    tool = object()
    monkeypatch.setattr(cli, "load_mcp_tools", lambda _path: [tool])
    calls: list[list[Any]] = []

    async def fake_serve(path: Path, extra_tools: list[Any]) -> int:
        calls.append(extra_tools)
        return 0

    monkeypatch.setattr(acp_server, "serve", fake_serve)

    code = cli.main(["--acp", "--path", str(tmp_path)])

    assert code == 0
    assert calls == [[tool]]


def test_acp_reports_mcp_setup_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")

    def broken(path: Path):
        raise RuntimeError("MCP 配置坏了")

    monkeypatch.setattr(cli, "load_mcp_tools", broken)

    code = cli.main(["--acp", "--path", str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "MCP 配置坏了" in captured.err


def test_acp_error_maps_to_exit_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")

    async def fake_serve(path: Path, extra_tools: list[Any]) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(acp_server, "serve", fake_serve)

    code = cli.main(["--acp", "--path", str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "boom" in captured.err



