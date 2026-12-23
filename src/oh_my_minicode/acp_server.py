"""ACP server 的会话边界与运行时接线。"""

import os
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from acp import run_agent
from acp.exceptions import RequestError
from deepagents_acp.server import AgentServerACP, AgentSessionContext
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from oh_my_minicode.agent import build_agent, build_model, ensure_omn_dir
from oh_my_minicode.config import Settings
from oh_my_minicode.permission import PermissionMode


def _validate_request(
    cwd: str | Path,
    additional_directories: object,
    mcp_servers: object,
    workspace: Path,
) -> Path:
    """校验 ACP 会话只使用 server 的工作区，返回解析后的 cwd。

    ACP 客户端传入的附加目录和 MCP 描述符由适配器忽略，不连接也不落盘。
    """
    cwd_path = Path(cwd)
    if not cwd_path.is_absolute():
        raise RequestError.invalid_params(
            {"cwd": "must be an absolute path matching the workspace"}
        )
    resolved = cwd_path.resolve()
    if resolved != workspace:
        raise RequestError.invalid_params(
            {"cwd": "must be an absolute path matching the workspace"}
        )
    return resolved


class OmnAcpServer(AgentServerACP):
    """收紧工作区边界和对外广告的 ACP 能力。"""

    def __init__(
        self,
        agent: Any,
        *,
        workspace: Path,
    ) -> None:
        super().__init__(agent, load_sessions=True)
        self._workspace = workspace.resolve()

    async def initialize(
        self,
        protocol_version: int,
        client_capabilities: Any = None,
        client_info: Any = None,
        **kwargs: Any,
    ) -> Any:
        """关闭未支持的图片输入，保留会话加载。"""
        response = await super().initialize(
            protocol_version,
            client_capabilities=client_capabilities,
            client_info=client_info,
            **kwargs,
        )
        capabilities = response.agent_capabilities
        if capabilities is not None:
            prompt = capabilities.prompt_capabilities
            if prompt is not None:
                prompt = prompt.model_copy(
                    update={"image": False, "embedded_context": True}
                )
            capabilities = capabilities.model_copy(
                update={"prompt_capabilities": prompt}
            )
            response = response.model_copy(update={"agent_capabilities": capabilities})
        return response

    async def new_session(
        self,
        cwd: str,
        additional_directories: Any = None,
        mcp_servers: Any = None,
        **kwargs: Any,
    ) -> Any:
        """在创建工作区会话前校验 cwd 和附加资源。"""
        cwd = str(_validate_request(cwd, additional_directories, mcp_servers, self._workspace))
        return await super().new_session(
            cwd,
            additional_directories=additional_directories,
            mcp_servers=mcp_servers,
            **kwargs,
        )

    async def load_session(
        self,
        cwd: str,
        session_id: str,
        additional_directories: Any = None,
        mcp_servers: Any = None,
        **kwargs: Any,
    ) -> Any:
        """恢复会话前重新校验工作区。"""
        cwd = str(_validate_request(cwd, additional_directories, mcp_servers, self._workspace))
        return await super().load_session(
            cwd,
            session_id,
            additional_directories=additional_directories,
            mcp_servers=mcp_servers,
            **kwargs,
        )


def build_acp_server(
    workspace: Path,
    api_key: str,
    saver: AsyncSqliteSaver,
    *,
    model_factory: Callable[[], Any] | None = None,
    extra_tools: Sequence[Any] = (),
    settings: Settings | None = None,
    permission: PermissionMode = PermissionMode.STANDARD,
) -> OmnAcpServer:
    """构造 ACP server；saver、extra_tools 由调用方提供。"""
    workspace = workspace.resolve()

    def graph_factory(context: AgentSessionContext) -> Any:
        _validate_request(context.cwd, (), (), workspace)
        model = (
            model_factory()
            if model_factory is not None
            else build_model(api_key, f"acp:{workspace}", settings)
        )
        return build_agent(
            model,
            workspace,
            checkpointer=saver,
            extra_tools=extra_tools,
            permission=permission,
            interaction="acp",
            can_approve=True,
        )

    return OmnAcpServer(graph_factory, workspace=workspace)


def _ensure_not_linked(path: Path) -> None:
    """拒绝指向其他位置的符号链接或 junction。"""
    if path.is_symlink() or path.is_junction():
        raise RuntimeError(f"refusing to use a linked ACP path: {path}")


def _lock_fd(fd: int, workspace: Path, lock_path: Path) -> None:
    """非阻塞获取文件独占锁；Windows 需锁 1 个字节，文件为空时先写入占位字节，冲突时报错。"""
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.fchmod(fd, 0o600)
    except OSError as exc:
        raise RuntimeError(
            "another omn --acp server is already running for this workspace: "
            f"{workspace} (lock file: {lock_path})"
        ) from exc


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        with suppress(OSError):
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


@contextmanager
def _workspace_lock(workspace: Path) -> Generator[None, None, None]:
    """持有工作区级 ACP 互斥锁；正常退出或进程崩溃后由系统释放。"""
    lock_path = ensure_omn_dir(workspace) / "acp.lock"
    _ensure_not_linked(lock_path)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        _lock_fd(fd, workspace, lock_path)
        yield
    finally:
        _unlock_fd(fd)
        os.close(fd)


async def serve(
    workspace: Path,
    api_key: str,
    extra_tools: Sequence[Any] = (),
    *,
    settings: Settings | None = None,
    permission: PermissionMode = PermissionMode.STANDARD,
) -> int:
    """在 stdio 上运行 ACP server；extra_tools 为工作区 MCP 工具，正常 EOF 返回 0。"""
    workspace = workspace.resolve()
    omn_dir = ensure_omn_dir(workspace)
    lock_path = omn_dir / "acp.lock"
    database = omn_dir / "acp.sqlite"
    for path in (
        lock_path,
        database,
        database.with_name(f"{database.name}-wal"),
        database.with_name(f"{database.name}-shm"),
        database.with_name(f"{database.name}-journal"),
    ):
        _ensure_not_linked(path)

    with _workspace_lock(workspace):
        async with AsyncSqliteSaver.from_conn_string(str(database)) as saver:
            if os.name != "nt":
                database.chmod(0o600)  # checkpoint 是明文，只允许属主读写
            await saver.setup()
            server = build_acp_server(
                workspace,
                api_key,
                saver,
                extra_tools=extra_tools,
                settings=settings,
                permission=permission,
            )
            await run_agent(server)
    return 0
