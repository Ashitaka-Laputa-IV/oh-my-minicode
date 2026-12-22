import io
import platform
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from agent_fakes import FakeModel, _final, _run, _tool_call, run_with_stdout
from deepagents.backends import CompositeBackend, LocalShellBackend
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langchain_litellm import ChatLiteLLM

from oh_my_minicode.agent import (
    EXECUTE_DESCRIPTION,
    INTERRUPTION_MESSAGE,
    ApprovalAborted,
    InterruptionRecoveryError,
    NoFinalAnswerError,
    build_agent,
    build_backend,
    build_checkpointer,
    build_memory,
    build_model,
    ensure_omn_dir,
    run,
    shell_env,
)
from oh_my_minicode.config import DEFAULT_MODEL, Settings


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
    assert "extra_body" not in model.model_kwargs
    assert build_model("dummy", "session-a").request_timeout is None

    with_effort = build_model(
        "dummy",
        "session-a",
        Settings(model="opencode_go/hy4-flash", reasoning_effort="none"),
    )
    assert with_effort.model_kwargs["extra_body"] == {"reasoning_effort": "none"}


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
    agent = build_agent(model, tmp_path, use_approval=False)
    _run(agent, "hello")

    execute = next(
        tool for tool in captured["tools"] if _tool_name(tool) == "execute"
    )
    assert _tool_description(execute) == EXECUTE_DESCRIPTION


def test_agent_binds_shell_and_task_tools(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, use_approval=False)
    _run(agent, "hello")

    names = {_tool_name(tool) for tool in fake.bound_tools}
    assert {"ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep", "execute", "task"} <= names


def test_agent_exposes_compact_conversation_tool(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, use_approval=False)
    _run(agent, "hello")

    names = {_tool_name(tool) for tool in fake.bound_tools}
    assert "compact_conversation" in names


def _echo_tool() -> StructuredTool:
    def echo(text: str = "") -> str:
        return f"echo:{text}"

    return StructuredTool.from_function(echo, name="srv_echo", description="echo")


def test_agent_binds_extra_tools(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, use_approval=False, extra_tools=[_echo_tool()])
    _run(agent, "hello")

    assert "srv_echo" in {_tool_name(tool) for tool in fake.bound_tools}


def test_agent_rejects_nameless_or_duplicate_extra_tools(tmp_path: Path):
    fake = FakeModel(responses=[_final()])

    with pytest.raises(ValueError, match="must have names"):
        build_agent(fake, tmp_path, use_approval=False, extra_tools=[object()])

    tool = _echo_tool()
    with pytest.raises(ValueError, match="unique"):
        build_agent(fake, tmp_path, use_approval=False, extra_tools=[tool, tool])


def test_execute_description_describes_host_shell(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, use_approval=False)
    _run(agent, "hello")

    execute = next(tool for tool in fake.bound_tools if _tool_name(tool) == "execute")
    description = _tool_description(execute).lower()
    assert "主机" in description
    assert "不是隔离的沙箱" in description
    assert "策略" in description
    assert "不要重试" in description


def test_system_prompt_contains_workspace_contract(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, use_approval=False)
    _run(agent, "hello")

    system = _system_text(fake.seen_messages[0])
    assert str(tmp_path) in system
    assert "非交互" in system
    assert "审批" in system
    assert "不要重试" in system
    assert "/src/app.py" in system
    assert "宿主绝对路径" in system
    assert "glob`/`grep" in system or ("glob" in system and "不能省略" in system)
    assert "api 密钥" in system.lower()
    assert platform.system() in system or sys.platform in system
    assert any(isinstance(message, HumanMessage) and message.content == "hello" for message in fake.seen_messages[0])


def test_agents_md_memory_is_loaded_without_edit_instruction(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("PROJECT-SENTINEL", encoding="utf-8")
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, use_approval=False)
    _run(agent, "hello")

    system = _system_text(fake.seen_messages[0])
    assert "PROJECT-SENTINEL" in system
    assert "save new knowledge" not in system.lower()
    assert "persist new knowledge" not in system.lower()


def test_missing_agents_md_is_skipped(tmp_path: Path):
    fake = FakeModel(responses=[_final()])
    agent = build_agent(fake, tmp_path, use_approval=False)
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
    agent = build_agent(fake, tmp_path, use_approval=False)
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
    agent = build_agent(fake, tmp_path, use_approval=False)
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
    agent = build_agent(fake, tmp_path, use_approval=False)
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
    agent = build_agent(fake, tmp_path, use_approval=False)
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
    agent = build_agent(fake, tmp_path, use_approval=False)
    _, progress = _run(agent, "artifact")

    assert "-> write_file" in progress
    assert not (tmp_path / "large_tool_results").exists()
    assert not (tmp_path / "conversation_history").exists()
    backend = build_backend(tmp_path)
    assert "/large_tool_results/" in backend.routes
    assert "/conversation_history/" in backend.routes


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
    agent = build_agent(fake, tmp_path, use_approval=False)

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
    agent = build_agent(fake, tmp_path, use_approval=False)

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


def test_build_checkpointer_creates_ignored_database(tmp_path: Path):
    with build_checkpointer(tmp_path, "default") as saver:
        assert saver is not None

    databases = list((tmp_path / ".omn").glob("*.sqlite"))
    assert len(databases) == 1
    assert (tmp_path / ".omn" / ".gitignore").read_text(encoding="utf-8") == "*\n"


def test_build_checkpointer_does_not_overwrite_existing_gitignore(tmp_path: Path):
    omn = tmp_path / ".omn"
    omn.mkdir()
    (omn / ".gitignore").write_text("custom\n", encoding="utf-8")

    with build_checkpointer(tmp_path, "default"):
        pass

    assert (omn / ".gitignore").read_text(encoding="utf-8") == "custom\n"


def test_ensure_omn_dir_rejects_symlinked_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == ".omn")

    with pytest.raises(RuntimeError, match="linked history"):
        ensure_omn_dir(tmp_path)

    assert not (tmp_path / ".omn").exists()


def test_ensure_omn_dir_rejects_junction_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Path, "is_junction", lambda self: self.name == ".omn")

    with pytest.raises(RuntimeError, match="linked history"):
        ensure_omn_dir(tmp_path)

    assert not (tmp_path / ".omn").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions only")
def test_ensure_omn_dir_restricts_permissions(tmp_path: Path):
    (tmp_path / ".omn").mkdir(mode=0o777)

    omn = ensure_omn_dir(tmp_path)

    assert stat.S_IMODE(omn.stat().st_mode) == 0o700


def test_checkpoint_database_is_git_ignored(tmp_path: Path):
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not available")

    subprocess.run([git, "init", "-q"], cwd=tmp_path, check=True)
    with build_checkpointer(tmp_path, "default"):
        pass

    database = next((tmp_path / ".omn").glob("*.sqlite"))
    relative = database.relative_to(tmp_path).as_posix()
    result = subprocess.run(
        [git, "check-ignore", relative],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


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
    agent = build_agent(fake, tmp_path, use_approval=False)
    _, progress = _run(agent, "host path")

    assert "virtual paths" in progress.lower() or "not supported" in progress.lower()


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


def test_session_history_resumes_across_checkpointer_openings(tmp_path: Path):
    with build_checkpointer(tmp_path, "s") as saver:
        first = FakeModel(responses=[_final("one")])
        _run(build_agent(first, tmp_path, checkpointer=saver), "first", session="s")

    with build_checkpointer(tmp_path, "s") as saver:
        second = FakeModel(responses=[_final("two")])
        _run(build_agent(second, tmp_path, checkpointer=saver), "second", session="s")

    assert any(getattr(message, "content", None) == "first" for message in second.seen_messages[0])
    assert any(getattr(message, "content", None) == "one" for message in second.seen_messages[0])


def test_general_purpose_subagent_gets_workspace_rules_and_memory(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("SUBAGENT-SENTINEL", encoding="utf-8")
    fake = FakeModel(
        responses=[
            _tool_call("task", {"description": "subtask", "subagent_type": "general-purpose"}, "c1"),
            _final("subdone"),
            _final("done"),
        ]
    )
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, _ = _run(agent, "delegate")

    assert final == "done"
    subagent_system = _system_text(fake.seen_messages[1])
    assert "SUBAGENT-SENTINEL" in subagent_system
    assert "非交互" in subagent_system


def test_general_purpose_subagent_sees_skills(tmp_path: Path):
    _write_skill(tmp_path, "sub-skill", "SUB-SKILL-SENTINEL")
    fake = FakeModel(
        responses=[
            _tool_call("task", {"description": "subtask", "subagent_type": "general-purpose"}, "c1"),
            _final("subdone"),
            _final("done"),
        ]
    )
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, _ = _run(agent, "delegate")

    assert final == "done"
    subagent_system = _system_text(fake.seen_messages[1])
    assert "SUB-SKILL-SENTINEL" in subagent_system
    assert "/skills/sub-skill/SKILL.md" in subagent_system


def _tool_messages(fake: FakeModel, name: str) -> list[ToolMessage]:
    return [
        message
        for messages in fake.seen_messages
        for message in messages
        if isinstance(message, ToolMessage) and message.name == name
    ]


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


def test_file_permissions_deny_env_and_root_delete(tmp_path: Path):
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / ".env.local").write_text("LOCAL=1", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]", encoding="utf-8")
    (tmp_path / "apps").mkdir()
    (tmp_path / "apps" / ".env").write_text("NESTED=1", encoding="utf-8")
    (tmp_path / "apps" / ".git").mkdir()
    (tmp_path / "apps" / ".git" / "config").write_text("[nested]", encoding="utf-8")
    fake = FakeModel(
        responses=[
            _tool_call("read_file", {"file_path": "/.env"}, "c1"),
            _tool_call("read_file", {"file_path": "/.env.local"}, "c2"),
            _tool_call("read_file", {"file_path": "/.git/config"}, "c3"),
            _tool_call("read_file", {"file_path": "/apps/.env"}, "c4"),
            _tool_call("read_file", {"file_path": "/apps/.git/config"}, "c5"),
            _tool_call("write_file", {"file_path": "/.env", "content": "X=1"}, "c6"),
            _tool_call("write_file", {"file_path": "/.git/config", "content": "x"}, "c7"),
            _tool_call("delete", {"file_path": "/"}, "c8"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, progress = _run(agent, "files")

    assert final == "done"
    assert "permission denied" in progress.lower()
    read_messages = {
        message.tool_call_id: message for message in _tool_messages(fake, "read_file")
    }
    assert len(read_messages) == 5
    assert all(message.status == "error" for message in read_messages.values())
    for secret in ("SECRET=1", "LOCAL=1", "[core]", "NESTED=1", "[nested]"):
        assert secret not in progress
    assert tmp_path.exists()
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "SECRET=1"
    assert (tmp_path / ".git" / "config").read_text(encoding="utf-8") == "[core]"
    assert (tmp_path / "apps" / ".env").read_text(encoding="utf-8") == "NESTED=1"


def test_file_permissions_allow_build_and_example(tmp_path: Path):
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "out.txt").write_text("BUILD-OK", encoding="utf-8")
    (tmp_path / ".env.example").write_text("EXAMPLE=1", encoding="utf-8")
    (tmp_path / "apps").mkdir()
    (tmp_path / "apps" / ".env.example").write_text("NESTED-EXAMPLE=1", encoding="utf-8")
    fake = FakeModel(
        responses=[
            _tool_call("read_file", {"file_path": "/build/out.txt"}, "c1"),
            _tool_call("read_file", {"file_path": "/.env.example"}, "c2"),
            _tool_call("read_file", {"file_path": "/apps/.env.example"}, "c3"),
            _tool_call("delete", {"file_path": "/build"}, "c4"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, progress = _run(agent, "files")

    assert final == "done"
    assert "BUILD-OK" in progress
    assert "EXAMPLE=1" in progress
    assert "NESTED-EXAMPLE=1" in progress
    assert not (tmp_path / "build").exists()


def test_subagent_inherits_file_permissions(tmp_path: Path):
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    fake = FakeModel(
        responses=[
            _tool_call("task", {"description": "subtask", "subagent_type": "general-purpose"}, "c1"),
            _tool_call("read_file", {"file_path": "/.env"}, "c2"),
            _final("subdone"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, _ = _run(agent, "delegate")

    assert final == "done"
    read_results = _tool_messages(fake, "read_file")
    assert any("permission denied" in message.content.lower() for message in read_results)


def test_main_agent_execute_denial_is_a_tool_error(tmp_path: Path):
    marker = tmp_path / "marker"
    fake = FakeModel(
        responses=[
            _tool_call(
                "execute",
                {"command": f"echo x > {marker} && git push origin main"},
                "c1",
            ),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, progress = _run(agent, "deny")

    assert final == "done"
    assert not marker.exists()
    assert "策略拒绝" in progress
    execute_results = _tool_messages(fake, "execute")
    assert execute_results
    assert execute_results[-1].status == "error"
    assert execute_results[-1].artifact is None
    assert "策略拒绝" in execute_results[-1].content
    assert "Invalid parameter" not in execute_results[-1].content


def test_subagent_execute_denial_is_a_tool_error(tmp_path: Path):
    marker = tmp_path / "marker"
    fake = FakeModel(
        responses=[
            _tool_call("task", {"description": "subtask", "subagent_type": "general-purpose"}, "c1"),
            _tool_call(
                "execute",
                {"command": f"echo x > {marker} && git push origin main"},
                "c2",
            ),
            _final("subdone"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, _ = _run(agent, "delegate")

    assert final == "done"
    assert not marker.exists()
    execute_results = _tool_messages(fake, "execute")
    assert execute_results
    assert execute_results[-1].status == "error"
    assert execute_results[-1].artifact is None
    assert "策略拒绝" in execute_results[-1].content
    assert "Invalid parameter" not in execute_results[-1].content

