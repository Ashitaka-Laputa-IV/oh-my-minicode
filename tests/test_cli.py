import io
from pathlib import Path

import pytest
from cli_fakes import FakeRuntime, make_runtime, run_cli
from rich.console import Console

from oh_my_minicode import __version__, cli
from oh_my_minicode.approval import ApprovalAborted, NoFinalAnswerError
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
from oh_my_minicode.render import print_final


def test_main_writes_progress_and_final(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    runtime = make_runtime(monkeypatch)

    code = run_cli(runtime, ["--path", str(tmp_path), "--session", "s", "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 0
    assert "tool: execute finished" in captured.out
    assert "final" in captured.out


def test_print_final_renders_markdown_on_terminal():
    buffer = io.StringIO()
    console = Console(file=buffer, force_terminal=True, width=80)

    print_final("# Head", console)

    assert "Head" in buffer.getvalue()
    assert "# Head" not in buffer.getvalue()


def test_print_final_writes_raw_text_when_redirected():
    buffer = io.StringIO()
    console = cli.make_console(buffer)
    text = ("x" * 200) + "\t:rocket:"

    print_final(text, console)

    assert buffer.getvalue() == text + "\n"


def test_print_final_escapes_terminal_control_characters():
    buffer = io.StringIO()
    console = Console(file=buffer, force_terminal=True, width=80)

    print_final("hello\x1b[2Jworld\rnext", console)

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
    console = cli.make_console(buffer)

    assert console.is_terminal is False
    console.print("[red]x[/]", highlight=False)
    assert "\x1b[" not in buffer.getvalue()


def test_main_passes_path_session_and_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runtime = make_runtime(monkeypatch)

    code = run_cli(runtime, 
        ["--path", str(tmp_path), "--session", "custom", "--task", "hello"]
    )

    assert code == 0
    assert runtime["path"] == tmp_path.resolve()
    assert runtime["session"] == "custom"
    assert runtime["task"] == "hello"
    assert runtime["config"] == {
        "configurable": {"thread_id": "custom"},
        "recursion_limit": 100,
    }
    assert runtime["redactions"] == ("dummy",)
    assert runtime["decide"] is None
    assert runtime["show_actions"] is False
    assert runtime["permission"] is PermissionMode.STANDARD
    assert runtime["interaction"] == "oneshot"
    assert runtime["console"] is not None
    assert runtime["checkpointer"] is runtime["saver"]
    assert runtime["checkpointer_session"] == "custom"
    assert runtime["settings"] == Settings(
        model=DEFAULT_MODEL,
        api_key_env=DEFAULT_API_KEY_ENV,
        request_timeout=None,
        recursion_limit=DEFAULT_RECURSION_LIMIT,
    )


def test_settings_override_model_timeout_and_recursion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    runtime = make_runtime(monkeypatch)
    monkeypatch.setenv(ENV_MODEL, "opencode_go/custom-model")
    monkeypatch.setenv(ENV_REQUEST_TIMEOUT, "12.5")
    monkeypatch.setenv(ENV_RECURSION_LIMIT, "250")

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    assert code == 0
    assert runtime["settings"] == Settings(
        model="opencode_go/custom-model",
        api_key_env=DEFAULT_API_KEY_ENV,
        request_timeout=12.5,
        recursion_limit=250,
    )
    assert runtime["config"]["recursion_limit"] == 250


def test_custom_api_key_env_reads_and_redacts_value(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    runtime = make_runtime(monkeypatch)
    monkeypatch.delenv("OPENCODE_GO_API_KEY")
    monkeypatch.setenv(ENV_API_KEY_ENV, "CUSTOM_OMN_KEY")
    monkeypatch.setenv("CUSTOM_OMN_KEY", "custom-secret")

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    assert code == 0
    assert runtime["api_key"] == "custom-secret"
    assert runtime["redactions"] == ("custom-secret",)


def test_missing_custom_api_key_names_the_variable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    runtime = make_runtime(monkeypatch)
    monkeypatch.delenv("OPENCODE_GO_API_KEY")
    monkeypatch.setenv(ENV_API_KEY_ENV, "CUSTOM_OMN_KEY")
    monkeypatch.delenv("CUSTOM_OMN_KEY", raising=False)

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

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
    runtime = make_runtime(monkeypatch)
    monkeypatch.setenv(variable, value)

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 2
    assert message in captured.err
    assert "api_key" not in runtime
    assert "agent_path" not in runtime


def test_help_ignores_invalid_settings(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    runtime = FakeRuntime()

    monkeypatch.setenv(ENV_REQUEST_TIMEOUT, "not-a-number")
    monkeypatch.setenv(ENV_RECURSION_LIMIT, "0")

    with pytest.raises(SystemExit) as exc:
        run_cli(runtime, ["--help"])

    assert exc.value.code == 0
    assert "--task" in capsys.readouterr().out


def test_version_prints_package_version(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    runtime = FakeRuntime()

    monkeypatch.setenv(ENV_REQUEST_TIMEOUT, "not-a-number")
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)

    with pytest.raises(SystemExit) as exc:
        run_cli(runtime, ["--version"])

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
    runtime = FakeRuntime()

    monkeypatch.setenv(ENV_API_KEY_ENV, "CUSTOM_OMN_KEY")

    with pytest.raises(SystemExit) as exc:
        run_cli(runtime, ["--help"])

    text = capsys.readouterr().out
    assert exc.value.code == 0
    assert "CUSTOM_OMN_KEY" in text
    assert ENV_API_KEY_ENV in text








def test_missing_task_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    runtime = make_runtime(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        run_cli(runtime, ["--path", str(tmp_path)])

    assert exc.value.code == 2


def test_missing_api_key_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    runtime = make_runtime(monkeypatch)
    monkeypatch.delenv("OPENCODE_GO_API_KEY")

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "OPENCODE_GO_API_KEY" in captured.err


def test_relative_path_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    runtime = make_runtime(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        run_cli(runtime, ["--path", ".", "--task", "hello"])

    assert exc.value.code == 2
    assert "absolute" in capsys.readouterr().err.lower()


def test_missing_directory_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runtime = make_runtime(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        run_cli(runtime, ["--path", str(tmp_path / "missing"), "--task", "hello"])

    assert exc.value.code == 2


def test_help_lists_contract(monkeypatch: pytest.MonkeyPatch, capsys):
    runtime = make_runtime(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        run_cli(runtime, ["--help"])

    text = capsys.readouterr().out
    assert exc.value.code == 0
    for expected in (
        "--task",
        "-i",
        "--path",
        "--session",
        "--permission",
        "OPENCODE_GO_API_KEY",
        ".omn/",
        "shell",
        "审批",
    ):
        assert expected in text
    assert "--yes" not in text
    assert "--acp" not in text
    assert "策略" not in text


def test_yes_flag_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runtime = make_runtime(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        run_cli(runtime, ["--path", str(tmp_path), "--yes", "--task", "hello"])

    assert exc.value.code == 2


def test_acp_flag_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runtime = make_runtime(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        run_cli(runtime, ["--path", str(tmp_path), "--acp"])

    assert exc.value.code == 2


def test_agent_error_exits_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    runtime = make_runtime(monkeypatch, error=RuntimeError("boom"))

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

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
    runtime = make_runtime(monkeypatch, error=RuntimeError(message))

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    err = capsys.readouterr().err
    assert code == 1
    assert f"error: {message}" in err


def test_missing_final_answer_exits_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    runtime = make_runtime(monkeypatch, error=NoFinalAnswerError("agent produced no final answer"))

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "final answer" in captured.err.lower()


def test_default_path_and_session(monkeypatch: pytest.MonkeyPatch):
    runtime = make_runtime(monkeypatch)

    code = run_cli(runtime, ["--task", "hello"])

    assert code == 0
    assert runtime["path"] == Path.cwd().resolve()
    assert runtime["session"] == "default"
    assert runtime["checkpointer_session"] == "default"


def test_approval_abort_exits_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    runtime = make_runtime(monkeypatch, error=ApprovalAborted("approval aborted"))

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "approval aborted" in captured.err


def test_non_tty_prints_startup_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    runtime = make_runtime(monkeypatch, interactive=False)

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 0
    assert "非交互环境" in captured.err
    assert "--yes" not in captured.err


def test_keyboard_interrupt_exits_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    runtime = make_runtime(monkeypatch, error=KeyboardInterrupt())

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "interrupted" in captured.err


def test_main_passes_mcp_tools_to_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    runtime = make_runtime(monkeypatch)
    runtime["mcp_tools"] = ["mcp-tool"]

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    assert code == 0
    assert runtime["mcp_path"] == tmp_path.resolve()
    assert runtime["extra_tools"] == ["mcp-tool"]


def test_main_read_only_skips_mcp_and_wires_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    runtime = make_runtime(monkeypatch)

    code = run_cli(runtime, 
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
    assert runtime["permission"] is PermissionMode.READ_ONLY
    assert runtime["extra_tools"] == []
    assert "mcp_path" not in runtime


def test_main_trusted_auto_wires_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    runtime = make_runtime(monkeypatch)

    code = run_cli(runtime, 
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
    assert runtime["permission"] is PermissionMode.TRUSTED_AUTO


def test_main_reports_mcp_setup_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    runtime = make_runtime(monkeypatch)

    def broken(path: Path):
        raise RuntimeError("MCP 配置坏了")

    monkeypatch.setattr(runtime, "load_mcp_tools", broken)

    code = run_cli(runtime, ["--path", str(tmp_path), "--task", "hello"])

    assert code == 2
    assert "MCP 配置坏了" in capsys.readouterr().err


def test_help_mentions_mcp_config(monkeypatch: pytest.MonkeyPatch, capsys):
    runtime = make_runtime(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        run_cli(runtime, ["--help"])

    assert exc.value.code == 0
    assert ".omn/mcp.json" in capsys.readouterr().out
