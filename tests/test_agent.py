import platform
import sys
from pathlib import Path
from typing import Any

import pytest
from agent_fakes import FakeModel, _final, _run, _tool_call
from deepagents.backends import CompositeBackend, LocalShellBackend
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langchain_litellm import ChatLiteLLM

from oh_my_minicode.agent import (
    build_agent,
    build_backend,
    build_memory,
    build_model,
    shell_env,
)
from oh_my_minicode.config import DEFAULT_MODEL, Settings
from oh_my_minicode.constants import (
    BUILTIN_TOOL_NAMES,
    EXECUTE_MAX_OUTPUT_BYTES,
    EXECUTE_TIMEOUT_SECONDS,
    GATED_TOOLS,
)
from oh_my_minicode.permission import PermissionMode
from oh_my_minicode.prompts import EXECUTE_DESCRIPTION
from oh_my_minicode.session import build_checkpointer


def _tool_name(tool: Any) -> str | None:
    if isinstance(tool, dict):
        return tool.get("name")
    return getattr(tool, "name", None)


def _tool_description(tool: Any) -> str:
    if isinstance(tool, dict):
        return str(tool.get("description", ""))
    return str(getattr(tool, "description", ""))


def _system_text(messages: list[Any]) -> str:
    parts: list[str] = []
    for message in messages:
        if not (isinstance(message, SystemMessage) or getattr(message, "type", None) == "system"):
            continue
        content = getattr(message, "content", "")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
        else:
            parts.append(str(content))
    return "\n".join(parts)


def test_build_model_uses_litellm_with_stable_session_id():
    model = build_model("dummy", "session-a")

    assert model.model == DEFAULT_MODEL
    assert model.api_key == "dummy"
    assert model._get_ls_params()["ls_provider"] == "litellm"
    assert model._get_ls_params()["ls_model_name"] == DEFAULT_MODEL
    assert model.max_retries == 3
    assert model.model_kwargs["litellm_session_id"]

    same = build_model("dummy", "session-a")
    other = build_model("dummy", "session-b")
    assert same.model_kwargs["litellm_session_id"] == model.model_kwargs["litellm_session_id"]
    assert other.model_kwargs["litellm_session_id"] != model.model_kwargs["litellm_session_id"]
    assert "litellm_session_id" not in build_model("dummy", None).model_kwargs
    assert "litellm_session_id" not in build_model("dummy", "").model_kwargs


def test_build_model_uses_settings_model_and_optional_timeout():
    settings = Settings(model="opencode_go/custom-model", request_timeout=12.5)

    model = build_model("dummy", "session-a", settings)

    assert model.model == "opencode_go/custom-model"
    assert model.request_timeout == 12.5
    assert build_model("dummy", "session-a").request_timeout is None


def test_litellm_harness_profile_overrides_execute_description(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    captured: dict[str, Any] = {}

    def fake_bind_tools(self: Any, tools: Any, *args: Any, **kwargs: Any) -> Any:
        captured["tools"] = list(tools)
        return self

    def fake_generate(
        self: Any,
        messages: Any,
        stop: Any = None,
        run_manager: Any = None,
        stream: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=_final())])

    monkeypatch.setattr(ChatLiteLLM, "bind_tools", fake_bind_tools)
    monkeypatch.setattr(ChatLiteLLM, "_generate", fake_generate)
    model = build_model(
        "dummy",
        "session-a",
        Settings(model="opencode_go/another-model"),
    )
    agent = build_agent(model, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _run(agent, "hello")

    execute = next(
        tool for tool in captured["tools"] if _tool_name(tool) == "execute"
    )
    assert _tool_description(execute) == EXECUTE_DESCRIPTION


def test_agent_binds_shell_and_task_tools(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _run(agent, "hello")

    names = {_tool_name(tool) for tool in fake.bound_tools}
    assert {"ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep", "execute", "task"} <= names
    assert names <= BUILTIN_TOOL_NAMES
    assert set(GATED_TOOLS) <= BUILTIN_TOOL_NAMES


def test_agent_exposes_compact_conversation_tool(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _run(agent, "hello")

    names = {_tool_name(tool) for tool in fake.bound_tools}
    assert "compact_conversation" in names


def _echo_tool() -> StructuredTool:
    def echo(text: str = "") -> str:
        return f"echo:{text}"

    return StructuredTool.from_function(echo, name="srv_echo", description="echo")


def test_agent_binds_extra_tools(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO, extra_tools=[_echo_tool()])
    _run(agent, "hello")

    assert "srv_echo" in {_tool_name(tool) for tool in fake.bound_tools}


def test_agent_rejects_nameless_or_duplicate_extra_tools(tmp_path: Path):
    fake = FakeModel(responses=[_final()])

    with pytest.raises(ValueError, match="must have names"):
        build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO, extra_tools=[object()])

    tool = _echo_tool()
    with pytest.raises(ValueError, match="unique"):
        build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO, extra_tools=[tool, tool])


def test_execute_description_describes_host_shell(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _run(agent, "hello")

    execute = next(tool for tool in fake.bound_tools if _tool_name(tool) == "execute")
    description = _tool_description(execute)
    assert "宿主" in description
    assert "不是隔离的沙箱" in description
    assert "新的 shell" in description
    assert str(EXECUTE_TIMEOUT_SECONDS) in description
    assert str(EXECUTE_MAX_OUTPUT_BYTES) in description


def test_system_prompt_contains_workspace_contract(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _run(agent, "hello")

    system = _system_text(fake.seen_messages[0])
    assert str(tmp_path) in system
    assert "通用编码代理" in system
    assert "trusted-auto" in system
    assert "不要向用户提问" in system
    assert "验证" in system
    assert "虚拟工作区路径" in system
    assert "宿主绝对路径" in system
    assert "glob" in system and "不能省略" in system
    assert "api 密钥" in system.lower()
    assert platform.system() in system or sys.platform in system
    assert any(isinstance(message, HumanMessage) and message.content == "hello" for message in fake.seen_messages[0])


def test_agents_md_memory_is_loaded_without_edit_instruction(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("PROJECT-SENTINEL", encoding="utf-8")
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _run(agent, "hello")

    system = _system_text(fake.seen_messages[0])
    assert "PROJECT-SENTINEL" in system
    assert "save new knowledge" not in system.lower()
    assert "persist new knowledge" not in system.lower()


def test_missing_agents_md_is_skipped(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    final, _ = _run(agent, "hello")

    assert final == "done"
    assert "PROJECT-SENTINEL" not in _system_text(fake.seen_messages[0])


def test_agents_md_is_snapshotted_per_session(tmp_path: Path):
    agents_md = tmp_path / "AGENTS.md"
    agents_md.write_text("MEMORY-A", encoding="utf-8")
    fake = FakeModel(responses=[_final("one"), _final("two"), _final("three")])

    with build_checkpointer(tmp_path, "default") as saver:
        agent = build_agent(fake, tmp_path, checkpointer=saver)
        _run(agent, "first", session="default")
        agents_md.write_text("MEMORY-B", encoding="utf-8")
        _run(agent, "second", session="default")

    with build_checkpointer(tmp_path, "other") as saver:
        agent = build_agent(fake, tmp_path, checkpointer=saver)
        _run(agent, "third", session="other")

    first_system = _system_text(fake.seen_messages[0])
    second_system = _system_text(fake.seen_messages[1])
    other_system = _system_text(fake.seen_messages[2])
    assert "MEMORY-A" in first_system
    assert "MEMORY-A" in second_system
    assert "MEMORY-B" not in second_system
    assert "MEMORY-B" in other_system
    assert any(getattr(message, "content", None) == "first" for message in fake.seen_messages[1])
    assert any(getattr(message, "content", None) == "one" for message in fake.seen_messages[1])
    assert not any(getattr(message, "content", None) == "first" for message in fake.seen_messages[2])


def _write_skill(root: Path, name: str, description: str) -> None:
    skill = root / "skills" / name / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n",
        encoding="utf-8",
    )


def test_skills_are_listed_and_reloaded_between_runs(tmp_path: Path):
    _write_skill(tmp_path, "release-check", "RELEASE-SENTINEL")
    fake = FakeModel(responses=[_final("one"), _final("two")])
    with build_checkpointer(tmp_path, "skills") as saver:
        agent = build_agent(fake, tmp_path, checkpointer=saver)
        _run(agent, "first", session="skills")
        _write_skill(tmp_path, "release-check", "RELEASE-EDITED")
        _run(agent, "second", session="skills")

    first_system = _system_text(fake.seen_messages[0])
    second_system = _system_text(fake.seen_messages[1])
    assert "RELEASE-SENTINEL" in first_system
    assert "/skills/release-check/SKILL.md" in first_system
    assert "RELEASE-SENTINEL" not in second_system
    assert "RELEASE-EDITED" in second_system


def test_no_skills_directory_adds_no_skill_prompt(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _run(agent, "hello")

    system = _system_text(fake.seen_messages[0])
    assert "Skills System" not in system
    assert "skill_load_warnings" not in system


def test_virtual_and_host_paths_bridge_both_directions(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call("write_file", {"file_path": "/probe.txt", "content": "SENTINEL-A"}, "c1"),
            _tool_call(
                "execute",
                {"command": "python -c \"print(open('probe.txt').read())\""},
                "c2",
            ),
            _tool_call(
                "execute",
                {"command": "python -c \"open('host.txt','w').write('SENTINEL-B')\""},
                "c3",
            ),
            _tool_call("read_file", {"file_path": "/host.txt"}, "c4"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _, progress = _run(agent, "bridge")

    assert (tmp_path / "probe.txt").read_text(encoding="utf-8") == "SENTINEL-A"
    assert "SENTINEL-A" in progress
    assert "SENTINEL-B" in progress


def test_execute_uses_allowlisted_environment_and_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("OMN_TEST_SENTINEL", "ENV-OK")
    monkeypatch.setenv("LANG", "omn-test")
    fake = FakeModel(
        responses=[
            _tool_call(
                "execute",
                {
                    "command": (
                        "python -c \"print(__import__('os').getcwd(), "
                        "__import__('os').environ.get('OMN_TEST_SENTINEL'), "
                        "__import__('os').environ.get('LANG'))\""
                    )
                },
                "c1",
            ),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _, progress = _run(agent, "environment")

    assert str(tmp_path) in progress
    assert "omn-test" in progress
    assert "ENV-OK" not in progress


def test_shell_env_keeps_proxy_and_index_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy:7890")
    monkeypatch.setenv("PIP_INDEX_URL", "https://mirror/simple")
    monkeypatch.setenv("UV_DEFAULT_INDEX", "https://mirror/simple")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")

    env = shell_env()

    assert env["HTTP_PROXY"] == "http://proxy:7890"
    assert env["PIP_INDEX_URL"] == "https://mirror/simple"
    assert env["UV_DEFAULT_INDEX"] == "https://mirror/simple"
    assert "DEEPSEEK_API_KEY" not in env
    assert "SSH_AUTH_SOCK" not in env


def test_failed_execute_is_not_reported_as_success(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call("execute", {"command": "python -c \"raise SystemExit(3)\""}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    final, progress = _run(agent, "fail")

    assert final == "done"
    assert "exit code 3" in progress
    assert "success" not in progress.lower()


def test_internal_artifacts_do_not_land_in_workspace(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call("write_file", {"file_path": "/large_tool_results/probe", "content": "x"}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _, progress = _run(agent, "artifact")

    assert "-> write_file" in progress
    assert not (tmp_path / "large_tool_results").exists()
    assert not (tmp_path / "conversation_history").exists()
    backend = build_backend(tmp_path)
    assert "/large_tool_results/" in backend.routes
    assert "/conversation_history/" in backend.routes


def test_build_memory_uses_custom_prompt(tmp_path: Path):
    backend = build_backend(tmp_path)
    memory = build_memory(backend)
    assert "{agent_memory}" in memory.system_prompt
    assert "edit_file" not in memory.system_prompt


@pytest.mark.skipif(
    platform.system() != "Windows",
    reason="Windows absolute-path rejection is Windows-specific",
)
def test_host_absolute_file_path_is_rejected(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call(
                "write_file",
                {"file_path": str(tmp_path / "host.txt"), "content": "x"},
                "c1",
            ),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    _, progress = _run(agent, "host path")

    assert "virtual paths" in progress.lower() or "not supported" in progress.lower()


def test_general_purpose_subagent_gets_workspace_rules_and_memory(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("SUBAGENT-SENTINEL", encoding="utf-8")
    fake = FakeModel(
        responses=[
            _tool_call("task", {"description": "subtask", "subagent_type": "general-purpose"}, "c1"),
            _final("subdone"),
            _final("done"),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    final, _ = _run(agent, "delegate")

    assert final == "done"
    subagent_system = _system_text(fake.seen_messages[1])
    assert "SUBAGENT-SENTINEL" in subagent_system
    assert "通用编码代理" in subagent_system
    assert "`task` 子代理" not in subagent_system


def test_general_purpose_subagent_sees_skills(tmp_path: Path):
    _write_skill(tmp_path, "sub-skill", "SUB-SKILL-SENTINEL")
    fake = FakeModel(
        responses=[
            _tool_call("task", {"description": "subtask", "subagent_type": "general-purpose"}, "c1"),
            _final("subdone"),
            _final("done"),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    final, _ = _run(agent, "delegate")

    assert final == "done"
    subagent_system = _system_text(fake.seen_messages[1])
    assert "SUB-SKILL-SENTINEL" in subagent_system
    assert "/skills/sub-skill/SKILL.md" in subagent_system


def test_build_backend_uses_composite_backend(tmp_path: Path):
    backend = build_backend(tmp_path)

    assert type(backend) is CompositeBackend
    assert isinstance(backend.default, LocalShellBackend)
    assert "/" in backend.routes
    assert "/large_tool_results/" in backend.routes
    assert "/conversation_history/" in backend.routes


def test_file_route_supports_non_read_tools(tmp_path: Path):
    (tmp_path / "app.py").write_text("SENTINEL", encoding="utf-8")
    (tmp_path / "app2.py").write_text("SENTINEL", encoding="utf-8")
    backend = build_backend(tmp_path)

    glob_paths = [match["path"] for match in backend.glob("**/*.py", "/").matches or []]
    grep_paths = [match["path"] for match in backend.grep("SENTINEL", path="/").matches or []]
    limited = backend.grep("SENTINEL", path="/", max_count=1)
    ls_paths = [entry["path"] for entry in backend.ls("/").entries or []]

    assert set(glob_paths) == {"/app.py", "/app2.py"}
    assert set(grep_paths) == {"/app.py", "/app2.py"}
    assert len(limited.matches or []) == 1
    assert limited.truncated is True
    assert "/app.py" in ls_paths

    result = backend.edit("/app.py", "SENTINEL", "CHANGED")
    assert result.error is None
    assert backend.read("/app.py").file_data["content"] == "CHANGED"


def test_file_tools_have_no_builtin_path_denials(tmp_path: Path):
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]", encoding="utf-8")
    fake = FakeModel(
        responses=[
            _tool_call("read_file", {"file_path": "/.env"}, "c1"),
            _tool_call("read_file", {"file_path": "/.git/config"}, "c2"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    final, progress = _run(agent, "files")

    assert final == "done"
    assert "SECRET=1" in progress
    assert "[core]" in progress


def test_file_tools_cannot_access_omn_directory(tmp_path: Path):
    omn = tmp_path / ".omn"
    omn.mkdir()
    (omn / "mcp.json").write_text("OMN-SENTINEL", encoding="utf-8")
    fake = FakeModel(
        responses=[
            _tool_call("read_file", {"file_path": "/.omn/mcp.json"}, "c1"),
            _tool_call("write_file", {"file_path": "/.omn/new.txt", "content": "x"}, "c2"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    final, progress = _run(agent, "omn")

    assert final == "done"
    assert "OMN-SENTINEL" not in progress
    assert not (omn / "new.txt").exists()


def test_shell_commands_have_no_builtin_denials(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call(
                "execute",
                {"command": "echo ok > marker.txt && echo done"},
                "c1",
            ),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    final, _ = _run(agent, "shell")

    assert final == "done"
    assert (tmp_path / "marker.txt").exists()
