"""工作区 `.omn` 目录和跨进程锁。"""

import os
from collections.abc import Generator
from contextlib import contextmanager, suppress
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


def ensure_not_linked(path: Path) -> None:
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
def workspace_lock(workspace: Path) -> Generator[None, None, None]:
    """持有工作区级 ACP 互斥锁；正常退出或进程崩溃后由系统释放。"""
    lock_path = ensure_omn_dir(workspace) / "acp.lock"
    ensure_not_linked(lock_path)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        _lock_fd(fd, workspace, lock_path)
        yield
    finally:
        _unlock_fd(fd)
        os.close(fd)
