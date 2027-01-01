import io
from typing import Any

import pytest
from agent_fakes import _final, run_with_stdout
from langgraph.types import Command, Interrupt
from rich.console import Console

from oh_my_minicode.approval import (
    USER_REJECT_MESSAGE,
    InvalidApprovalRequestError,
    build_resume,
    resume_command,
)


def test_mcp_elicitation_is_declined():
    pending = [
        Interrupt(
            value={
                "type": "mcp_elicitation",
                "tool_name": "srv_ask",
                "requests": [{"key": "k1"}, {"key": "k2"}],
            },
            id="i1",
        )
    ]
    console = Console(file=io.StringIO())

    resume = build_resume(pending, None, True, (), console)

    assert resume == {
        "i1": {
            "responses": {
                "k1": {"action": "decline"},
                "k2": {"action": "decline"},
            }
        }
    }
    assert resume_command(pending, resume).resume == resume["i1"]


def test_run_resumes_one_interrupt_with_flat_decisions():
    class FakeAgent:
        def __init__(self):
            self.inputs: list[Any] = []

        def stream(self, request: Any, config: Any, stream_mode: str):
            self.inputs.append(request)
            if len(self.inputs) == 1:
                yield {
                    "__interrupt__": (
                        Interrupt(
                            value={
                                "action_requests": [
                                    {"name": "execute", "args": {"command": "echo one"}}
                                ],
                                "review_configs": [
                                    {
                                        "action_name": "execute",
                                        "allowed_decisions": ["approve", "reject"],
                                    }
                                ],
                            },
                            id="0" * 32,
                        ),
                    )
                }
            else:
                yield {"model": {"messages": [_final("done")]}}

    agent = FakeAgent()
    final = run_with_stdout(
        agent,
        "one",
        {"configurable": {"thread_id": "s"}},
        io.StringIO(),
        decide=lambda _action: True,
    )

    assert final == "done"
    assert agent.inputs[1].resume == {"decisions": [{"type": "approve"}]}


def test_run_collects_multiple_interrupts_and_uses_id_map():
    class FakeAgent:
        def __init__(self):
            self.inputs: list[Any] = []

        def stream(self, request: Any, config: Any, stream_mode: str):
            self.inputs.append(request)
            if len(self.inputs) == 1:
                yield {
                    "__interrupt__": (
                        Interrupt(
                            value={
                                "action_requests": [
                                    {"name": "execute", "args": {"command": "echo one"}}
                                ],
                                "review_configs": [
                                    {
                                        "action_name": "execute",
                                        "allowed_decisions": ["approve", "reject"],
                                    }
                                ],
                            },
                            id="0" * 32,
                        ),
                    )
                }
                yield {
                    "__interrupt__": (
                        Interrupt(
                            value={
                                "action_requests": [
                                    {"name": "execute", "args": {"command": "echo two"}}
                                ],
                                "review_configs": [
                                    {
                                        "action_name": "execute",
                                        "allowed_decisions": ["approve", "reject"],
                                    }
                                ],
                            },
                            id="1" * 32,
                        ),
                    )
                }
            else:
                yield {"model": {"messages": [_final("done")]}}

    agent = FakeAgent()
    decisions = [True, False]
    final = run_with_stdout(
        agent,
        "two",
        {"configurable": {"thread_id": "s"}},
        io.StringIO(),
        decide=lambda _action: decisions.pop(0),
    )

    assert final == "done"
    assert isinstance(agent.inputs[1], Command)
    assert agent.inputs[1].resume == {
        "0" * 32: {"decisions": [{"type": "approve"}]},
        "1" * 32: {
            "decisions": [{"type": "reject", "message": USER_REJECT_MESSAGE}]
        },
    }


def test_run_redacts_approval_args():
    secret = "super-secret-value"

    class FakeAgent:
        def __init__(self):
            self.calls = 0

        def stream(self, request: Any, config: Any, stream_mode: str):
            self.calls += 1
            if self.calls == 1:
                yield {
                    "__interrupt__": (
                        Interrupt(
                            value={
                                "action_requests": [
                                    {
                                        "name": "execute",
                                        "args": {"command": f"echo {secret}"},
                                    }
                                ],
                                "review_configs": [
                                    {
                                        "action_name": "execute",
                                        "allowed_decisions": ["approve", "reject"],
                                    }
                                ],
                            },
                            id="0" * 32,
                        ),
                    )
                }
            else:
                yield {"model": {"messages": [_final()]}}

    out = io.StringIO()
    final = run_with_stdout(
        FakeAgent(),
        "secret",
        {"configurable": {"thread_id": "s"}},
        out,
        redactions=(secret,),
        decide=lambda _action: True,
    )

    assert final == "done"
    assert secret not in out.getvalue()
    assert "[redacted]" in out.getvalue()


def test_run_rejects_unknown_interrupt_shape():
    class FakeAgent:
        def stream(self, request: Any, config: Any, stream_mode: str):
            yield {"__interrupt__": (object(),)}

    with pytest.raises(InvalidApprovalRequestError):
        run_with_stdout(
            FakeAgent(),
            "bad",
            {"configurable": {"thread_id": "s"}},
            io.StringIO(),
            decide=lambda _action: True,
        )


def test_approval_write_failure_aborts_before_decision():
    class BrokenStream:
        def write(self, value: str) -> None:
            raise OSError("closed")

    class FakeAgent:
        def stream(self, request: Any, config: Any, stream_mode: str):
            yield {
                "__interrupt__": (
                    Interrupt(
                        value={
                            "action_requests": [
                                {"name": "execute", "args": {"command": "echo hi"}}
                            ],
                            "review_configs": [
                                {
                                    "action_name": "execute",
                                    "allowed_decisions": ["approve", "reject"],
                                }
                            ],
                        },
                        id="0" * 32,
                    ),
                )
            }

    decided: list[bool] = []

    with pytest.raises(OSError):
        run_with_stdout(
            FakeAgent(),
            "probe",
            {"configurable": {"thread_id": "s"}},
            BrokenStream(),
            decide=lambda _action: decided.append(True) or True,
        )

    assert decided == []


def test_preview_redacts_secret_before_truncating():
    secret = "super-secret-value"
    content = "x" * 1984 + secret + "tail"

    class FakeAgent:
        def __init__(self):
            self.calls = 0

        def stream(self, request: Any, config: Any, stream_mode: str):
            self.calls += 1
            if self.calls == 1:
                yield {
                    "__interrupt__": (
                        Interrupt(
                            value={
                                "action_requests": [
                                    {"name": "custom", "args": {"text": content}}
                                ],
                                "review_configs": [
                                    {
                                        "action_name": "custom",
                                        "allowed_decisions": ["approve", "reject"],
                                    }
                                ],
                            },
                            id="0" * 32,
                        ),
                    )
                }
            else:
                yield {"model": {"messages": [_final()]}}

    out = io.StringIO()
    final = run_with_stdout(
        FakeAgent(),
        "probe",
        {"configurable": {"thread_id": "s"}},
        out,
        redactions=(secret,),
        decide=lambda _action: True,
    )

    assert final == "done"
    assert "super" not in out.getvalue()
    assert "已截断" in out.getvalue()


def test_run_handles_a_second_pause():
    class FakeAgent:
        def __init__(self):
            self.calls = 0

        def stream(self, request: Any, config: Any, stream_mode: str):
            self.calls += 1
            if self.calls == 1:
                yield {
                    "__interrupt__": (
                        Interrupt(
                            value={
                                "action_requests": [
                                    {"name": "execute", "args": {"command": "echo one"}}
                                ],
                                "review_configs": [
                                    {
                                        "action_name": "execute",
                                        "allowed_decisions": ["approve", "reject"],
                                    }
                                ],
                            },
                            id="0" * 32,
                        ),
                    )
                }
            elif self.calls == 2:
                yield {
                    "__interrupt__": (
                        Interrupt(
                            value={
                                "action_requests": [
                                    {"name": "execute", "args": {"command": "echo two"}}
                                ],
                                "review_configs": [
                                    {
                                        "action_name": "execute",
                                        "allowed_decisions": ["approve", "reject"],
                                    }
                                ],
                            },
                            id="1" * 32,
                        ),
                    )
                }
            else:
                yield {"model": {"messages": [_final("done")]}}

    out = io.StringIO()
    final = run_with_stdout(
        FakeAgent(),
        "twice",
        {"configurable": {"thread_id": "s"}},
        out,
        decide=lambda _action: True,
    )

    assert final == "done"
    assert out.getvalue().count("需要批准") == 2


def test_run_rejects_missing_review_config():
    class FakeAgent:
        def stream(self, request: Any, config: Any, stream_mode: str):
            yield {
                "__interrupt__": (
                    Interrupt(
                        value={
                            "action_requests": [
                                {"name": "execute", "args": {"command": "echo hi"}}
                            ]
                        },
                        id="0" * 32,
                    ),
                )
            }

    with pytest.raises(InvalidApprovalRequestError):
        run_with_stdout(
            FakeAgent(),
            "bad",
            {"configurable": {"thread_id": "s"}},
            io.StringIO(),
            decide=lambda _action: True,
        )


def test_run_rejects_mismatched_review_config():
    class FakeAgent:
        def stream(self, request: Any, config: Any, stream_mode: str):
            yield {
                "__interrupt__": (
                    Interrupt(
                        value={
                            "action_requests": [
                                {"name": "execute", "args": {"command": "echo hi"}}
                            ],
                            "review_configs": [
                                {
                                    "action_name": "write_file",
                                    "allowed_decisions": ["approve", "reject"],
                                }
                            ],
                        },
                        id="0" * 32,
                    ),
                )
            }

    with pytest.raises(InvalidApprovalRequestError):
        run_with_stdout(
            FakeAgent(),
            "bad",
            {"configurable": {"thread_id": "s"}},
            io.StringIO(),
            decide=lambda _action: True,
        )


def test_run_rejects_invalid_decision():
    class FakeAgent:
        def stream(self, request: Any, config: Any, stream_mode: str):
            yield {
                "__interrupt__": (
                    Interrupt(
                        value={
                            "action_requests": [
                                {"name": "execute", "args": {"command": "echo hi"}}
                            ],
                            "review_configs": [
                                {
                                    "action_name": "execute",
                                    "allowed_decisions": ["approve", "reject"],
                                }
                            ],
                        },
                        id="0" * 32,
                    ),
                )
            }

    with pytest.raises(InvalidApprovalRequestError):
        run_with_stdout(
            FakeAgent(),
            "bad",
            {"configurable": {"thread_id": "s"}},
            io.StringIO(),
            decide=lambda _action: None,  # type: ignore[return-value]
        )


def test_run_rejects_empty_actions():
    class FakeAgent:
        def stream(self, request: Any, config: Any, stream_mode: str):
            yield {
                "__interrupt__": (
                    Interrupt(
                        value={"action_requests": [], "review_configs": []},
                        id="0" * 32,
                    ),
                )
            }

    with pytest.raises(InvalidApprovalRequestError):
        run_with_stdout(
            FakeAgent(),
            "bad",
            {"configurable": {"thread_id": "s"}},
            io.StringIO(),
            decide=lambda _action: True,
        )
