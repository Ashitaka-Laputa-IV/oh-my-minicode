"""ACP server 的会话存储与运行时接线。"""

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from acp import run_agent
from acp.exceptions import RequestError
from langchain_acp import (
    AcpSessionContext,
    AdapterConfig,
    AdapterPromptCapabilities,
    DeepAgentsProjectionMap,
    FactoryGraphSource,
    FileSessionStore,
    LangChainAcpAgent,
    NativeApprovalBridge,
)
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from oh_my_minicode.agent import build_agent, build_model, ensure_omn_dir


def _validate_workspace(
    cwd: Path,
    additional_directories: object,
    workspace: Path,
) -> None:
    """校验 cwd 属于工作区，并拒绝附加目录。"""
    if not cwd.is_absolute():
        raise RequestError.invalid_params(
            {"cwd": "must be an absolute path matching the workspace"}
        )
    if cwd != workspace and cwd.resolve() != workspace:
        raise RequestError.invalid_params(
            {"cwd": "must be an absolute path matching the workspace"}
        )
    if additional_directories:
        raise RequestError.invalid_params(
            {"additional_directories": "not supported in single-workspace mode"}
        )


@dataclass(slots=True)
class AcpSessionStore:
    """在 FileSessionStore 外做工作区校验和 MCP 描述符脱敏。"""

    inner: FileSessionStore
    workspace: Path

    def __post_init__(self) -> None:
        self.workspace = self.workspace.resolve()

    def _clean(self, session: AcpSessionContext) -> AcpSessionContext:
        """校验会话并剥离不落盘的 MCP 描述符。"""
        _validate_workspace(session.cwd, session.additional_directories, self.workspace)
        if not session.mcp_servers:
            return session
        return replace(session, mcp_servers=[], additional_directories=())

    def save(self, session: AcpSessionContext) -> None:
        """校验后写入会话。"""
        self.inner.save(self._clean(session))

    def get(self, session_id: str) -> AcpSessionContext | None:
        """读取会话；不存在时返回 None。"""
        return self.inner.get(session_id)

    def list_sessions(self) -> list[AcpSessionContext]:
        """列出全部会话。"""
        return self.inner.list_sessions()

    def fork(
        self,
        session_id: str,
        *,
        new_session_id: str,
        cwd: Path,
    ) -> AcpSessionContext | None:
        """校验目标 cwd 后复制会话并清理 MCP 描述符。"""
        original = self.inner.get(session_id)
        _validate_workspace(
            cwd,
            original.additional_directories if original is not None else (),
            self.workspace,
        )
        if original is not None and original.mcp_servers:
            self.inner.save(self._clean(original))
        forked = self.inner.fork(
            session_id,
            new_session_id=new_session_id,
            cwd=cwd,
        )
        if forked is None:
            return None
        cleaned = self._clean(forked)
        self.inner.save(cleaned)
        return cleaned

    def delete(self, session_id: str) -> None:
        """删除会话文件。"""
        self.inner.delete(session_id)


class _DrainOnInterruptGraph:
    """在把 interrupt 交给适配器前消费完流，确保 checkpoint 已提交。

    shortcut: langchain-acp 2.14.2 收到 interrupt 后会提前 break 流；
    deepagents 的恢复因此在流关闭前看不到 interrupt checkpoint。升级适配器后重测并删除。
    """

    def __init__(self, graph: Any) -> None:
        self._graph = graph

    def __getattr__(self, name: str) -> Any:
        return getattr(self._graph, name)

    async def astream(self, *args: Any, **kwargs: Any):
        """先消费 interrupt 后的剩余流，再把 interrupt 交给适配器。"""
        stream = self._graph.astream(*args, **kwargs)
        async for chunk in stream:
            if _is_interrupt_chunk(chunk):
                async for _ in stream:
                    pass
                yield chunk
                return
            yield chunk


def _is_interrupt_chunk(chunk: Any) -> bool:
    """判断 chunk 是否为 updates 流中的 interrupt 事件。"""
    return (
        isinstance(chunk, tuple)
        and len(chunk) == 3
        and chunk[1] == "updates"
        and isinstance(chunk[2], dict)
        and "__interrupt__" in chunk[2]
    )


class OmnAcpAgent(LangChainAcpAgent):
    """修正适配器不支持的 ACP 能力、fork 校验和 checkpoint 删除。"""

    def __init__(
        self,
        graph_source: FactoryGraphSource,
        *,
        config: AdapterConfig,
        saver: AsyncSqliteSaver,
        workspace: Path,
    ) -> None:
        super().__init__(graph_source, config=config)
        self._saver = saver
        self._workspace = workspace

    async def initialize(
        self,
        protocol_version: int,
        client_capabilities: Any = None,
        client_info: Any = None,
        **kwargs: Any,
    ) -> Any:
        """移除适配器广告的未支持能力。"""
        response = await super().initialize(
            protocol_version,
            client_capabilities=client_capabilities,
            client_info=client_info,
            **kwargs,
        )
        capabilities = response.agent_capabilities
        if capabilities is not None:
            session_capabilities = capabilities.session_capabilities
            if session_capabilities is not None:
                session_capabilities = session_capabilities.model_copy(
                    update={"additional_directories": None}
                )
            capabilities = capabilities.model_copy(
                update={
                    "mcp_capabilities": None,
                    "session_capabilities": session_capabilities,
                }
            )
            response = response.model_copy(update={"agent_capabilities": capabilities})
        return response

    async def delete_session(self, session_id: str, **kwargs: Any) -> Any:
        """删除会话后清理对应 checkpoint。"""
        response = await super().delete_session(session_id, **kwargs)
        await self._saver.adelete_thread(session_id)
        return response

    async def fork_session(
        self,
        session_id: str,
        cwd: str,
        cursor_id: str | None = None,
        additional_directories: list[str] | None = None,
        **kwargs: Any,
    ) -> Any:
        """在适配器写入前校验 fork 的目标工作区。"""
        _validate_workspace(Path(cwd), additional_directories, self._workspace)
        return await super().fork_session(
            session_id,
            cwd,
            cursor_id=cursor_id,
            additional_directories=additional_directories,
            **kwargs,
        )


def build_acp_agent(
    workspace: Path,
    api_key: str,
    saver: AsyncSqliteSaver,
    store: AcpSessionStore,
    model_factory: Callable[[str], Any] | None = None,
    extra_tools: Sequence[Any] = (),
) -> OmnAcpAgent:
    """构造 ACP agent；saver、store 由调用方管理，extra_tools 直接传给 build_agent。"""
    workspace = workspace.resolve()

    def make_model(session_id: str) -> Any:
        if model_factory is not None:
            return model_factory(session_id)
        return build_model(api_key, session_id)

    def graph_factory(session: AcpSessionContext) -> Any:
        _validate_workspace(session.cwd, session.additional_directories, workspace)
        return _DrainOnInterruptGraph(
            build_agent(
                make_model(session.session_id),
                workspace,
                checkpointer=saver,
                extra_tools=extra_tools,
            )
        )

    config = AdapterConfig(
        agent_name="omn",
        agent_title="oh-my-minicode",
        projection_maps=[DeepAgentsProjectionMap()],
        approval_bridge=NativeApprovalBridge(enable_persistent_choices=False),
        session_store=store,
        replay_history_on_load=True,
        prompt_capabilities=AdapterPromptCapabilities(
            audio=False,
            image=False,
            embedded_context=True,
        ),
    )
    return OmnAcpAgent(
        FactoryGraphSource(graph_factory),
        config=config,
        saver=saver,
        workspace=workspace,
    )


def _ensure_not_linked(path: Path) -> None:
    """拒绝指向其他位置的符号链接或 junction。"""
    if path.is_symlink() or path.is_junction():
        raise RuntimeError(f"refusing to use a linked ACP path: {path}")


async def serve(
    workspace: Path,
    api_key: str,
    extra_tools: Sequence[Any] = (),
) -> int:
    """在 stdio 上运行 ACP server；extra_tools 为工作区 MCP 工具，正常 EOF 返回 0。"""
    workspace = workspace.resolve()
    omn_dir = ensure_omn_dir(workspace)
    sessions = omn_dir / "acp-sessions"
    database = omn_dir / "acp.sqlite"
    _ensure_not_linked(sessions)
    _ensure_not_linked(database)

    async with AsyncSqliteSaver.from_conn_string(str(database)) as saver:
        if os.name != "nt":
            # acp.sqlite 存着会话 checkpoint 明文，只允许属主读写
            database.chmod(0o600)
        await saver.setup()
        store = AcpSessionStore(FileSessionStore(sessions), workspace)
        if os.name != "nt":
            sessions.chmod(0o700)
        agent = build_acp_agent(workspace, api_key, saver, store, extra_tools=extra_tools)
        await run_agent(agent, use_unstable_protocol=True)
    return 0

