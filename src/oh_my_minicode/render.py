"""CLI 输出渲染、终端清洗和脱敏。"""

import json
import unicodedata
from typing import Any

from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape

from oh_my_minicode.deepagents_contract import STREAM_MODEL_NODE, STREAM_TOOLS_NODE

ARG_LIMIT = 160
RESULT_LIMIT = 200
APPROVAL_PREVIEW_LIMIT = 2000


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


def sanitize_display(value: str, *, keep_newlines: bool = False) -> str:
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


def is_tty(stream: Any) -> bool:
    try:
        return stream is not None and stream.isatty()
    except (AttributeError, OSError, ValueError):
        return False


def make_console(stream: Any) -> Console:
    terminal = is_tty(stream)
    return Console(
        file=stream,
        soft_wrap=True,
        highlight=True,
        emoji=False,
        force_terminal=terminal,
    )


def print_final(text: str, console: Console) -> None:
    text = sanitize_display(text, keep_newlines=True)
    if console.is_terminal:
        console.print(Markdown(text))
        return
    stream = console.file
    stream.write(text if text.endswith("\n") else f"{text}\n")
    stream.flush()


def print_error(console: Console, message: str) -> None:
    console.print(f"[red]error:[/] {escape(sanitize_display(message))}")


def _preview(value: str, limit: int = APPROVAL_PREVIEW_LIMIT) -> str:
    if len(value) <= limit:
        return value
    return f"{value[:limit]}...（已截断，共 {len(value)} 字符）"


def format_action(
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


def print_progress(
    node: str,
    message: Any,
    redactions: tuple[str, ...],
    console: Console,
) -> str | None:
    """打印一条模型或工具更新；有最终回答时返回文本。"""
    if node == STREAM_MODEL_NODE:
        tool_calls = getattr(message, "tool_calls", None) or []
        if tool_calls:
            for tool_call in tool_calls:
                name = escape(
                    sanitize_display(_redact(str(tool_call.get("name", "tool")), redactions))
                )
                args = sanitize_display(
                    _redact_truncate(
                        _format_args(tool_call.get("args", {})),
                        ARG_LIMIT,
                        redactions,
                    )
                )
                console.print(f"[bold cyan]->[/] [bold]{name}[/] [dim]{escape(args)}[/]")
            return None
        text = _message_text(message).strip()
        return text or None
    if node == STREAM_TOOLS_NODE:
        name = escape(
            sanitize_display(_redact(str(getattr(message, "name", None) or "tool"), redactions))
        )
        summary = sanitize_display(
            " ".join(_redact_truncate(_message_text(message), RESULT_LIMIT, redactions).split())
        )
        console.print(f"[green]<-[/] [bold]{name}[/] [dim]{escape(summary)}[/]")
    return None
