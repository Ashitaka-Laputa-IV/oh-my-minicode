"""一次任务的运行循环：流式进度和审批暂停恢复。"""

import sys
from collections.abc import Callable
from typing import Any

from rich.console import Console

from oh_my_minicode.approval import (
    ApprovalAborted,
    NoFinalAnswerError,
    _build_resume,
    _record_interruption,
    _resume_command,
)
from oh_my_minicode.deepagents_contract import STREAM_INTERRUPTS_KEY, build_task_request
from oh_my_minicode.render import make_console, print_progress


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
        interrupts = update.get(STREAM_INTERRUPTS_KEY)
        if interrupts:
            pending.extend(interrupts)
            continue
        for node, payload in update.items():
            if not isinstance(payload, dict):
                continue
            for message in payload.get("messages", []) or []:
                text = print_progress(node, message, redactions, console)
                if text:
                    final = text
    return pending, final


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
        console = make_console(sys.stdout)
    if approval_console is None:
        approval_console = console
    final: str | None = None
    # 每次运行重新扫描 skills，避免同 session 复用旧缓存。
    request: Any = build_task_request(task)

    try:
        while True:
            pending, final = _stream_once(agent, request, config, redactions, final, console)
            if not pending:
                break

            resume = _build_resume(pending, decide, show_actions, redactions, approval_console)
            request = _resume_command(pending, resume)
    except (KeyboardInterrupt, ApprovalAborted):
        _record_interruption(agent, config)
        raise

    if not final:
        raise NoFinalAnswerError("agent produced no final answer")
    return final
