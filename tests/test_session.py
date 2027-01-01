import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from agent_fakes import FakeModel, _final, _run

from oh_my_minicode.agent import build_agent
from oh_my_minicode.session import build_checkpointer, ensure_omn_dir


def test_build_checkpointer_creates_ignored_database(tmp_path: Path):
    with build_checkpointer(tmp_path, "default") as saver:
        assert saver is not None

    databases = list((tmp_path / ".omn").glob("*.sqlite"))
    assert len(databases) == 1
    assert (tmp_path / ".omn" / ".gitignore").read_text(encoding="utf-8") == "*\n"


def test_build_checkpointer_does_not_overwrite_existing_gitignore(tmp_path: Path):
    omn = tmp_path / ".omn"
    omn.mkdir()
    (omn / ".gitignore").write_text("custom\n", encoding="utf-8")

    with build_checkpointer(tmp_path, "default"):
        pass

    assert (omn / ".gitignore").read_text(encoding="utf-8") == "custom\n"


def test_checkpoint_database_is_git_ignored(tmp_path: Path):
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not available")

    subprocess.run([git, "init", "-q"], cwd=tmp_path, check=True)
    with build_checkpointer(tmp_path, "default"):
        pass

    database = next((tmp_path / ".omn").glob("*.sqlite"))
    relative = database.relative_to(tmp_path).as_posix()
    result = subprocess.run(
        [git, "check-ignore", relative],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_session_history_resumes_across_checkpointer_openings(tmp_path: Path):
    with build_checkpointer(tmp_path, "s") as saver:
        first = FakeModel(responses=[_final("one")])
        _run(build_agent(first, tmp_path, checkpointer=saver), "first", session="s")

    with build_checkpointer(tmp_path, "s") as saver:
        second = FakeModel(responses=[_final("two")])
        _run(build_agent(second, tmp_path, checkpointer=saver), "second", session="s")

    assert any(getattr(message, "content", None) == "first" for message in second.seen_messages[0])
    assert any(getattr(message, "content", None) == "one" for message in second.seen_messages[0])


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
