"""会话目录、文件名和 SQLite checkpointer。"""

import hashlib
import os
import re
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from oh_my_minicode import paths


def ensure_omn_dir(resolved_path: Path) -> Path:
    """创建并校验工作区的 `.omn` 目录；POSIX 下收紧到 0700。"""
    omn_path = resolved_path / paths.OMN_DIR_NAME
    if omn_path.is_symlink() or omn_path.is_junction():
        raise RuntimeError(f"refusing to use a linked history directory: {omn_path}")
    omn_path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        omn_path.chmod(0o700)  # 会话和 trace 都是明文，只允许当前用户进入
    gitignore = omn_path / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*\n", encoding="utf-8")
    return omn_path


def _session_filename(session: str) -> str:
    """把会话名转成安全的文件名，附加短哈希避免不同会话重名。"""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", session).strip("._") or "default"
    digest = hashlib.sha256(session.encode("utf-8")).hexdigest()[:8]
    return f"{safe}-{digest}.sqlite"


@contextmanager
def build_checkpointer(
    resolved_path: Path,
    session: str,
) -> Generator[SqliteSaver, None, None]:
    """打开当前会话专属的 SQLite checkpointer。

    每个会话使用独立数据库，避免多个会话同时写同一个文件触发锁。
    """
    omn_dir = ensure_omn_dir(resolved_path)
    db_path = omn_dir / _session_filename(session)
    with SqliteSaver.from_conn_string(str(db_path)) as saver:
        yield saver
