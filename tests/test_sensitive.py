import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from agent_fakes import FakeModel, _final, _run, _tool_call
from langchain_core.messages import ToolMessage

from oh_my_minicode.agent import build_agent
from oh_my_minicode.middleware import FilesystemPolicyMiddleware
from oh_my_minicode.sensitive import (
    ENV_TEMPLATE_NAMES,
    is_sensitive_path,
    shell_path_patterns,
)

SENSITIVE_PATH_CASES = [
    ("env", "/.env", "/apps/.env"),
    ("env-local", "/.env.local", "/apps/.env.local"),
    ("env-example-bak", "/.env.example.bak", "/apps/.env.example.bak"),
    ("env-sample-prod", "/.env.sample.prod", "/apps/.env.sample.prod"),
    ("env-template-bak", "/.env.template.bak", "/apps/.env.template.bak"),
    ("git", "/.git/config", "/apps/.git/config"),
    ("omn", "/.omn/mcp.json", "/apps/.omn/mcp.json"),
    ("pem", "/server.pem", "/apps/server.pem"),
    ("private-key", "/id_rsa", "/apps/id_ed25519"),
    ("ssh", "/.ssh/id_rsa", "/apps/.ssh/id_ecdsa"),
    ("aws", "/.aws/credentials", "/apps/.aws/credentials"),
    ("gh-apps", "/.config/gh-apps/token.js", "/apps/.config/gh-apps/token.js"),
    ("netrc", "/.netrc", "/apps/.netrc"),
    ("npmrc", "/.npmrc", "/apps/.npmrc"),
    ("credentials-json", "/credentials.json", "/apps/credentials-prod.json"),
    ("token-js", "/token.js", "/apps/token.js"),
]

SENSITIVE_RELATIVE_PATHS = {
    "/.env",
    "/.env.local",
    "/.git/config",
    "/.omn/mcp.json",
    "/server.pem",
    "/id_rsa",
    "/id_rsa.pub",
    "/.ssh/id_rsa",
    "/.aws/credentials",
    "/.config/gh-apps/token.js",
    "/.netrc",
    "/.npmrc",
    "/credentials.json",
    "/credentials-prod.json",
    "/token.js",
    "/repo/.git/config",
    "/repo/.omn/mcp.json",
    "/repo/server.pem",
    "/repo/keys.pem/file",
    "/repo/.ssh",
    "/repo/.aws",
    "/repo/.config/gh-apps",
    "/repo/credentials.json",
    "/repo/token.js",
    "/repo/.netrc",
    "/repo/.npmrc",
    "/repo/.env.example/nested",
    "/repo/.env.template/cache",
    "/repo/.omn./mcp.json",
    "/repo/.git.",
    "/repo/.env.",
    "/repo/server.pem.",
    "/repo/.config./gh-apps./token.js",
    "/repo/.env.example.bak.",
    "/repo/.ENV",
    "C:\\repo\\.env",
}

NON_SENSITIVE_PATHS = {
    "/.env.example",
    "/.env.sample",
    "/.env.template",
    "/apps/.env.example",
    "/apps/.env.sample",
    "/apps/.env.template",
    "/repo/README.env",
    "/repo/omni/notes.md",
    "/repo/.gitignore",
    "/repo/keys.pem.txt",
    "/repo/credentials.txt",
    "/repo/token.json",
    "/repo/.netrc2",
    "/repo/.npmrc2",
    "/repo/.config/gh-apps-other",
    "/repo/.env.example.",
    "/repo/.pem.txt",
}


@pytest.mark.parametrize("path", sorted(SENSITIVE_RELATIVE_PATHS))
def test_is_sensitive_path_flags_root_and_nested_sensitive_paths(path: str):
    assert is_sensitive_path(path)


@pytest.mark.parametrize("path", sorted(NON_SENSITIVE_PATHS))
def test_is_sensitive_path_allows_templates_and_unrelated_names(path: str):
    assert not is_sensitive_path(path)


@pytest.mark.parametrize(
    "path",
    sorted(SENSITIVE_RELATIVE_PATHS | {"/.env.example.bak", "/apps/.env.sample.prod"}),
)
def test_shell_and_file_rules_agree_on_sensitive_paths(path: str):
    command = f"cat {path.replace('\\', '/')}"
    assert any(pattern.search(command) for pattern in shell_path_patterns())
    assert is_sensitive_path(path)


@pytest.mark.parametrize(
    "path",
    sorted(NON_SENSITIVE_PATHS | {f"/apps/{name}" for name in ENV_TEMPLATE_NAMES}),
)
def test_shell_and_file_rules_agree_on_allowed_paths(path: str):
    command = f"cat {path.replace('\\', '/')}"
    assert not any(pattern.search(command) for pattern in shell_path_patterns())
    assert not is_sensitive_path(path)


def _write(path: Path, content: str = "ORIGINAL") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _tool_args(tool: str, path: str) -> dict[str, str]:
    if tool == "write_file":
        return {"file_path": path, "content": "CHANGED"}
    if tool == "edit_file":
        return {"file_path": path, "old_string": "ORIGINAL", "new_string": "CHANGED"}
    return {"file_path": path}


def _messages_by_call(fake: FakeModel, name: str) -> dict[str, ToolMessage]:
    results: dict[str, ToolMessage] = {}
    for messages in fake.seen_messages:
        for message in messages:
            if isinstance(message, ToolMessage) and message.name == name:
                results[message.tool_call_id] = message
    return results


@pytest.mark.parametrize(
    ("root_path", "nested_path"),
    [(root_path, nested_path) for _, root_path, nested_path in SENSITIVE_PATH_CASES],
    ids=[family for family, _, _ in SENSITIVE_PATH_CASES],
)
@pytest.mark.parametrize("tool", ["read_file", "write_file", "edit_file", "delete"])
def test_file_tools_deny_sensitive_paths_at_root_and_nested(
    tool: str,
    root_path: str,
    nested_path: str,
    tmp_path: Path,
):
    paths = (root_path, nested_path)
    for path in paths:
        _write(tmp_path / path.lstrip("/"))
    responses = [
        _tool_call(tool, _tool_args(tool, path), f"{tool}-{index}")
        for index, path in enumerate(paths)
    ]
    fake = FakeModel(responses=[*responses, _final()])
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, _ = _run(agent, "sensitive")

    assert final == "done"
    results = _messages_by_call(fake, tool)
    for index, path in enumerate(paths):
        message = results[f"{tool}-{index}"]
        assert message.status == "error"
        assert "permission denied" in message.content.lower()
        assert (tmp_path / path.lstrip("/")).read_text(encoding="utf-8") == "ORIGINAL"


@pytest.mark.parametrize("template", ENV_TEMPLATE_NAMES)
def test_file_tools_allow_exact_env_templates(template: str, tmp_path: Path):
    paths = (f"/{template}", f"/apps/{template}")
    for path in paths:
        _write(tmp_path / path.lstrip("/"))
    call_id = 0
    responses: list[Any] = []
    for path in paths:
        for tool in ("read_file", "write_file", "edit_file"):
            if tool == "write_file":
                args = {"file_path": path, "content": "REPLACED"}
            elif tool == "edit_file":
                args = {
                    "file_path": path,
                    "old_string": "REPLACED",
                    "new_string": "EDITED",
                }
            else:
                args = {"file_path": path}
            responses.append(_tool_call(tool, args, f"c{call_id}"))
            call_id += 1
    delete_responses = [
        _tool_call("delete", {"file_path": path}, f"delete-{index}")
        for index, path in enumerate(paths)
    ]
    fake = FakeModel(responses=[*responses, _final()])
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, _ = _run(agent, "templates")
    assert final == "done"
    for tool in ("read_file", "write_file", "edit_file"):
        messages = _messages_by_call(fake, tool)
        assert len(messages) == len(paths)
        assert all(message.status == "success" for message in messages.values())
    for index, path in enumerate(paths):
        assert (tmp_path / path.lstrip("/")).read_text(encoding="utf-8") == "EDITED"

    fake_delete = FakeModel(responses=[*delete_responses, _final()])
    agent_delete = build_agent(fake_delete, tmp_path, use_approval=False)
    final_delete, _ = _run(agent_delete, "delete templates")
    assert final_delete == "done"
    delete_messages = _messages_by_call(fake_delete, "delete")
    assert all(message.status == "success" for message in delete_messages.values())
    for path in paths:
        assert not (tmp_path / path.lstrip("/")).exists()


def test_delete_allows_plain_directory_and_denies_sensitive_subtrees(tmp_path: Path):
    _write(tmp_path / "build" / "out.txt", "BUILD-OK")
    sensitive_files = [
        ("env", ".env"),
        ("env-local", ".env.local"),
        ("git", ".git/config"),
        ("omn", ".omn/mcp.json"),
        ("pem", "server.pem"),
        ("credentials", "credentials.json"),
        ("token", "token.js"),
        ("npmrc", ".npmrc"),
        ("netrc", ".netrc"),
        ("ssh", ".ssh/id_rsa"),
        ("aws", ".aws/credentials"),
        ("gh-apps", ".config/gh-apps/token.js"),
        ("deep", "a/b/.env"),
    ]
    for directory, relative in sensitive_files:
        _write(tmp_path / "apps" / directory / relative)
    _write(tmp_path / ".git" / "config")
    _write(tmp_path / ".omn" / "mcp.json")

    responses = [_tool_call("delete", {"file_path": "/build"}, "clean")]
    for directory, _ in sensitive_files:
        responses.append(
            _tool_call("delete", {"file_path": f"/apps/{directory}"}, f"dir-{directory}")
        )
    responses.extend(
        [
            _tool_call("delete", {"file_path": "/.git"}, "root-git"),
            _tool_call("delete", {"file_path": "/.omn"}, "root-omn"),
            _final(),
        ]
    )
    fake = FakeModel(responses=responses)
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, _ = _run(agent, "delete")
    assert final == "done"

    results = _messages_by_call(fake, "delete")
    assert results["clean"].status == "success"
    assert not (tmp_path / "build").exists()
    for directory, relative in sensitive_files:
        message = results[f"dir-{directory}"]
        assert message.status == "error"
        assert "permission denied" in message.content.lower()
        assert (tmp_path / "apps" / directory / relative).exists()
    for call_id, relative in (("root-git", ".git/config"), ("root-omn", ".omn/mcp.json")):
        assert results[call_id].status == "error"
        assert (tmp_path / relative).exists()


def _fs_request(
    name: str = "write_file",
    path: object = "/.env",
    *,
    call_id: str = "c1",
    args: dict[str, Any] | None = None,
) -> Any:
    tool_args = args if args is not None else {"file_path": path}
    return SimpleNamespace(
        tool_call={"name": name, "args": tool_args, "id": call_id}
    )


def _handler(request: Any) -> ToolMessage:
    return ToolMessage(
        content="ran",
        name=request.tool_call["name"],
        tool_call_id=request.tool_call["id"],
    )


@pytest.mark.parametrize("args", [{"file_path": 1}, {"file_path": "../outside"}, {}])
def test_filesystem_policy_ignores_invalid_or_missing_paths(
    args: dict[str, Any],
    tmp_path: Path,
):
    middleware = FilesystemPolicyMiddleware(tmp_path)
    called = False

    def handler(request: Any) -> ToolMessage:
        nonlocal called
        called = True
        return _handler(request)

    result = middleware.wrap_tool_call(
        _fs_request("write_file", args=args), handler
    )

    assert called
    assert result.status == "success"


def test_filesystem_policy_untouched_for_other_tools(tmp_path: Path):
    middleware = FilesystemPolicyMiddleware(tmp_path)
    result = middleware.wrap_tool_call(
        _fs_request("ls", "/.env", args={"path": "/.env"}), _handler
    )

    assert result.status == "success"


def test_delete_symlink_to_directory_with_sensitive_path_is_denied(tmp_path: Path):
    real = tmp_path / "real"
    _write(real / ".env")
    link = tmp_path / "build"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlink is not supported on this platform")
    fake = FakeModel(
        responses=[
            _tool_call("delete", {"file_path": "/build"}, "c1"),
            _final(),
        ]
    )
    agent = build_agent(fake, tmp_path, use_approval=False)
    final, _ = _run(agent, "delete symlink")

    assert final == "done"
    message = _messages_by_call(fake, "delete")["c1"]
    assert message.status == "error"
    assert "permission denied" in message.content.lower()
    assert link.is_symlink()
    assert (real / ".env").exists()


@pytest.mark.parametrize("path", ["/", "/.", "//", ""])
def test_filesystem_policy_denies_all_root_delete_forms(path: str, tmp_path: Path):
    middleware = FilesystemPolicyMiddleware(tmp_path)
    called = False

    def handler(request: Any) -> ToolMessage:
        nonlocal called
        called = True
        return _handler(request)

    result = middleware.wrap_tool_call(
        _fs_request("delete", path), handler
    )

    assert not called
    assert result.status == "error"
    assert "permission denied" in result.content.lower()


def test_filesystem_policy_async_denied_and_allowed(tmp_path: Path):
    middleware = FilesystemPolicyMiddleware(tmp_path)

    async def handler(request: Any) -> ToolMessage:
        return _handler(request)

    denied = asyncio.run(
        middleware.awrap_tool_call(
            _fs_request("write_file", "/apps/.env"), handler
        )
    )
    allowed = asyncio.run(
        middleware.awrap_tool_call(
            _fs_request("write_file", "/apps/ok.txt"), handler
        )
    )

    assert denied.status == "error"
    assert "permission denied" in denied.content.lower()
    assert allowed.status == "success"


def test_filesystem_policy_fails_closed_when_delete_target_stat_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    target = tmp_path / "broken"
    original_is_dir = Path.is_dir

    def broken_is_dir(self: Path) -> bool:
        if self == target:
            raise OSError("boom")
        return original_is_dir(self)

    middleware = FilesystemPolicyMiddleware(tmp_path)
    monkeypatch.setattr(Path, "is_dir", broken_is_dir)
    result = middleware.wrap_tool_call(
        _fs_request("delete", "/broken"), _handler
    )

    assert result.status == "error"
    assert "permission denied" in result.content.lower()


def test_filesystem_policy_fails_closed_when_tree_walk_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _write(tmp_path / "build" / "out.txt")

    def broken_walk(*args: object, **kwargs: object) -> Any:
        raise OSError("boom")

    middleware = FilesystemPolicyMiddleware(tmp_path)
    monkeypatch.setattr("oh_my_minicode.middleware.os.walk", broken_walk)
    result = middleware.wrap_tool_call(
        _fs_request("delete", "/build"), _handler
    )

    assert result.status == "error"
    assert "permission denied" in result.content.lower()
