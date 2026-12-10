"""ACP server 的会话存储与运行时接线。"""

from dataclasses import dataclass, replace
from pathlib import Path

from acp.exceptions import RequestError
from langchain_acp import AcpSessionContext, FileSessionStore


@dataclass(slots=True)
class AcpSessionStore:
    """在 FileSessionStore 外做工作区校验和 MCP 描述符脱敏。"""

    inner: FileSessionStore
    workspace: Path

    def __post_init__(self) -> None:
        self.workspace = self.workspace.resolve()

    def _clean(self, session: AcpSessionContext) -> AcpSessionContext:
        if not session.cwd.is_absolute():
            raise RequestError.invalid_params(
                {"cwd": "must be an absolute path matching the workspace"}
            )
        if session.cwd.resolve() != self.workspace:
            raise RequestError.invalid_params(
                {"cwd": "must match the workspace configured for this server"}
            )
        if session.additional_directories:
            raise RequestError.invalid_params(
                {"additional_directories": "not supported in single-workspace mode"}
            )
        return replace(session, mcp_servers=[], additional_directories=())

    def save(self, session: AcpSessionContext) -> None:
        self.inner.save(self._clean(session))

    def get(self, session_id: str) -> AcpSessionContext | None:
        return self.inner.get(session_id)

    def list_sessions(self) -> list[AcpSessionContext]:
        return self.inner.list_sessions()

    def fork(
        self,
        session_id: str,
        *,
        new_session_id: str,
        cwd: Path,
    ) -> AcpSessionContext | None:
        if not cwd.is_absolute() or cwd.resolve() != self.workspace:
            raise RequestError.invalid_params(
                {"cwd": "must be an absolute path matching the workspace"}
            )
        original = self.inner.get(session_id)
        if original is not None and original.additional_directories:
            raise RequestError.invalid_params(
                {"additional_directories": "not supported in single-workspace mode"}
            )
        forked = self.inner.fork(
            session_id,
            new_session_id=new_session_id,
            cwd=cwd,
        )
        if forked is None:
            return None
        cleaned = replace(forked, mcp_servers=[], additional_directories=())
        self.inner.save(cleaned)
        return cleaned

    def delete(self, session_id: str) -> None:
        self.inner.delete(session_id)
