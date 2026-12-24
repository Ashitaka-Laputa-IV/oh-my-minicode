import hashlib
import json
import os
import re
import sys
import unicodedata
import uuid
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from deepagents import (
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
from deepagents.backends.protocol import ExecuteResponse
from deepagents.middleware.summarization import create_summarization_tool_middleware
from langchain_litellm import ChatLiteLLM
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from rich.console import Console
from rich.markup import escape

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

ARG_LIMIT = 160
RESULT_LIMIT = 200
APPROVAL_PREVIEW_LIMIT = 2000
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

AUTO_REJECT_MESSAGE = (
    "当前会话没有可用的审批（非交互环境），这个工具调用被自动拒绝，未执行。"
    "不要原样重试；改用无需审批的方式，或向用户说明被阻塞的操作和原因。"
)
USER_REJECT_MESSAGE = (
    "用户拒绝了这次工具调用，未执行。不要原样重试或绕过；"
    "调整方案，或询问用户下一步。"
)


class NoFinalAnswerError(RuntimeError):
    pass


class ApprovalAborted(RuntimeError):
    pass


class InvalidApprovalRequestError(RuntimeError):
    pass


class InterruptionRecoveryError(RuntimeError):
    pass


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
    if settings.reasoning_effort is not None:
        # LiteLLM 的 opencode_go 路由未声明 reasoning_effort，走 extra_body 透传。
        model_kwargs["extra_body"] = {"reasoning_effort": settings.reasoning_effort}
    kwargs: dict[str, Any] = {
        "model": settings.model,
        "api_key": api_key,
        "model_kwargs": model_kwargs,
        "max_retries": 3,
    }
    if settings.request_timeout is not None:
        kwargs["request_timeout"] = settings.request_timeout
    return ChatLiteLLM(**kwargs)


NETWORK_DISABLED_ENV = "OMN_DISABLE_NETWORK"
_BLOCKED_NETWORK_ENV_KEYS = {
    "ALL_PROXY",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "PIP_INDEX_URL",
    "UV_DEFAULT_INDEX",
    "UV_INDEX_URL",
}
_BLOCKED_NETWORK_COMMAND = re.compile(
    r"(?i)(?:"
    r"\b(?:curl|wget|invoke-webrequest|invoke-restmethod|irm|iwr|ssh|scp|sftp|ftp|"
    r"telnet|nc|ncat|nslookup|ping|tracert)\b"
    r"|\bgit\s+(?:-[^\s]+\s+)*(?:fetch|clone|pull|push|ls-remote|submodule)\b"
    r"|\b(?:pip3?|python(?:\.exe)?\s+-m\s+pip)\s+(?:-[^\s]+\s+)*"
    r"(?:download|index|search)\b"
    r"|\b(?:npm|pnpm|yarn)\b[^|&;]*\b(?:install|add|update|fetch)\b"
    r"|\burllib\.request\b|\brequests\.(?:get|post|put|patch|delete|request|Session)\b"
    r"|\bhttpx\b|\baiohttp\b|\bhttp\.client\b|\bsocket\.socket\b"
    r"|\b(?:PIP_NO_INDEX|UV_OFFLINE|GIT_ALLOW_PROTOCOL|HTTP_PROXY|HTTPS_PROXY|"
    r"ALL_PROXY|NO_PROXY)\b"
    r"|https?://"
    r")"
)


def network_disabled() -> bool:
    return os.environ.get(NETWORK_DISABLED_ENV, "").strip().lower() not in (
        "",
        "0",
        "false",
    )


def shell_env() -> dict[str, str]:
    """只返回 shell 命令需要的环境变量，避免把密钥带进子进程。"""
    env = {key: value for key, value in os.environ.items() if key.upper() in SHELL_ENV_ALLOWLIST}
    if network_disabled():
        for key in list(env):
            if key.upper() in _BLOCKED_NETWORK_ENV_KEYS:
                env.pop(key)
        dead_proxy = "http://127.0.0.1:9"
        env.update(
            {
                "HTTP_PROXY": dead_proxy,
                "HTTPS_PROXY": dead_proxy,
                "ALL_PROXY": dead_proxy,
                "NO_PROXY": "",
                "PIP_NO_INDEX": "1",
                "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                "UV_OFFLINE": "1",
                "GIT_ALLOW_PROTOCOL": "file",
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
    return env


class OfflineShellBackend(LocalShellBackend):
    """Benchmark mode: reject network commands before they reach the shell."""

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        if isinstance(command, str) and _BLOCKED_NETWORK_COMMAND.search(command):
            return ExecuteResponse(
                output="Error: network access is disabled in offline benchmark mode.",
                exit_code=1,
                truncated=False,
            )
        return super().execute(command, timeout=timeout)


def build_backend(resolved_path: Path) -> CompositeBackend:
    backend_cls = OfflineShellBackend if network_disabled() else LocalShellBackend
    return CompositeBackend(
        default=backend_cls(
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
        interrupt_on=_approval_gate(permission, extra_tool_names) or None,
        checkpointer=checkpointer,
        debug=False,
    )


def _session_filename(session: str) -> str:
    """把会话名转成安全的文件名，附加短哈希避免不同会话重名。"""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", session).strip("._") or "default"
    digest = hashlib.sha256(session.encode("utf-8")).hexdigest()[:8]
    return f"{safe}-{digest}.sqlite"


def ensure_omn_dir(resolved_path: Path) -> Path:
    """创建并校验工作区的 `.omn` 目录；POSIX 下收紧到 0700。"""
    omn_path = resolved_path / paths.OMN_DIR_NAME
    if omn_path.is_symlink() or omn_path.is_junction():
        raise RuntimeError(f"refusing to use a linked history directory: {omn_path}")
    omn_path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        omn_path.chmod(0o700)  # 会话和 trace 都是明文，只允许当前用户进入
    gitignore = omn_path / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*\n", encoding="utf-8")
    return omn_path


@contextmanager
def build_checkpointer(
    resolved_path: Path,
    session: str,
) -> Generator[SqliteSaver, None, None]:
    """打开当前会话专属的 SQLite checkpointer。

    每个会话使用独立数据库，避免多个会话同时写同一个文件触发锁。
    """
    omn_dir = ensure_omn_dir(resolved_path)
    db_path = omn_dir / _session_filename(session)
    with SqliteSaver.from_conn_string(str(db_path)) as saver:
        yield saver


def _message_text(message: Any) -> str:
    text = getattr(message, "text", "")
    return text if isinstance(text, str) else str(text)


def _format_args(args: Any) -> str:
    if isinstance(args, str):
        return args
    return json.dumps(args, ensure_ascii=False, default=str)


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + "..."


def _redact(value: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        if secret:
            value = value.replace(secret, "[redacted]")
    return value


def _redact_truncate(value: str, limit: int, secrets: tuple[str, ...]) -> str:
    """先脱敏再截断，避免 secret 跨过截断点时露出前缀。"""
    return _truncate(_redact(value, secrets), limit)


def _sanitize_display(value: str, *, keep_newlines: bool = False) -> str:
    """把终端控制字符转成可见转义，防止模型文本伪造或清屏。"""
    parts: list[str] = []
    for char in value:
        if (char == "\n" and keep_newlines) or char == "\t":
            parts.append(char)
        elif unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"}:
            parts.append(f"\\x{ord(char):02x}")
        else:
            parts.append(char)
    return "".join(parts)


def _is_tty(stream: Any) -> bool:
    try:
        return stream is not None and stream.isatty()
    except (AttributeError, OSError, ValueError):
        return False


def _make_console(stream: Any) -> Console:
    terminal = _is_tty(stream)
    return Console(
        file=stream,
        soft_wrap=True,
        highlight=True,
        emoji=False,
        force_terminal=terminal,
    )


def _preview(value: str, limit: int = APPROVAL_PREVIEW_LIMIT) -> str:
    if len(value) <= limit:
        return value
    return f"{value[:limit]}...（已截断，共 {len(value)} 字符）"


def _format_action(
    name: str,
    args: dict[str, Any],
    redactions: tuple[str, ...],
) -> list[str]:
    if name == "execute" and isinstance(args.get("command"), str):
        return [
            "运行位置：你的机器，使用你的权限",
            f"参数：{_redact(_format_args(args), redactions)}",
        ]
    if name == "delete" and isinstance(args.get("file_path"), str):
        return [f"参数：{_redact(_format_args(args), redactions)}"]
    if name == "write_file" and isinstance(args.get("file_path"), str):
        lines = [f"文件：{_redact(str(args['file_path']), redactions)}"]
        content = args.get("content")
        if isinstance(content, str):
            lines.append(f"内容预览：{_preview(_redact(content, redactions))}")
        return lines
    if name == "edit_file" and isinstance(args.get("file_path"), str):
        lines = [f"文件：{_redact(str(args['file_path']), redactions)}"]
        for label, key in (("替换前", "old_string"), ("替换后", "new_string")):
            value = args.get(key)
            if isinstance(value, str):
                lines.append(f"{label}：{_preview(_redact(value, redactions))}")
        if "replace_all" in args:
            lines.append(f"全部替换：{'是' if args.get('replace_all') else '否'}")
        return lines
    return [_preview(_redact(_format_args(args), redactions))]


def _print_progress(
    node: str,
    message: Any,
    redactions: tuple[str, ...],
    console: Console,
) -> str | None:
    """打印一条模型或工具更新；有最终回答时返回文本。"""
    if node == "model":
        tool_calls = getattr(message, "tool_calls", None) or []
        if tool_calls:
            for tool_call in tool_calls:
                name = escape(
                    _sanitize_display(
                        _redact(str(tool_call.get("name", "tool")), redactions)
                    )
                )
                args = _sanitize_display(
                    _redact_truncate(
                        _format_args(tool_call.get("args", {})),
                        ARG_LIMIT,
                        redactions,
                    )
                )
                console.print(
                    f"[bold cyan]->[/] [bold]{name}[/] [dim]{escape(args)}[/]"
                )
            return None
        text = _message_text(message).strip()
        return text or None
    if node == "tools":
        name = escape(
            _sanitize_display(
                _redact(str(getattr(message, "name", None) or "tool"), redactions)
            )
        )
        summary = _sanitize_display(
            " ".join(
                _redact_truncate(
                    _message_text(message), RESULT_LIMIT, redactions
                ).split()
            )
        )
        console.print(f"[green]<-[/] [bold]{name}[/] [dim]{escape(summary)}[/]")
    return None


def _stream_once(
    agent: Any,
    request: Any,
    config: dict[str, Any],
    redactions: tuple[str, ...],
    final: str | None,
    console: Console,
) -> tuple[list[Any], str | None]:
    """跑一次流，收集中断和最后一个最终回答。"""
    pending: list[Any] = []
    for update in agent.stream(request, config=config, stream_mode="updates"):
        if not isinstance(update, dict):
            continue
        interrupts = update.get("__interrupt__")
        if interrupts:
            pending.extend(interrupts)
            continue
        for node, payload in update.items():
            if not isinstance(payload, dict):
                continue
            for message in payload.get("messages", []) or []:
                text = _print_progress(node, message, redactions, console)
                if text:
                    final = text
    return pending, final


def _approval_parts(value: Any) -> tuple[list[Any], list[Any]]:
    """校验一个审批请求，返回动作和审阅配置。"""
    if not isinstance(value, dict):
        raise InvalidApprovalRequestError("unexpected interrupt payload")
    actions = value.get("action_requests")
    configs = value.get("review_configs", [])
    if not isinstance(actions, list) or not actions:
        raise InvalidApprovalRequestError("approval request has no actions")
    if not isinstance(configs, list) or len(configs) != len(actions):
        raise InvalidApprovalRequestError(
            "review config count does not match action count"
        )
    return actions, configs


def _decisions_for(
    actions: list[Any],
    configs: list[Any],
    decide: Callable[[dict[str, Any]], bool | str] | None,
    show_actions: bool,
    redactions: tuple[str, ...],
    console: Console,
) -> list[dict[str, str]]:
    """逐个动作询问决定，并在恢复前校验整批。"""
    decisions: list[dict[str, str]] = []
    for index, action in enumerate(actions, 1):
        if not isinstance(action, dict):
            raise InvalidApprovalRequestError("invalid approval action")
        name = action.get("name")
        if not isinstance(name, str) or not name:
            raise InvalidApprovalRequestError("approval action has no tool name")
        args = action.get("args")
        if not isinstance(args, dict):
            args = {}

        display_name = escape(_sanitize_display(name))
        if show_actions and decide is not None:
            console.print(
                f"[bold yellow]\\[{index}/{len(actions)}][/] "
                f"[yellow]需要批准：[/][bold]{display_name}[/]"
            )
            for line in _format_action(name, args, redactions):
                console.print(
                    _sanitize_display(line), style="dim", markup=False
                )

        result = False if decide is None else decide(action)
        if not isinstance(result, (bool, str)) or (
            isinstance(result, str) and not result.strip()
        ):
            raise InvalidApprovalRequestError(
                "approver returned an invalid decision"
            )
        approved = result is True
        reason = result.strip() if isinstance(result, str) else None

        if decide is None:
            console.print(
                f"[red]rejected (non-interactive)[/]: {display_name}"
            )
        else:
            color = "green" if approved else "red"
            word = "approved" if approved else "rejected"
            console.print(f"[{color}]{word}[/]: {display_name}")

        decision = {"type": "approve" if approved else "reject"}
        if reason is not None:
            decision["message"] = reason
        elif decide is None:
            decision["message"] = AUTO_REJECT_MESSAGE
        elif not approved:
            decision["message"] = USER_REJECT_MESSAGE
        decisions.append(decision)

    for action, review, decision in zip(actions, configs, decisions):
        if not isinstance(review, dict):
            raise InvalidApprovalRequestError("invalid review config")
        if review.get("action_name") != action["name"]:
            raise InvalidApprovalRequestError(
                "review config does not match its action"
            )
        allowed = review.get("allowed_decisions")
        if not isinstance(allowed, list):
            raise InvalidApprovalRequestError(
                "review config has no allowed decisions"
            )
        if decision["type"] not in allowed:
            raise InvalidApprovalRequestError(
                f"decision not allowed for {action['name']}"
            )
    return decisions


def _build_resume(
    pending: list[Any],
    decide: Callable[[dict[str, Any]], bool | str] | None,
    show_actions: bool,
    redactions: tuple[str, ...],
    console: Console,
) -> dict[str, dict[str, Any]]:
    """为所有待处理中断构造恢复映射。"""
    resume: dict[str, dict[str, Any]] = {}
    for interrupt in pending:
        value = getattr(interrupt, "value", None)
        if isinstance(value, dict) and value.get("type") == "mcp_elicitation":
            payload = {
                "responses": {
                    request["key"]: {"action": "decline"}
                    for request in value.get("requests", [])
                }
            }
        else:
            actions, configs = _approval_parts(value)
            payload = {
                "decisions": _decisions_for(
                    actions,
                    configs,
                    decide,
                    show_actions,
                    redactions,
                    console,
                )
            }
        interrupt_id = getattr(interrupt, "id", None)
        if not isinstance(interrupt_id, str) or not interrupt_id:
            raise InvalidApprovalRequestError("interrupt has no id")
        resume[interrupt_id] = payload
    return resume


def _resume_command(
    pending: list[Any],
    resume: dict[str, dict[str, Any]],
) -> Command:
    """单个中断直接传 payload，多个中断用 ID 映射。"""
    if len(pending) == 1:
        return Command(resume=resume[pending[0].id])
    return Command(resume=resume)


INTERRUPTION_MESSAGE = (
    "The user interrupted the previous turn. Cancel its unfinished work. "
    "Use the preserved conversation and follow the user's next message; "
    "do not resume the interrupted work unless explicitly asked."
)


def _record_interruption(agent: Any, config: dict[str, Any]) -> None:
    try:
        agent.update_state(
            config,
            {"messages": [{"role": "user", "content": INTERRUPTION_MESSAGE}]},
        )
    except Exception as exc:
        raise InterruptionRecoveryError(
            f"cannot preserve the interrupted turn: {exc}"
        ) from exc


def run(
    agent: Any,
    task: str,
    config: dict[str, Any],
    redactions: tuple[str, ...] = (),
    decide: Callable[[dict[str, Any]], bool | str] | None = None,
    show_actions: bool = True,
    console: Console | None = None,
    approval_console: Console | None = None,
) -> str:
    """运行一次任务，遇到审批暂停时继续，直到拿到最终回答。"""
    if console is None:
        console = _make_console(sys.stdout)
    if approval_console is None:
        approval_console = console
    final: str | None = None
    # 每次运行重新扫描 skills，避免同 session 复用旧缓存。
    request: Any = {
        "messages": [{"role": "user", "content": task}],
        "skills_metadata": None,
    }

    try:
        while True:
            pending, final = _stream_once(
                agent, request, config, redactions, final, console
            )
            if not pending:
                break

            resume = _build_resume(
                pending, decide, show_actions, redactions, approval_console
            )
            request = _resume_command(pending, resume)
    except (KeyboardInterrupt, ApprovalAborted):
        _record_interruption(agent, config)
        raise

    if not final:
        raise NoFinalAnswerError("agent produced no final answer")
    return final
