"""Shell backend that rejects high-risk commands before execution."""

from deepagents.backends import LocalShellBackend
from deepagents.backends.protocol import ExecuteResponse

from oh_my_minicode.policy import PolicyDenied, check_command

_CHECK_ERROR_REASON = "策略拒绝：策略检查失败，已拒绝执行；请让用户手动处理。"


class PolicyBackend(LocalShellBackend):
    """Local shell backend with a best-effort command policy."""

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        if not isinstance(command, str) or not command.strip():
            return super().execute(command, timeout=timeout)
        try:
            reason = check_command(command, self.cwd)
        except Exception:  # noqa: BLE001 - policy failures must fail closed
            reason = _CHECK_ERROR_REASON
        if reason:
            raise PolicyDenied(reason)
        return super().execute(command, timeout=timeout)
