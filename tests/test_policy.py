import shutil
import subprocess
from pathlib import Path

import pytest

from oh_my_minicode.policy import check_command


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /",
        "rm -fr ~",
        "rm -rf ~/",
        "rm -rf *",
        "rm -rf ..",
        "rm -rf ../other-repo",
        "rm -rf .git",
        "rm -rf build/*",
        "rm -r -f /",
        "rm --recursive --force /",
        "rd /s /q C:\\",
        "rmdir /s /q C:\\",
        "del /f /s /q %USERPROFILE%",
        "del /s /q %USERPROFILE%",
        "Remove-Item -Recurse -Force $HOME",
        "Remove-Item -r -fo $HOME",
        "Format-Volume",
        "Clear-Disk",
        "diskpart",
        "shutdown /s",
        "git push origin main",
        "git push origin HEAD:main",
        "git push origin :main",
        "git push origin refs/heads/main",
        "git push --force-with-lease origin main",
        "git push --all",
        "git push --mirror",
        "git push --force origin feat/x",
        "git push -f origin feat/x",
        "git push origin +feat/x",
        "git push origin +main",
        "git push",
        "git push origin",
        "git push origin HEAD",
        "git push --force-with-lease",
        "git reset --hard",
        "git clean -f",
        "git clean -fd",
        "git clean -fdx",
        "git checkout -- .",
        "git checkout .",
        "git checkout -- ./",
        "git checkout -- *",
        "git checkout HEAD -- .",
        "git checkout -f",
        "git restore .",
        "git restore :/",
        "git restore ./",
        "git restore *",
        "cat .env",
        "cat .env|head",
        "cat .env;echo",
        "cat .env.local",
        "cat .env.example.bak",
        "cat .env.sample.prod",
        "echo ${GH_TOKEN}",
        "echo ${env:GH_TOKEN}",
        "printenv GH_TOKEN",
        "printenv OPENCODE_GO_API_KEY",
        "set OPENCODE_GO_API_KEY",
        "set GH_TOKEN",
        "Get-Item Env:GH_TOKEN",
        "env > out.txt",
        "type .env",
        "Get-Content .env",
        "cat config.pem",
        "cat ~/.ssh/id_rsa",
        "cat ~/.aws/credentials",
        "cat ~/.config/gh-apps/token.js",
        "gh auth token",
        "type %USERPROFILE%\\.aws\\credentials",
        "Get-Content $env:USERPROFILE\\.ssh\\id_ecdsa",
        "echo $env:GH_TOKEN",
        "echo %GH_TOKEN%",
        "env",
        "printenv",
        "set",
        "Get-ChildItem Env:",
        "[Environment]::GetEnvironmentVariables()",
        "echo $env:OPENCODE_GO_API_KEY",
        "sudo apt install x",
        "runas /user:admin cmd",
        "reg delete HKLM\\Software\\X",
        "sc delete foo",
        "Set-ExecutionPolicy Bypass",
        "bcdedit",
        "chmod -R 777 /",
        "echo ok && rm -rf /",
        "echo ok & rm -rf /",
        "echo ok & del /f /s /q C:\\",
        "echo ok; sudo apt install x",
        "echo ok\nrm -rf /",
        "RM -RF /",
        "GH PR MERGE",
        "git  push  origin  main",
    ],
)
def test_denied(command: str, tmp_path: Path):
    assert check_command(command, tmp_path) is not None


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build",
        "rm -rf dist",
        "rm file.txt",
        "del build\\out.txt",
        "sc query foo",
        "reg query HKLM\\Software",
        "chmod +x script.sh",
        "git push origin feat/x",
        "git push --force-with-lease origin feat/x",
        "git push origin feature/main",
        "gh pr view 12",
        "git commit -m \"don't push main\"",
        "git stash",
        "git stash push",
        "git stash push -m wip",
        "git log --grep push",
        "git restore --staged .",
        "git clean -nd",
        "git status",
        "git diff",
        "Remove-Item -Recurse build",
        "cat .env.example",
        "cat README.env",
        "cat README.md",
        "env FOO=bar python -c \"print('ok')\"",
        "set FOO=bar",
        "printenv PATH",
        "ruff format .",
        "echo \"rm -rf /\"",
        "pytest -k shutdown",
        "python -c \"print('ok')\"",
    ],
)
def test_allowed(command: str, tmp_path: Path):
    assert check_command(command, tmp_path) is None


def test_delete_targets_are_resolved_against_workspace(tmp_path: Path):
    build = tmp_path / "build"
    build.mkdir()
    outside = tmp_path.parent / "outside"
    outside.mkdir(exist_ok=True)

    assert check_command(f"rm -rf {tmp_path}", tmp_path) is not None
    assert check_command(f"rm -rf {build}", tmp_path) is None
    assert check_command(f"rm -rf {tmp_path.parent}", tmp_path) is not None
    assert check_command(f"rm -rf {build / 'cache'}", tmp_path) is None
    assert check_command(f"rm -rf {tmp_path / '.git'}", tmp_path) is not None
    assert check_command(f"cd {outside} && rm -rf child", tmp_path) is not None
    assert check_command(f"cd {tmp_path} && rm -rf .", tmp_path) is not None
    assert check_command(f"cd {build} && rm -rf .", tmp_path) is None
    assert check_command(f"cd {tmp_path / '.git'} && rm -rf objects", tmp_path) is not None
    assert check_command("cd $UNKNOWN && rm -rf .", tmp_path) is not None


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not available")
def test_cd_changes_push_branch_context(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)

    assert check_command(f"cd {repo.as_posix()} && git push", tmp_path) is not None

    subprocess.run(["git", "checkout", "-q", "-b", "feat/x"], cwd=repo, check=True)

    assert check_command(f"cd {repo.as_posix()} && git push", tmp_path) is None


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not available")
def test_bare_push_uses_current_branch(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)

    assert check_command("git push", repo) is not None
    assert check_command("git push origin", repo) is not None
    assert check_command("git push origin HEAD", repo) is not None
    assert check_command("git push --force-with-lease", repo) is not None

    subprocess.run(["git", "checkout", "-q", "-b", "feat/x"], cwd=repo, check=True)

    assert check_command("git push", repo) is None
    assert check_command("git push origin", repo) is None
    assert check_command("git push origin HEAD", repo) is None
    assert check_command("git push --force-with-lease", repo) is None


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not available")
def test_git_dash_c_push_uses_selected_repo(tmp_path: Path):
    main_repo = tmp_path / "main-repo"
    feat_repo = tmp_path / "feat-repo"
    main_repo.mkdir()
    feat_repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=main_repo, check=True)
    subprocess.run(["git", "init", "-q", "-b", "feat/x"], cwd=feat_repo, check=True)

    assert check_command(f"git -C {main_repo.as_posix()} push", tmp_path) is not None
    assert check_command(f"git -C {feat_repo.as_posix()} push", tmp_path) is None


def test_check_command_is_total(tmp_path: Path):
    assert check_command("", tmp_path) is None
    assert check_command("   ", tmp_path) is None
    assert check_command("a" * 10_000, tmp_path) is None
    assert check_command(None, tmp_path) is None  # type: ignore[arg-type]


def test_internal_matcher_error_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("oh_my_minicode.policy._check_segment", broken)

    assert check_command("echo ok", tmp_path) is not None


def test_denial_text_does_not_echo_command(tmp_path: Path):
    reason = check_command("rm -rf / # sk-live-secret", tmp_path)

    assert reason is not None
    assert "sk-live-secret" not in reason
