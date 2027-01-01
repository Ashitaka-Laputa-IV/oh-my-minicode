"""交互式 REPL 和终端审批输入。"""

import sys
from collections.abc import Callable
from typing import Any

from rich.console import Console

from oh_my_minicode.approval import (
    ApprovalAborted,
    InterruptionRecoveryError,
    InvalidApprovalRequestError,
)
from oh_my_minicode.render import is_tty, print_error, print_final


def is_interactive() -> bool:
    return is_tty(sys.stdin) and is_tty(sys.stderr)


def make_decider(
    tty: bool,
    console: Console,
) -> Callable[[dict[str, Any]], bool | str] | None:
    if not tty:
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
        print_error(console, f"重置会话失败：{exc}")
        return False
    return True


def run_repl(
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
            print_error(error, str(exc))
            error.print("[yellow]审批中止，历史已保留；输入新指令可转向。[/]")
            continue
        except InterruptionRecoveryError as exc:
            reset_ok = _try_reset(reset, error)
            print_error(error, str(exc))
            if reset_ok:
                error.print("[yellow]中断状态无法恢复，当前会话历史已重置。[/]")
            continue
        except InvalidApprovalRequestError as exc:
            reset_ok = _try_reset(reset, error)
            print_error(error, str(exc))
            if reset_ok:
                error.print("[yellow]审批中止，当前会话历史已清空。[/]")
            continue
        except Exception as exc:  # noqa: BLE001 - REPL must survive a failed turn
            print_error(error, str(exc))
            error.print("[dim]本轮失败；如果下一轮状态异常，输入 /reset。[/]")
            continue

        print_final(final, output)
