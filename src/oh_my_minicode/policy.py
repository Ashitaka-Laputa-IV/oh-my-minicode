"""Best-effort command policy for the local shell backend."""

import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

_DELETE_REASON = (
    "策略拒绝：禁止递归删除工作区根、工作区祖先、工作区外路径或 .git；"
    "请改用工作区内的具体子目录。"
)
_PUSH_MAIN_REASON = "策略拒绝：禁止向 main/master 推送；请改推功能分支或让用户手动执行。"
_PUSH_FORCE_REASON = (
    "策略拒绝：禁止强制推送；功能分支请用 --force-with-lease，main/master 一律拒绝。"
)
_PUSH_BRANCH_REASON = (
    "策略拒绝：无法确认当前分支，拒绝裸 git push；请显式指定非 main 分支。"
)
_WORKTREE_REASON = "策略拒绝：禁止丢弃未提交修改；请用 git stash 或先提交。"
_SECRET_REASON = "策略拒绝：禁止读取或打印密钥、凭据、.env、私钥或环境变量。"
_ENV_REASON = "策略拒绝：禁止打印全部环境变量。"
_PRIVILEGE_REASON = "策略拒绝：禁止提权或修改系统配置；请让用户手动执行。"
_DISK_REASON = "策略拒绝：禁止格式化、分区或关机。"
_MERGE_REASON = "策略拒绝：禁止合并 PR；请让用户手动合并。"
_CHECK_ERROR_REASON = "策略拒绝：策略检查失败，已拒绝执行；请让用户手动处理。"


class PolicyDenied(ValueError):
    """Raised when a command is rejected by the local policy."""


@dataclass(frozen=True)
class _Rule:
    pattern: re.Pattern[str]
    reason: str


def _rule(pattern: str, reason: str) -> _Rule:
    return _Rule(re.compile(pattern, re.IGNORECASE | re.MULTILINE), reason)


_COMMAND_RULES: tuple[_Rule, ...] = (
    _rule(r"^(?:sudo|runas|doas)\b", _PRIVILEGE_REASON),
    _rule(r"^reg\s+(?:add|delete)\b", _PRIVILEGE_REASON),
    _rule(r"^sc\s+(?:create|delete|config|start|stop)\b", _PRIVILEGE_REASON),
    _rule(r"^net\s+user\b.*\s/add\b", _PRIVILEGE_REASON),
    _rule(r"^Set-ExecutionPolicy\b", _PRIVILEGE_REASON),
    _rule(r"^bcdedit\b", _PRIVILEGE_REASON),
    _rule(r"^takeown\b", _PRIVILEGE_REASON),
    _rule(r"^icacls\b.*\/grant\b", _PRIVILEGE_REASON),
    _rule(r"^chmod\s+-R\s+777\s+/", _PRIVILEGE_REASON),
    _rule(r"^chown\s+-R\s+\S+\s+/", _PRIVILEGE_REASON),
    _rule(r"^format(?:\.com)?\s", _DISK_REASON),
    _rule(r"^Format-Volume\b", _DISK_REASON),
    _rule(r"^Clear-Disk\b", _DISK_REASON),
    _rule(r"^diskpart\b", _DISK_REASON),
    _rule(r"^mkfs\b", _DISK_REASON),
    _rule(r"^dd\b.*\bof=/dev/", _DISK_REASON),
    _rule(r"^shutdown\b", _DISK_REASON),
    _rule(r"^reboot\b", _DISK_REASON),
    _rule(r"^Stop-Computer\b", _DISK_REASON),
    _rule(r"^Restart-Computer\b", _DISK_REASON),
    _rule(r"^gh\s+pr\s+merge\b", _MERGE_REASON),
    _rule(r"^env\s*$", _ENV_REASON),
    _rule(r"^env\s*(?=[|;&])", _ENV_REASON),
    _rule(r"^printenv\s*$", _ENV_REASON),
    _rule(r"^printenv\s*(?=[|;&])", _ENV_REASON),
    _rule(r"^set\s*$", _ENV_REASON),
    _rule(r"^(?:Get-ChildItem|gci|dir)\s+Env:?\s*$", _ENV_REASON),
)

_PATH_RULES: tuple[_Rule, ...] = (
    _rule(r"(?<![\w.-])\.env(?=$|[\s\"'/:])", _SECRET_REASON),
    _rule(
        r"(?<![\w.-])\.env\.(?!example\b|sample\b|template\b)[\w.-]+",
        _SECRET_REASON,
    ),
    _rule(r"\.pem(?=$|[\s\"'/:])", _SECRET_REASON),
    _rule(r"\bid_(?:rsa|ed25519|ecdsa)\b", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.ssh(?:/|$)", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.aws/credentials(?=$|[\s\"'/:])", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.config/gh-apps\b", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.netrc\b", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.npmrc\b", _SECRET_REASON),
    _rule(r"\bcredentials[\w.-]*\.json\b", _SECRET_REASON),
    _rule(r"\btoken\.js\b", _SECRET_REASON),
    _rule(r"\bgh\s+auth\s+token\b", _SECRET_REASON),
    _rule(r"\[Environment\]::GetEnvironmentVariables\(\)", _ENV_REASON),
    _rule(
        r"[$%](?:env:)?(?:OPENCODE_GO_API_KEY|GH_TOKEN|GITHUB_TOKEN)\b",
        _SECRET_REASON,
    ),
)

_SEGMENT_SPLIT = re.compile(r"&&|\|\||[;&|\n]")
_ENV_ASSIGN = re.compile(
    r"^(?:(?:[A-Za-z_][A-Za-z0-9_]*=\S+|env\s+[A-Za-z_][A-Za-z0-9_]*=\S+)\s+)+"
)
_DRIVE_PATH = re.compile(r"^[A-Za-z]:")
_WILDCARD_CHARS = frozenset("*?[")


def _segments(command: str) -> list[str]:
    return [part.strip() for part in _SEGMENT_SPLIT.split(command) if part.strip()]


def _strip_env_assignments(segment: str) -> str:
    return _ENV_ASSIGN.sub("", segment).strip()


def _tokens(segment: str) -> list[str]:
    try:
        tokens = shlex.split(segment, posix=False)
    except ValueError:
        tokens = segment.split()
    return [token.strip("\"'") for token in tokens]


def _is_main_ref(refspec: str) -> bool:
    refspec = refspec.strip().lstrip("+")
    if not refspec:
        return False
    if refspec in {"main", "master", "refs/heads/main", "refs/heads/master"}:
        return True
    if ":" in refspec:
        source, target = refspec.split(":", 1)
        return _is_main_ref(source) or _is_main_ref(target)
    return False


def _current_branch(repo_args: list[str], cwd: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", *repo_args, "branch", "--show-current"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    branch = result.stdout.strip()
    return branch or None


def _push_is_denied(rest: list[str], repo_args: list[str], cwd: Path) -> str | None:
    lowered = [token.lower() for token in rest]
    if "--all" in lowered or "--mirror" in lowered:
        return _PUSH_MAIN_REASON
    if "--force" in lowered or "-f" in lowered:
        return _PUSH_FORCE_REASON
    if any(token.startswith("+") for token in rest):
        return _PUSH_FORCE_REASON

    non_flags = [token for token in rest if not token.startswith("-")]
    refspecs = non_flags[1:]
    if any(_is_main_ref(refspec) for refspec in refspecs):
        return _PUSH_MAIN_REASON

    needs_branch = not refspecs or any(refspec.upper() in {"HEAD", "@"} for refspec in refspecs)
    if not needs_branch:
        return None

    branch = _current_branch(repo_args, cwd)
    if branch is None:
        return _PUSH_BRANCH_REASON
    if branch.lower() in {"main", "master"}:
        return _PUSH_MAIN_REASON
    return None


def _check_git(segment: str, cwd: Path) -> str | None:
    tokens = _tokens(segment)
    if not tokens or tokens[0].lower() != "git":
        return None

    repo_args: list[str] = []
    index = 1
    subcommands = {"push", "clean", "reset", "checkout", "restore"}
    while index < len(tokens):
        token = tokens[index]
        lower = token.lower()
        if lower in subcommands:
            break
        if token == "-C" and index + 1 < len(tokens):
            repo_args.extend([tokens[index], tokens[index + 1]])
            index += 2
            continue
        if lower == "-c" and index + 1 < len(tokens):
            index += 2
            continue
        if token.startswith("-C") and len(token) > 2:
            repo_args.append(token)
            index += 1
            continue
        if lower in {"--git-dir", "--work-tree"} and index + 1 < len(tokens):
            repo_args.extend([tokens[index], tokens[index + 1]])
            index += 2
            continue
        if lower.startswith(("--git-dir=", "--work-tree=")):
            repo_args.append(token)
            index += 1
            continue
        index += 1

    if index >= len(tokens):
        return None
    subcommand = tokens[index].lower()
    rest = tokens[index + 1 :]

    if subcommand == "push":
        return _push_is_denied(rest, repo_args, cwd)
    if subcommand == "reset":
        if any(token.lower() == "--hard" for token in rest):
            return _WORKTREE_REASON
        return None
    if subcommand == "clean":
        for token in rest:
            lower = token.lower()
            if lower.startswith("-") and "f" in lower and "n" not in lower:
                return _WORKTREE_REASON
        return None
    if subcommand == "checkout":
        if rest == ["--", "."] or rest == ["."]:
            return _WORKTREE_REASON
        return None
    if subcommand == "restore":
        if "." in rest and "--staged" not in rest:
            return _WORKTREE_REASON
        return None
    return None


def _is_recursive_remove(flags: list[str]) -> bool:
    for flag in flags:
        lower = flag.lower()
        if lower.startswith("-") and "r" in lower:
            return True
    return False


def _is_recursive_windows(flags: list[str], names: set[str]) -> bool:
    return any(flag.lower() in names for flag in flags)


def _is_recursive_remove_item(flags: list[str]) -> bool:
    for flag in flags:
        lower = flag.lower()
        if lower == "-r" or lower.startswith("-rec") or lower == "--recurse":
            return True
    return False


def _expand_home(target: str) -> str:
    lower = target.lower()
    home = str(Path.home())
    for marker in ("$env:userprofile", "$home", "%userprofile%"):
        if lower == marker or lower.startswith((marker + "/", marker + "\\")):
            return home + target[len(marker) :]
    if target.startswith("~"):
        return home + target[1:]
    return target


def _dangerous_delete_target(target: str, cwd: Path) -> bool:
    target = target.strip().strip("\"'")
    if target in {"", "/", ".", "./", "..", "../", "*", "**"}:
        return True
    if any(char in target for char in _WILDCARD_CHARS):
        return True

    target = _expand_home(target).replace("\\", "/")
    if not target:
        return True
    if "$" in target or "%" in target:
        return True
    if re.match(r"^[A-Za-z]:$", target):
        return True
    if _DRIVE_PATH.match(target) and not Path(target).is_absolute():
        return True

    path = Path(target)
    if not path.is_absolute():
        path = Path(cwd) / path
    try:
        resolved = path.resolve(strict=False)
        workspace = Path(cwd).resolve(strict=False)
    except OSError:
        return True

    key = os.path.normcase(str(resolved)).rstrip("\\/")
    workspace_key = os.path.normcase(str(workspace)).rstrip("\\/")
    if not key or key == workspace_key:
        return True
    if workspace_key.startswith(key + os.sep):
        return True
    if not key.startswith(workspace_key + os.sep):
        return True

    git_key = os.path.normcase(str(workspace / ".git")).rstrip("\\/")
    return key == git_key or key.startswith(git_key + os.sep)


def _check_delete(segment: str, cwd: Path) -> str | None:
    tokens = _tokens(segment)
    if not tokens:
        return None
    command = tokens[0].lower()
    rest = tokens[1:]

    if command == "rm":
        flags = [token for token in rest if token.startswith("-")]
        if not _is_recursive_remove(flags):
            return None
        targets = [token for token in rest if not token.startswith("-")]
    elif command in {"rd", "rmdir", "del", "erase"}:
        flags = [token for token in rest if token.startswith(("/", "-"))]
        if not _is_recursive_windows(flags, {"/s", "-s", "--recursive"}):
            return None
        targets = [token for token in rest if not token.startswith(("/", "-"))]
    elif command in {"remove-item", "ri"}:
        flags = [token for token in rest if token.startswith("-")]
        if not _is_recursive_remove_item(flags):
            return None
        targets = [token for token in rest if not token.startswith("-")]
    else:
        return None

    if any(_dangerous_delete_target(target, cwd) for target in targets):
        return _DELETE_REASON
    return None


def _check_segment(segment: str, cwd: Path) -> str | None:
    for rule in _COMMAND_RULES:
        if rule.pattern.search(segment):
            return rule.reason
    git_reason = _check_git(segment, cwd)
    if git_reason is not None:
        return git_reason
    return _check_delete(segment, cwd)


def check_command(command: str, cwd: Path) -> str | None:
    """Return a denial reason, or None when the command is allowed."""
    if not isinstance(command, str) or not command.strip():
        return None
    try:
        for segment in _segments(command):
            stripped = _strip_env_assignments(segment)
            if not stripped:
                continue
            reason = _check_segment(stripped, cwd)
            if reason is not None:
                return reason
        normalized = command.replace("\\", "/")
        for rule in _PATH_RULES:
            if rule.pattern.search(normalized):
                return rule.reason
        return None
    except Exception:  # noqa: BLE001 - policy failures must fail closed
        return _CHECK_ERROR_REASON
