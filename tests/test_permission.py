from pathlib import Path
from typing import Any

import pytest
from agent_fakes import FakeModel, _final, _run, _tool_call
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver

from oh_my_minicode.agent import build_agent
from oh_my_minicode.constants import GATED_TOOLS
from oh_my_minicode.permission import (
    PERMISSION_DENIED_REASON,
    PermissionDecision,
    PermissionMode,
    approval_gate,
    decide_tool,
)


def _no_approval(_action: dict[str, Any]) -> bool:
    raise AssertionError("this permission mode must not ask for approval")


def test_permission_modes():
    assert [mode.value for mode in PermissionMode] == [
        "read-only",
        "standard",
        "trusted-auto",
    ]


@pytest.mark.parametrize(
    ("mode", "tool", "extras", "expected"),
    [
        (PermissionMode.READ_ONLY, "read_file", (), PermissionDecision.ALLOW),
        (PermissionMode.READ_ONLY, "execute", (), PermissionDecision.DENY),
        (PermissionMode.READ_ONLY, "write_file", (), PermissionDecision.DENY),
        (PermissionMode.READ_ONLY, "srv_tool", ("srv_tool",), PermissionDecision.DENY),
        (PermissionMode.STANDARD, "read_file", (), PermissionDecision.ALLOW),
        (PermissionMode.STANDARD, "execute", (), PermissionDecision.ASK),
        (PermissionMode.STANDARD, "srv_tool", ("srv_tool",), PermissionDecision.ASK),
        (PermissionMode.TRUSTED_AUTO, "execute", (), PermissionDecision.ALLOW),
        (PermissionMode.TRUSTED_AUTO, "srv_tool", ("srv_tool",), PermissionDecision.ALLOW),
    ],
)
def test_permission_decision_table(
    mode: PermissionMode,
    tool: str,
    extras: tuple[str, ...],
    expected: PermissionDecision,
):
    assert decide_tool(mode, tool, extras) is expected


def test_approval_gate_only_includes_ask_tools():
    standard = approval_gate(PermissionMode.STANDARD, ("srv_tool",))
    assert standard == {
        name: {"allowed_decisions": ["approve", "reject"]}
        for name in (*GATED_TOOLS, "srv_tool")
    }
    assert approval_gate(PermissionMode.STANDARD) == {
        name: {"allowed_decisions": ["approve", "reject"]} for name in GATED_TOOLS
    }
    assert approval_gate(PermissionMode.READ_ONLY, ("srv_tool",)) == {}
    assert approval_gate(PermissionMode.TRUSTED_AUTO, ("srv_tool",)) == {}


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("execute", {"command": "python -c \"open('execute.txt','w').write('x')\""}),
        ("write_file", {"file_path": "/write.txt", "content": "x"}),
        ("edit_file", {"file_path": "/existing.txt", "old_string": "old", "new_string": "new"}),
        ("delete", {"file_path": "/existing.txt"}),
    ],
)
def test_read_only_denies_side_effect_tools_without_approval(
    tmp_path: Path,
    name: str,
    args: dict[str, Any],
):
    (tmp_path / "existing.txt").write_text("old", encoding="utf-8")
    fake = FakeModel(responses=[_tool_call(name, args, "c1"), _final()])
    agent = build_agent(
        fake,
        tmp_path,
        checkpointer=InMemorySaver(),
        permission=PermissionMode.READ_ONLY,
    )

    final, progress = _run(agent, "probe", decide=_no_approval)

    assert final == "done"
    assert PERMISSION_DENIED_REASON in progress
    assert not (tmp_path / "execute.txt").exists()
    assert not (tmp_path / "write.txt").exists()
    assert (tmp_path / "existing.txt").read_text(encoding="utf-8") == "old"


def test_read_only_allows_file_read(tmp_path: Path):
    (tmp_path / "probe.txt").write_text("READ-ONLY-SENTINEL", encoding="utf-8")
    fake = FakeModel(
        responses=[
            _tool_call("read_file", {"file_path": "/probe.txt"}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(
        fake,
        tmp_path,
        checkpointer=InMemorySaver(),
        permission=PermissionMode.READ_ONLY,
    )

    final, progress = _run(agent, "read", decide=_no_approval)

    assert final == "done"
    assert "READ-ONLY-SENTINEL" in progress


def test_read_only_denies_mcp_tool(tmp_path: Path):
    called = False

    def side_effect() -> str:
        nonlocal called
        called = True
        return "ran"

    tool = StructuredTool.from_function(side_effect, name="srv_write", description="write")
    fake = FakeModel(responses=[_tool_call("srv_write", {}, "c1"), _final()])
    agent = build_agent(
        fake,
        tmp_path,
        checkpointer=InMemorySaver(),
        extra_tools=[tool],
        permission=PermissionMode.READ_ONLY,
    )

    final, _ = _run(agent, "call", decide=_no_approval)

    assert final == "done"
    assert not called


def test_read_only_subagent_cannot_write(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call(
                "task",
                {"description": "subtask", "subagent_type": "general-purpose"},
                "c1",
            ),
            _tool_call("write_file", {"file_path": "/sub.txt", "content": "x"}, "c2"),
            _final("subdone"),
            _final("done"),
        ]
    )
    agent = build_agent(
        fake,
        tmp_path,
        checkpointer=InMemorySaver(),
        permission=PermissionMode.READ_ONLY,
    )

    final, _ = _run(agent, "delegate")

    assert final == "done"
    assert not (tmp_path / "sub.txt").exists()


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("execute", {"command": "python -c \"open('execute.txt','w').write('x')\""}),
        ("write_file", {"file_path": "/write.txt", "content": "x"}),
        ("edit_file", {"file_path": "/existing.txt", "old_string": "old", "new_string": "new"}),
        ("delete", {"file_path": "/existing.txt"}),
    ],
)
def test_trusted_auto_approves_side_effect_tools(
    tmp_path: Path,
    name: str,
    args: dict[str, Any],
):
    (tmp_path / "existing.txt").write_text("old", encoding="utf-8")
    fake = FakeModel(responses=[_tool_call(name, args, "c1"), _final()])
    agent = build_agent(
        fake,
        tmp_path,
        checkpointer=InMemorySaver(),
        permission=PermissionMode.TRUSTED_AUTO,
    )

    final, progress = _run(agent, "probe", decide=_no_approval)

    assert final == "done"
    assert "需要批准" not in progress
    if name == "execute":
        assert (tmp_path / "execute.txt").read_text(encoding="utf-8") == "x"
    elif name == "write_file":
        assert (tmp_path / "write.txt").read_text(encoding="utf-8") == "x"
    elif name == "edit_file":
        assert (tmp_path / "existing.txt").read_text(encoding="utf-8") == "new"
    else:
        assert not (tmp_path / "existing.txt").exists()


def test_trusted_auto_approves_mcp_tool(tmp_path: Path):
    tool = StructuredTool.from_function(lambda: "ran", name="srv_write", description="write")
    fake = FakeModel(responses=[_tool_call("srv_write", {}, "c1"), _final()])
    agent = build_agent(
        fake,
        tmp_path,
        checkpointer=InMemorySaver(),
        extra_tools=[tool],
        permission=PermissionMode.TRUSTED_AUTO,
    )

    final, progress = _run(agent, "call", decide=_no_approval)

    assert final == "done"
    assert "ran" in progress
    assert "需要批准" not in progress


def test_non_standard_modes_do_not_require_checkpointer(tmp_path: Path):
    for mode in (PermissionMode.READ_ONLY, PermissionMode.TRUSTED_AUTO):
        agent = build_agent(FakeModel(responses=[_final()]), tmp_path, permission=mode)
        assert "HumanInTheLoopMiddleware.after_model" not in agent.get_graph().nodes
