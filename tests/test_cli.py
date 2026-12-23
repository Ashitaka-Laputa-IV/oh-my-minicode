import io
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from oh_my_minicode import __version__, acp_server, cli
from oh_my_minicode.agent import (
    ApprovalAborted,
    InterruptionRecoveryError,
    InvalidApprovalRequestError,
    NoFinalAnswerError,
)
from oh_my_minicode.config import (
    DEFAULT_API_KEY_ENV,
    DEFAULT_MODEL,
    DEFAULT_RECURSION_LIMIT,
    ENV_API_KEY_ENV,
    ENV_MODEL,
    ENV_RECURSION_LIMIT,
    ENV_REQUEST_TIMEOUT,
    Settings,
)
from oh_my_minicode.permission import PermissionMode


def _install_stubs(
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
        can_approve: bool = False,
    ):
        recorded["agent_path"] = path
        recorded["checkpointer"] = checkpointer
        recorded["extra_tools"] = extra_tools
        recorded["permission"] = permission
        recorded["interaction"] = interaction
        recorded["can_approve"] = can_approve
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
    assert recorded["redactions"] == ("dummy",)
    assert recorded["decide"] is None
    assert recorded["show_actions"] is False
    assert recorded["permission"] is PermissionMode.STANDARD
    assert recorded["interaction"] == "oneshot"
    assert recorded["can_approve"] is False
    assert recorded["console"] is not None
    assert recorded["checkpointer"] is recorded["saver"]
    assert recorded["checkpointer_session"] == "custom"
    assert recorded["instrument"] == ["omn:custom"]
    assert recorded["export"] == [("handle", tmp_path.resolve())]
    assert recorded["settings"] == Settings(
        model=DEFAULT_MODEL,
        api_key_env=DEFAULT_API_KEY_ENV,
        request_timeout=None,
        recursion_limit=DEFAULT_RECURSION_LIMIT,
    )


def test_settings_override_model_timeout_and_recursion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    recorded = _install_stubs(monkeypatch)
    monkeypatch.setenv(ENV_MODEL, "opencode_go/custom-model")
    monkeypatch.setenv(ENV_REQUEST_TIMEOUT, "12.5")
    monkeypatch.setenv(ENV_RECURSION_LIMIT, "250")

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    assert code == 0
    assert recorded["settings"] == Settings(
        model="opencode_go/custom-model",
        api_key_env=DEFAULT_API_KEY_ENV,
        request_timeout=12.5,
        recursion_limit=250,
    )
    assert recorded["config"]["recursion_limit"] == 250


def test_custom_api_key_env_reads_and_redacts_value(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    recorded = _install_stubs(monkeypatch)
    monkeypatch.delenv("OPENCODE_GO_API_KEY")
    monkeypatch.setenv(ENV_API_KEY_ENV, "CUSTOM_OMN_KEY")
    monkeypatch.setenv("CUSTOM_OMN_KEY", "custom-secret")

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    assert code == 0
    assert recorded["api_key"] == "custom-secret"
    assert recorded["redactions"] == ("custom-secret",)


def test_missing_custom_api_key_names_the_variable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    _install_stubs(monkeypatch)
    monkeypatch.delenv("OPENCODE_GO_API_KEY")
    monkeypatch.setenv(ENV_API_KEY_ENV, "CUSTOM_OMN_KEY")
    monkeypatch.delenv("CUSTOM_OMN_KEY", raising=False)

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 2
    assert "CUSTOM_OMN_KEY" in captured.err
    assert "OPENCODE_GO_API_KEY" not in captured.err


@pytest.mark.parametrize(
    ("variable", "value", "message"),
    [
        (ENV_REQUEST_TIMEOUT, "abc", "OMN_REQUEST_TIMEOUT"),
        (ENV_REQUEST_TIMEOUT, "0", "OMN_REQUEST_TIMEOUT"),
        (ENV_REQUEST_TIMEOUT, "-3", "OMN_REQUEST_TIMEOUT"),
        (ENV_RECURSION_LIMIT, "abc", "OMN_RECURSION_LIMIT"),
        (ENV_RECURSION_LIMIT, "0", "OMN_RECURSION_LIMIT"),
        (ENV_RECURSION_LIMIT, "-3", "OMN_RECURSION_LIMIT"),
    ],
)
def test_invalid_settings_exit_two_before_run(
    variable: str,
    value: str,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    recorded = _install_stubs(monkeypatch)
    monkeypatch.setenv(variable, value)

    code = cli.main(["--path", str(tmp_path), "--task", "hello", "--trace"])

    captured = capsys.readouterr()
    assert code == 2
    assert message in captured.err
    assert "api_key" not in recorded
    assert "agent_path" not in recorded
    assert "instrument" not in recorded


def test_help_ignores_invalid_settings(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    monkeypatch.setenv(ENV_REQUEST_TIMEOUT, "not-a-number")
    monkeypatch.setenv(ENV_RECURSION_LIMIT, "0")

    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])

    assert exc.value.code == 0
    assert "--task" in capsys.readouterr().out


def test_version_prints_package_version(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    monkeypatch.setenv(ENV_REQUEST_TIMEOUT, "not-a-number")
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)

    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])

    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"omn {__version__}"


def test_package_version_falls_back_to_source(monkeypatch: pytest.MonkeyPatch):
    def missing(name: str):
        raise cli.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(cli.metadata, "version", missing)

    assert cli._package_version() == __version__


def test_help_uses_configured_api_key_env(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    monkeypatch.setenv(ENV_API_KEY_ENV, "CUSTOM_OMN_KEY")

    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])

    text = capsys.readouterr().out
    assert exc.value.code == 0
    assert "CUSTOM_OMN_KEY" in text
    assert ENV_API_KEY_ENV in text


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
    for expected in (
        "--task",
        "-i",
        "--acp",
        "--path",
        "--session",
        "--trace",
        "--permission",
        "OPENCODE_GO_API_KEY",
        ".omn/",
        "shell",
        "审批",
    ):
        assert expected in text
    assert "--yes" not in text
    assert "策略" not in text


def test_yes_flag_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _install_stubs(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cli.main(["--path", str(tmp_path), "--yes", "--task", "hello"])

    assert exc.value.code == 2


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
    decider = cli._make_decider(False, console)
    assert decider is None


@pytest.mark.parametrize("answer", ["y\n", "yes\n", "Y\n", " yes \n"])
def test_tty_decider_accepts_yes(
    answer: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    monkeypatch.setattr(cli.sys, "stdin", FakeInput(answer))
    decider = cli._make_decider(True, cli._make_console(sys.stderr))
    assert decider is not None

    assert decider({"name": "execute", "args": {}}) is True
    captured = capsys.readouterr()
    assert "批准执行？[y/N]" in captured.err


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (" 请先给出方案，不要修改文件 \n", "请先给出方案，不要修改文件"),
        ("all\n", "all"),
        ("是\n", "是"),
    ],
)
def test_tty_decider_treats_other_text_as_rejection_reason(
    answer: str,
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(cli.sys, "stdin", FakeInput(answer))
    decider = cli._make_decider(True, cli._make_console(sys.stderr))
    assert decider is not None

    assert decider({"name": "execute", "args": {}}) == reason


@pytest.mark.parametrize("answer", ["\n", " \n", "n\n", "N\n", "no\n", "NO\n"])
def test_tty_decider_rejects_without_reason(
    answer: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(cli.sys, "stdin", FakeInput(answer))
    decider = cli._make_decider(True, cli._make_console(sys.stderr))
    assert decider is not None

    assert decider({"name": "execute", "args": {}}) is False


def test_tty_decider_aborts_on_eof(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli.sys, "stdin", FakeInput(""))
    decider = cli._make_decider(True, cli._make_console(sys.stderr))
    assert decider is not None

    with pytest.raises(ApprovalAborted):
        decider({"name": "execute", "args": {}})


def test_tty_decider_aborts_on_ctrl_c(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli.sys, "stdin", FakeInput(error=KeyboardInterrupt()))
    decider = cli._make_decider(True, cli._make_console(sys.stderr))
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
    assert "--yes" not in captured.err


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
    assert recorded["interaction"] == "oneshot"
    assert recorded["can_approve"] is True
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


def test_repl_interrupt_preserves_history_and_continues(
    monkeypatch: pytest.MonkeyPatch,
):
    _feed_inputs(monkeypatch, "hello", "/exit")
    resets: list[str] = []
    output, error, _, err_buffer = _repl_consoles()

    def run_turn(task: str) -> str:
        raise KeyboardInterrupt

    code = cli._repl(run_turn, lambda: resets.append("reset"), output, error)

    assert code == 0
    assert resets == []
    assert "已中断" in err_buffer.getvalue()
    assert "历史已保留" in err_buffer.getvalue()
    assert "输入新指令可转向" in err_buffer.getvalue()


def test_repl_unrecoverable_interrupt_resets_and_continues(
    monkeypatch: pytest.MonkeyPatch,
):
    _feed_inputs(monkeypatch, "hello", "/exit")
    resets: list[str] = []
    output, error, _, err_buffer = _repl_consoles()

    def run_turn(task: str) -> str:
        raise InterruptionRecoveryError("cannot preserve")

    code = cli._repl(run_turn, lambda: resets.append("reset"), output, error)

    assert code == 0
    assert resets == ["reset"]
    assert "中断状态无法恢复" in err_buffer.getvalue()
    assert "当前会话历史已重置" in err_buffer.getvalue()


def test_repl_interrupt_reports_when_reset_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    _feed_inputs(monkeypatch, "hello", "/exit")
    output, error, _, err_buffer = _repl_consoles()

    def run_turn(task: str) -> str:
        raise InterruptionRecoveryError("cannot preserve")

    def reset() -> None:
        raise RuntimeError("locked")

    code = cli._repl(run_turn, reset, output, error)

    assert code == 0
    assert "cannot preserve" in err_buffer.getvalue()
    assert "当前会话历史已重置" not in err_buffer.getvalue()
    assert "重置会话失败" in err_buffer.getvalue()


def test_repl_approval_abort_preserves_history(
    monkeypatch: pytest.MonkeyPatch,
):
    _feed_inputs(monkeypatch, "hello", "/exit")
    resets: list[str] = []
    output, error, _, err_buffer = _repl_consoles()

    def run_turn(task: str) -> str:
        raise ApprovalAborted("approval aborted")

    code = cli._repl(run_turn, lambda: resets.append("reset"), output, error)

    assert code == 0
    assert resets == []
    assert "approval aborted" in err_buffer.getvalue()
    assert "历史已保留" in err_buffer.getvalue()


def test_repl_invalid_approval_resets_and_continues(
    monkeypatch: pytest.MonkeyPatch,
):
    _feed_inputs(monkeypatch, "hello", "/exit")
    resets: list[str] = []
    output, error, _, err_buffer = _repl_consoles()

    def run_turn(task: str) -> str:
        raise InvalidApprovalRequestError("bad payload")

    code = cli._repl(run_turn, lambda: resets.append("reset"), output, error)

    assert code == 0
    assert resets == ["reset"]
    assert "bad payload" in err_buffer.getvalue()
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
    assert recorded["interaction"] == "repl"
    assert recorded["can_approve"] is True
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


def test_main_read_only_skips_mcp_and_wires_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    recorded = _install_stubs(monkeypatch)

    code = cli.main(
        [
            "--path",
            str(tmp_path),
            "--task",
            "review",
            "--permission",
            "read-only",
        ]
    )

    assert code == 0
    assert recorded["permission"] is PermissionMode.READ_ONLY
    assert recorded["extra_tools"] == []
    assert "mcp_path" not in recorded


def test_main_trusted_auto_wires_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    recorded = _install_stubs(monkeypatch)

    code = cli.main(
        [
            "--path",
            str(tmp_path),
            "--task",
            "change",
            "--permission",
            "trusted-auto",
        ]
    )

    assert code == 0
    assert recorded["permission"] is PermissionMode.TRUSTED_AUTO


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


def test_acp_rejects_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")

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
    calls: list[tuple[Path, str, list[Any]]] = []

    async def fake_serve(
        path: Path,
        api_key: str,
        extra_tools: list[Any],
        *,
        settings: Any = None,
        permission: PermissionMode = PermissionMode.STANDARD,
    ) -> int:
        calls.append((path, api_key, extra_tools))
        return 0

    monkeypatch.setattr(acp_server, "serve", fake_serve)

    code = cli.main(["--acp", "--path", str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 0
    assert calls == [(tmp_path.resolve(), "dummy", [])]
    assert captured.out == ""
    assert "非交互环境" not in captured.err


def test_acp_read_only_skips_mcp_and_wires_serve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    monkeypatch.setattr(
        cli,
        "load_mcp_tools",
        lambda _path: pytest.fail("read-only must not connect MCP servers"),
    )
    seen: list[PermissionMode] = []

    async def fake_serve(
        path: Path,
        api_key: str,
        extra_tools: list[Any],
        *,
        settings: Any = None,
        permission: PermissionMode = PermissionMode.STANDARD,
    ) -> int:
        seen.append(permission)
        return 0

    monkeypatch.setattr(acp_server, "serve", fake_serve)

    code = cli.main(
        ["--acp", "--path", str(tmp_path), "--permission", "read-only"]
    )

    assert code == 0
    assert seen == [PermissionMode.READ_ONLY]


def test_acp_passes_mcp_tools_to_serve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    tool = object()
    monkeypatch.setattr(cli, "load_mcp_tools", lambda _path: [tool])
    calls: list[list[Any]] = []

    async def fake_serve(
        path: Path,
        api_key: str,
        extra_tools: list[Any],
        *,
        settings: Any = None,
        permission: PermissionMode = PermissionMode.STANDARD,
    ) -> int:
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

    async def fake_serve(
        path: Path,
        api_key: str,
        extra_tools: list[Any],
        *,
        settings: Any = None,
        permission: PermissionMode = PermissionMode.STANDARD,
    ) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(acp_server, "serve", fake_serve)

    code = cli.main(["--acp", "--path", str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "boom" in captured.err



