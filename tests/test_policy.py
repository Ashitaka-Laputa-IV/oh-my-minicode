import shutil
import subprocess
from pathlib import Path

import pytest

from oh_my_minicode.policy import _segments, check_command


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
        "del -r -fo C:\\",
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
        "git push --branches",
        "git push --branches origin",
        "git push --force origin feat/x",
        "git push -f origin feat/x",
        "git push origin +feat/x",
        "git push origin +main",
        "git push",
        "git push origin",
        "git push origin HEAD",
        "git push --force-with-lease",
        "git checkout main && git push",
        "git checkout -b feat/x && git push",
        "git --exec-path /tmp push origin main",
        "git config --list",
        "git config --get remote.origin.url",
        "git remote -v",
        "git remote show origin",
        "git remote get-url origin",
        "GIT_DIR=/other/.git git push",
        "export GIT_DIR=/other/.git && git push",
        "$env:GIT_DIR=\"/other/.git\"; git push",
        "set GIT_DIR=C:\\repo && git push",
        "set \"GIT_DIR=C:\\repo\" && git push",
        "set GIT_DIR=\"C:\\repo\\.git\" && git push",
        "FOO=bar GIT_DIR=/other/.git git push",
        "env GIT_DIR=/other/.git git push",
        "timeout 5 rm -rf /",
        "nice -n 5 rm -rf /",
        "xargs rm -rf",
        "git reset --hard",
        "git clean -f",
        "git clean -fd",
        "git clean -df",
        "git clean -fdx",
        "git checkout -- .",
        "git checkout .",
        "git checkout -- ./",
        "git checkout -- *",
        "git checkout HEAD -- .",
        "git checkout -f",
        "git checkout -qf",
        "git restore .",
        "git restore :/",
        "git restore ./",
        "git restore *",
        "git restore ./*",
        "git restore **",
        "git switch --discard-changes",
        "git switch -f",
        "git switch --force",
        "git switch -qf",
        "git restore :",
        "cat .env",
        "cat .env|head",
        "cat .env;echo",
        "cat .env.local",
        "cat .env.example.bak",
        "cat .env.sample.prod",
        "cat .env.template.bak",
        "cat .omn/mcp.json",
        "cat apps/.omn/mcp.json",
        "cat ./.omn/mcp.json",
        "cat .omn./mcp.json",
        "cat .git./config",
        "ls .omn",
        "cat .npmrc",
        "cat .netrc",
        "cat apps/.config/gh-apps/token.js",
        "cat credentials.json",
        "cat credentials-prod.json",
        "cat token.js",
        "cat apps/token.js",
        "cat .ssh/id_rsa",
        "cat .aws/credentials",
        "cat server.pem",
        "echo ${GH_TOKEN}",
        "echo ${env:GH_TOKEN}",
        "echo $OPENAI_API_KEY",
        "echo ${AWS_SECRET_ACCESS_KEY}",
        "echo $env:OPENAI_API_KEY",
        "echo %AWS_SECRET_ACCESS_KEY%",
        "printenv GH_TOKEN",
        "printenv GH_TOKEN PATH",
        "printenv -0",
        "printenv OPENCODE_GO_API_KEY",
        "printenv OPENAI_API_KEY",
        "printenv AWS_SECRET_ACCESS_KEY",
        "set OPENCODE_GO_API_KEY",
        "set GH_TOKEN",
        "Get-Item Env:GH_TOKEN",
        "Get-Item Env:OPENAI_API_KEY",
        "env > out.txt",
        "env FOO=bar > out.txt",
        "env -i",
        "env -i FOO=bar",
        "env -0",
        "env -i python -c \"print('ok')\"",
        "command -p rm -rf /",
        "time -p rm -rf /",
        "set 2>&1",
        "Get-ChildItem -Path Env:",
        "[Environment]::GetEnvironmentVariable('GH_TOKEN')",
        "FOO=bar rm -rf /",
        "FOO=\"a b\" rm -rf /",
        "command rm -rf /",
        "type .env",
        "Get-Content .env",
        "cat config.pem",
        "cat ~/.ssh/id_rsa",
        "cd ~/.ssh && cat config",
        "cd .git && cat config",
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
        "rm.exe -rf /",
        "reg.exe delete HKLM\\Software\\X",
        "GH PR MERGE",
        "git  push  origin  main",
        "del build\\out.txt",
        "sc query foo",
        "reg query HKLM\\Software",
        "chmod +x script.sh",
        "Remove-Item -Recurse build",
        "set FOO=bar",
        "printenv PATH",
        "printenv PATH HOME",
        "rm -rf build",
        "rm -rf dist",
        "rm file.txt",
        "env FOO=bar python -c \"print('ok')\"",
        "echo $HOME",
        "python -c \"print(1)\"; rm -rf /",
        "python -c \"print(1)\" && rm -rf /",
        "python -c \"print(1)\" | rm -rf /",
        "echo 'x; rm -rf /'",
        "python -c \"$(rm -rf /)\"",
        "python --version || rm -rf /",
        "echo \\\"a; rm -rf / \\\"",
        "echo ^\"a && rm -rf /^\"",
        "echo \"a\\\" && rm -rf / \"",
        "echo \\^\"a && rm -rf /",
        "python -c \"print(\\\"a && b\\\")\"",
    ],
)
def test_denied(command: str, tmp_path: Path):
    assert check_command(command, tmp_path) is not None


@pytest.mark.parametrize(
    "command",
    [
        "git push origin feat/x",
        "git push --force-with-lease origin feat/x",
        "git push origin feature/main",
        "git checkout feat/x && git push origin feat/x",
        "git config user.name",
        "git remote",
        "gh pr view 12",
        "git commit -m \"don't push main\"",
        "git stash",
        "git stash push",
        "git stash push -m wip",
        "git log --grep push",
        "git restore --staged .",
        "git clean -nd",
        "git switch -c feat/x",
        "git switch main",
        "git status",
        "git diff",
        "cat .env.example",
        "cat .env.sample",
        "cat .env.template",
        "cat apps/.env.example",
        "cat apps/.env.sample",
        "cat apps/.env.template",
        "cat README.env",
        "cat omni/notes.md",
        "cat README.md",
        "ruff format .",
        "echo \"rm -rf /\"",
        "pytest -k shutdown",
        "python -c \"print('ok')\"",
        "python -c \"print('a; b && c | d')\"",
        "python --version && python -c \"import fastapi; print('ok')\"",
        "python -c \"print(\\\"a; b\\\")\"",
        "git commit -m \"fix: a; b\"",
        "python --version || python -c \"print('ok')\"",
    ],
)
def test_allowed(command: str, tmp_path: Path):
    assert check_command(command, tmp_path) is None


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("", []),
        ("   ", []),
        ("echo ok", ["echo ok"]),
        ("echo a && echo b", ["echo a", "echo b"]),
        ("echo a || echo b", ["echo a", "echo b"]),
        ("echo a | echo b", ["echo a", "echo b"]),
        ("echo a ; echo b", ["echo a", "echo b"]),
        ("echo a&&echo b", ["echo a", "echo b"]),
        ("echo a ||| echo b", ["echo a", "echo b"]),
        ("echo a;;  echo b;", ["echo a", "echo b"]),
        ("; echo a ;", ["echo a"]),
        ('echo "a; b && c | d"', ['echo "a; b && c | d"']),
        ('echo "a" ; echo "b"', ['echo "a"', 'echo "b"']),
        ('echo "a; b" && echo c', ['echo "a; b"', "echo c"]),
        (r'echo "a\" ; b" ; echo c', [r'echo "a\" ; b"', "echo c"]),
        (r'echo "a\\" ; b', [r'echo "a\\"', "b"]),
        ('echo "a; b', ['echo "a; b']),
        ('echo "a\\', ['echo "a\\']),
        ("echo 'a; b'", ["echo 'a", "b'"]),
        ('echo "a ||| b"', ['echo "a ||| b"']),
        # 只有分隔符/空段
        ("&&", []),
        ("||", []),
        ("|", []),
        (";;;", []),
        ("|||", []),
        # 开头/结尾/连续分隔符
        ("&& echo a", ["echo a"]),
        ("|| echo a", ["echo a"]),
        ("echo a &&", ["echo a"]),
        ("echo a ||", ["echo a"]),
        ("echo a;|", ["echo a"]),
        ("echo a || | echo b", ["echo a", "echo b"]),
        ("echo a &&& echo b", ["echo a", "& echo b"]),
        # 单 &、重定向、空白不是 _segments 的分隔符
        ("echo a & echo b", ["echo a & echo b"]),
        ("echo a > out; echo b", ["echo a > out", "echo b"]),
        ("  echo a  &&   echo b  ", ["echo a", "echo b"]),
        ("echo   a", ["echo   a"]),
        # 引号位置
        ('""', ['""']),
        ('"a" "b"', ['"a" "b"']),
        ('a"b;c"d;e', ['a"b;c"d', "e"]),
        ('echo "a; b" ; echo "c; d"', ['echo "a; b"', 'echo "c; d"']),
        ('echo "a" ; echo "b', ['echo "a"', 'echo "b']),
        ('"', ['"']),
        ('echo "a" "b; c" | echo d', ['echo "a" "b; c"', "echo d"]),
        ('echo ";"', ['echo ";"']),
        (r'echo "a\; b" ; c', [r'echo "a\; b"', "c"]),
        # 引号外反斜杠：POSIX 的 \" 和 cmd.exe 的 ^" 不打开引号
        (r'echo \"a; echo b\"', [r'echo \"a', r'echo b\"']),
        ('echo ^"a && echo b^"', ['echo ^"a', 'echo b^"']),
        (r'echo \^"a && echo b', [r'echo \^"a', "echo b"]),
        (r'echo \\"a; b"', [r'echo \\"a', 'b"']),
        # 引号内 \" 在 cmd.exe 可能已闭合：只额外切 &&、||、|
        (r'echo "a\" && echo b "', [r'echo "a\"', 'echo b "']),
        (r'echo "a\" || echo b "', [r'echo "a\"', 'echo b "']),
        (r'echo "a\" | echo b "', [r'echo "a\"', 'echo b "']),
        (r'echo "a\" ; b " ; c', [r'echo "a\" ; b "', "c"]),
        (r'echo "a\"b" ; c', [r'echo "a\"b"', "c"]),
        # 其他
        (r'echo a\; echo b', ["echo a\\", "echo b"]),
        ('echo "你好; 世界"', ['echo "你好; 世界"']),
    ],
)
def test_segments(command: str, expected: list[str]):
    assert _segments(command) == expected


def test_rm_is_not_allowlisted(tmp_path: Path):
    assert check_command("rm -rf build", tmp_path) is not None
    assert check_command("rm -rf /", tmp_path) is not None
    assert check_command("rm -rf .git", tmp_path) is not None


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not available")
def test_cd_and_bare_push_are_denied(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)

    assert check_command(f"cd {repo.as_posix()} && git push", tmp_path) is not None
    assert check_command("git push -o ci.skip origin", repo) is not None

    subprocess.run(["git", "checkout", "-q", "-b", "feat/x"], cwd=repo, check=True)

    assert check_command(f"cd {repo.as_posix()} && git push", tmp_path) is not None
    assert check_command("git push -o ci.skip origin", repo) is not None
    assert check_command("git push origin feat/x", repo) is None


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not available")
def test_bare_push_is_denied_on_any_branch(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)

    assert check_command("git push", repo) is not None
    assert check_command("git push origin", repo) is not None
    assert check_command("git push origin HEAD", repo) is not None
    assert check_command("git push --force-with-lease", repo) is not None

    subprocess.run(["git", "checkout", "-q", "-b", "feat/x"], cwd=repo, check=True)

    assert check_command("git push", repo) is not None
    assert check_command("git push origin", repo) is not None
    assert check_command("git push origin HEAD", repo) is not None
    assert check_command("git push --force-with-lease", repo) is not None


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not available")
def test_git_dash_c_push_requires_explicit_branch(tmp_path: Path):
    main_repo = tmp_path / "main-repo"
    feat_repo = tmp_path / "feat-repo"
    main_repo.mkdir()
    feat_repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=main_repo, check=True)
    subprocess.run(["git", "init", "-q", "-b", "feat/x"], cwd=feat_repo, check=True)

    assert check_command(f"git -C {main_repo.as_posix()} push", tmp_path) is not None
    assert check_command(f"git -C {feat_repo.as_posix()} push", tmp_path) is not None
    assert check_command(
        f"git -C {feat_repo.as_posix()} push origin feat/x", tmp_path
    ) is None


def test_check_command_is_total(tmp_path: Path):
    assert check_command("", tmp_path) is None
    assert check_command("   ", tmp_path) is None
    assert check_command("a" * 10_000, tmp_path) is not None
    assert check_command(None, tmp_path) is None  # type: ignore[arg-type]


def test_internal_matcher_error_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("oh_my_minicode.policy._allowed", broken)

    assert check_command("echo ok", tmp_path) is not None


def test_denial_text_does_not_echo_command(tmp_path: Path):
    reason = check_command("rm -rf / # sk-live-secret", tmp_path)

    assert reason is not None
    assert "sk-live-secret" not in reason
