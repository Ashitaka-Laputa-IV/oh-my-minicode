import hashlib
import json
import platform
import re
import sys
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from deepagents import (
    HarnessProfile,
    MemoryMiddleware,
    create_deep_agent,
    register_harness_profile,
)
from deepagents.backends import CompositeBackend, LocalShellBackend, StateBackend
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.sqlite import SqliteSaver

DEFAULT_MODEL = "hy4-flash"
BASE_URL = "https://opencode.ai/inference/go/openai/v1"
USER_AGENT = "oh-my-minicode/0.1"
SESSION_NAMESPACE = uuid.UUID("6f1a7f1e-6f6f-4f6f-8f6f-6f6f6f6f6f6f")

MEMORY_PROMPT = "<agent_memory>\n{agent_memory}\n</agent_memory>\n"

EXECUTE_DESCRIPTION = (
    "Run a shell command on the host in the workspace root. "
    "This is not an isolated sandbox: commands run with the caller's permissions. "
    "Use host paths or paths relative to the workspace root."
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
    return CompositeBackend(
        default=LocalShellBackend(root_dir=resolved_path, inherit_env=True),
        routes={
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
    return f"""You are a minimal one-shot coding agent.

The workspace root is {resolved_path}.
You are running on {platform.system()} ({sys.platform}); commands use {shell}.
File tools accept only virtual workspace paths starting with `/`.
For example, `/src/app.py` means:
{resolved_path / 'src' / 'app.py'}.
Do not pass host absolute paths such as C:\\Users\\... to file tools; they are rejected.
The execute tool starts in the workspace root and uses host paths, including absolute paths.

Commands are non-interactive. Do not wait for stdin, ask questions, or request approval.
Do not read or print API keys, tokens, .env files, credentials, or private keys.
A general-purpose subagent is available through the task tool when a subtask benefits from isolation.
Work directly and finish with a concise final answer.
"""


def build_agent(
    model: ChatOpenAI,
    resolved_path: Path,
    checkpointer: Any = None,
):
    backend = build_backend(resolved_path)
    memory = build_memory(backend)
    register_harness_profile(
        f"openai:{DEFAULT_MODEL}",
        HarnessProfile(tool_description_overrides={"execute": EXECUTE_DESCRIPTION}),
    )
    system_prompt = build_system_prompt(resolved_path)
    return create_deep_agent(
        model=model,
        system_prompt=system_prompt,
        backend=backend,
        middleware=[memory],
        subagents=[
            {
                "name": "general-purpose",
                "description": "General-purpose subagent for isolated subtasks.",
                "system_prompt": system_prompt,
                "middleware": [memory],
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
    """把 agent 的 updates 流转成 stderr 进度，并返回最终回答。

    model 节点有 tool_calls 时打印工具名和参数；没有 tool_calls 时把文本记为最终回答。
    tools 节点打印工具名和截断后的结果摘要。
    进度文本里的 secret 会替换成 [redacted]。
    """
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
