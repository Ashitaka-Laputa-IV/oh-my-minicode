import io
import json
from pathlib import Path
from typing import Any

import pytest
from agent_fakes import FakeModel, _final, _run, _tool_call, run_with_stdout
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, Interrupt, interrupt
from rich.console import Console

from oh_my_minicode import mcp
from oh_my_minicode.agent import build_agent
from oh_my_minicode.approval import (
    AUTO_REJECT_MESSAGE,
    USER_REJECT_MESSAGE,
    ApprovalAborted,
    InvalidApprovalRequestError,
    _build_resume,
    _resume_command,
)
from oh_my_minicode.constants import GATED_TOOLS
from oh_my_minicode.mcp import load_mcp_tools
from oh_my_minicode.permission import PermissionMode
from oh_my_minicode.session import build_checkpointer


def test_build_agent_gates_side_effect_tools(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())

    assert "HumanInTheLoopMiddleware.after_model" in agent.get_graph().nodes
    assert set(GATED_TOOLS) == {"execute", "write_file", "edit_file", "delete"}


def test_mcp_tool_pauses_for_approval(tmp_path: Path):
    def echo(text: str = "") -> str:
        return f"echo:{text}"

    tool = StructuredTool.from_function(echo, name="srv_echo", description="echo")
    fake = FakeModel(responses=[_tool_call("srv_echo", {"text": "hi"}, "c1"), _final()])
    agent = build_agent(
        fake,
        tmp_path,
        checkpointer=InMemorySaver(),
        extra_tools=[tool],
    )
    seen: list[str] = []

    def decide(action: dict[str, Any]) -> bool:
        seen.append(action["name"])
        return False

    final, _ = _run(agent, "probe", decide=decide)

    assert final == "done"
    assert seen == ["srv_echo"]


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

    resume = _build_resume(pending, None, True, (), console)

    assert resume == {
        "i1": {
            "responses": {
                "k1": {"action": "decline"},
                "k2": {"action": "decline"},
            }
        }
    }
    assert _resume_command(pending, resume).resume == resume["i1"]


def test_mcp_elicitation_is_declined_through_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    async def ask(text: str = ""):
        answer = interrupt(
            {
                "type": "mcp_elicitation",
                "tool_name": "srv_ask",
                "requests": [{"key": "k1"}],
            }
        )
        return f"resumed:{answer}"

    tool = StructuredTool.from_function(coroutine=ask, name="ask", description="ask")

    class FakeAdapter:
        def __init__(self, config: dict[str, Any]):
            pass

        async def list_tools(self):
            return [tool]

    config = tmp_path / ".omn" / "mcp.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"mcpServers": {"srv": {"url": "http://x"}}}))
    monkeypatch.setattr(mcp, "_adapter", FakeAdapter)
    fake = FakeModel(responses=[_tool_call("srv_ask", {}, "c1"), _final()])
    agent = build_agent(
        fake,
        tmp_path,
        checkpointer=InMemorySaver(),
        permission=PermissionMode.TRUSTED_AUTO,
        extra_tools=load_mcp_tools(tmp_path),
    )

    final, _ = _run(agent, "ask")

    assert final == "done"
    tool_messages = [
        message
        for message in fake.seen_messages[-1]
        if getattr(message, "type", None) == "tool"
        and getattr(message, "name", None) == "srv_ask"
    ]
    assert tool_messages
    assert "decline" in str(tool_messages[-1].content)


def test_build_agent_requires_checkpointer_when_gate_is_on(tmp_path: Path):
    fake = FakeModel(responses=[_final()])

    with pytest.raises(ValueError, match="checkpointer"):
        build_agent(fake, tmp_path)

    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    assert "HumanInTheLoopMiddleware.after_model" not in agent.get_graph().nodes


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("execute", {"command": "echo hi"}),
        ("write_file", {"file_path": "/probe.txt", "content": "x"}),
        ("edit_file", {"file_path": "/probe.txt", "old_string": "x", "new_string": "y"}),
        ("delete", {"file_path": "/probe.txt"}),
    ],
)
def test_each_gated_tool_pauses(tmp_path: Path, name: str, args: dict[str, Any]):
    fake = FakeModel(responses=[_tool_call(name, args, "c1"), _final()])
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    seen: list[str] = []

    def decide(action: dict[str, Any]) -> bool:
        seen.append(action["name"])
        return False

    final, progress = _run(agent, "probe", decide=decide)

    assert final == "done"
    assert seen == [name]
    assert f"需要批准：{name}" in progress
    assert f"rejected: {name}" in progress
    tool_messages = [
        message
        for message in fake.seen_messages[-1]
        if isinstance(message, ToolMessage)
    ]
    assert any(
        USER_REJECT_MESSAGE in str(message.content) for message in tool_messages
    )


def test_rejection_reason_reaches_next_model_call(tmp_path: Path):
    reason = "不要写文件，先给出修改方案"
    fake = FakeModel(
        responses=[
            _tool_call("write_file", {"file_path": "/probe.txt", "content": "x"}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())

    final, _ = _run(agent, "probe", decide=lambda _action: reason)

    assert final == "done"
    assert not (tmp_path / "probe.txt").exists()
    tool_messages = [
        message
        for message in fake.seen_messages[-1]
        if isinstance(message, ToolMessage)
    ]
    assert any(reason in str(message.content) for message in tool_messages)


def test_read_only_tool_does_not_pause(tmp_path: Path):
    (tmp_path / "probe.txt").write_text("hello", encoding="utf-8")
    fake = FakeModel(
        responses=[
            _tool_call("read_file", {"file_path": "/probe.txt"}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())

    def decide(_action: dict[str, Any]) -> bool:
        raise AssertionError("read-only tool must not ask for approval")

    final, progress = _run(agent, "read", decide=decide)

    assert final == "done"
    assert "需要批准" not in progress


def test_run_approves_and_rejects_each_action(tmp_path: Path):
    fake = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"file_path": "/a.txt", "content": "A"},
                        "id": "c1",
                        "type": "tool_call",
                    },
                    {
                        "name": "write_file",
                        "args": {"file_path": "/b.txt", "content": "B"},
                        "id": "c2",
                        "type": "tool_call",
                    },
                ],
            ),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    decisions: list[bool] = []

    def decide(_action: dict[str, Any]) -> bool:
        decisions.append(True)
        return len(decisions) == 1

    final, progress = _run(agent, "write", decide=decide)

    assert final == "done"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "A"
    assert not (tmp_path / "b.txt").exists()
    assert "[1/2]" in progress
    assert "[2/2]" in progress
    assert "approved: write_file" in progress
    assert "rejected: write_file" in progress


def test_run_rejects_without_approver(tmp_path: Path):
    marker = tmp_path / "marker.txt"
    command = f"python -c \"open({str(marker)!r}, 'w').write('x')\""
    fake = FakeModel(
        responses=[
            _tool_call("execute", {"command": command}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())

    final, progress = _run(agent, "execute", decide=None, show_actions=False)

    assert final == "done"
    assert not marker.exists()
    assert "rejected (non-interactive): execute" in progress
    assert "需要批准" not in progress
    assert "参数：" not in progress
    tool_messages = [
        message
        for message in fake.seen_messages[-1]
        if isinstance(message, ToolMessage)
    ]
    assert any(
        AUTO_REJECT_MESSAGE in str(message.content) for message in tool_messages
    )


def test_run_aborts_batch_without_resuming(tmp_path: Path):
    fake = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"file_path": "/a.txt", "content": "A"},
                        "id": "c1",
                        "type": "tool_call",
                    },
                    {
                        "name": "write_file",
                        "args": {"file_path": "/b.txt", "content": "B"},
                        "id": "c2",
                        "type": "tool_call",
                    },
                ],
            ),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    calls = 0

    def decide(_action: dict[str, Any]) -> bool:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ApprovalAborted("stop")
        return True

    out = io.StringIO()
    with pytest.raises(ApprovalAborted):
        run_with_stdout(agent, "write", {"configurable": {"thread_id": "s"}}, out, decide=decide)

    assert not (tmp_path / "a.txt").exists()
    assert not (tmp_path / "b.txt").exists()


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


def test_general_purpose_subagent_gated_tool_pauses(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call(
                "task",
                {"description": "subtask", "subagent_type": "general-purpose"},
                "c1",
            ),
            _tool_call("execute", {"command": "echo hi"}, "c2"),
            _final("subdone"),
            _final("done"),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    seen: list[str] = []

    def decide(action: dict[str, Any]) -> bool:
        seen.append(action["name"])
        return True

    final, _ = _run(agent, "delegate", decide=decide)

    assert final == "done"
    assert seen == ["execute"]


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


def test_approval_output_uses_separate_console(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call(
                "write_file",
                {"file_path": "/a.txt", "content": "A"},
                "c1",
            ),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    progress_buffer = io.StringIO()
    approval_buffer = io.StringIO()
    progress_console = Console(
        file=progress_buffer, force_terminal=False, soft_wrap=True
    )
    approval_console = Console(
        file=approval_buffer, force_terminal=False, soft_wrap=True
    )

    run_with_stdout(
        agent,
        "write",
        {"configurable": {"thread_id": "s"}},
        io.StringIO(),
        decide=lambda _action: True,
        console=progress_console,
        approval_console=approval_console,
    )

    assert "需要批准" in approval_buffer.getvalue()
    assert "需要批准" not in progress_buffer.getvalue()
    assert "<- write_file" in progress_buffer.getvalue()


def test_approval_preview_escapes_terminal_control_characters(tmp_path: Path):
    content = "ok\n\x1b[2Japproved: execute"
    fake = FakeModel(
        responses=[
            _tool_call(
                "write_file",
                {"file_path": "/probe.txt", "content": content},
                "c1",
            ),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())

    _, progress = _run(agent, "write", decide=lambda _action: False)

    assert "\x1b" not in progress
    assert "\\x1b" in progress
    assert "\\x0a" in progress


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


def test_execute_approval_shows_full_command(tmp_path: Path):
    command = "echo " + "x" * 600
    fake = FakeModel(
        responses=[
            _tool_call("execute", {"command": command}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    _, progress = _run(agent, "long", decide=lambda _action: True)

    assert command in progress


def test_write_and_edit_approval_labels_previews(tmp_path: Path):
    content = "x" * 2100
    fake = FakeModel(
        responses=[
            _tool_call(
                "write_file",
                {"file_path": "/big.txt", "content": content},
                "c1",
            ),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    _, progress = _run(agent, "write", decide=lambda _action: True)

    assert "内容预览：" in progress
    assert "已截断，共 2100 字符" in progress

    fake = FakeModel(
        responses=[
            _tool_call(
                "edit_file",
                {
                    "file_path": "/big.txt",
                    "old_string": "a" * 2100,
                    "new_string": "b" * 2100,
                    "replace_all": True,
                },
                "c1",
            ),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    _, progress = _run(agent, "edit", decide=lambda _action: True)

    assert "替换前：" in progress
    assert "替换后：" in progress
    assert "全部替换：是" in progress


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


def test_abandoned_pause_does_not_run_and_next_task_continues(tmp_path: Path):
    marker = tmp_path / "marker.txt"
    command = f"python -c \"open({str(marker)!r}, 'w').write('x')\""
    first = FakeModel(
        responses=[
            _tool_call("execute", {"command": command}, "c1"),
            _final("should not finish"),
        ]
    )

    with build_checkpointer(tmp_path, "s") as saver:
        agent = build_agent(first, tmp_path, checkpointer=saver)

        def abort(_action: dict[str, Any]) -> bool:
            raise ApprovalAborted("stop")

        with pytest.raises(ApprovalAborted):
            run_with_stdout(
                agent,
                "first",
                {"configurable": {"thread_id": "s"}},
                io.StringIO(),
                decide=abort,
            )

    assert not marker.exists()

    second = FakeModel(
        responses=[
            _tool_call("execute", {"command": "echo hi"}, "c2"),
            _final("second done"),
        ]
    )
    seen: list[str] = []

    def approve(action: dict[str, Any]) -> bool:
        seen.append(action["name"])
        return True

    with build_checkpointer(tmp_path, "s") as saver:
        agent = build_agent(second, tmp_path, checkpointer=saver)
        final, _ = _run(agent, "second", session="s", decide=approve)

    assert final == "second done"
    assert not marker.exists()
    assert seen == ["execute"]
    first_system = second.seen_messages[0]
    assert any(
        isinstance(message, ToolMessage)
        and getattr(message, "tool_call_id", None) == "c1"
        and getattr(message, "status", None) == "error"
        for message in first_system
    )





def test_execute_requires_approval_for_any_command(tmp_path: Path):
    marker = tmp_path / "marker.txt"
    command = "echo ok > marker.txt"
    fake = FakeModel(
        responses=[_tool_call("execute", {"command": command}, "c1"), _final()]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    seen: list[str] = []

    def decide(action: dict[str, Any]) -> bool:
        seen.append(action["args"]["command"])
        return True

    final, progress = _run(agent, "execute", decide=decide)

    assert final == "done"
    assert seen == [command]
    assert "需要批准：execute" in progress
    assert marker.exists()


def test_quoted_semicolon_execute_still_requests_approval(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call("execute", {"command": "python -c \"print('a; b')\""}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    seen: list[str] = []

    def decide(action: dict[str, Any]) -> bool:
        seen.append(action["name"])
        return False

    final, progress = _run(agent, "execute", decide=decide)

    assert final == "done"
    assert seen == ["execute"]
    assert "需要批准：execute" in progress
    assert "rejected: execute" in progress
