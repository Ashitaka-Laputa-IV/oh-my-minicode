import itertools
from pathlib import Path
from typing import Any

import pytest
from agent_fakes import FakeModel, _final, _run, _tool_call

from oh_my_minicode.agent import build_agent, build_backend
from oh_my_minicode.constants import EXECUTE_MAX_OUTPUT_BYTES, EXECUTE_TIMEOUT_SECONDS
from oh_my_minicode.permission import PermissionMode
from oh_my_minicode.prompts import (
    EXECUTE_DESCRIPTION,
    READ_ONLY_EXECUTE_DESCRIPTION,
    PromptContext,
    build_system_prompt,
)

ALL_CONTEXTS = [
    PromptContext(
        workspace=Path("C:/workspace"),
        permission=permission,
        interaction=interaction,
        can_approve=can_approve,
        role=role,
        has_mcp=has_mcp,
    )
    for permission, interaction, can_approve, role, has_mcp in itertools.product(
        PermissionMode,
        ("oneshot", "repl", "acp"),
        (False, True),
        ("main", "subagent"),
        (False, True),
    )
]

SECTIONS = (
    "# 角色与目标",
    "# 环境与路径",
    "# 工具使用",
    "# 工作流与验证",
    "# 失败与拒绝",
    "# 权限与交互",
    "# 仓库指令",
    "# 最终回答",
)


def test_prompt_always_contains_work_protocol():
    for ctx in ALL_CONTEXTS:
        prompt = build_system_prompt(ctx)

        assert prompt.startswith("# 角色与目标")
        for section in SECTIONS:
            assert section in prompt
        assert "端到端完成" in prompt
        assert "修改后必须验证" in prompt
        assert "不要原样重试" in prompt
        assert "如实说明" in prompt
        assert "AGENTS.md" in prompt
        assert "`path:line`" in prompt
        if ctx.role == "subagent":
            assert "不能向用户提问" in prompt
        elif ctx.interaction == "oneshot":
            assert "不要向用户提问" in prompt
        else:
            assert "才提问" in prompt
        assert str(ctx.workspace) in prompt
        assert "不要主动读取或打印 API 密钥" in prompt


def test_prompt_has_no_stale_or_unenforced_claims():
    for ctx in ALL_CONTEXTS:
        prompt = build_system_prompt(ctx)

        assert "server_" not in prompt
        assert "让用户手动执行" not in prompt
        assert "或给出最终回答" not in prompt
        assert "你是一个最小的单次运行编码代理" not in prompt
        assert "MCP" in prompt if ctx.has_mcp else "MCP" not in prompt


def test_read_only_prompt_denies_controlled_tools_without_approval():
    prompt = build_system_prompt(
        PromptContext(workspace=Path("/w"), permission=PermissionMode.READ_ONLY)
    )

    assert "read-only 模式" in prompt
    assert "直接拒绝，不会请求审批" in prompt
    assert "`execute`" in prompt and "`write_file`" in prompt
    assert "MCP" not in prompt


def test_read_only_prompt_mentions_mcp_when_present():
    prompt = build_system_prompt(
        PromptContext(
            workspace=Path("/w"),
            permission=PermissionMode.READ_ONLY,
            has_mcp=True,
        )
    )

    assert "MCP 工具" in prompt


def test_trusted_auto_prompt_states_auto_approval_and_risk():
    prompt = build_system_prompt(
        PromptContext(workspace=Path("/w"), permission=PermissionMode.TRUSTED_AUTO)
    )

    assert "trusted-auto 模式" in prompt
    assert "自动批准" in prompt
    assert "不可撤销" in prompt


def test_standard_prompt_with_approval_channel():
    prompt = build_system_prompt(
        PromptContext(
            workspace=Path("/w"),
            permission=PermissionMode.STANDARD,
            interaction="repl",
            can_approve=True,
        )
    )

    assert "standard 模式" in prompt
    assert "暂停并请求用户审批" in prompt
    assert "自动拒绝" not in prompt
    assert "交互式会话" in prompt


def test_standard_prompt_without_approval_channel():
    prompt = build_system_prompt(
        PromptContext(
            workspace=Path("/w"),
            permission=PermissionMode.STANDARD,
            can_approve=False,
            has_mcp=True,
        )
    )

    assert "没有可用的审批（非交互环境）" in prompt
    assert "自动拒绝" in prompt
    assert "`execute`" in prompt and "MCP 工具" in prompt
    assert "改用只读工具或其他无需审批的方式" in prompt


@pytest.mark.parametrize(
    ("interaction", "expected"),
    [
        ("oneshot", "不要向用户提问或等待 stdin"),
        ("repl", "当前是交互式会话"),
        ("acp", "通过 ACP 客户端会话运行"),
    ],
)
def test_interaction_prompt_variants(interaction: str, expected: str):
    prompt = build_system_prompt(
        PromptContext(
            workspace=Path("/w"),
            permission=PermissionMode.TRUSTED_AUTO,
            interaction=interaction,
        )
    )

    assert expected in prompt
    if interaction != "oneshot":
        assert "不要向用户提问" not in prompt


@pytest.mark.parametrize("interaction", ["repl", "acp"])
def test_subagent_prompt_never_asks_user_even_in_interactive_modes(interaction: str):
    main = build_system_prompt(
        PromptContext(
            workspace=Path("/w"),
            permission=PermissionMode.STANDARD,
            interaction=interaction,
            can_approve=True,
        )
    )
    subagent = build_system_prompt(
        PromptContext(
            workspace=Path("/w"),
            permission=PermissionMode.STANDARD,
            interaction=interaction,
            can_approve=True,
            role="subagent",
        )
    )

    assert "才提问" in main
    assert "隔离子代理" in subagent
    assert "交回主代理" in subagent
    assert "不能向用户提问" in subagent
    assert "才提问" not in subagent
    assert "交互式会话" not in subagent
    assert "ACP 客户端" not in subagent


def test_repl_subagent_prompt_returned_to_main_does_not_ask_user(tmp_path: Path):
    from langchain_core.messages import SystemMessage
    from langgraph.checkpoint.memory import InMemorySaver

    fake = FakeModel(
        responses=[
            _tool_call(
                "task",
                {"description": "subtask", "subagent_type": "general-purpose"},
                "c1",
            ),
            _final("subdone"),
            _final("done"),
        ]
    )
    agent = build_agent(
        fake,
        tmp_path,
        checkpointer=InMemorySaver(),
        interaction="repl",
        can_approve=True,
    )
    final, _ = _run(agent, "delegate")

    assert final == "done"
    subagent_system = "\n".join(
        str(message.content)
        for message in fake.seen_messages[1]
        if isinstance(message, SystemMessage)
    )
    assert "隔离子代理" in subagent_system
    assert "不能向用户提问" in subagent_system
    assert "才提问" not in subagent_system
    assert "当前是交互式会话" not in subagent_system


def test_main_prompt_describes_delegation_but_subagent_prompt_does_not():
    main = build_system_prompt(
        PromptContext(workspace=Path("/w"), permission=PermissionMode.TRUSTED_AUTO)
    )
    subagent = build_system_prompt(
        PromptContext(
            workspace=Path("/w"),
            permission=PermissionMode.TRUSTED_AUTO,
            role="subagent",
        )
    )

    assert "`task` 子代理" in main
    assert "`task` 子代理" not in subagent
    assert "验证" in subagent


def test_execute_descriptions_match_runtime_limits(tmp_path: Path):
    backend = build_backend(tmp_path)

    assert str(EXECUTE_TIMEOUT_SECONDS) in EXECUTE_DESCRIPTION
    assert str(EXECUTE_MAX_OUTPUT_BYTES) in EXECUTE_DESCRIPTION
    assert backend.default._default_timeout == EXECUTE_TIMEOUT_SECONDS
    assert backend.default._max_output_bytes == EXECUTE_MAX_OUTPUT_BYTES
    assert "新的 shell" in EXECUTE_DESCRIPTION
    assert "不是隔离的沙箱" in EXECUTE_DESCRIPTION
    assert "read-only" in READ_ONLY_EXECUTE_DESCRIPTION
    assert "直接拒绝" in READ_ONLY_EXECUTE_DESCRIPTION


def _capture_system(tmp_path: Path, **kwargs: Any) -> str:
    from langchain_core.messages import SystemMessage
    from langgraph.checkpoint.memory import InMemorySaver

    fake = FakeModel(responses=[_final()])
    kwargs.setdefault("checkpointer", InMemorySaver())
    agent = build_agent(fake, tmp_path, **kwargs)
    _run(agent, "hello")
    parts = [
        str(message.content)
        for message in fake.seen_messages[0]
        if isinstance(message, SystemMessage)
    ]
    return "\n".join(parts)


def test_build_agent_wires_interaction_and_approval_context(tmp_path: Path):
    system = _capture_system(
        tmp_path,
        permission=PermissionMode.STANDARD,
        interaction="repl",
        can_approve=True,
    )

    assert "standard 模式" in system
    assert "暂停并请求用户审批" in system
    assert "当前是交互式会话" in system


def test_build_agent_uses_read_only_prompt_and_execute_description(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, permission=PermissionMode.READ_ONLY)
    _run(agent, "hello")

    system = "\n".join(
        str(message.content)
        for message in fake.seen_messages[0]
        if getattr(message, "type", None) == "system"
    )
    execute = next(
        tool
        for tool in fake.bound_tools
        if (tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", None))
        == "execute"
    )
    description = (
        execute.get("description")
        if isinstance(execute, dict)
        else getattr(execute, "description", None)
    )

    assert "read-only 模式" in system
    assert description == READ_ONLY_EXECUTE_DESCRIPTION


def test_build_agent_marks_mcp_in_system_prompt(tmp_path: Path):
    from langchain_core.tools import StructuredTool

    tool = StructuredTool.from_function(lambda: "ok", name="srv_tool", description="t")
    fake = FakeModel(responses=[_tool_call("srv_tool", {}, "c1"), _final()])
    agent = build_agent(
        fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO, extra_tools=[tool]
    )
    _run(agent, "call")

    system = "\n".join(
        str(message.content)
        for message in fake.seen_messages[0]
        if getattr(message, "type", None) == "system"
    )
    assert "额外的 MCP 工具来自外部服务" in system
    assert "server_" not in system
