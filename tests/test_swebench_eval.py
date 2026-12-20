import argparse
import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer


def _load_module() -> Any:
    path = Path(__file__).parents[1] / "evals" / "swebench" / "run_infer.py"
    spec = importlib.util.spec_from_file_location("swebench_run_infer", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run_infer = _load_module()


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout.strip()


def _make_bare_repo(tmp_path: Path) -> tuple[Path, str]:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init")
    _git(source, "config", "user.name", "test")
    _git(source, "config", "user.email", "test@example.com")
    (source / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(source, "add", "-A")
    _git(source, "commit", "-m", "init")
    commit = _git(source, "rev-parse", "HEAD")
    bare = tmp_path / "repo.git"
    _git(tmp_path, "clone", "--bare", str(source), str(bare))
    return bare, commit


def _write_local_dataset(tmp_path: Path, repo: str, commit: str) -> Path:
    dataset = tmp_path / "instances.jsonl"
    row = {
        "instance_id": "owner__repo-1",
        "repo": repo,
        "base_commit": commit,
        "difficulty": "<15 min fix",
        "problem_statement": "Fix the value.",
    }
    dataset.write_text(json.dumps(row) + "\n", encoding="utf-8")
    return dataset


def test_load_and_select_instances(tmp_path: Path):
    dataset = _write_local_dataset(tmp_path, "owner/repo", "abc")
    rows = run_infer.load_instances(str(dataset), "test")

    assert rows[0]["instance_id"] == "owner__repo-1"
    assert run_infer.select_instances(rows, ["owner__repo-1"], 1)[0]["repo"] == "owner/repo"
    assert run_infer.select_instances(rows, None, 0) == []
    with pytest.raises(run_infer.DatasetError, match="unknown instance"):
        run_infer.select_instances(rows, ["missing"], None)

    json_path = tmp_path / "instances.json"
    json_path.write_text(json.dumps(rows), encoding="utf-8")
    assert run_infer.load_instances(str(json_path), "test") == rows


def test_collect_patch_includes_new_files_and_excludes_omn(tmp_path: Path):
    bare, commit = _make_bare_repo(tmp_path)
    workdir = tmp_path / "work"
    run_infer.prepare_workdir(bare, workdir, commit)
    (workdir / "app.py").write_text("value = 2\n", encoding="utf-8")
    (workdir / "new.txt").write_text("new\n", encoding="utf-8")
    (workdir / ".omn").mkdir()
    (workdir / ".omn" / "session.sqlite").write_text("ignored", encoding="utf-8")

    patch, stats = run_infer.collect_patch(workdir)

    assert "app.py" in patch
    assert "new.txt" in patch
    assert ".omn" not in patch
    assert not (workdir / ".omn").exists()
    assert stats == {"changed_files": 2, "insertions": 2, "deletions": 1}

    run_infer.cleanup_workdir(bare, workdir)
    assert not workdir.exists()


def test_parse_omn_usage_deduplicates_and_uses_provider_cost(tmp_path: Path):
    db = tmp_path / "session.sqlite"
    connection = sqlite3.connect(db)
    connection.execute("create table writes (channel text, type text, value blob)")
    serde = JsonPlusSerializer()
    message = AIMessage(
        content="",
        id="ai-1",
        tool_calls=[{"name": "write_file", "args": {}, "id": "call-1"}],
        usage_metadata={
            "input_tokens": 3466,
            "output_tokens": 11,
            "total_tokens": 3477,
            "input_token_details": {"cache_read": 3328},
            "output_token_details": {"reasoning": 0},
        },
        response_metadata={
            "token_usage": {
                "opencode": {
                    "list_cost": 2.274e-05,
                    "allowance": 1.364e-05,
                    "tokens": {"input": 138, "output": 11, "reasoning": 0, "cache_read": 3328},
                }
            }
        },
    )
    tool = ToolMessage(content="ok", tool_call_id="call-1", id="tool-1")
    for obj in ([message, tool], [message]):
        msg_type, value = serde.dumps_typed(obj)
        connection.execute("insert into writes values ('messages', ?, ?)", (msg_type, value))
    connection.commit()
    connection.close()

    usage = run_infer.parse_omn_usage(db)

    assert usage["input_tokens"] == 3466
    assert usage["output_tokens"] == 11
    assert usage["cache_read_tokens"] == 3328
    assert usage["model_turns"] == 1
    assert usage["tool_calls"] == 1
    assert usage["provider_cost_usd"] == 2.274e-05
    assert usage["allowance_usd"] == 1.364e-05
    assert usage["cost_usd"] == 2.274e-05
    assert run_infer.parse_omn_usage(None)["total_tokens"] == 0


def test_parse_claude_output():
    stdout = "warning line\n" + json.dumps(
        {
            "is_error": False,
            "num_turns": 3,
            "usage": {
                "input_tokens": 1000,
                "cache_creation_input_tokens": 100,
                "cache_read_input_tokens": 500,
                "output_tokens": 80,
                "output_tokens_details": {"thinking_tokens": 20},
            },
        }
    )
    metrics, error = run_infer.parse_claude_output(stdout, (0.15, 0.6, 0.003))

    assert error is None
    assert metrics["input_tokens"] == 1600
    assert metrics["cache_read_tokens"] == 500
    assert metrics["output_tokens"] == 80
    assert metrics["reasoning_tokens"] == 20
    assert metrics["model_turns"] == 3
    assert metrics["tool_calls"] is None
    expected = (1100 * 0.15 + 500 * 0.003 + 80 * 0.6) / 1_000_000
    assert metrics["cost_usd"] == pytest.approx(expected)


def test_parse_claude_output_error_and_garbage():
    metrics, error = run_infer.parse_claude_output(
        json.dumps({"is_error": True, "result": "boom", "usage": {}})
    )
    assert error == "boom"
    assert metrics["total_tokens"] == 0

    metrics, error = run_infer.parse_claude_output("not json")
    assert error is None
    assert metrics["model_turns"] == 0


def test_claude_env_and_command(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy-token")
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(run_infer.shutil, "which", lambda name: "/usr/bin/claude")

    env = run_infer._claude_env(tmp_path, "hy4-flash", "none")

    assert env["ANTHROPIC_AUTH_TOKEN"] == "dummy-token"
    assert env["ANTHROPIC_BASE_URL"] == "https://opencode.ai/inference/go/anthropic"
    assert env["ANTHROPIC_MODEL"] == "hy4-flash"
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "hy4-flash"
    assert env["CLAUDE_CODE_EFFORT_LEVEL"] == "none"
    assert env["CLAUDE_CONFIG_DIR"] == str((tmp_path / ".claude-config").resolve())
    assert run_infer._claude_command("hy4-flash") == [
        "/usr/bin/claude",
        "-p",
        "--model",
        "hy4-flash",
        "--bare",
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
    ]


def test_run_agent_timeout(tmp_path: Path):
    args = argparse.Namespace(
        agent="omn",
        omn_cmd=f'"{sys.executable}" -c "import time; time.sleep(5)"',
    )
    exit_code, timed_out, error, _ = run_infer.run_agent(
        args,
        tmp_path,
        tmp_path,
        "inst-1",
        "do nothing",
        tmp_path / "log.txt",
        0.2,
    )

    assert exit_code is None
    assert timed_out is True
    assert "timeout" in (error or "")


def test_main_end_to_end_with_fake_omn(tmp_path: Path, monkeypatch):
    bare, commit = _make_bare_repo(tmp_path)
    monkeypatch.setattr(run_infer, "ensure_bare_repo", lambda repo, cache: bare)
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    monkeypatch.delenv("OMN_API_KEY_ENV", raising=False)

    fake_omn = tmp_path / "fake_omn.py"
    fake_omn.write_text(
        "import argparse, pathlib, sqlite3\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('--path')\n"
        "parser.add_argument('--session')\n"
        "parser.add_argument('--task')\n"
        "parser.add_argument('--yes', action='store_true')\n"
        "args = parser.parse_args()\n"
        "work = pathlib.Path(args.path)\n"
        "(work / 'app.py').write_text('value = 2\\n', encoding='utf-8')\n"
        "(work / 'added.py').write_text('added = True\\n', encoding='utf-8')\n"
        "omn = work / '.omn'\n"
        "omn.mkdir()\n"
        "sqlite3.connect(omn / 'session.sqlite').close()\n"
        "print('done')\n",
        encoding="utf-8",
    )
    dataset = _write_local_dataset(tmp_path, "owner/repo", commit)
    run_dir = tmp_path / "run"

    code = run_infer.main(
        [
            "--dataset",
            str(dataset),
            "--run-dir",
            str(run_dir),
            "--omn-cmd",
            f'"{sys.executable}" "{fake_omn}"',
        ]
    )

    assert code == 0
    predictions = [
        json.loads(line)
        for line in (run_dir / "predictions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(predictions) == 1
    assert predictions[0]["instance_id"] == "owner__repo-1"
    assert predictions[0]["model_name_or_path"] == "omn"
    assert "added.py" in predictions[0]["model_patch"]
    assert ".omn" not in predictions[0]["model_patch"]
    assert (run_dir / "patches" / "owner__repo-1.diff").read_text(encoding="utf-8")
    result = json.loads((run_dir / "results.jsonl").read_text(encoding="utf-8").strip())
    assert result["status"] == "completed"
    assert result["changed_files"] == 2
    assert result["has_patch"] is True
    assert (run_dir / "sessions" / "owner__repo-1.sqlite").is_file()
    assert json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["finished_at"]
    assert not (run_dir / "work" / "owner__repo-1").exists()

    assert run_infer.main(
        [
            "--dataset",
            str(dataset),
            "--run-dir",
            str(run_dir),
            "--resume",
            "--omn-cmd",
            f'"{sys.executable}" "{fake_omn}"',
        ]
    ) == 0
    assert len((run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_main_requires_api_key(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.delenv("OMN_API_KEY_ENV", raising=False)
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    dataset = _write_local_dataset(tmp_path, "owner/repo", "abc")

    code = run_infer.main(["--dataset", str(dataset), "--run-dir", str(tmp_path / "run")])

    assert code == 2
    assert "OPENCODE_GO_API_KEY is not set" in capsys.readouterr().err

    code = run_infer.main(
        ["--agent", "claude", "--dataset", str(dataset), "--run-dir", str(tmp_path / "run2")]
    )
    assert code == 2
    assert "ANTHROPIC_AUTH_TOKEN or OPENCODE_GO_API_KEY is not set" in capsys.readouterr().err
