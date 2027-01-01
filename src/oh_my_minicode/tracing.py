"""可选的 Tracekit 记录和导出。"""

import subprocess
import sys
from pathlib import Path

import tracekit
from rich.console import Console
from rich.markup import escape

from oh_my_minicode.paths import OMN_DIR_NAME
from oh_my_minicode.render import make_console, sanitize_display


def start_trace(name: str):
    """用 Tracekit 启动（或复用）本机 dev signer 并开始记录本次运行。"""
    return tracekit.instrument(name)


def _flush_trace() -> None:
    from tracekit import autotrace

    autotrace.flush()


def export_trace(
    handle,
    resolved_path: Path,
    console: Console | None = None,
) -> None:
    """把本次 Tracekit 记录导出到工作区 .omn/；失败只警告，不影响任务结果。"""
    # shortcut: `tracekit last` 取最新一条 run；并行会话同时跑时应改用 export --run <id>。
    out = resolved_path / OMN_DIR_NAME / "last.tkb"
    if console is None:
        console = make_console(sys.stderr)
    try:
        _flush_trace()
        handle.close("omn finished")
        result = subprocess.run(
            [sys.executable, "-m", "tracekit", "last", "-o", str(out)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode == 0:
            status = "已导出并校验" if "VERIFIED" in result.stdout else "已导出"
            console.print(f"[green]trace: {status}到 {escape(str(out))}[/]")
        else:
            console.print(
                f"[yellow]trace: 导出失败（exit {result.returncode}）；"
                f'重试：tracekit last -o "{escape(str(out))}"[/]'
            )
    except Exception as exc:  # noqa: BLE001 - tracing must not fail the task
        console.print(f"[yellow]trace: 导出失败：{escape(sanitize_display(str(exc)))}[/]")
