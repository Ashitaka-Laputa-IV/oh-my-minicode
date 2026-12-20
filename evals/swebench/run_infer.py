"""Run omn or Claude Code on SWE-bench instances and write official predictions JSONL."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DATASETS = {"verified": "princeton-nlp/SWE-bench_Verified", "lite": "princeton-nlp/SWE-bench_Lite"}
ROWS_URL = "https://datasets-server.huggingface.co/rows"
DEFAULT_PRICES = (0.07, 0.281, 0.003)  # OpenCode Go Hy4 flash: input, output, cache read / M
DATASET_ERROR = "failed to load dataset"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def load_instances(dataset: str, split: str) -> list[dict[str, Any]]:
    path = Path(dataset)
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        if text.lstrip().startswith("["):
            return list(json.loads(text))
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    dataset_id = DATASETS.get(dataset, dataset)
    rows, offset = [], 0
    while True:
        query = urllib.parse.urlencode(
            {"dataset": dataset_id, "config": "default", "split": split, "offset": offset, "length": 100}
        )
        try:
            with urllib.request.urlopen(f"{ROWS_URL}?{query}", timeout=60) as response:
                payload = json.load(response)
        except Exception as exc:
            raise RuntimeError(f"{DATASET_ERROR} {dataset_id}: {exc}") from exc
        batch = [item["row"] for item in payload.get("rows", [])]
        rows.extend(batch)
        offset += len(batch)
        if not batch or offset >= int(payload.get("num_rows_total", len(rows))):
            return rows


def select_instances(
    rows: list[dict[str, Any]], instance_ids: list[str] | None, limit: int | None
) -> list[dict[str, Any]]:
    if instance_ids:
        by_id = {row["instance_id"]: row for row in rows}
        missing = [instance_id for instance_id in instance_ids if instance_id not in by_id]
        if missing:
            raise RuntimeError(f"unknown instance(s): {', '.join(missing)}")
        rows = [by_id[instance_id] for instance_id in instance_ids]
    return rows[:limit] if limit is not None else rows


def _git(args: list[str]) -> str:
    result = subprocess.run(
        ["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])} failed: {(result.stderr or result.stdout)[:500]}")
    return result.stdout


def ensure_bare_repo(repo: str, cache_dir: Path) -> Path:
    bare = cache_dir / f"{repo.replace('/', '__')}.git"
    if bare.is_dir():
        try:
            _git(["-C", str(bare), "rev-parse", "--git-dir"])
            return bare
        except RuntimeError:
            shutil.rmtree(bare, ignore_errors=True)
    bare.parent.mkdir(parents=True, exist_ok=True)
    try:
        _git(["clone", "--bare", f"https://github.com/{repo}.git", str(bare)])
    except RuntimeError:
        shutil.rmtree(bare, ignore_errors=True)
        raise
    return bare


def prepare_workdir(bare: Path, workdir: Path, base_commit: str) -> None:
    if workdir.exists():
        cleanup_workdir(bare, workdir)
    workdir.parent.mkdir(parents=True, exist_ok=True)
    _git(["-C", str(bare), "worktree", "prune"])
    _git(["-C", str(bare), "worktree", "add", "--detach", str(workdir), base_commit])


def cleanup_workdir(bare: Path, workdir: Path) -> None:
    try:
        _git(["-C", str(bare), "worktree", "remove", "--force", str(workdir)])
    except RuntimeError:
        shutil.rmtree(workdir, ignore_errors=True)
    try:
        _git(["-C", str(bare), "worktree", "prune"])
    except RuntimeError:
        pass


def collect_patch(workdir: Path) -> tuple[str, dict[str, int]]:
    if (workdir / ".omn").exists():
        shutil.rmtree(workdir / ".omn", ignore_errors=True)
    _git(["-C", str(workdir), "add", "-A"])
    patch = _git(["-C", str(workdir), "diff", "--cached", "--binary", "--no-color", "--no-ext-diff"])
    changed = ins = dels = 0
    for line in _git(["-C", str(workdir), "diff", "--cached", "--numstat"]).splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            changed += 1
            ins += int(parts[0]) if parts[0] != "-" else 0
            dels += int(parts[1]) if parts[1] != "-" else 0
    return patch, {"changed_files": changed, "insertions": ins, "deletions": dels}


def _usage(
    input_tokens: int,
    output_tokens: int,
    cache_read: int,
    reasoning: int,
    turns: int,
    tool_calls: int | None,
    prices: tuple[float, float, float],
    provider_cost: float = 0.0,
) -> dict[str, Any]:
    uncached = max(input_tokens - cache_read, 0)
    cost = (uncached * prices[0] + cache_read * prices[2] + output_tokens * prices[1]) / 1_000_000
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "reasoning_tokens": reasoning,
        "total_tokens": input_tokens + output_tokens,
        "model_turns": turns,
        "tool_calls": tool_calls,
        "cost_usd": provider_cost or round(cost, 8),
    }


def parse_omn_usage(
    sqlite_path: Path | None, prices: tuple[float, float, float] = DEFAULT_PRICES
) -> dict[str, Any]:
    if sqlite_path is None or not sqlite_path.is_file():
        return _usage(0, 0, 0, 0, 0, 0, prices)
    connection: sqlite3.Connection | None = None
    try:
        from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

        connection = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
        rows = connection.execute(
            "select type, value from writes where channel='messages' order by rowid"
        ).fetchall()
    except Exception:  # noqa: BLE001 - best effort usage parsing
        return _usage(0, 0, 0, 0, 0, 0, prices)
    finally:
        if connection is not None:
            connection.close()

    serde = JsonPlusSerializer()
    seen: dict[str, Any] = {}
    for kind, value in rows:
        try:
            messages = serde.loads_typed((kind, value))
        except Exception:  # noqa: BLE001, S112 - skip malformed checkpoint rows
            continue
        if isinstance(messages, list):
            for message in messages:
                if getattr(message, "id", None):
                    seen[message.id] = message

    totals = [0, 0, 0, 0, 0, 0]
    provider_cost = 0.0
    for message in seen.values():
        metadata = getattr(message, "usage_metadata", None) or {}
        if type(message).__name__ != "AIMessage" or not metadata:
            continue
        totals[0] += int(metadata.get("input_tokens", 0) or 0)
        totals[1] += int(metadata.get("output_tokens", 0) or 0)
        totals[2] += int((metadata.get("input_token_details") or {}).get("cache_read", 0) or 0)
        totals[3] += int((metadata.get("output_token_details") or {}).get("reasoning", 0) or 0)
        totals[4] += 1
        totals[5] += len(getattr(message, "tool_calls", None) or [])
        token_usage = (getattr(message, "response_metadata", None) or {}).get("token_usage") or {}
        opencode = token_usage.get("opencode") if isinstance(token_usage, dict) else None
        if isinstance(opencode, dict):
            provider_cost += float(opencode.get("list_cost") or 0.0)
    return _usage(*totals, prices, round(provider_cost, 8))


def parse_claude_output(
    stdout: str, prices: tuple[float, float, float] = DEFAULT_PRICES
) -> tuple[dict[str, Any], str | None]:
    payload: dict[str, Any] = {}
    for line in reversed(stdout.splitlines()):
        if line.strip().startswith("{"):
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                payload = parsed
                break
    usage = payload.get("usage") or {}
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    input_tokens = (
        int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0)
        + cache_read
    )
    reasoning = int((usage.get("output_tokens_details") or {}).get("thinking_tokens") or 0)
    metrics = _usage(
        input_tokens,
        int(usage.get("output_tokens") or 0),
        cache_read,
        reasoning,
        int(payload.get("num_turns") or 0),
        None,
        prices,
    )
    error = str(payload.get("result") or "claude reported is_error")[:1000] if payload.get("is_error") else None
    return metrics, error


def _claude_setup(run_dir: Path, model: str, effort: str) -> tuple[list[str], dict[str, str]]:
    executable = shutil.which("claude")
    if not executable:
        raise RuntimeError("claude executable not found")
    env = os.environ.copy()
    token = env.get("ANTHROPIC_AUTH_TOKEN") or env.get("OPENCODE_GO_API_KEY") or ""
    if token:
        env["ANTHROPIC_AUTH_TOKEN"] = token
    env.setdefault("ANTHROPIC_BASE_URL", "https://opencode.ai/inference/go/anthropic")
    env.update(
        {
            "CLAUDE_CONFIG_DIR": str((run_dir / ".claude-config").resolve()),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_EFFORT_LEVEL": effort,
            "ANTHROPIC_MODEL": model,
            "ANTHROPIC_SMALL_FAST_MODEL": model,
            **{f"ANTHROPIC_DEFAULT_{a}_MODEL": model for a in ("OPUS", "SONNET", "HAIKU")},
        }
    )
    command = [
        executable, "-p", "--model", model, "--bare",
        "--dangerously-skip-permissions", "--output-format", "json",
    ]
    return command, env


def run_agent(
    args: argparse.Namespace,
    run_dir: Path,
    workdir: Path,
    instance_id: str,
    task: str,
    log_path: Path,
    timeout: float,
) -> tuple[int | None, bool, str | None, str]:
    if args.agent == "omn":
        command = [
            *shlex.split(args.omn_cmd), "--path", str(workdir.resolve()),
            "--session", instance_id, "--task", task, "--yes",
        ]
        env, stdin_text = os.environ.copy(), None
    else:
        command, env = _claude_setup(run_dir, args.model, args.effort)
        stdin_text = task
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if stdin_text is None:
            with log_path.open("w", encoding="utf-8", errors="replace") as log:
                result = subprocess.run(
                    command, cwd=workdir, env=env, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, timeout=timeout, check=False,
                )
            return result.returncode, False, None, ""
        result = subprocess.run(
            command, cwd=workdir, env=env, input=stdin_text, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False,
        )
        log_path.write_text(
            f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}\n",
            encoding="utf-8", newline="\n",
        )
        return result.returncode, False, None, result.stdout
    except subprocess.TimeoutExpired:
        return None, True, f"timeout after {timeout:g}s", ""
    except OSError as exc:
        return None, False, f"failed to launch {args.agent}: {exc}", ""


def _append(path: Path, item: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(item, ensure_ascii=False) + "\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run a coding agent on SWE-bench.")
    parser.add_argument("--agent", choices=("omn", "claude"), default="omn")
    parser.add_argument("--dataset", default="verified", help="verified, lite, HF id, or JSONL path")
    parser.add_argument("--split", default="test")
    parser.add_argument("--instance-id", action="append")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--omn-cmd", default="omn")
    parser.add_argument("--model", default="hy4-flash", help="Claude Code model id")
    parser.add_argument("--effort", default="none", help="Claude Code effort level")
    parser.add_argument("--price-input", type=float, default=DEFAULT_PRICES[0])
    parser.add_argument("--price-output", type=float, default=DEFAULT_PRICES[1])
    parser.add_argument("--price-cache-read", type=float, default=DEFAULT_PRICES[2])
    parser.add_argument("--timeout", type=float, default=1800.0)
    parser.add_argument("--model-name")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if (args.limit is not None and args.limit <= 0) or args.timeout <= 0:
        print("error: --limit and --timeout must be positive", file=sys.stderr)
        return 2
    prices = (args.price_input, args.price_output, args.price_cache_read)
    if any(price < 0 for price in prices):
        print("error: prices must be non-negative", file=sys.stderr)
        return 2
    if args.agent == "omn":
        missing_key = os.environ.get("OMN_API_KEY_ENV", "OPENCODE_GO_API_KEY")
        has_key = bool(os.environ.get(missing_key))
    else:
        missing_key = "ANTHROPIC_AUTH_TOKEN or OPENCODE_GO_API_KEY"
        has_key = bool(os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("OPENCODE_GO_API_KEY"))
    if not has_key:
        print(f"error: {missing_key} is not set", file=sys.stderr)
        return 2

    run_dir = Path(args.run_dir).resolve()
    for sub in ("patches", "logs"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    if args.agent == "claude":
        (run_dir / ".claude-config").mkdir(parents=True, exist_ok=True)
    predictions_path, results_path = run_dir / "predictions.jsonl", run_dir / "results.jsonl"
    predictions_path.write_text("", encoding="utf-8")
    results_path.write_text("", encoding="utf-8")
    try:
        rows = load_instances(args.dataset, args.split)
        instances = select_instances(rows, args.instance_id, args.limit)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    model_name = args.model_name or args.agent
    metadata = {
        "agent": args.agent,
        "dataset": args.dataset,
        "split": args.split,
        "instance_ids": [row["instance_id"] for row in instances],
        "model_name_or_path": model_name,
        "omn_cmd": args.omn_cmd if args.agent == "omn" else None,
        "omn_model_env": os.environ.get("OMN_MODEL", ""),
        "reasoning_effort_env": os.environ.get("OMN_REASONING_EFFORT", ""),
        "claude_model": args.model if args.agent == "claude" else None,
        "claude_effort": args.effort if args.agent == "claude" else None,
        "timeout_seconds": args.timeout,
        "pricing_usd_per_million_tokens": {
            "input": prices[0], "output": prices[1], "cache_read": prices[2],
        },
        "started_at": _now(),
        "finished_at": None,
    }
    (run_dir / "run.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    repo_cache = Path(".cache/swebench/repos").resolve()

    for index, row in enumerate(instances, start=1):
        instance_id, started_at, clock = row["instance_id"], _now(), time.perf_counter()
        patch, stats = "", {"changed_files": 0, "insertions": 0, "deletions": 0}
        exit_code, timed_out, error, stdout = None, False, None, ""
        metrics = _usage(0, 0, 0, 0, 0, 0, prices)
        workdir, bare = run_dir / "work" / instance_id, None
        try:
            bare = ensure_bare_repo(row["repo"], repo_cache)
            prepare_workdir(bare, workdir, row["base_commit"])
            exit_code, timed_out, error, stdout = run_agent(
                args, run_dir, workdir, instance_id, row["problem_statement"],
                run_dir / "logs" / f"{instance_id}.log", args.timeout,
            )
            if args.agent == "omn":
                databases = list((workdir / ".omn").glob("*.sqlite")) if (workdir / ".omn").is_dir() else []
                metrics = parse_omn_usage(max(databases, key=lambda p: p.stat().st_mtime) if databases else None, prices)
            else:
                metrics, claude_error = parse_claude_output(stdout, prices)
                error = error or claude_error
            patch, stats = collect_patch(workdir)
        except Exception as exc:  # noqa: BLE001 - keep batch running after one failure
            error = error or str(exc)
        finally:
            if bare is not None:
                cleanup_workdir(bare, workdir)

        if timed_out or error or exit_code != 0:
            status = "timeout" if timed_out else "error"
        else:
            status = "completed"
        duration = round(time.perf_counter() - clock, 3)
        (run_dir / "patches" / f"{instance_id}.diff").write_text(
            patch, encoding="utf-8", newline="\n"
        )
        _append(predictions_path, {
            "instance_id": instance_id, "model_name_or_path": model_name, "model_patch": patch,
        })
        _append(results_path, {
            "instance_id": instance_id, "repo": row["repo"], "base_commit": row["base_commit"],
            "difficulty": row.get("difficulty"), "status": status, "exit_code": exit_code,
            "timed_out": timed_out, "duration_seconds": duration,
            "has_patch": bool(patch.strip()), "patch_bytes": len(patch.encode("utf-8")),
            **stats, **metrics, "started_at": started_at, "finished_at": _now(),
            "error": error[:1000] if error else None,
        })
        print(
            f"[{index}/{len(instances)}] {instance_id} {status} "
            f"{duration:.1f}s patch={stats['changed_files']}f "
            f"turns={metrics['model_turns']} cost=${metrics['cost_usd']:.4f}",
            flush=True,
        )

    # restart timer isn't needed; only finished_at updates metadata
    metadata["finished_at"] = _now()
    (run_dir / "run.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
