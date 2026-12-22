"""工作区敏感路径的单一来源，供 shell 策略与文件工具权限共用。"""

import re
from pathlib import PurePosixPath

from oh_my_minicode.paths import OMN_DIR_NAME

ENV_TEMPLATE_NAMES = (".env.example", ".env.sample", ".env.template")
SENSITIVE_DIR_NAMES = (".git", OMN_DIR_NAME, ".ssh", ".aws")
SENSITIVE_EXACT_NAMES = (".netrc", ".npmrc")
PRIVATE_KEY_NAMES = ("id_rsa", "id_ed25519", "id_ecdsa")
GH_APPS_DIR = ".config/gh-apps"
CREDENTIALS_JSON_RE = re.compile(r"\bcredentials[\w.-]*\.json\b", re.IGNORECASE)
TOKEN_JS_RE = re.compile(r"\btoken\.js\b", re.IGNORECASE)
PRIVATE_KEY_RE = re.compile(
    rf"\b(?:{'|'.join(PRIVATE_KEY_NAMES)})\b",
    re.IGNORECASE,
)


def _is_sensitive_component(
    name: str,
    next_name: str | None = None,
    *,
    is_last: bool = True,
) -> bool:
    """判断单个路径组件是否敏感。

    先按 Win32 规则去掉尾部点和空格再匹配；环境变量模板只作为最后一段时放行。
    """
    lower = name.rstrip(" .").casefold()
    if not lower:
        return False
    if lower == ".env":
        return True
    if lower.startswith(".env.") and len(lower) > len(".env."):
        return not (is_last and lower in ENV_TEMPLATE_NAMES)
    if lower in SENSITIVE_DIR_NAMES or lower in SENSITIVE_EXACT_NAMES:
        return True
    if lower.endswith(".pem"):
        return True
    if PRIVATE_KEY_RE.search(lower) or CREDENTIALS_JSON_RE.search(lower):
        return True
    if TOKEN_JS_RE.search(lower):
        return True
    # .config/gh-apps 需要两个相邻组件共同判断，单独的 .config 不算敏感。
    return lower == ".config" and next_name == "gh-apps"


def is_sensitive_path(path: str) -> bool:
    """判断虚拟路径或宿主路径是否落在受保护的敏感路径下。"""
    normalized = path.replace("\\", "/")
    parts = [
        part.rstrip(" .").casefold()
        for part in PurePosixPath(normalized).parts
        if part not in {"/", ".", ""}
    ]
    return any(
        _is_sensitive_component(
            part,
            parts[index + 1] if index + 1 < len(parts) else None,
            is_last=index == len(parts) - 1,
        )
        for index, part in enumerate(parts)
    )


def shell_path_patterns() -> tuple[re.Pattern[str], ...]:
    """派生 shell 命令文本中匹配敏感路径的正则（含 Win32 尾部点/空格别名）。"""
    template_guard = "|".join(
        rf"{re.escape(name.removeprefix('.env.'))}(?=$|[. ]*$|[\s\"':])"
        for name in ENV_TEMPLATE_NAMES
    )
    patterns = [
        re.compile(
            r"(?<![\w.-])\.env(?:[. ]*(?=$|[/\s\"':])|(?![.\w-]))",
            re.IGNORECASE,
        ),
        re.compile(
            rf"(?<![\w.-])\.env\.(?!{template_guard})[\w.-]+",
            re.IGNORECASE,
        ),
        re.compile(r"\.pem[. ]*(?=$|[\s\"'/:])", re.IGNORECASE),
        PRIVATE_KEY_RE,
    ]
    for name in (*SENSITIVE_DIR_NAMES, *SENSITIVE_EXACT_NAMES):
        patterns.append(
            re.compile(
                rf"(?:^|[/\s\"'=]){re.escape(name)}[. ]*(?:/|[\s\"']|$)",
                re.IGNORECASE,
            )
        )
    patterns.append(
        re.compile(
            r"(?:^|[/\s\"'=])\.config[. ]*/gh-apps[. ]*(?:/|[\s\"']|$)",
            re.IGNORECASE,
        )
    )
    patterns.extend((CREDENTIALS_JSON_RE, TOKEN_JS_RE))
    return tuple(patterns)


def env_template_globs() -> tuple[str, ...]:
    """FilesystemPermission 里精确放行的模板路径。"""
    patterns: list[str] = []
    for name in ENV_TEMPLATE_NAMES:
        patterns.extend((f"/{name}", f"/**/{name}"))
    return tuple(patterns)


def sensitive_read_globs() -> tuple[str, ...]:
    """FilesystemPermission 的读取拒绝规则，覆盖根目录和任意嵌套路径。"""
    patterns = ["/**/.env", "/**/.env/**", "/**/.env.*", "/**/.env.*/**"]
    for name in (*SENSITIVE_DIR_NAMES, *SENSITIVE_EXACT_NAMES, GH_APPS_DIR):
        patterns.extend((f"/**/{name}", f"/**/{name}/**"))
    patterns.extend(("/**/*.pem", "/**/*.pem/**"))
    for name in PRIVATE_KEY_NAMES:
        patterns.extend((f"/**/{name}*", f"/**/{name}*/**"))
    patterns.extend(("/**/*credentials*.json", "/**/*credentials*.json/**"))
    patterns.extend(("/**/*token.js*", "/**/*token.js*/**"))
    return tuple(dict.fromkeys(patterns))


def root_write_deny_globs() -> tuple[str, ...]:
    """可安全用于写入权限的字面量根路径；嵌套与通配路径由文件策略中间件检查。"""
    patterns: list[str] = []
    for name in (".env", *SENSITIVE_DIR_NAMES, *SENSITIVE_EXACT_NAMES, GH_APPS_DIR):
        patterns.extend((f"/{name}", f"/{name}/**"))
    return tuple(dict.fromkeys(patterns))
