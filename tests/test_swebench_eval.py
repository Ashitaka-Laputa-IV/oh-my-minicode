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


def test_collect_patch_includes_new_files_and_excludes_omn(tmp_path: Path, monkeypatch):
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


def test_prepare_workdir_does_not_expose_future_commits(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init")
    _git(source, "config", "user.name", "test")
    _git(source, "config", "user.email", "test@example.com")
    (source / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(source, "add", "-A")
    _git(source, "commit", "-m", "base")
    base = _git(source, "rev-parse", "HEAD")
    (source / "app.py").write_text("value = 2\n", encoding="utf-8")
    _git(source, "commit", "-am", "future")
    future = _git(source, "rev-parse", "HEAD")
    bare = tmp_path / "repo.git"
    _git(tmp_path, "clone", "--bare", str(source), str(bare))
    workdir = tmp_path / "work"

    run_infer.prepare_workdir(bare, workdir, base)

    assert _git(workdir, "rev-parse", "HEAD") == base
    commits = _git(workdir, "log", "--all", "--format=%H")
    assert future not in commits
    assert _git(workdir, "status", "--short") == ""


def test_parse_usage_deduplicates_messages_and_computes_cost(tmp_path: Path):
    db = tmp_path / "session.sqlite"
    connection = sqlite3.connect(db)
    connection.execute(
        "create table writes (channel text, type text, value blob)"
    )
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
                    "tokens": {"input": 138, "output": 11, "reasoning": 0, "cache_read": 3328},
                }
            }
        },
    )
    tool = ToolMessage(content="ok", tool_call_id="call-1", id="tool-1")
    for obj in ([message, tool], [message]):
        msg_type, value = serde.dumps_typed(obj)
        connection.execute(
            "insert into writes values ('messages', ?, ?)", (msg_type, value)
        )
    connection.commit()
    connection.close()

    usage = run_infer.parse_usage(db)

    assert usage["input_tokens"] == 3466
    assert usage["output_tokens"] == 11
    assert usage["cache_read_tokens"] == 3328
    assert usage["model_turns"] == 1
    assert usage["tool_calls"] == 1
    assert usage["provider_reported_cost_usd"] == 2.274e-05
    assert usage["cost_usd"] == pytest.approx(2.2735e-05, rel=1e-3)

    assert run_infer.parse_usage(None)["total_tokens"] == 0


def test_parse_usage_custom_prices(tmp_path: Path):
    db = tmp_path / "session.sqlite"
    connection = sqlite3.connect(db)
    connection.execute("create table writes (channel text, type text, value blob)")
    serde = JsonPlusSerializer()
    message = AIMessage(
        content="",
        id="ai-1",
        usage_metadata={
            "input_tokens": 1000,
            "output_tokens": 100,
            "total_tokens": 1100,
            "input_token_details": {"cache_read": 200},
        },
    )
    msg_type, value = serde.dumps_typed([message])
    connection.execute("insert into writes values ('messages', ?, ?)", (msg_type, value))
    connection.commit()
    connection.close()

    usage = run_infer.parse_usage(db, (0.15, 0.6, 0.003))

    assert usage["cost_usd"] == pytest.approx((800 * 0.15 + 200 * 0.003 + 100 * 0.6) / 1e6)


def test_main_rejects_negative_price(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "dummy")
    dataset = _write_local_dataset(tmp_path, "owner/repo", "abc")

    code = run_infer.main(
        ["--dataset", str(dataset), "--run-dir", str(tmp_path / "run"), "--price-input", "-1"]
    )

    assert code == 2
    assert "prices must be non-negative" in capsys.readouterr().err


def test_run_omn_timeout(tmp_path: Path):
    exit_code, timed_out, error = run_infer.run_omn(
        f'"{sys.executable}" -c "import time; time.sleep(5)"',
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
        "import argparse, pathlib, sqlite3, sys\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('--path')\n"
        "parser.add_argument('--session')\n"
        "parser.add_argument('--task')\n"
        "parser.add_argument('--permission', required=True)\n"
        "args = parser.parse_args()\n"
        "assert args.permission == 'trusted-auto'\n"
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
    metadata = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert metadata["finished_at"]
    assert metadata["network"] == "disabled"
    assert not (run_dir / "work" / "owner__repo-1").exists()

    # Resume skips already completed instances.
    assert run_infer.main(
        ["--dataset", str(dataset), "--run-dir", str(run_dir), "--resume",
         "--omn-cmd", f'"{sys.executable}" "{fake_omn}"']
    ) == 0
    assert len((run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_main_requires_api_key(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.delenv("OMN_API_KEY_ENV", raising=False)
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    dataset = _write_local_dataset(tmp_path, "owner/repo", "abc")

    code = run_infer.main(["--dataset", str(dataset), "--run-dir", str(tmp_path / "run")])

    assert code == 2
    assert "OPENCODE_GO_API_KEY is not set" in capsys.readouterr().err


def _load_report_module() -> Any:
    path = Path(__file__).parents[1] / "evals" / "swebench" / "report.py"
    spec = importlib.util.spec_from_file_location("swebench_report", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_report_builds_summary_markdown_and_html(tmp_path: Path):
    report = _load_report_module()
    run_dir = tmp_path / "run"
    (run_dir / "patches").mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "dataset": "verified",
                "split": "test",
                "model_name_or_path": "omn-hy4flash-none",
                "omn_model_env": "opencode_go/hy4-flash",
                "reasoning_effort_env": "none",
                "started_at": "2026-12-20T10:00:00+00:00",
                "finished_at": "2026-12-20T10:01:40+00:00",
            }
        ),
        encoding="utf-8",
    )
    results = [
        {
            "instance_id": "a__a-1",
            "repo": "a/a",
            "base_commit": "1",
            "difficulty": "<15 min fix",
            "status": "completed",
            "exit_code": 0,
            "timed_out": False,
            "duration_seconds": 40.0,
            "has_patch": True,
            "changed_files": 1,
            "insertions": 2,
            "deletions": 1,
            "input_tokens": 1000,
            "output_tokens": 100,
            "cache_read_tokens": 200,
            "total_tokens": 1100,
            "model_turns": 4,
            "tool_calls": 3,
            "cost_usd": 0.01,
            "started_at": "2026-12-20T10:00:00+00:00",
            "finished_at": "2026-12-20T10:00:40+00:00",
        },
        {
            "instance_id": "a__a-2",
            "repo": "a/a",
            "base_commit": "2",
            "difficulty": "15 min - 1 hour",
            "status": "completed",
            "exit_code": 0,
            "timed_out": False,
            "duration_seconds": 60.0,
            "has_patch": True,
            "changed_files": 1,
            "insertions": 1,
            "deletions": 1,
            "input_tokens": 2000,
            "output_tokens": 200,
            "cache_read_tokens": 400,
            "total_tokens": 2200,
            "model_turns": 6,
            "tool_calls": 5,
            "cost_usd": 0.02,
            "started_at": "2026-12-20T10:00:40+00:00",
            "finished_at": "2026-12-20T10:01:40+00:00",
        },
    ]
    (run_dir / "results.jsonl").write_text(
        "\n".join(json.dumps(item) for item in results) + "\n", encoding="utf-8"
    )
    (run_dir / "predictions.jsonl").write_text(
        "\n".join(
            json.dumps(
                {"instance_id": item["instance_id"], "model_name_or_path": "omn", "model_patch": "x"}
            )
            for item in results
        )
        + "\n",
        encoding="utf-8",
    )
    (run_dir / "patches" / "a__a-1.diff").write_text("+fixed\n-old\n", encoding="utf-8")
    (run_dir / "patches" / "a__a-2.diff").write_text("", encoding="utf-8")
    eval_report = run_dir / "omn-hy4flash-none.eval.json"
    eval_report.write_text(
        json.dumps(
            {
                "total_instances": 2,
                "submitted_instances": 2,
                "resolved_ids": ["a__a-1"],
                "unresolved_ids": ["a__a-2"],
                "error_ids": [],
                "failure_reasons": {"a__a-2": "test_failed"},
            }
        ),
        encoding="utf-8",
    )
    reports_dir = run_dir / "eval_reports"
    reports_dir.mkdir()
    (reports_dir / "a__a-1.json").write_text(
        json.dumps(
            {
                "a__a-1": {
                    "resolved": True,
                    "patch_successfully_applied": True,
                    "tests_status": {
                        "FAIL_TO_PASS": {"success": ["t1", "t2"], "failure": []},
                        "PASS_TO_PASS": {"success": ["t3"], "failure": []},
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    (reports_dir / "a__a-2.json").write_text(
        json.dumps(
            {
                "a__a-2": {
                    "resolved": False,
                    "patch_successfully_applied": False,
                    "tests_status": {
                        "FAIL_TO_PASS": {"success": ["t1"], "failure": ["t2"]},
                        "PASS_TO_PASS": {"success": [], "failure": ["t3"]},
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    summary = report.build_summary(run_dir, eval_report, reports_dir, eval_seconds=30.0)
    assert summary["total_instances"] == 2
    assert summary["official_resolved_instances"] == 1
    assert summary["official_resolved_rate"] == 0.5
    assert summary["patch_applied_instances"] == 1
    assert summary["mean_f2p_pass_rate"] == pytest.approx((1.0 + 0.5) / 2)
    assert summary["mean_p2p_pass_rate"] == pytest.approx((1.0 + 0.0) / 2)
    assert summary["tokens"]["input"] == 3000
    assert summary["tokens"]["cache_hit_rate"] == pytest.approx(600 / 3000)
    assert summary["cost"]["total_usd"] == pytest.approx(0.03)
    assert summary["timing"]["inference_wall_seconds"] == 100.0
    assert summary["timing"]["eval_wall_seconds"] == 30.0

    markdown = report.render_markdown(summary)
    assert "官方解决率 | 50.00%" in markdown
    assert "a__a-1" in markdown
    html = report.render_html(
        summary, {"a__a-1": "+fixed\n-old\n", "a__a-2": ""}
    )
    assert "PASS" in html
    assert "a__a-2" in html

    out_dir = tmp_path / "out"
    assert report.main(
        [
            "--run-dir",
            str(run_dir),
            "--eval-report",
            str(eval_report),
            "--eval-reports-dir",
            str(reports_dir),
            "--eval-seconds",
            "30",
            "--out-dir",
            str(out_dir),
        ]
    ) == 0
    assert (out_dir / "summary.json").is_file()
    assert (out_dir / "summary.md").is_file()
    assert (out_dir / "report.html").is_file()
