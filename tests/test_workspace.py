import stat
import sys
from pathlib import Path

import pytest

from oh_my_minicode.workspace import ensure_omn_dir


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
