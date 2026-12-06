import hashlib
import json
import platform
import re
import sys
import textwrap
import uuid
from collections.abc import Generator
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
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.sqlite import SqliteSaver

from oh_my_minicode.backend import FileRouteCompositeBackend
from oh_my_minicode.middleware import ShellPolicyMiddleware

DEFAULT_MODEL = "hy4-flash"
BASE_URL = "https://opencode.ai/inference/go/openai/v1"
USER_AGENT = "oh-my-minicode/0.1"
SESSION_NAMESPACE = uuid.UUID("6f1a7f1e-6f6f-4f6f-8f6f-6f6f6f6f6f6f")

MEMORY_PROMPT = "<agent_memory>\n{agent_memory}\n</agent_memory>\n"

EXECUTE_DESCRIPTION = (
    "在主机上执行 shell 命令，工作目录为工作区根目录。"
    "这不是隔离的沙箱：命令以调用者的权限运行。"
    "执行前会经过策略检查；破坏性删除、推 main/强推、丢弃未提交修改、"
    "读取密钥/环境变量、提权等会被拒绝。"
    "策略拒绝是最终结果：不要重试同一条命令，也不要换工具绕过；"
    "换一种安全的做法，或让用户手动执行。"
    "请使用主机路径或相对于工作区根目录的路径。"
)

ARG_LIMIT = 500
RESULT_LIMIT = 1000


class NoFinalAnswerError(RuntimeError):
    pass


def build_model(api_key: str, session: str | None) -> ChatOpenAI:
    headers = {"User-Agent": USER_AGENT}
    if session:
        headers["x-opencode-session"] = str(uuid.uuid5(SESSION_NAMESPACE, session))
    return ChatOpenAI(
        model=DEFAULT_MODEL,
        base_url=BASE_URL,
        api_key=api_key,
        use_responses_api=False,
        request_timeout=300,
        default_headers=headers,
    )


def build_backend(resolved_path: Path) -> CompositeBackend:
    return FileRouteCompositeBackend(
        default=LocalShellBackend(root_dir=resolved_path, inherit_env=True),
        routes={
            # Filesystem permissions reject execution-capable defaults unless
            # every permission path is route-scoped; keep file tools on a
            # non-execution backend and execute on the default.
            "/": FilesystemBackend(root_dir=resolved_path, virtual_mode=True),
            "/large_tool_results/": StateBackend(),
            "/conversation_history/": StateBackend(),
        },
    )


def build_memory(backend: CompositeBackend) -> MemoryMiddleware:
    return MemoryMiddleware(
        backend=backend,
        sources=["/AGENTS.md"],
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
        - execute 工具在工作区根目录启动，并使用宿主路径，包括绝对路径。

        命令是非交互式的。不要等待 stdin、提问或请求批准。
        不要读取或打印 API 密钥、token、.env 文件、凭据或私钥。
        当某个子任务受益于隔离时，可以通过 task 工具使用一个通用子代理。
        直接开始工作，最后给出简洁的最终答案。
        """
    )


def build_agent(
    model: ChatOpenAI,
    resolved_path: Path,
    checkpointer: Any = None,
):
    backend = build_backend(resolved_path)
    memory = build_memory(backend)
    shell_policy = ShellPolicyMiddleware(resolved_path)
    register_harness_profile(
        f"openai:{DEFAULT_MODEL}",
        HarnessProfile(tool_description_overrides={"execute": EXECUTE_DESCRIPTION}),
    )
    system_prompt = build_system_prompt(resolved_path)
    return create_deep_agent(
        model=model,
        system_prompt=system_prompt,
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
                paths=["/.env", "/.git", "/.git/**"],
                mode="deny",
            ),
        ],
        middleware=[memory, shell_policy],
        subagents=[
            {
                "name": "general-purpose",
                "description": "General-purpose subagent for isolated subtasks.",
                "system_prompt": system_prompt,
                "middleware": [memory, shell_policy],
            }
        ],
        checkpointer=checkpointer,
        debug=False,
    )


def _session_filename(session: str) -> str:
    """把会话名转成安全的文件名，附加短哈希避免不同会话重名。"""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", session).strip("._") or "default"
    digest = hashlib.sha256(session.encode("utf-8")).hexdigest()[:8]
    return f"{safe}-{digest}.sqlite"


@contextmanager
def build_checkpointer(
    resolved_path: Path,
    session: str,
) -> Generator[SqliteSaver, None, None]:
    """打开当前会话专属的 SQLite checkpointer。

    每个会话使用独立数据库，避免多个会话同时写同一个文件触发锁。
    """
    omn_dir = resolved_path / ".omn"
    if omn_dir.is_symlink():
        raise RuntimeError(f"refusing to use a symlinked history directory: {omn_dir}")
    omn_dir.mkdir(parents=True, exist_ok=True)
    gitignore = omn_dir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*\n", encoding="utf-8")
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


def _write_progress(err: Any, line: str) -> None:
    """把一行进度写到 err；stderr 关闭或编码失败时静默跳过，不影响最终回答。"""
    try:
        print(line, file=err)
    except (OSError, UnicodeEncodeError):
        pass


def run(
    agent: Any,
    task: str,
    config: dict[str, Any],
    err: Any,
    redactions: tuple[str, ...] = (),
) -> str:
    final: str | None = None
    for update in agent.stream(
        {"messages": [{"role": "user", "content": task}]},
        config=config,
        stream_mode="updates",
    ):
        if not isinstance(update, dict):
            continue
        for node, payload in update.items():
            if not isinstance(payload, dict):
                continue
            for message in payload.get("messages", []) or []:
                if node == "model":
                    tool_calls = getattr(message, "tool_calls", None) or []
                    if tool_calls:
                        for tool_call in tool_calls:
                            name = tool_call.get("name", "tool")
                            args = _truncate(_format_args(tool_call.get("args", {})), ARG_LIMIT)
                            _write_progress(err, _redact(f"tool: {name} {args}", redactions))
                    else:
                        text = _message_text(message).strip()
                        if text:
                            final = text
                elif node == "tools":
                    name = getattr(message, "name", None) or "tool"
                    summary = _truncate(_message_text(message), RESULT_LIMIT)
                    _write_progress(err, _redact(f"tool: {name} {summary}", redactions))

    if not final:
        raise NoFinalAnswerError("agent produced no final answer")
    return final
