import re
from pathlib import Path

from oh_my_minicode import __version__, cli
from oh_my_minicode.agent import EXECUTE_DESCRIPTION, _session_filename
from oh_my_minicode.config import (
    DEFAULT_API_KEY_ENV,
    DEFAULT_MODEL,
    DEFAULT_RECURSION_LIMIT,
    ENV_API_KEY_ENV,
    ENV_MODEL,
    ENV_RECURSION_LIMIT,
    ENV_REQUEST_TIMEOUT,
)

ROOT = Path(__file__).resolve().parents[1]


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _parse_env(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, raw = line.partition("=")
        assert sep, f"invalid example.env line: {line}"
        value = raw.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        values[key.strip()] = value
    return values


def test_readme_has_single_trace_section():
    readme = _read("README.md")

    assert readme.count("## 可追溯记录") == 1


def test_example_env_matches_config_constants():
    text = _read("example.env")
    values = _parse_env(text)

    assert values[ENV_MODEL] == DEFAULT_MODEL
    assert values[ENV_API_KEY_ENV] == DEFAULT_API_KEY_ENV
    assert values[DEFAULT_API_KEY_ENV]
    assert "OMN_MODEL_NAME" not in text
    assert "OMN_API_KEY=" not in text
    for name in (
        ENV_MODEL,
        ENV_API_KEY_ENV,
        ENV_REQUEST_TIMEOUT,
        ENV_RECURSION_LIMIT,
    ):
        assert name in text


def test_readme_env_table_matches_config_constants():
    readme = _read("README.md")
    rows: dict[str, str] = {}
    for line in readme.splitlines():
        match = re.match(r"\|\s*`([^`]+)`\s*\|\s*([^|]+?)\s*\|", line)
        if match:
            rows[match.group(1)] = match.group(2).strip()

    assert rows[ENV_MODEL] == f"`{DEFAULT_MODEL}`"
    assert rows[ENV_API_KEY_ENV] == f"`{DEFAULT_API_KEY_ENV}`"
    assert rows[ENV_REQUEST_TIMEOUT] == "未设置"
    assert rows[ENV_RECURSION_LIMIT] == f"`{DEFAULT_RECURSION_LIMIT}`"


def test_docs_describe_hashed_session_filename():
    readme = _read("README.md")

    assert _session_filename("fix-tests") == "fix-tests-8cee8848.sqlite"
    assert _session_filename("fix-tests") in readme
    assert "<session>.sqlite" not in readme
    assert "<session>.sqlite" not in cli.build_parser().format_help()


def test_changelog_lists_current_version():
    changelog = _read("CHANGELOG.md")

    assert re.search(rf"^## \[{re.escape(__version__)}\]", changelog, re.MULTILINE)


def test_sensitive_path_and_git_docs_are_consistent():
    readme = _read("README.md")
    help_text = cli.build_parser().format_help()
    for text in (readme, help_text, EXECUTE_DESCRIPTION):
        assert "不是" in text
        assert "沙箱" in text
        assert ".omn" in text
        assert "git status" in text
        assert "高危 git" in text or "高风险 git" in text
    assert ".env.*` 的写入/删除仍未拦" not in readme
    assert "读写取密钥" not in EXECUTE_DESCRIPTION
    assert "、git、" not in EXECUTE_DESCRIPTION
