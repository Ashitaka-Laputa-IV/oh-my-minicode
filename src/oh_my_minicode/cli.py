import argparse
import os
import subprocess
import sys
from pathlib import Path

import tracekit

from oh_my_minicode.agent import build_agent, build_checkpointer, build_model, run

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


def _export_trace(handle, resolved_path: Path) -> None:
    """把本次 Tracekit 记录导出到工作区 .omn/；失败只警告，不影响任务结果。"""
    # shortcut: `tracekit last` 取最新一条 run；并行会话同时跑时应改用 export --run <id>。
    out = resolved_path / ".omn" / "last.tkb"
    try:
        _flush_trace()
        handle.close("omn finished")
        print(f"trace: exporting to {out}", file=sys.stderr)
        result = subprocess.run(
            [sys.executable, "-m", "tracekit", "last", "-o", str(out)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        for text in (result.stdout, result.stderr):
            if text:
                print(text.rstrip(), file=sys.stderr)
        if result.returncode != 0:
            print(
                f'trace: export failed (exit {result.returncode}); retry: tracekit last -o "{out}"',
                file=sys.stderr,
            )
    except Exception as exc:  # noqa: BLE001 - tracing must not fail the task
        print(f"trace: export failed: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    _reconfigure_streams()
    parser = build_parser()
    args = parser.parse_args(argv)

    path = Path(args.path)
    if not path.is_absolute():
        parser.error("--path must be an absolute path")
    if not path.is_dir():
        parser.error(f"--path is not a directory: {path}")
    path = path.resolve()

    api_key = os.environ.get(KEY_ENV)
    if not api_key:
        print(f"error: {KEY_ENV} is not set", file=sys.stderr)
        return 2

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
                sys.stderr,
                redactions=(api_key,),
            )
        print(final, file=sys.stdout)
        sys.stdout.flush()
        if trace_handle is not None:
            _export_trace(trace_handle, path)
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary must report any run failure
        print(f"error: {exc}", file=sys.stderr)
        return 1
