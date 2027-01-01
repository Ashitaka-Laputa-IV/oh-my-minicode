import argparse
import asyncio
import os
import sys
from importlib import metadata
from pathlib import Path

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
from oh_my_minicode.render import make_console, print_error, print_final
from oh_my_minicode.repl import is_interactive, make_decider, run_repl
from oh_my_minicode.runner import run
from oh_my_minicode.session import build_checkpointer
from oh_my_minicode.tracing import export_trace, start_trace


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
        print_error(err_console, str(exc))
        return 2

    api_key = os.environ.get(settings.api_key_env)
    if not api_key:
        print_error(err_console, f"{settings.api_key_env} is not set")
        return 2

    if args.acp and args.trace:
        parser.error("--trace cannot be used with --acp")

    tty = is_interactive()
    if args.interactive and not tty:
        parser.error("-i/--interactive requires a terminal on stdin and stderr")
    if not args.acp and not tty and args.permission is PermissionMode.STANDARD:
        err_console.print(
            "[dim]非交互环境：需要审批的工具会被拒绝。[/]",
            highlight=False,
        )
    decide = make_decider(tty, err_console)

    try:
        # read-only 不连接 MCP server，避免启动阶段就产生网络调用。
        mcp_tools = [] if args.permission is PermissionMode.READ_ONLY else load_mcp_tools(path)
    except Exception as exc:  # noqa: BLE001 - 启动阶段 fail closed
        print_error(err_console, str(exc))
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
            trace_handle = start_trace(f"omn:{args.session}")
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
                print_final(run_turn(args.task), out_console)
                code = 0
            else:
                code = run_repl(
                    run_turn,
                    lambda: checkpointer.delete_thread(args.session),
                    out_console,
                    err_console,
                )
        if trace_handle is not None:
            export_trace(trace_handle, path, err_console)
        return code
    except KeyboardInterrupt:
        print_error(err_console, "interrupted")
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI boundary must report any run failure
        print_error(err_console, str(exc))
        return 1
