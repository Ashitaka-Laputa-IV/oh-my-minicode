"""一次任务的运行循环：进度输出、审批暂停恢复和中断历史。"""

import sys
from collections.abc import Callable
from typing import Any

from langgraph.types import Command
from rich.console import Console
from rich.markup import escape

from oh_my_minicode.deepagents_contract import (
    APPROVAL_ACTIONS_KEY,
    APPROVAL_REVIEWS_KEY,
    MCP_ELICITATION_TYPE,
    STREAM_INTERRUPTS_KEY,
    build_task_request,
)
from oh_my_minicode.render import (
    format_action,
    make_console,
    print_progress,
    sanitize_display,
)

AUTO_REJECT_MESSAGE = (
    "当前会话没有可用的审批（非交互环境），这个工具调用被自动拒绝，未执行。"
    "不要原样重试；改用无需审批的方式，或向用户说明被阻塞的操作和原因。"
)
USER_REJECT_MESSAGE = (
    "用户拒绝了这次工具调用，未执行。不要原样重试或绕过；调整方案，或询问用户下一步。"
)


class NoFinalAnswerError(RuntimeError):
    pass


class ApprovalAborted(RuntimeError):
    pass


class InvalidApprovalRequestError(RuntimeError):
    pass


class InterruptionRecoveryError(RuntimeError):
    pass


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


def _approval_parts(value: Any) -> tuple[list[Any], list[Any]]:
    """校验一个审批请求，返回动作和审阅配置。"""
    if not isinstance(value, dict):
        raise InvalidApprovalRequestError("unexpected interrupt payload")
    actions = value.get(APPROVAL_ACTIONS_KEY)
    configs = value.get(APPROVAL_REVIEWS_KEY, [])
    if not isinstance(actions, list) or not actions:
        raise InvalidApprovalRequestError("approval request has no actions")
    if not isinstance(configs, list) or len(configs) != len(actions):
        raise InvalidApprovalRequestError("review config count does not match action count")
    return actions, configs


def _decisions_for(
    actions: list[Any],
    configs: list[Any],
    decide: Callable[[dict[str, Any]], bool | str] | None,
    show_actions: bool,
    redactions: tuple[str, ...],
    console: Console,
) -> list[dict[str, str]]:
    """逐个动作询问决定，并在恢复前校验整批。"""
    decisions: list[dict[str, str]] = []
    for index, action in enumerate(actions, 1):
        if not isinstance(action, dict):
            raise InvalidApprovalRequestError("invalid approval action")
        name = action.get("name")
        if not isinstance(name, str) or not name:
            raise InvalidApprovalRequestError("approval action has no tool name")
        args = action.get("args")
        if not isinstance(args, dict):
            args = {}

        display_name = escape(sanitize_display(name))
        if show_actions and decide is not None:
            console.print(
                f"[bold yellow]\\[{index}/{len(actions)}][/] "
                f"[yellow]需要批准：[/][bold]{display_name}[/]"
            )
            for line in format_action(name, args, redactions):
                console.print(sanitize_display(line), style="dim", markup=False)

        result = False if decide is None else decide(action)
        if not isinstance(result, (bool, str)) or (isinstance(result, str) and not result.strip()):
            raise InvalidApprovalRequestError("approver returned an invalid decision")
        approved = result is True
        reason = result.strip() if isinstance(result, str) else None

        if decide is None:
            console.print(f"[red]rejected (non-interactive)[/]: {display_name}")
        else:
            color = "green" if approved else "red"
            word = "approved" if approved else "rejected"
            console.print(f"[{color}]{word}[/]: {display_name}")

        decision = {"type": "approve" if approved else "reject"}
        if reason is not None:
            decision["message"] = reason
        elif decide is None:
            decision["message"] = AUTO_REJECT_MESSAGE
        elif not approved:
            decision["message"] = USER_REJECT_MESSAGE
        decisions.append(decision)

    for action, review, decision in zip(actions, configs, decisions):
        if not isinstance(review, dict):
            raise InvalidApprovalRequestError("invalid review config")
        if review.get("action_name") != action["name"]:
            raise InvalidApprovalRequestError("review config does not match its action")
        allowed = review.get("allowed_decisions")
        if not isinstance(allowed, list):
            raise InvalidApprovalRequestError("review config has no allowed decisions")
        if decision["type"] not in allowed:
            raise InvalidApprovalRequestError(f"decision not allowed for {action['name']}")
    return decisions


def _build_resume(
    pending: list[Any],
    decide: Callable[[dict[str, Any]], bool | str] | None,
    show_actions: bool,
    redactions: tuple[str, ...],
    console: Console,
) -> dict[str, dict[str, Any]]:
    """为所有待处理中断构造恢复映射。"""
    resume: dict[str, dict[str, Any]] = {}
    for interrupt in pending:
        value = getattr(interrupt, "value", None)
        if isinstance(value, dict) and value.get("type") == MCP_ELICITATION_TYPE:
            payload = {
                "responses": {
                    request["key"]: {"action": "decline"} for request in value.get("requests", [])
                }
            }
        else:
            actions, configs = _approval_parts(value)
            payload = {
                "decisions": _decisions_for(
                    actions,
                    configs,
                    decide,
                    show_actions,
                    redactions,
                    console,
                )
            }
        interrupt_id = getattr(interrupt, "id", None)
        if not isinstance(interrupt_id, str) or not interrupt_id:
            raise InvalidApprovalRequestError("interrupt has no id")
        resume[interrupt_id] = payload
    return resume


def _resume_command(
    pending: list[Any],
    resume: dict[str, dict[str, Any]],
) -> Command:
    """单个中断直接传 payload，多个中断用 ID 映射。"""
    if len(pending) == 1:
        return Command(resume=resume[pending[0].id])
    return Command(resume=resume)


INTERRUPTION_MESSAGE = (
    "The user interrupted the previous turn. Cancel its unfinished work. "
    "Use the preserved conversation and follow the user's next message; "
    "do not resume the interrupted work unless explicitly asked."
)


def _record_interruption(agent: Any, config: dict[str, Any]) -> None:
    try:
        agent.update_state(
            config,
            {"messages": [{"role": "user", "content": INTERRUPTION_MESSAGE}]},
        )
    except Exception as exc:
        raise InterruptionRecoveryError(f"cannot preserve the interrupted turn: {exc}") from exc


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
