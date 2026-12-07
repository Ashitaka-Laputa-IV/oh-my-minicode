import argparse
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import tracekit
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape

from oh_my_minicode.agent import (
    GATED_TOOLS,
    ApprovalAborted,
    _is_tty,
    _make_console,
    _sanitize_display,
    build_agent,
    build_checkpointer,
    build_model,
    run,
)

KEY_ENV = "OPENCODE_GO_API_KEY"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omn",
        description="在工作区中运行一次性代码代理。",
        epilog=(
            f"运行前请设置 {KEY_ENV}。"
            "历史记录保存在 <path>/.omn/<session>.sqlite 下，并已被 git 忽略。"
            "execute 工具在主机上以你的权限运行 shell 命令，并受固定策略限制；"
            ".env/.git 由文件权限保护。这不是沙箱。"
            f"{'、'.join(GATED_TOOLS)} 会先暂停等待审批；"
            "非终端环境默认拒绝，--yes 自动批准。"
            "退出码：0 有最终回答，1 运行中止或没有最终回答，2 还没开始。"
        ),
    )
    parser.add_argument(
        "--path",
        default=str(Path.cwd()),
        help="工作区绝对目录（默认：当前目录）。",
    )
    parser.add_argument(
        "--session",
        default="default",
        help="会话名称（默认：default）。",
    )
    parser.add_argument(
        "--trace",
        action="store_true",
        help="用 Tracekit 记录并签名本次运行（默认关闭）。",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="自动批准需要审批的工具调用；只对本次运行有效。",
    )
    parser.add_argument("--task", required=True, help="要执行的任务。")
    return parser


def _reconfigure_streams() -> None:
    """固定 UTF-8，避免 Windows 重定向或非 UTF-8 code page 下输出中文/emoji 报错。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="backslashreplace")


def _flush_trace() -> None:
    from tracekit import autotrace

    autotrace.flush()


def _export_trace(
    handle,
    resolved_path: Path,
    console: Console | None = None,
) -> None:
    """把本次 Tracekit 记录导出到工作区 .omn/；失败只警告，不影响任务结果。"""
    # shortcut: `tracekit last` 取最新一条 run；并行会话同时跑时应改用 export --run <id>。
    out = resolved_path / ".omn" / "last.tkb"
    if console is None:
        console = _make_console(sys.stderr)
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
        console.print(
            f"[yellow]trace: 导出失败：{escape(_sanitize_display(str(exc)))}[/]"
        )


def _is_interactive() -> bool:
    return _is_tty(sys.stdin) and _is_tty(sys.stderr)


def _print_final(text: str, console: Console) -> None:
    text = _sanitize_display(text, keep_newlines=True)
    if console.is_terminal:
        console.print(Markdown(text))
        return
    stream = console.file
    stream.write(text if text.endswith("\n") else f"{text}\n")
    stream.flush()


def _print_error(console: Console, message: str) -> None:
    console.print(f"[red]error:[/] {escape(_sanitize_display(message))}")


def _make_decider(
    auto_approve: bool,
    interactive: bool,
    console: Console,
) -> Callable[[dict[str, Any]], bool] | None:
    if auto_approve:
        return lambda _action: True
    if not interactive:
        return None

    def decide(_action: dict[str, Any]) -> bool:
        try:
            console.print(
                "批准执行？[y/N] ", end="", markup=False, highlight=False
            )
            answer = sys.stdin.readline()
        except KeyboardInterrupt as exc:
            raise ApprovalAborted("approval aborted") from exc
        except (AttributeError, OSError, UnicodeEncodeError) as exc:
            raise ApprovalAborted(f"cannot read approval: {exc}") from exc
        if answer == "":
            raise ApprovalAborted("approval aborted")
        return answer.strip().casefold() in {"y", "yes"}

    return decide


def main(argv: list[str] | None = None) -> int:
    _reconfigure_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    out_console = _make_console(sys.stdout)
    err_console = _make_console(sys.stderr)

    path = Path(args.path)
    if not path.is_absolute():
        parser.error("--path must be an absolute path")
    if not path.is_dir():
        parser.error(f"--path is not a directory: {path}")
    path = path.resolve()

    api_key = os.environ.get(KEY_ENV)
    if not api_key:
        _print_error(err_console, f"{KEY_ENV} is not set")
        return 2

    interactive = _is_interactive()
    if not args.yes and not interactive:
        err_console.print(
            "[dim]非交互环境：需要审批的工具会被拒绝；使用 --yes 自动批准。[/]",
            highlight=False,
        )
    decide = _make_decider(args.yes, interactive, err_console)

    try:
        trace_handle = None
        if args.trace:
            trace_handle = tracekit.instrument(f"omn:{args.session}")
        model = build_model(api_key, args.session)
        with build_checkpointer(path, args.session) as checkpointer:
            agent = build_agent(model, path, checkpointer=checkpointer)
            final = run(
                agent,
                args.task,
                {"configurable": {"thread_id": args.session}, "recursion_limit": 100},
                redactions=(api_key,),
                decide=decide,
                show_actions=interactive and not args.yes,
                console=out_console,
                approval_console=err_console,
            )
        _print_final(final, out_console)
        if trace_handle is not None:
            _export_trace(trace_handle, path, err_console)
        return 0
    except KeyboardInterrupt:
        _print_error(err_console, "interrupted")
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI boundary must report any run failure
        _print_error(err_console, str(exc))
        return 1
