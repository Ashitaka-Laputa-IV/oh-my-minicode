import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from oh_my_minicode.workspace import ensure_omn_dir, workspace_lock


def test_ensure_omn_dir_rejects_symlinked_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == ".omn")

    with pytest.raises(RuntimeError, match="linked history"):
        ensure_omn_dir(tmp_path)

    assert not (tmp_path / ".omn").exists()


def test_ensure_omn_dir_rejects_junction_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Path, "is_junction", lambda self: self.name == ".omn")

    with pytest.raises(RuntimeError, match="linked history"):
        ensure_omn_dir(tmp_path)

    assert not (tmp_path / ".omn").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions only")
def test_ensure_omn_dir_restricts_permissions(tmp_path: Path):
    (tmp_path / ".omn").mkdir(mode=0o777)

    omn = ensure_omn_dir(tmp_path)

    assert stat.S_IMODE(omn.stat().st_mode) == 0o700


def test_workspace_lock_rejects_concurrent_and_isolates_workspaces(tmp_path: Path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()

    with workspace_lock(first):
        with pytest.raises(RuntimeError, match="already running"), workspace_lock(first):
            pass
        with workspace_lock(second):
            pass

    with workspace_lock(first):
        pass


_LOCK_CHILD = """
import os
import sys
from pathlib import Path

from oh_my_minicode.workspace import workspace_lock

with workspace_lock(Path(sys.argv[1])):
    print("locked", flush=True)
    sys.stdin.readline()
    if sys.argv[2] == "crash":
        os._exit(1)
"""


def _spawn_lock_child(tmp_path: Path, mode: str) -> subprocess.Popen[str]:
    env = os.environ.copy()
    src = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.Popen(
        [sys.executable, "-c", _LOCK_CHILD, str(tmp_path), mode],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def _wait_for_child_lock(proc: subprocess.Popen[str]) -> None:
    assert proc.stdout is not None
    line = proc.stdout.readline()
    if line.strip() != "locked":
        _, err = proc.communicate(timeout=10)
        pytest.fail(f"child failed to acquire lock: {line!r} {err!r}")


def _stop_child(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=10)


def test_workspace_lock_blocks_other_process_until_normal_release(tmp_path: Path):
    proc = _spawn_lock_child(tmp_path, "hold")
    try:
        _wait_for_child_lock(proc)
        with pytest.raises(RuntimeError, match="already running"), workspace_lock(tmp_path):
            pass
        assert proc.stdin is not None
        proc.stdin.write("\n")
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        _stop_child(proc)

    with workspace_lock(tmp_path):
        pass


def test_workspace_lock_released_after_child_crash(tmp_path: Path):
    proc = _spawn_lock_child(tmp_path, "crash")
    try:
        _wait_for_child_lock(proc)
        with pytest.raises(RuntimeError, match="already running"), workspace_lock(tmp_path):
            pass
        assert proc.stdin is not None
        proc.stdin.write("\n")
        proc.stdin.close()
        assert proc.wait(timeout=10) == 1
    finally:
        _stop_child(proc)

    with workspace_lock(tmp_path):
        pass
