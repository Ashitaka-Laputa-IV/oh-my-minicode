"""本地 shell 的声明式命令策略。"""

import re
import subprocess
from pathlib import Path

from seatbelt.context import Context as ShellContext
from seatbelt.engine import analyze
from seatbelt.model import Level

_DELETE_REASON = (
    "策略拒绝：禁止递归删除工作区根、工作区祖先、工作区外路径、通配路径或 .git；"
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
_GIT_ENV_REASON = (
    "策略拒绝：GIT_DIR/GIT_WORK_TREE 会改变 git 目标仓库，无法确认安全性；"
    "请让用户手动执行。"
)
_ALLOWLIST_REASON = "策略拒绝：命令不在允许列表中；请使用文件工具或让用户手动执行。"
_CHECK_ERROR_REASON = "策略拒绝：策略检查失败，已拒绝执行；请让用户手动处理。"
_SECRET_NAME = r"[A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSW(?:OR)?D|CREDENTIAL)[A-Za-z0-9_]*"

_ALLOWED_COMMANDS = frozenset(
    {
        "bun",
        "cargo",
        "cat",
        "cd",
        "chdir",
        "curl",
        "date",
        "diff",
        "dir",
        "dotnet",
        "echo",
        "env",
        "export",
        "find",
        "gh",
        "git",
        "go",
        "gradle",
        "grep",
        "head",
        "java",
        "ls",
        "make",
        "mvn",
        "node",
        "npm",
        "npx",
        "pnpm",
        "popd",
        "printf",
        "ps",
        "pushd",
        "pwd",
        "pytest",
        "python",
        "python3",
        "rg",
        "rm",
        "ruff",
        "tail",
        "tr",
        "uv",
        "wc",
        "where",
        "which",
        "whoami",
        "yarn",
    }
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
_EXTRA_RULES = (
    (re.compile(r"^gh\s+pr\s+merge\b", re.IGNORECASE), _PUSH_MAIN_REASON),
    (re.compile(r"^(?:env|command|nohup|time)\s+-", re.IGNORECASE), _ENV_REASON),
)
_DISCARD_TARGETS = frozenset(
    {".", "./", "*", "**", "./*", "./**", ":", ":/", ":(top)", ":/**"}
)


def _is_discard_all(rest: list[str]) -> bool:
    targets = [token.strip("\"'") for token in rest if not token.startswith("-")]
    return any(target in _DISCARD_TARGETS for target in targets)


def _shell_path(path: str | Path) -> str:
    """把 Windows 盘符路径转成 seatbelt 能处理的 POSIX 形式。"""
    text = str(path).replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", text):
        return "/" + text[0].lower() + text[2:]
    return text


def _cd_target(item) -> Path | None:
    """从 seatbelt 的 cd/pushd 命令取目标路径。"""
    for token in item.argv[1:]:
        if not token.startswith("-"):
            return Path(token)
    return None


def _command_name(name: str) -> str:
    """取可执行文件名并去掉 Windows 后缀。"""
    return Path(name).name.lower().removesuffix(".exe")


def _command_for_analysis(command: str) -> str:
    """统一首个命令词的大小写和 .exe 后缀，便于 seatbelt 识别。"""
    head, separator, tail = command.partition(" ")
    return head.lower().removesuffix(".exe") + separator + tail


def _seatbelt_reason(verdict) -> str | None:
    """把 seatbelt 的判定映射成中文拒绝原因。"""
    if verdict.level == Level.ALLOW:
        return None
    fixed: list[str] = []
    for finding in sorted(verdict.findings, key=lambda item: -int(item.level)):
        rule = finding.rule
        if rule == "git.push.force-lease":
            # 功能分支的 force-with-lease 交给 git 规则判断。
            fixed.append("")
        elif rule.startswith("secret.env-dump"):
            fixed.append(_ENV_REASON)
        elif rule.startswith(("secret.", "exfil.")):
            fixed.append(_SECRET_REASON)
        elif rule.startswith(("fs.rm", "fs.find", "code.delete-protected")):
            fixed.append(_DELETE_REASON)
        elif rule == "git.push.mirror":
            fixed.append(_PUSH_MAIN_REASON)
        elif rule.startswith("git.push"):
            fixed.append(_PUSH_FORCE_REASON)
        elif rule.startswith(("git.reset", "git.clean", "git.checkout", "git.restore", "git.switch")):
            fixed.append(_WORKTREE_REASON)
        elif rule.startswith("system."):
            fixed.append(_PRIVILEGE_REASON)
        else:
            fixed.append(_CHECK_ERROR_REASON)
    reasons = [reason for reason in fixed if reason]
    return reasons[0] if reasons else None


def _parse_git(argv: list[str]) -> tuple[str, list[str], list[str]] | None:
    """解析 git 全局选项，返回子命令、仓库参数和剩余参数。"""
    repo_args: list[str] = []
    index = 1
    while index < len(argv):
        token = argv[index]
        lower = token.lower()
        if token == "-C" and index + 1 < len(argv):
            repo_args.extend([token, argv[index + 1]])
            index += 2
            continue
        if lower == "-c" and index + 1 < len(argv):
            index += 2
            continue
        if token.startswith("-C") and len(token) > 2:
            repo_args.append(token)
            index += 1
            continue
        if lower in _GIT_VALUE_OPTIONS and index + 1 < len(argv):
            if lower in {"--git-dir", "--work-tree"}:
                repo_args.extend([token, argv[index + 1]])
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

    if index >= len(argv):
        return None
    return argv[index].lower(), repo_args, argv[index + 1 :]


def _check_git(cwd: Path, argv: list[str], branch_changed: bool) -> str | None:
    """检查 git 子命令；seatbelt 已覆盖强推和大部分丢弃修改。"""
    parsed = _parse_git(argv)
    if parsed is None:
        return None
    subcommand, repo_args, rest = parsed
    if subcommand == "push":
        return _push_is_denied(rest, repo_args, cwd, branch_changed)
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
    return None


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

    needs_branch = not refspecs or any(
        refspec.upper() in {"HEAD", "@"} for refspec in refspecs
    )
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


def _check_text(command: str) -> str | None:
    """检查 seatbelt 没覆盖的路径和秘密变量形式。"""
    if _GIT_ENV_ASSIGN.search(command):
        return _GIT_ENV_REASON
    normalized = command.replace("\\", "/")
    for rule in _PATH_RULES:
        if rule.search(normalized):
            return _SECRET_REASON
    return None


def check_command(command: str, cwd: Path) -> str | None:
    """返回拒绝原因；允许时返回 None。"""
    if not isinstance(command, str) or not command.strip():
        return None
    try:
        analysis_command = _command_for_analysis(command)
        verdict = analyze(analysis_command, ShellContext(cwd=_shell_path(cwd)))
        reason = _seatbelt_reason(verdict)
        if reason is not None:
            return reason
        if not verdict.commands:
            return _CHECK_ERROR_REASON

        names = [_command_name(item.name) for item in verdict.commands]
        if any(name not in _ALLOWED_COMMANDS for name in names):
            return _ALLOWLIST_REASON
        for pattern, extra_reason in _EXTRA_RULES:
            if pattern.search(command):
                return extra_reason

        branch_changed = False
        effective_cwd = cwd
        for item in verdict.commands:
            name = _command_name(item.name)
            if name in {"cd", "chdir", "pushd"}:
                target = _cd_target(item)
                if target is not None:
                    effective_cwd = target if target.is_absolute() else effective_cwd / target
                continue
            if name != "git":
                continue
            parsed = _parse_git(item.argv)
            if parsed is not None and parsed[0] in {"checkout", "switch"}:
                branch_changed = True
            reason = _check_git(effective_cwd, item.argv, branch_changed)
            if reason is not None:
                return reason

        return _check_text(command)
    except Exception:  # noqa: BLE001 - 策略失败必须 fail closed
        return _CHECK_ERROR_REASON
