import asyncio
import hashlib
import json
import os
import platform
import re
import sys
import textwrap
import time
import unicodedata
import uuid
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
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
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from rich.console import Console
from rich.markup import escape

from oh_my_minicode import paths
from oh_my_minicode.config import Settings
from oh_my_minicode.constants import GATED_TOOLS
from oh_my_minicode.middleware import ShellPolicyMiddleware
from oh_my_minicode.policy import check_command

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

EXECUTE_DESCRIPTION = (
    "在主机上执行 shell 命令，工作目录为工作区根目录。"
    "这不是隔离的沙箱：命令以调用者的权限运行。"
    "执行前会经过策略检查；破坏性删除、推 main/强推、丢弃未提交修改、"
    f"读写取密钥/环境变量、git、{paths.OMN_DIR_NAME}/和提权等会被拒绝。"
    "策略拒绝是最终结果：不要重试同一条命令，也不要换工具绕过；"
    "换一种安全的做法，或让用户手动执行。"
    "请使用主机路径或相对于工作区根目录的路径。"
)


class NoFinalAnswerError(RuntimeError):
    pass


class ApprovalAborted(RuntimeError):
    pass


class InvalidApprovalRequestError(RuntimeError):
    pass


class InterruptionRecoveryError(RuntimeError):
    pass


def _is_transient_model_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        return status in {408, 429} or 500 <= status <= 599
    return isinstance(exc, (TimeoutError, ConnectionError))


class RetryChatLiteLLM(ChatLiteLLM):
    """只重试瞬态 provider 错误，不在响应解析层重复模型调用。"""

    def completion_with_retry(self, run_manager: Any = None, **kwargs: Any) -> Any:
        for attempt in range(3):
            try:
                return self.client.completion(**kwargs)
            except Exception as exc:
                if attempt == 2 or not _is_transient_model_error(exc):
                    raise
                time.sleep(2**attempt)

    async def acompletion_with_retry(
        self, run_manager: Any = None, **kwargs: Any
    ) -> Any:
        for attempt in range(3):
            try:
                return await self.client.acompletion(**kwargs)
            except Exception as exc:
                if attempt == 2 or not _is_transient_model_error(exc):
                    raise
                await asyncio.sleep(2**attempt)


def _approval_gate(
    extra_tool_names: Sequence[str] = (),
) -> dict[str, dict[str, list[str]]]:
    """生成 deepagents 的 interrupt_on 配置：受控工具只允许批准或拒绝。"""
    return {
        name: {"allowed_decisions": ["approve", "reject"]}
        for name in (*GATED_TOOLS, *extra_tool_names)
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
        "max_retries": 0,
    }
    if settings.request_timeout is not None:
        kwargs["request_timeout"] = settings.request_timeout
    return RetryChatLiteLLM(**kwargs)


def shell_env() -> dict[str, str]:
    """只返回 shell 命令需要的环境变量，避免把密钥带进子进程。"""
    return {key: value for key, value in os.environ.items() if key.upper() in SHELL_ENV_ALLOWLIST}


def build_backend(resolved_path: Path) -> CompositeBackend:
    return CompositeBackend(
        default=LocalShellBackend(root_dir=resolved_path, env=shell_env(), inherit_env=False),
        routes={
            # permissions 不允许和可执行 default 共存，除非所有 permission
            # 路径都在 route 下；所以文件工具单独走 `/` route，execute 留在默认 backend。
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


def build_system_prompt(resolved_path: Path) -> str:
    shell = "cmd.exe" if platform.system() == "Windows" else "the host shell"
    return textwrap.dedent(
        f"""\
        你是一个最小的单次运行编码代理。

        工作区根目录是 {resolved_path}。
        你运行在 {platform.system()} ({sys.platform}) 上；命令使用 {shell}。

        文件工具：
        - 只接受以 `/` 开头的虚拟工作区路径。
        - 例如 `/src/app.py` 表示 {resolved_path / 'src' / 'app.py'}。
        - 不要把 `C:\\Users\\...` 这类宿主绝对路径传给文件工具；它们会被拒绝。
        - 调用文件工具时必须显式给出路径：`ls`/`read_file` 给完整路径，`glob`/`grep` 的 `path` 不能省略，根目录写 `/`；不要依赖默认值。
        - execute 工具在工作区根目录启动，并使用宿主路径，包括绝对路径。

        命令是非交互式的。不要等待 stdin、向用户提问或在回答里请求批准。
        {"、".join(GATED_TOOLS)} 由外层客户端在执行前处理审批；交互环境会询问用户，非交互或自动批准模式可能直接执行。
        MCP 工具名以 server_ 开头，属于外部服务；它们同样由外层客户端审批。
        工具被拒绝时，不要重试同一调用，也不要用另一个工具绕过；改用不绕过审批的做法，或给出最终回答。
        不要读取或打印 API 密钥、token、.env 文件、凭据或私钥。
        当某个子任务受益于隔离时，可以通过 task 工具使用一个通用子代理。
        直接开始工作，最后给出简洁的最终答案。
        """
    )


def build_agent(
    model: ChatLiteLLM,
    resolved_path: Path,
    checkpointer: Any = None,
    *,
    use_approval: bool = True,
    extra_tools: Sequence[Any] | None = None,
):
    if use_approval and checkpointer is None:
        raise ValueError("approval gate requires a checkpointer")
    extra_tools = list(extra_tools or ())
    extra_tool_names = [str(getattr(tool, "name", "")) for tool in extra_tools]
    if any(not name for name in extra_tool_names):
        raise ValueError("extra tools must have names")
    if len(set(extra_tool_names)) != len(extra_tool_names):
        raise ValueError("extra tool names must be unique")
    backend = build_backend(resolved_path)
    memory = build_memory(backend)
    shell_policy = ShellPolicyMiddleware(resolved_path)
    # 暴漏 compact 工具, 让 agent 能够主动压缩上下文
    compact = create_summarization_tool_middleware(model, backend)
    system_prompt = build_system_prompt(resolved_path)
    # 只在工作区有 skills/ 时启用；否则 SkillsMiddleware 会把缺失目录警告
    # 注入每次模型调用的系统提示词。
    skills = [paths.SKILLS_PATH] if (resolved_path / "skills").is_dir() else None
    subagent = {
        "name": "general-purpose",
        "description": "用于隔离子任务的通用子代理。",
        "system_prompt": system_prompt,
        "middleware": [memory, shell_policy],
    }
    if skills is not None:
        subagent["skills"] = skills
    # ChatLiteLLM 上报的 ls_provider 是 `litellm`，deepagents 按它匹配 profile。
    register_harness_profile(
        "litellm",
        HarnessProfile(tool_description_overrides={"execute": EXECUTE_DESCRIPTION}),
    )
    return create_deep_agent(
        model=model,
        system_prompt=system_prompt,
        tools=extra_tools or None,
        backend=backend,
        permissions=[
            FilesystemPermission(
                operations=["read", "write"],
                paths=[
                    "/.env.example",
                    "/.env.sample",
                    "/.env.template",
                    "/**/.env.example",
                    "/**/.env.sample",
                    "/**/.env.template",
                ],
                mode="allow",
            ),
            FilesystemPermission(
                operations=["read"],
                paths=["/**/.env", "/**/.env.*", "/**/.git/**"],
                mode="deny",
            ),
            FilesystemPermission(
                operations=["read"],
                paths=["/.env.*"],
                mode="deny",
            ),
            FilesystemPermission(
                operations=["read", "write"],
                paths=[
                    "/.env",
                    "/.git",
                    "/.git/**",
                    paths.OMN_VIRTUAL_PATH,
                    f"{paths.OMN_VIRTUAL_PATH}/**",
                ],
                mode="deny",
            ),
        ],
        middleware=[memory, shell_policy, compact],
        skills=skills,
        subagents=[subagent],
        interrupt_on=_approval_gate(extra_tool_names) if use_approval else None,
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
        policy_reason = None
        if name == "execute":
            command = args.get("command")
            if isinstance(command, str):
                policy_reason = check_command(command, Path("."))

        if policy_reason is not None:
            approved = False
            console.print(f"[red]rejected (policy)[/]: {display_name}")
            decision = {"type": "reject", "message": policy_reason}
        else:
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
                decision["message"] = (
                    "Rejected automatically because this session is not "
                    "interactive and --yes was not passed. The tool was not "
                    "executed. Do not retry unless the user asks."
                )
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
