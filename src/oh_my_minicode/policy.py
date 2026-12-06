"""Best-effort command policy for the local shell backend."""

import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_DELETE_REASON = (
    "策略拒绝：禁止递归删除工作区根、工作区祖先、工作区外路径、通配路径或 .git；"
    "请改用工作区内的具体子目录。"
)
_CWD_REASON = "策略拒绝：无法确定命令的工作目录，拒绝执行可能越过工作区的操作。"
_PUSH_MAIN_REASON = "策略拒绝：禁止向 main/master 推送；请改推功能分支或让用户手动执行。"
_WRAPPER_REASON = (
    "策略拒绝：无法解析带选项的命令包装（env/command/nohup/time），"
    "请直接运行目标命令或让用户手动执行。"
)
_GIT_ENV_REASON = (
    "策略拒绝：GIT_DIR/GIT_WORK_TREE 会改变 git 目标仓库，无法确认安全性；"
    "请让用户手动执行。"
)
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
_SECRET_NAME = r"[A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSW(?:OR)?D|CREDENTIAL)[A-Za-z0-9_]*"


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
    _rule(
        r"^env\b(?:\s+(?:-\S+|[A-Za-z_][A-Za-z0-9_]*=\S+))*\s*(?:$|[|;&<>])",
        _ENV_REASON,
    ),
    _rule(r"^(?:env|command|nohup|time)\s+-", _WRAPPER_REASON),
    _rule(r"^(?:timeout|nice|exec|setsid|stdbuf|xargs)\b", _WRAPPER_REASON),
    _rule(r"^printenv\s*$", _ENV_REASON),
    _rule(r"^printenv\s+-\S+\s*$", _ENV_REASON),
    _rule(r"^printenv\b.*" + _SECRET_NAME + r"\b", _SECRET_REASON),
    _rule(r"^set\s*(?:$|[|;&<>])", _ENV_REASON),
    _rule(r"^set\s+\d*>\s*$", _ENV_REASON),
    _rule(r"^set\s+" + _SECRET_NAME + r"\s*$", _SECRET_REASON),
    _rule(r"^(?:Get-ChildItem|gci|dir)\b.*\bEnv:\s*$", _ENV_REASON),
    _rule(r"\[Environment\]::GetEnvironmentVariable\(", _ENV_REASON),
)

_PATH_RULES: tuple[_Rule, ...] = (
    _rule(r"(?<![\w.-])\.env(?![.\w-])", _SECRET_REASON),
    _rule(
        r"(?<![\w.-])\.env\.(?!example(?:$|[\s\"'/:])|sample(?:$|[\s\"'/:])|"
        r"template(?:$|[\s\"'/:]))[\w.-]+",
        _SECRET_REASON,
    ),
    _rule(r"\.pem(?=$|[\s\"'/:])", _SECRET_REASON),
    _rule(r"\bid_(?:rsa|ed25519|ecdsa)\b", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.ssh(?:/|\s|$)", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.aws(?:/|\s|$)", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.config/gh-apps\b", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.git(?:/|[\s\"']|$)", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.netrc\b", _SECRET_REASON),
    _rule(r"(?:^|[/\s\"'=])\.npmrc\b", _SECRET_REASON),
    _rule(r"\bcredentials[\w.-]*\.json\b", _SECRET_REASON),
    _rule(r"\btoken\.js\b", _SECRET_REASON),
    _rule(r"\bgh\s+auth\s+token\b", _SECRET_REASON),
    _rule(r"\[Environment\]::GetEnvironmentVariables\(\)", _ENV_REASON),
    _rule(r"\bEnv:?" + _SECRET_NAME + r"\b", _SECRET_REASON),
    _rule(r"[$%]\{?(?:env:)?" + _SECRET_NAME + r"\b\}?", _SECRET_REASON),
)

_SEGMENT_SPLIT = re.compile(r"(&&|\|\||[;&|\n])")
_ENV_ORIGIN = re.compile(r"^\s*env\b", re.IGNORECASE)
_REDIRECT_ONLY = re.compile(r"^\s*\d*[<>]")
_GIT_ENV_ASSIGN = re.compile(
    r"(?:^|[\s;&|'\"`:(])GIT_(?:DIR|WORK_TREE)\s*=", re.IGNORECASE
)
_ENV_ASSIGN = re.compile(
    r"^(?:(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S+)"
    r"|env\s+[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S+))\s+)+"
)
_WRAPPER = re.compile(r"^(?:(?:env|command|nohup|time)\s+(?=[A-Za-z_./~])(?!\S+=))+")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:")
_WILDCARD_CHARS = frozenset("*?[")
_CD_COMMANDS = frozenset({"cd", "chdir", "pushd", "push-location", "set-location", "sl"})
_SUBCOMMANDS = frozenset(
    {"push", "clean", "reset", "checkout", "restore", "switch", "config", "remote"}
)


def _segments(command: str) -> list[tuple[str, str]]:
    """Split into (preceding separator, segment) pairs."""
    parts = _SEGMENT_SPLIT.split(command)
    segments: list[tuple[str, str]] = []
    separator = ""
    for index, part in enumerate(parts):
        if index % 2 == 0:
            if part.strip():
                segments.append((separator, part.strip()))
        else:
            separator = part
    return segments


def _strip_prefixes(segment: str) -> str:
    while True:
        stripped = _ENV_ASSIGN.sub("", segment).strip()
        stripped = _WRAPPER.sub("", stripped).strip()
        if stripped == segment:
            return segment
        segment = stripped


def _tokens(segment: str) -> list[str]:
    try:
        tokens = shlex.split(segment, posix=False)
    except ValueError:
        tokens = segment.split()
    return [token.strip("\"'") for token in tokens]


def _expand_home(target: str) -> str:
    lower = target.lower()
    home = str(Path.home())
    for marker in ("$env:userprofile", "$home", "%userprofile%"):
        if lower == marker or lower.startswith((marker + "/", marker + "\\")):
            return home + target[len(marker) :]
    if target.startswith("~"):
        return home + target[1:]
    return target


def _is_main_ref(refspec: str) -> bool:
    refspec = refspec.strip().lstrip("+").lower()
    if not refspec:
        return False
    if refspec in {"main", "master", "refs/heads/main", "refs/heads/master"}:
        return True
    if ":" in refspec:
        source, target = refspec.split(":", 1)
        return _is_main_ref(source) or _is_main_ref(target)
    return False


def _current_branch(repo_args: list[str], cwd: Path | None) -> str | None:
    if cwd is None:
        return None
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


_PUSH_VALUE_OPTIONS = frozenset(
    {"-o", "--push-option", "--receive-pack", "--exec", "--repo"}
)


def _push_is_denied(
    rest: list[str],
    repo_args: list[str],
    cwd: Path | None,
    branch_changed: bool = False,
) -> str | None:
    lowered = [token.lower() for token in rest]
    if any(
        token in {"--all", "--mirror"} or token.startswith("--branches")
        for token in lowered
    ):
        return _PUSH_MAIN_REASON
    force_short = any(
        token.startswith("-") and not token.startswith("--") and "f" in token.lower()
        for token in rest
    )
    if "--force" in lowered or force_short or any(token.startswith("+") for token in rest):
        return _PUSH_FORCE_REASON

    positional: list[str] = []
    skip_value = False
    for token in rest:
        if skip_value:
            skip_value = False
            continue
        if token.lower() in _PUSH_VALUE_OPTIONS:
            skip_value = True
            continue
        if token.startswith("-"):
            continue
        positional.append(token)
    refspecs = positional[1:]
    if any(_is_main_ref(refspec) for refspec in refspecs):
        return _PUSH_MAIN_REASON

    needs_branch = not refspecs or any(refspec.upper() in {"HEAD", "@"} for refspec in refspecs)
    if not needs_branch:
        return None
    if branch_changed:
        return _PUSH_BRANCH_REASON

    branch = _current_branch(repo_args, cwd)
    if branch is None:
        return _PUSH_BRANCH_REASON
    if branch.lower() in {"main", "master"}:
        return _PUSH_MAIN_REASON
    return None


_GIT_VALUE_OPTIONS = frozenset(
    {
        "--git-dir",
        "--work-tree",
        "--exec-path",
        "--namespace",
        "--shallow-file",
        "--super-prefix",
    }
)


def _parse_git(segment: str) -> tuple[str, list[str], list[str]] | None:
    tokens = _tokens(segment)
    if not tokens or Path(tokens[0]).name.lower() not in {"git", "git.exe"}:
        return None

    repo_args: list[str] = []
    index = 1
    while index < len(tokens):
        token = tokens[index]
        lower = token.lower()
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
        if lower in _GIT_VALUE_OPTIONS and index + 1 < len(tokens):
            if lower in {"--git-dir", "--work-tree"}:
                repo_args.extend([tokens[index], tokens[index + 1]])
            index += 2
            continue
        if lower.startswith(tuple(option + "=" for option in _GIT_VALUE_OPTIONS)):
            if lower.startswith(("--git-dir=", "--work-tree=")):
                repo_args.append(token)
            index += 1
            continue
        if token.startswith("-"):
            index += 1
            continue
        break

    if index >= len(tokens):
        return None
    return tokens[index].lower(), repo_args, tokens[index + 1 :]


def _is_branch_switch(segment: str) -> bool:
    parsed = _parse_git(segment)
    return parsed is not None and parsed[0] in {"checkout", "switch"}


def _is_discard_all(rest: list[str]) -> bool:
    targets = [token.strip("\"'") for token in rest if not token.startswith("-")]
    return any(
        target in {".", "./", "*", "**", "./*", "./**", ":", ":/", ":(top)", ":/**"}
        for target in targets
    )


def _check_git(
    segment: str,
    cwd: Path | None,
    branch_changed: bool = False,
) -> str | None:
    parsed = _parse_git(segment)
    if parsed is None:
        return None
    subcommand, repo_args, rest = parsed
    if subcommand not in _SUBCOMMANDS:
        return None

    if subcommand == "push":
        return _push_is_denied(rest, repo_args, cwd, branch_changed)
    if subcommand in {"config", "remote"}:
        lowered = [token.lower() for token in rest]
        if subcommand == "config":
            exposed = {"--list", "-l", "--get", "--get-all", "--get-regexp"}
        else:
            exposed = {"-v", "--verbose", "show", "get-url"}
        return _SECRET_REASON if exposed.intersection(lowered) else None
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
    if subcommand in {"checkout", "switch"}:
        force_short = any(
            token.startswith("-") and not token.startswith("--") and "f" in token.lower()
            for token in rest
        )
        if force_short or {"--force", "--discard-changes"}.intersection(
            token.lower() for token in rest
        ):
            return _WORKTREE_REASON
        if _is_discard_all(rest):
            return _WORKTREE_REASON
        return None
    if subcommand == "restore":
        lowered = [token.lower() for token in rest]
        if "--staged" in lowered and "--worktree" not in lowered and "-w" not in lowered:
            return None
        if _is_discard_all(rest):
            return _WORKTREE_REASON
        return None
    return None


def _is_recursive_remove(flags: list[str]) -> bool:
    return any(flag.lower().startswith("-") and "r" in flag.lower() for flag in flags)


def _is_recursive_windows(flags: list[str], names: set[str]) -> bool:
    return any(flag.lower() in names for flag in flags)


def _is_recursive_remove_item(flags: list[str]) -> bool:
    for flag in flags:
        lower = flag.lower()
        if lower == "-r" or lower.startswith("-rec") or lower == "--recurse":
            return True
    return False


def _dangerous_delete_target(target: str, cwd: Path | None, workspace_root: Path) -> bool:
    target = target.strip().strip("\"'").rstrip(")}")
    if target in {"", "/", "*", "**"}:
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
    if cwd is None:
        return True

    path = Path(target)
    if not path.is_absolute():
        path = Path(cwd) / path
    try:
        resolved = path.resolve(strict=False)
        workspace = Path(workspace_root).resolve(strict=False)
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
    parts = PurePosixPath(key.replace(os.sep, "/")).parts
    return ".git" in parts


def _check_delete(segment: str, cwd: Path | None, workspace_root: Path) -> str | None:
    tokens = _tokens(segment)
    if not tokens:
        return None
    command = Path(tokens[0]).name.lower()
    rest = tokens[1:]

    if command == "rm":
        flags = [token for token in rest if token.startswith("-")]
        if not _is_recursive_remove(flags):
            return None
        targets = [token for token in rest if not token.startswith("-")]
    elif command in {"rd", "rmdir", "del", "erase"}:
        flags = [token for token in rest if token.startswith(("/", "-"))]
        if not (
            _is_recursive_windows(flags, {"/s", "-s", "--recursive"})
            or _is_recursive_remove_item(flags)
        ):
            return None
        targets = [token for token in rest if not token.startswith(("/", "-"))]
    elif command in {"remove-item", "ri"}:
        flags = [token for token in rest if token.startswith("-")]
        if not _is_recursive_remove_item(flags):
            return None
        targets = [token for token in rest if not token.startswith("-")]
    else:
        return None

    if not targets:
        return None
    if cwd is None:
        return _CWD_REASON
    if any(_dangerous_delete_target(target, cwd, workspace_root) for target in targets):
        return _DELETE_REASON
    return None


def _normalize_executable(segment: str) -> str:
    head, separator, tail = segment.partition(" ")
    for suffix in (".exe", ".com"):
        if head.lower().endswith(suffix):
            head = head[: -len(suffix)]
            break
    return head + separator + tail


def _check_segment(
    segment: str,
    cwd: Path | None,
    workspace_root: Path,
    branch_changed: bool = False,
) -> str | None:
    for rule in _COMMAND_RULES:
        if rule.pattern.search(segment):
            return rule.reason
    git_reason = _check_git(segment, cwd, branch_changed)
    if git_reason is not None:
        return git_reason
    return _check_delete(segment, cwd, workspace_root)


def _change_directory(segment: str, cwd: Path | None) -> tuple[Path | None, bool]:
    tokens = _tokens(segment)
    if not tokens:
        return cwd, False
    command = Path(tokens[0]).name.lower()
    if command in {"popd", "pop-location"}:
        return None, True
    if command not in _CD_COMMANDS:
        return cwd, False

    args = tokens[1:]
    if command in {"pushd", "push-location"} and not args:
        return None, True
    directory_options = {
        "/d",
        "-d",
        "-l",
        "-p",
        "-e",
        "-path",
        "-literalpath",
        "--literal-path",
        "--physical",
        "--logical",
    }
    while args and args[0].lower() in directory_options:
        args = args[1:]
    if args and args[0] == "--":
        args = args[1:]
    target = args[0] if args else str(Path.home())
    if target in {"-", "+1", "+2"} or target.startswith(("-+", "+")):
        return None, True
    if target.startswith("-"):
        return None, True
    target = _expand_home(target.strip("\"'").rstrip(")}"))
    if "$" in target or "%" in target or any(char in target for char in _WILDCARD_CHARS):
        return None, True

    path = Path(target)
    if not path.is_absolute():
        if cwd is None:
            return None, True
        path = Path(cwd) / path
    try:
        return path.resolve(strict=False), True
    except OSError:
        return None, True


def check_command(command: str, cwd: Path) -> str | None:
    """Return a denial reason, or None when the command is allowed."""
    if not isinstance(command, str) or not command.strip():
        return None
    try:
        workspace_root = Path(cwd).resolve(strict=False)
        effective_cwd: Path | None = workspace_root
        branch_changed = False
        segments = _segments(command)
        for index, (_, segment) in enumerate(segments):
            if _GIT_ENV_ASSIGN.search(segment):
                return _GIT_ENV_REASON
            stripped = _strip_prefixes(segment)
            if not stripped:
                if _ENV_ORIGIN.match(segment):
                    return _ENV_REASON
                continue
            if _ENV_ORIGIN.match(segment) and _REDIRECT_ONLY.match(stripped):
                return _ENV_REASON
            stripped = _normalize_executable(stripped.lstrip("({").strip())
            if not stripped:
                continue
            if _is_branch_switch(stripped):
                branch_changed = True
            changed_cwd, changed = _change_directory(stripped, effective_cwd)
            if changed:
                next_separator = segments[index + 1][0] if index + 1 < len(segments) else ""
                effective_cwd = changed_cwd if next_separator == "&&" else None
                continue
            reason = _check_segment(stripped, effective_cwd, workspace_root, branch_changed)
            if reason is not None:
                return reason
        normalized = command.replace("\\", "/")
        for rule in _PATH_RULES:
            if rule.pattern.search(normalized):
                return rule.reason
        return None
    except Exception:  # noqa: BLE001 - policy failures must fail closed
        return _CHECK_ERROR_REASON
