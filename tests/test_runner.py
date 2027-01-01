import io
from pathlib import Path
from typing import Any

import pytest
from agent_fakes import FakeModel, _final, _run, _tool_call, run_with_stdout
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatResult

from oh_my_minicode.agent import build_agent
from oh_my_minicode.approval import (
    INTERRUPTION_MESSAGE,
    ApprovalAborted,
    InterruptionRecoveryError,
    NoFinalAnswerError,
)
from oh_my_minicode.permission import PermissionMode
from oh_my_minicode.runner import run
from oh_my_minicode.session import build_checkpointer


def test_run_reports_progress_and_final_answer(capsys):
    class FakeAgent:
        def stream(self, *args: Any, **kwargs: Any):
            yield {"model": {"messages": [_tool_call("execute", {"command": "echo hi"}, "c1")]}}
            yield {"model": None}
            yield {
                "tools": {
                    "messages": [
                        ToolMessage(content="hi\n\n[Command succeeded with exit code 0]", tool_call_id="c1", name="execute")
                    ]
                }
            }
            yield {"model": {"messages": [_final("final answer")]}}

    out = io.StringIO()
    final = run_with_stdout(FakeAgent(), "do it", {"configurable": {"thread_id": "s"}}, out)

    assert final == "final answer"
    assert "-> execute" in out.getvalue()
    assert "<- execute" in out.getvalue()
    assert "tool: execute" not in out.getvalue()
    assert "final answer" not in out.getvalue()
    assert capsys.readouterr().out == ""


def test_progress_uses_arrow_lines_and_preserves_literal_text(tmp_path: Path):
    (tmp_path / "probe.txt").write_text("[red]x[/red] :rocket:", encoding="utf-8")
    fake = FakeModel(
        responses=[
            _tool_call("read_file", {"file_path": "/probe.txt"}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)

    _, progress = _run(agent, "read")

    assert "-> read_file" in progress
    assert "<- read_file" in progress
    assert "tool: read_file" not in progress
    assert "[red]x[/red]" in progress
    assert ":rocket:" in progress


def test_progress_escapes_terminal_control_characters(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call("execute", {"command": "echo \x1b[2J"}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)

    _, progress = _run(agent, "run")

    assert "\x1b" not in progress
    assert "\\x1b" in progress


def test_progress_redacts_secret_straddling_truncation():
    secret = "s" * 80
    content = "x" * 180 + secret + "tail"

    class FakeAgent:
        def stream(self, *args: Any, **kwargs: Any):
            yield {"model": {"messages": [_tool_call("read_file", {"file_path": "/big"}, "c1")]}}
            yield {
                "tools": {
                    "messages": [ToolMessage(content=content, tool_call_id="c1", name="read_file")]
                }
            }
            yield {"model": {"messages": [_final()]}}

    out = io.StringIO()
    run_with_stdout(
        FakeAgent(),
        "read",
        {"configurable": {"thread_id": "s"}},
        out,
        redactions=(secret,),
    )

    assert "<- read_file" in out.getvalue()
    assert secret not in out.getvalue()
    assert "s" * 20 not in out.getvalue()


def test_run_truncates_long_results():
    long_text = "x" * 10_000

    class FakeAgent:
        def stream(self, *args: Any, **kwargs: Any):
            yield {"model": {"messages": [_tool_call("read_file", {"file_path": "/big"}, "c1")]}}
            yield {
                "tools": {
                    "messages": [ToolMessage(content=long_text, tool_call_id="c1", name="read_file")]
                }
            }
            yield {"model": {"messages": [_final()]}}

    out = io.StringIO()
    run_with_stdout(FakeAgent(), "read", {"configurable": {"thread_id": "s"}}, out)
    assert len(out.getvalue()) < 500


def test_run_raises_when_no_final_answer():
    class FakeAgent:
        def stream(self, *args: Any, **kwargs: Any):
            yield {"model": {"messages": [_tool_call("execute", {"command": "echo hi"}, "c1")]}}
            yield {
                "tools": {
                    "messages": [
                        ToolMessage(content="hi", tool_call_id="c1", name="execute")
                    ]
                }
            }

    with pytest.raises(NoFinalAnswerError):
        run_with_stdout(FakeAgent(), "do it", {"configurable": {"thread_id": "s"}}, io.StringIO())


def test_whitespace_only_final_answer_is_an_error():
    class FakeAgent:
        def stream(self, *args: Any, **kwargs: Any):
            yield {"model": {"messages": [AIMessage(content="   \n")]}}

    with pytest.raises(NoFinalAnswerError):
        run_with_stdout(FakeAgent(), "do it", {"configurable": {"thread_id": "s"}}, io.StringIO())


def test_run_uses_last_tool_call_free_message():
    class FakeAgent:
        def stream(self, *args: Any, **kwargs: Any):
            yield {"model": {"messages": [AIMessage(content="intermediate")]}}
            yield {"model": {"messages": [_final("last")]}}

    out = io.StringIO()
    assert run_with_stdout(FakeAgent(), "do it", {"configurable": {"thread_id": "s"}}, out) == "last"


def test_progress_redacts_secrets(tmp_path: Path):
    secret = "super-secret-value"

    class FakeAgent:
        def stream(self, *args: Any, **kwargs: Any):
            yield {
                "tools": {
                    "messages": [
                        ToolMessage(content=f"echo {secret}", tool_call_id="c1", name="execute")
                    ]
                }
            }
            yield {"model": {"messages": [_final()]}}

    out = io.StringIO()
    run_with_stdout(FakeAgent(), "secret", {"configurable": {"thread_id": "s"}}, out, redactions=(secret,))

    assert secret not in out.getvalue()
    assert "[redacted]" in out.getvalue()


def test_interrupt_preserves_history_usage_and_accepts_steering(tmp_path: Path):
    billed = AIMessage(
        content="one",
        usage_metadata={"input_tokens": 2, "output_tokens": 1, "total_tokens": 3},
        response_metadata={"response_cost": 0.01},
    )

    class InterruptSecondCall(FakeModel):
        def _generate(self, messages: list[Any], **kwargs: Any) -> ChatResult:
            if self.index == 1:
                object.__setattr__(self, "index", self.index + 1)
                raise KeyboardInterrupt
            return super()._generate(messages, **kwargs)

    config = {"configurable": {"thread_id": "s"}}
    model = InterruptSecondCall(responses=[billed, _final("after")])
    with build_checkpointer(tmp_path, "s") as saver:
        agent = build_agent(model, tmp_path, checkpointer=saver)
        assert run(agent, "first", config) == "one"
        with pytest.raises(KeyboardInterrupt):
            run(agent, "interrupted", config)
        assert run(agent, "steer", config) == "after"
        messages = agent.get_state(config).values["messages"]

    billed_messages = [message for message in messages if message.content == "one"]
    assert billed_messages[0].usage_metadata["total_tokens"] == 3
    assert billed_messages[0].response_metadata["response_cost"] == 0.01
    contents = [getattr(message, "content", "") for message in messages]
    assert contents.count(INTERRUPTION_MESSAGE) == 1
    assert contents[-2:] == ["steer", "after"]
    steered_messages = model.seen_messages[-1]
    assert any(getattr(message, "content", "") == "one" for message in steered_messages)
    assert any(getattr(message, "content", "") == INTERRUPTION_MESSAGE for message in steered_messages)


def test_interrupted_approval_is_cancelled_without_losing_history(tmp_path: Path):
    config = {"configurable": {"thread_id": "s"}}
    model = FakeModel(
        responses=[
            _tool_call("execute", {"command": "echo hi"}, "c1"),
            _final("after"),
        ]
    )

    def abort(_action: Any) -> bool:
        raise ApprovalAborted("approval aborted")

    with build_checkpointer(tmp_path, "s") as saver:
        agent = build_agent(model, tmp_path, checkpointer=saver)
        with pytest.raises(ApprovalAborted, match="approval aborted"):
            run(agent, "first", config, decide=abort)
        assert run(agent, "steer", config) == "after"
        messages = agent.get_state(config).values["messages"]

    contents = [getattr(message, "content", "") for message in messages]
    assert INTERRUPTION_MESSAGE in contents
    assert any("did not complete" in content for content in contents)
    steered_messages = model.seen_messages[-1]
    assert any(getattr(message, "content", "") == "first" for message in steered_messages)
    assert any(getattr(message, "content", "") == "steer" for message in steered_messages)


def test_interruption_recovery_failure_is_reported():
    class FakeAgent:
        def stream(self, *args: Any, **kwargs: Any):
            raise KeyboardInterrupt
            yield

        def update_state(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("checkpoint locked")

    with pytest.raises(InterruptionRecoveryError, match="checkpoint locked"):
        run(FakeAgent(), "task", {"configurable": {"thread_id": "s"}})
