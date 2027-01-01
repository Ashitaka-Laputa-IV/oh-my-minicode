import argparse
import asyncio
import os
import subprocess
import sys
from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from typing import Any

import tracekit
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape

from oh_my_minicode import __version__
from oh_my_minicode.agent import build_agent, build_model
from oh_my_minicode.config import (
    DEFAULT_API_KEY_ENV,
    ENV_API_KEY_ENV,
    ConfigError,
    load_settings,
)
from oh_my_minicode.constants import GATED_TOOLS
from oh_my_minicode.mcp import load_mcp_tools
from oh_my_minicode.paths import OMN_DIR_NAME
from oh_my_minicode.permission import PermissionMode
from oh_my_minicode.render import is_tty, make_console, sanitize_display
from oh_my_minicode.runner import (
    ApprovalAborted,
    InterruptionRecoveryError,
    InvalidApprovalRequestError,
    run,
)
from oh_my_minicode.session import build_checkpointer


def _package_version() -> str:
    try:
        return metadata.version("oh-my-minicode")
    except metadata.PackageNotFoundError:
        return __version__


def build_parser() -> argparse.ArgumentParser:
    api_key_env = os.environ.get(ENV_API_KEY_ENV) or DEFAULT_API_KEY_ENV
    parser = argparse.ArgumentParser(
        prog="omn",
        description="在工作区中运行代码代理（一次性任务、交互式 REPL 或 ACP server）。",
        epilog=(
            f"运行前请设置 {api_key_env}（可用 {ENV_API_KEY_ENV} 指定变量名）。"
            f"历史记录保存在 <path>/{OMN_DIR_NAME}/<session>-<hash>.sqlite 下，并已被 git 忽略。"
            "execute 工具在主机上以你的权限运行 shell 命令；这不是沙箱。"
            f"standard 模式下 {'、'.join(GATED_TOOLS)} 会先暂停等待审批，"
            "非终端环境默认拒绝；trusted-auto 全部批准。"
            f"工作区 {OMN_DIR_NAME}/mcp.json 里的 HTTP MCP 工具在非 read-only 模式加载，"
            "并和受控工具一样按权限模式处理。"
            "-i/--interactive、--task、--acp 三选一；REPL 里 /help 查看命令，/exit 退出。"
            "--acp 启动 ACP server，用 --path 指定工作区；stdout 只输出 ACP 协议，"
            "不能与 --trace 同用。"
            "退出码：0 正常结束，1 运行中止或没有最终回答，2 还没开始。"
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
        "--permission",
        type=PermissionMode,
        choices=list(PermissionMode),
        default=PermissionMode.STANDARD,
        help="权限模式：read-only 只读、standard 审批（默认）、trusted-auto 全部批准。",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {_package_version()}",
    )
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument("--task", help="要执行的任务。")
    task.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="启动交互式 REPL；与 --task、--acp 互斥。",
    )
    task.add_argument(
        "--acp",
        action="store_true",
        help="启动 stdio ACP server；与 --task、-i 互斥。",
    )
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
        console.print(
            f"[yellow]trace: 导出失败：{escape(sanitize_display(str(exc)))}[/]"
        )


def _is_interactive() -> bool:
    return is_tty(sys.stdin) and is_tty(sys.stderr)


def _print_final(text: str, console: Console) -> None:
    text = sanitize_display(text, keep_newlines=True)
    if console.is_terminal:
        console.print(Markdown(text))
        return
    stream = console.file
    stream.write(text if text.endswith("\n") else f"{text}\n")
    stream.flush()


def _print_error(console: Console, message: str) -> None:
    console.print(f"[red]error:[/] {escape(sanitize_display(message))}")


def _make_decider(
    interactive: bool,
    console: Console,
) -> Callable[[dict[str, Any]], bool | str] | None:
    if not interactive:
        return None

    def decide(_action: dict[str, Any]) -> bool | str:
        try:
            console.print(
                "批准执行？[y/N]（其他输入作为拒绝理由） ",
                end="",
                markup=False,
                highlight=False,
            )
            answer = sys.stdin.readline()
        except KeyboardInterrupt as exc:
            raise ApprovalAborted("approval aborted") from exc
        except (AttributeError, OSError, UnicodeEncodeError) as exc:
            raise ApprovalAborted(f"cannot read approval: {exc}") from exc
        if answer == "":
            raise ApprovalAborted("approval aborted")
        answer = answer.strip()
        if answer.casefold() in {"y", "yes"}:
            return True
        if answer.casefold() in {"", "n", "no"}:
            return False
        return answer

    return decide


def _try_reset(reset: Callable[[], None], console: Console) -> bool:
    """重置当前会话；失败只报告，不结束 REPL。"""
    try:
        reset()
    except Exception as exc:  # noqa: BLE001 - REPL must survive a failed reset
        _print_error(console, f"重置会话失败：{exc}")
        return False
    return True


def _repl(
    run_turn: Callable[[str], str],
    reset: Callable[[], None],
    output: Console,
    error: Console,
) -> int:
    """运行交互式会话，直到 /exit、/quit 或 EOF。"""
    output.print("[bold]交互模式[/] [dim]输入 /help 查看命令，/exit 退出。[/]")
    while True:
        try:
            task = output.input("[bold cyan]omn>[/] ").strip()
        except (EOFError, KeyboardInterrupt):
            output.print()
            return 0
        if not task:
            continue
        if task in {"/exit", "/quit"}:
            return 0
        if task == "/help":
            output.print("[dim]命令：/help、/reset、/exit、/quit[/]")
            continue
        if task == "/reset":
            if _try_reset(reset, error):
                output.print("[dim]已清空当前会话历史。[/]")
            continue

        try:
            final = run_turn(task)
        except KeyboardInterrupt:
            error.print("[yellow]已中断，历史已保留；输入新指令可转向。[/]")
            continue
        except ApprovalAborted as exc:
            _print_error(error, str(exc))
            error.print("[yellow]审批中止，历史已保留；输入新指令可转向。[/]")
            continue
        except InterruptionRecoveryError as exc:
            reset_ok = _try_reset(reset, error)
            _print_error(error, str(exc))
            if reset_ok:
                error.print("[yellow]中断状态无法恢复，当前会话历史已重置。[/]")
            continue
        except InvalidApprovalRequestError as exc:
            reset_ok = _try_reset(reset, error)
            _print_error(error, str(exc))
            if reset_ok:
                error.print("[yellow]审批中止，当前会话历史已清空。[/]")
            continue
        except Exception as exc:  # noqa: BLE001 - REPL must survive a failed turn
            _print_error(error, str(exc))
            error.print("[dim]本轮失败；如果下一轮状态异常，输入 /reset。[/]")
            continue

        _print_final(final, output)


def main(argv: list[str] | None = None) -> int:
    _reconfigure_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    out_console = make_console(sys.stdout)
    err_console = make_console(sys.stderr)

    path = Path(args.path)
    if not path.is_absolute():
        parser.error("--path must be an absolute path")
    if not path.is_dir():
        parser.error(f"--path is not a directory: {path}")
    path = path.resolve()

    try:
        settings = load_settings()
    except ConfigError as exc:
        _print_error(err_console, str(exc))
        return 2

    api_key = os.environ.get(settings.api_key_env)
    if not api_key:
        _print_error(err_console, f"{settings.api_key_env} is not set")
        return 2

    if args.acp and args.trace:
        parser.error("--trace cannot be used with --acp")

    tty = _is_interactive()
    if args.interactive and not tty:
        parser.error("-i/--interactive requires a terminal on stdin and stderr")
    if not args.acp and not tty and args.permission is PermissionMode.STANDARD:
        err_console.print(
            "[dim]非交互环境：需要审批的工具会被拒绝。[/]",
            highlight=False,
        )
    decide = _make_decider(tty, err_console)

    try:
        # read-only 不连接 MCP server，避免启动阶段就产生网络调用。
        mcp_tools = (
            []
            if args.permission is PermissionMode.READ_ONLY
            else load_mcp_tools(path)
        )
    except Exception as exc:  # noqa: BLE001 - 启动阶段 fail closed
        _print_error(err_console, str(exc))
        return 2

    try:
        if args.acp:
            from oh_my_minicode import acp_server

            return asyncio.run(
                acp_server.serve(
                    path,
                    api_key,
                    mcp_tools,
                    settings=settings,
                    permission=args.permission,
                )
            )
        trace_handle = None
        if args.trace:
            trace_handle = tracekit.instrument(f"omn:{args.session}")
        model = build_model(api_key, args.session, settings)
        config = {
            "configurable": {"thread_id": args.session},
            "recursion_limit": settings.recursion_limit,
        }
        with build_checkpointer(path, args.session) as checkpointer:
            agent = build_agent(
                model,
                path,
                checkpointer=checkpointer,
                extra_tools=mcp_tools,
                permission=args.permission,
                interaction="repl" if args.interactive else "oneshot",
            )

            def run_turn(task: str) -> str:
                return run(
                    agent,
                    task,
                    config,
                    redactions=(api_key,),
                    decide=decide,
                    show_actions=tty,
                    console=out_console,
                    approval_console=err_console,
                )

            if args.task is not None:
                _print_final(run_turn(args.task), out_console)
                code = 0
            else:
                code = _repl(
                    run_turn,
                    lambda: checkpointer.delete_thread(args.session),
                    out_console,
                    err_console,
                )
        if trace_handle is not None:
            _export_trace(trace_handle, path, err_console)
        return code
    except KeyboardInterrupt:
        _print_error(err_console, "interrupted")
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI boundary must report any run failure
        _print_error(err_console, str(exc))
        return 1
