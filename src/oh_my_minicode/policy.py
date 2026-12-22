"""dcode 风格的 shell allow-list 策略。"""

import re
import shlex
from pathlib import Path

_DANGEROUS_REASON = (
    "策略拒绝：命令包含不允许的 shell 语法（命令替换、重定向、后台执行、"
    "变量展开或换行）；请拆成简单命令。"
)
_ALLOWLIST_REASON = "策略拒绝：命令不在允许列表中；请使用文件工具或让用户手动执行。"
_PUSH_MAIN_REASON = "策略拒绝：禁止向 main/master 推送；请改推功能分支或让用户手动执行。"
_PUSH_FORCE_REASON = "策略拒绝：禁止强制推送；功能分支请用 --force-with-lease。"
_PUSH_BRANCH_REASON = "策略拒绝：裸 git push 无法确认目标分支；请显式指定非 main 分支。"
_WORKTREE_REASON = "策略拒绝：禁止丢弃未提交修改；请用 git stash 或先提交。"
_SECRET_REASON = "策略拒绝：禁止读取或打印密钥、凭据、.env、私钥或环境变量。"
_GIT_ENV_REASON = (
    "策略拒绝：GIT_DIR/GIT_WORK_TREE 会改变 git 目标仓库，无法确认安全性；"
    "请让用户手动执行。"
)
_MERGE_REASON = "策略拒绝：禁止合并 PR；请让用户手动合并。"
_CHECK_ERROR_REASON = "策略拒绝：策略检查失败，已拒绝执行；请让用户手动处理。"
_SECRET_NAME = r"[A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSW(?:OR)?D|CREDENTIAL)[A-Za-z0-9_]*"

_ALLOWED_COMMANDS = frozenset(
    """
    bun cargo cat cd chdir date diff dir dotnet echo gh git go gradle grep head
    java ls make mvn node npm npx pnpm popd printf ps pushd pwd pytest python
    python3 rg ruff tail tr uv wc where which whoami yarn
    """.split()  # noqa: SIM905 - 一行放完比长列表更好读
)
_DANGEROUS_PATTERNS = (
    "$(",
    "`",
    "$'",
    "\n",
    "\r",
    "\t",
    "<(",
    ">(",
    "<<<",
    "<<",
    ">>",
    ">",
    "<",
    "${",
)
_BARE_VAR = re.compile(r"\$[A-Za-z_]")
_BACKGROUND = re.compile(r"(?<![&])&(?![&])")
_GIT_ENV_ASSIGN = re.compile(
    r"(?:^|[\s;&|'\"`:(])GIT_(?:DIR|WORK_TREE)\s*=", re.IGNORECASE
)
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
_PUSH_VALUE_OPTIONS = frozenset(
    {"-o", "--push-option", "--receive-pack", "--exec", "--repo"}
)
_DISCARD_TARGETS = frozenset(
    {".", "./", "*", "**", "./*", "./**", ":", ":/", ":(top)", ":/**"}
)

_PATH_RULES = (
    re.compile(r"(?<![\w.-])\.env(?![.\w-])", re.IGNORECASE),
    re.compile(
        r"(?<![\w.-])\.env\.(?!example(?:$|[\s\"'/:])|sample(?:$|[\s\"'/:])|"
        r"template(?:$|[\s\"'/:]))[\w.-]+",
        re.IGNORECASE,
    ),
    re.compile(r"\.pem(?=$|[\s\"'/:])", re.IGNORECASE),
    re.compile(r"\bid_(?:rsa|ed25519|ecdsa)\b", re.IGNORECASE),
    re.compile(r"(?:^|[/\s\"'=])\.ssh(?:/|[\s\"']|$)", re.IGNORECASE),
    re.compile(r"(?:^|[/\s\"'=])\.aws(?:/|[\s\"']|$)", re.IGNORECASE),
    re.compile(r"(?:^|[/\s\"'=])\.config/gh-apps\b", re.IGNORECASE),
    re.compile(r"(?:^|[/\s\"'=])\.git(?:/|[\s\"']|$)", re.IGNORECASE),
    re.compile(r"(?:^|[/\s\"'=])\.netrc\b", re.IGNORECASE),
    re.compile(r"(?:^|[/\s\"'=])\.npmrc\b", re.IGNORECASE),
    re.compile(r"\bcredentials[\w.-]*\.json\b", re.IGNORECASE),
    re.compile(r"\btoken\.js\b", re.IGNORECASE),
    re.compile(r"\bgh\s+auth\s+token\b", re.IGNORECASE),
    re.compile(r"[%$]\{?(?:env:)?" + _SECRET_NAME + r"\b\}?", re.IGNORECASE),
    re.compile(r"\bEnv:?" + _SECRET_NAME + r"\b", re.IGNORECASE),
)


def _has_dangerous_syntax(command: str) -> bool:
    """按 dcode 的规则拒绝无法安全拆分的 shell 语法。"""
    if any(pattern in command for pattern in _DANGEROUS_PATTERNS):
        return True
    if _BARE_VAR.search(command):
        return True
    return bool(_BACKGROUND.search(command))


def _segments(command: str) -> list[str]:
    """按未在双引号内的 &&、||、|、; 切分 shell 命令。"""
    segments: list[str] = []
    chars: list[str] = []
    in_double_quote = False
    ambiguous_quote = False
    index = 0
    while index < len(command):
        char = command[index]
        if in_double_quote:
            if ambiguous_quote and (
                command.startswith("&&", index) or command.startswith("||", index)
            ):
                segments.append("".join(chars))
                chars = []
                in_double_quote = False
                ambiguous_quote = False
                index += 2
                continue
            if ambiguous_quote and char == "|":
                segments.append("".join(chars))
                chars = []
                in_double_quote = False
                ambiguous_quote = False
                index += 1
                continue
            chars.append(char)
            if char == "\\" and index + 1 < len(command):
                if command[index + 1] == '"':
                    # cmd.exe 不把 \" 当转义，引号可能已闭合；
                    # 之后按未加引号继续检查 &&、||、|。
                    ambiguous_quote = True
                chars.append(command[index + 1])
                index += 2
                continue
            if char == '"':
                in_double_quote = False
                ambiguous_quote = False
            index += 1
            continue
        if char == '"':
            # POSIX 的 \" 与 cmd.exe 的 ^" 都不会打开引号。
            if index > 0 and command[index - 1] in "\\^":
                chars.append(char)
                index += 1
                continue
            in_double_quote = True
            chars.append(char)
            index += 1
            continue
        if command.startswith("&&", index) or command.startswith("||", index):
            segments.append("".join(chars))
            chars = []
            index += 2
            continue
        if char in "|;":
            segments.append("".join(chars))
            chars = []
            index += 1
            continue
        chars.append(char)
        index += 1
    segments.append("".join(chars))
    return [part.strip() for part in segments if part.strip()]


def _allowed(command: str) -> bool:
    """dcode 的 allow-list 检查：每个子命令的首 token 必须在列表里。"""
    found = False
    for segment in _segments(command):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            return False
        if not tokens:
            continue
        found = True
        if tokens[0] not in _ALLOWED_COMMANDS:
            return False
    return found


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


def _is_discard_all(rest: list[str]) -> bool:
    targets = [token.strip("\"'") for token in rest if not token.startswith("-")]
    return any(target in _DISCARD_TARGETS for target in targets)


def _parse_git(segment: str) -> tuple[str, list[str]] | None:
    tokens = shlex.split(segment, posix=False)
    if not tokens or Path(tokens[0]).name.lower() not in {"git", "git.exe"}:
        return None
    index = 1
    while index < len(tokens):
        token = tokens[index]
        lower = token.lower()
        if token == "-C" and index + 1 < len(tokens):
            index += 2
            continue
        if lower == "-c" and index + 1 < len(tokens):
            index += 2
            continue
        if token.startswith("-C") and len(token) > 2:
            index += 1
            continue
        if lower in _GIT_VALUE_OPTIONS and index + 1 < len(tokens):
            index += 2
            continue
        if lower.startswith(tuple(option + "=" for option in _GIT_VALUE_OPTIONS)):
            index += 1
            continue
        if token.startswith("-"):
            index += 1
            continue
        break
    if index >= len(tokens):
        return None
    return tokens[index].lower(), [token.strip("\"'") for token in tokens[index + 1 :]]


def _push_is_denied(rest: list[str]) -> str | None:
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
    if not refspecs or any(refspec.upper() in {"HEAD", "@"} for refspec in refspecs):
        return _PUSH_BRANCH_REASON
    return None


def _check_git(segment: str) -> str | None:
    parsed = _parse_git(segment)
    if parsed is None:
        return None
    subcommand, rest = parsed
    if subcommand == "push":
        return _push_is_denied(rest)
    if subcommand == "config":
        exposed = {"--list", "-l", "--get", "--get-all", "--get-regexp"}
        return _SECRET_REASON if exposed.intersection(
            token.lower() for token in rest
        ) else None
    if subcommand == "remote":
        exposed = {"-v", "--verbose", "show", "get-url"}
        return _SECRET_REASON if exposed.intersection(
            token.lower() for token in rest
        ) else None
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
    if subcommand == "restore":
        lowered = [token.lower() for token in rest]
        if "--staged" in lowered and "--worktree" not in lowered and "-w" not in lowered:
            return None
        if _is_discard_all(rest):
            return _WORKTREE_REASON
    if subcommand == "reset" and any(token.lower() == "--hard" for token in rest):
        return _WORKTREE_REASON
    if subcommand == "clean":
        for token in rest:
            lower = token.lower()
            if lower.startswith("-") and "f" in lower and "n" not in lower:
                return _WORKTREE_REASON
    return None


def _check_secrets(command: str) -> str | None:
    if _GIT_ENV_ASSIGN.search(command):
        return _GIT_ENV_REASON
    normalized = command.replace("\\", "/")
    for rule in _PATH_RULES:
        if rule.search(normalized):
            return _SECRET_REASON
    if re.search(r"^gh\s+pr\s+merge\b", command, re.IGNORECASE):
        return _MERGE_REASON
    return None


def check_command(command: str, cwd: Path) -> str | None:
    """返回拒绝原因；允许时返回 None。"""
    if not isinstance(command, str) or not command.strip():
        return None
    try:
        if _has_dangerous_syntax(command):
            return _DANGEROUS_REASON
        if not _allowed(command):
            return _ALLOWLIST_REASON
        for segment in _segments(command):
            reason = _check_git(segment)
            if reason is not None:
                return reason
        return _check_secrets(command)
    except Exception:  # noqa: BLE001 - 策略失败必须 fail closed
        return _CHECK_ERROR_REASON
