"""工作区 `.omn` 目录。"""

import os
from pathlib import Path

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
