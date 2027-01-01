import io
import sys
from pathlib import Path

import pytest
from cli_fakes import install_stubs
from rich.console import Console

from oh_my_minicode import cli, repl
from oh_my_minicode.approval import (
    ApprovalAborted,
    InterruptionRecoveryError,
    InvalidApprovalRequestError,
)
from oh_my_minicode.render import make_console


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
    monkeypatch.setattr(repl.sys, "stdin", FakeTtyStream(True))
    monkeypatch.setattr(repl.sys, "stderr", FakeTtyStream(False))
    assert repl.is_interactive() is False

    monkeypatch.setattr(repl.sys, "stderr", FakeTtyStream(True))
    assert repl.is_interactive() is True


def test_non_tty_has_no_decider(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(repl.sys, "stdin", FakeInput())
    console = make_console(io.StringIO())
    decider = repl.make_decider(False, console)
    assert decider is None


@pytest.mark.parametrize("answer", ["y\n", "yes\n", "Y\n", " yes \n"])
def test_tty_decider_accepts_yes(
    answer: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    monkeypatch.setattr(repl.sys, "stdin", FakeInput(answer))
    decider = repl.make_decider(True, make_console(sys.stderr))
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
    monkeypatch.setattr(repl.sys, "stdin", FakeInput(answer))
    decider = repl.make_decider(True, make_console(sys.stderr))
    assert decider is not None

    assert decider({"name": "execute", "args": {}}) == reason


@pytest.mark.parametrize("answer", ["\n", " \n", "n\n", "N\n", "no\n", "NO\n"])
def test_tty_decider_rejects_without_reason(
    answer: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(repl.sys, "stdin", FakeInput(answer))
    decider = repl.make_decider(True, make_console(sys.stderr))
    assert decider is not None

    assert decider({"name": "execute", "args": {}}) is False


def test_tty_decider_aborts_on_eof(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(repl.sys, "stdin", FakeInput(""))
    decider = repl.make_decider(True, make_console(sys.stderr))
    assert decider is not None

    with pytest.raises(ApprovalAborted):
        decider({"name": "execute", "args": {}})


def test_tty_decider_aborts_on_ctrl_c(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(repl.sys, "stdin", FakeInput(error=KeyboardInterrupt()))
    decider = repl.make_decider(True, make_console(sys.stderr))
    assert decider is not None

    with pytest.raises(ApprovalAborted):
        decider({"name": "execute", "args": {}})


def test_interactive_main_wires_decider_and_actions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    recorded = install_stubs(monkeypatch, interactive=True)
    monkeypatch.setattr(repl.sys, "stdin", FakeInput("y\n"))

    code = cli.main(["--path", str(tmp_path), "--task", "hello"])

    decide = recorded["decide"]
    assert code == 0
    assert callable(decide)
    assert decide({"name": "execute", "args": {}}) is True
    assert recorded["show_actions"] is True
    assert recorded["interaction"] == "oneshot"
    captured = capsys.readouterr()
    assert "final" in captured.out
    assert "批准执行？[y/N]" in captured.err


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
        make_console(out_buffer),
        make_console(err_buffer),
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

    code = repl.run_repl(run_turn, lambda: resets.append("reset"), output, error)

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

    code = repl.run_repl(lambda task: "answer", lambda: None, output, error)

    assert code == 0


def test_repl_eof_returns_zero(monkeypatch: pytest.MonkeyPatch):
    _feed_inputs(monkeypatch)
    output, error, _, _ = _repl_consoles()

    code = repl.run_repl(lambda task: "answer", lambda: None, output, error)

    assert code == 0


def test_repl_ctrl_c_at_prompt_returns_zero(monkeypatch: pytest.MonkeyPatch):
    def raise_interrupt(self: Console, prompt: str = "", **kwargs: object) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(Console, "input", raise_interrupt)
    output, error, _, _ = _repl_consoles()

    code = repl.run_repl(lambda task: "answer", lambda: None, output, error)

    assert code == 0


def test_repl_reset_failure_is_reported(monkeypatch: pytest.MonkeyPatch):
    _feed_inputs(monkeypatch, "/reset", "/exit")
    output, error, out_buffer, err_buffer = _repl_consoles()

    def reset() -> None:
        raise RuntimeError("locked")

    code = repl.run_repl(lambda task: "answer", reset, output, error)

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

    code = repl.run_repl(run_turn, lambda: resets.append("reset"), output, error)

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

    code = repl.run_repl(run_turn, lambda: resets.append("reset"), output, error)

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

    code = repl.run_repl(run_turn, reset, output, error)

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

    code = repl.run_repl(run_turn, lambda: resets.append("reset"), output, error)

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

    code = repl.run_repl(run_turn, lambda: resets.append("reset"), output, error)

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

    code = repl.run_repl(run_turn, lambda: resets.append("reset"), output, error)

    assert code == 0
    assert resets == []
    assert "boom" in err_buffer.getvalue()
    assert "本轮失败" in err_buffer.getvalue()


def test_interactive_flag_requires_tty(monkeypatch: pytest.MonkeyPatch):
    install_stubs(monkeypatch, interactive=False)

    with pytest.raises(SystemExit) as exc:
        cli.main(["-i"])

    assert exc.value.code == 2


def test_interactive_flag_rejects_task(monkeypatch: pytest.MonkeyPatch):
    install_stubs(monkeypatch, interactive=True)

    with pytest.raises(SystemExit) as exc:
        cli.main(["-i", "--task", "hello"])

    assert exc.value.code == 2


def test_interactive_main_runs_repl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
):
    recorded = install_stubs(monkeypatch, interactive=True)
    _feed_inputs(monkeypatch, "hello", "/reset", "/exit")

    code = cli.main(["--path", str(tmp_path), "--session", "s", "-i"])

    assert code == 0
    assert recorded["task"] == "hello"
    assert recorded["deleted_thread"] == "s"
    assert recorded["show_actions"] is True
    assert recorded["interaction"] == "repl"
    assert "final" in capsys.readouterr().out


def test_interactive_trace_exports_at_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    recorded = install_stubs(monkeypatch, interactive=True)
    _feed_inputs(monkeypatch, "/exit")

    code = cli.main(["--path", str(tmp_path), "--session", "s", "-i", "--trace"])

    assert code == 0
    assert recorded["instrument"] == ["omn:s"]
    assert recorded["export"] == [("handle", tmp_path.resolve())]
