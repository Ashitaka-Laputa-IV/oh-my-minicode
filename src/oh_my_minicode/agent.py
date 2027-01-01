"""模型、后端和 deepagents 运行配置的组装。"""

import os
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from deepagents import (
    FilesystemPermission,
    HarnessProfile,
    MemoryMiddleware,
    create_deep_agent,
    register_harness_profile,
)
from deepagents.backends import (
    CompositeBackend,
    FilesystemBackend,
    LocalShellBackend,
    StateBackend,
)
from deepagents.middleware.summarization import create_summarization_tool_middleware
from langchain_litellm import ChatLiteLLM

from oh_my_minicode import paths
from oh_my_minicode.config import Settings
from oh_my_minicode.constants import (
    EXECUTE_MAX_OUTPUT_BYTES,
    EXECUTE_TIMEOUT_SECONDS,
    GATED_TOOLS,
)
from oh_my_minicode.permission import (
    PermissionDecision,
    PermissionMiddleware,
    PermissionMode,
    decide_tool,
)
from oh_my_minicode.prompts import (
    EXECUTE_DESCRIPTION,
    READ_ONLY_EXECUTE_DESCRIPTION,
    Interaction,
    PromptContext,
    build_system_prompt,
)

# 固定值；修改会让已有会话的 litellm_session_id 改变。
SESSION_NAMESPACE = uuid.UUID("6f1a7f1e-6f6f-4f6f-8f6f-6f6f6f6f6f6f")

# 代理和镜像变量让 execute 里的 uv/pip 沿用本机配置；代理或镜像 URL 若带凭据会被子进程读到。
SHELL_ENV_ALLOWLIST = {
    "ALL_PROXY",
    "ALLUSERSPROFILE",
    "APPDATA",
    "COMSPEC",
    "HOME",
    "HOMEDRIVE",
    "HOMEPATH",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "LANG",
    "LC_ALL",
    "LOCALAPPDATA",
    "LOGONSERVER",
    "NO_PROXY",
    "NUMBER_OF_PROCESSORS",
    "OS",
    "PATH",
    "PATHEXT",
    "PIP_INDEX_URL",
    "PROCESSOR_ARCHITECTURE",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
    "SESSIONNAME",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TERM",
    "TMP",
    "USERDOMAIN",
    "USERNAME",
    "USERPROFILE",
    "UV_CACHE_DIR",
    "UV_DEFAULT_INDEX",
    "UV_INDEX_URL",
    "UV_PROJECT_ENVIRONMENT",
    "VIRTUAL_ENV",
    "WINDIR",
}

MEMORY_PROMPT = "<agent_memory>\n{agent_memory}\n</agent_memory>\n"


def _approval_gate(
    permission: PermissionMode = PermissionMode.STANDARD,
    extra_tool_names: Sequence[str] = (),
) -> dict[str, dict[str, list[str]]]:
    """生成 deepagents 的 interrupt_on 配置：只有 ask 决策进入审批。"""
    return {
        name: {"allowed_decisions": ["approve", "reject"]}
        for name in (*GATED_TOOLS, *extra_tool_names)
        if decide_tool(permission, name, extra_tool_names)
        is PermissionDecision.ASK
    }


def build_model(
    api_key: str,
    session: str | None,
    settings: Settings | None = None,
) -> ChatLiteLLM:
    settings = settings or Settings()
    model_kwargs = {}
    if session:
        model_kwargs["litellm_session_id"] = str(uuid.uuid5(SESSION_NAMESPACE, session))
    kwargs: dict[str, Any] = {
        "model": settings.model,
        "api_key": api_key,
        "model_kwargs": model_kwargs,
        "max_retries": 3,
    }
    if settings.request_timeout is not None:
        kwargs["request_timeout"] = settings.request_timeout
    return ChatLiteLLM(**kwargs)


def shell_env() -> dict[str, str]:
    """只返回 shell 命令需要的环境变量，避免把密钥带进子进程。"""
    return {key: value for key, value in os.environ.items() if key.upper() in SHELL_ENV_ALLOWLIST}


def build_backend(resolved_path: Path) -> CompositeBackend:
    return CompositeBackend(
        default=LocalShellBackend(
            root_dir=resolved_path,
            env=shell_env(),
            inherit_env=False,
            timeout=EXECUTE_TIMEOUT_SECONDS,
            max_output_bytes=EXECUTE_MAX_OUTPUT_BYTES,
        ),
        routes={
            # 文件工具单独走 `/` route，execute 留在默认 backend。
            "/": FilesystemBackend(root_dir=resolved_path, virtual_mode=True),
            paths.LARGE_TOOL_RESULTS_PATH: StateBackend(),
            paths.CONVERSATION_HISTORY_PATH: StateBackend(),
        },
    )


def build_memory(backend: CompositeBackend) -> MemoryMiddleware:
    return MemoryMiddleware(
        backend=backend,
        sources=[paths.AGENTS_MD_PATH],
        system_prompt=MEMORY_PROMPT,
    )


def build_agent(
    model: ChatLiteLLM,
    resolved_path: Path,
    checkpointer: Any = None,
    *,
    extra_tools: Sequence[Any] | None = None,
    permission: PermissionMode = PermissionMode.STANDARD,
    interaction: Interaction = "oneshot",
):
    if permission is PermissionMode.STANDARD and checkpointer is None:
        raise ValueError("approval gate requires a checkpointer")
    extra_tools = list(extra_tools or ())
    extra_tool_names = [str(getattr(tool, "name", "")) for tool in extra_tools]
    if any(not name for name in extra_tool_names):
        raise ValueError("extra tools must have names")
    if len(set(extra_tool_names)) != len(extra_tool_names):
        raise ValueError("extra tool names must be unique")
    backend = build_backend(resolved_path)
    memory = build_memory(backend)
    # 暴漏 compact 工具, 让 agent 能够主动压缩上下文
    compact = create_summarization_tool_middleware(model, backend)
    context = PromptContext(
        workspace=resolved_path,
        permission=permission,
        interaction=interaction,
        has_mcp=bool(extra_tools),
    )
    system_prompt = build_system_prompt(context)
    subagent_prompt = build_system_prompt(
        PromptContext(
            workspace=resolved_path,
            permission=permission,
            interaction="oneshot",
            role="subagent",
            has_mcp=bool(extra_tools),
        )
    )
    policy = PermissionMiddleware(permission, extra_tool_names)
    # 只在工作区有 skills/ 时启用；否则 SkillsMiddleware 会把缺失目录警告
    # 注入每次模型调用的系统提示词。
    skills = [paths.SKILLS_PATH] if (resolved_path / "skills").is_dir() else None
    subagent = {
        "name": "general-purpose",
        "description": "用于隔离子任务的通用子代理。",
        "system_prompt": subagent_prompt,
        "middleware": [memory, policy],
    }
    if skills is not None:
        subagent["skills"] = skills
    # ChatLiteLLM 上报的 ls_provider 是 `litellm`，deepagents 按它匹配 profile。
    execute_description = (
        READ_ONLY_EXECUTE_DESCRIPTION
        if permission is PermissionMode.READ_ONLY
        else EXECUTE_DESCRIPTION
    )
    register_harness_profile(
        "litellm",
        HarnessProfile(tool_description_overrides={"execute": execute_description}),
    )
    return create_deep_agent(
        model=model,
        system_prompt=system_prompt,
        tools=extra_tools or None,
        backend=backend,
        middleware=[memory, compact, policy],
        skills=skills,
        subagents=[subagent],
        permissions=[
            FilesystemPermission(
                operations=["read", "write"],
                paths=[paths.OMN_VIRTUAL_PATH, f"{paths.OMN_VIRTUAL_PATH}/**"],
                mode="deny",
            )
        ],
        interrupt_on=_approval_gate(permission, extra_tool_names) or None,
        checkpointer=checkpointer,
        debug=False,
    )
