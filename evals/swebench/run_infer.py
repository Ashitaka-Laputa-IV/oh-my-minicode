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

DATASET_IDS = {
    "verified": "princeton-nlp/SWE-bench_Verified",
    "lite": "princeton-nlp/SWE-bench_Lite",
}
ROWS_URL = "https://datasets-server.huggingface.co/rows"
PRICE_INPUT_PER_M = 0.07
PRICE_OUTPUT_PER_M = 0.281
PRICE_CACHE_READ_PER_M = 0.003
DEFAULT_PRICES = (PRICE_INPUT_PER_M, PRICE_OUTPUT_PER_M, PRICE_CACHE_READ_PER_M)


class DatasetError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


def load_instances(dataset: str, split: str) -> list[dict[str, Any]]:
    """Load a local JSON/JSONL file or fetch a Hugging Face SWE-bench split."""
    path = Path(dataset)
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        if text.lstrip().startswith("["):
            return list(json.loads(text))
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    dataset_id = DATASET_IDS.get(dataset, dataset)
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        query = urllib.parse.urlencode(
            {
                "dataset": dataset_id,
                "config": "default",
                "split": split,
                "offset": offset,
                "length": 100,
            }
        )
        try:
            with urllib.request.urlopen(f"{ROWS_URL}?{query}", timeout=60) as response:
                payload = json.load(response)
        except Exception as exc:
            raise DatasetError(f"failed to load {dataset_id}: {exc}") from exc
        batch = [item["row"] for item in payload.get("rows", [])]
        rows.extend(batch)
        total = int(payload.get("num_rows_total", len(rows)))
        offset += len(batch)
        if not batch or offset >= total:
            break
    if not rows:
        raise DatasetError(f"dataset {dataset_id} returned no rows")
    return rows


def select_instances(
    rows: list[dict[str, Any]],
    instance_ids: list[str] | None,
    limit: int | None,
) -> list[dict[str, Any]]:
    selected = list(rows)
    if instance_ids:
        by_id = {row["instance_id"]: row for row in rows}
        missing = [instance_id for instance_id in instance_ids if instance_id not in by_id]
        if missing:
            raise DatasetError(f"unknown instance(s): {', '.join(missing)}")
        selected = [by_id[instance_id] for instance_id in instance_ids]
    if limit is not None:
        selected = selected[:limit]
    return selected


def _run_git(args: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"git {' '.join(args[:3])} failed: {detail[:500]}")
    return result.stdout


def ensure_bare_repo(repo: str, cache_dir: Path) -> Path:
    bare = cache_dir / f"{repo.replace('/', '__')}.git"
    if bare.is_dir():
        try:
            _run_git(["-C", str(bare), "rev-parse", "--git-dir"])
            return bare
        except RuntimeError:
            shutil.rmtree(bare, ignore_errors=True)
    bare.parent.mkdir(parents=True, exist_ok=True)
    try:
        _run_git(["clone", "--bare", f"https://github.com/{repo}.git", str(bare)])
    except RuntimeError:
        shutil.rmtree(bare, ignore_errors=True)
        raise
    return bare


def prepare_workdir(bare: Path, workdir: Path, base_commit: str) -> None:
    if workdir.exists():
        try:
            _run_git(["-C", str(bare), "worktree", "remove", "--force", str(workdir)])
        except RuntimeError:
            shutil.rmtree(workdir, ignore_errors=True)
    workdir.parent.mkdir(parents=True, exist_ok=True)
    _run_git(["-C", str(bare), "worktree", "prune"])
    _run_git(["-C", str(bare), "worktree", "add", "--detach", str(workdir), base_commit])


def cleanup_workdir(bare: Path, workdir: Path) -> None:
    try:
        _run_git(["-C", str(bare), "worktree", "remove", "--force", str(workdir)])
    except RuntimeError:
        shutil.rmtree(workdir, ignore_errors=True)
    try:
        _run_git(["-C", str(bare), "worktree", "prune"])
    except RuntimeError:
        pass


def collect_patch(workdir: Path) -> tuple[str, dict[str, int]]:
    omn_dir = workdir / ".omn"
    if omn_dir.exists():
        shutil.rmtree(omn_dir, ignore_errors=True)
    _run_git(["-C", str(workdir), "add", "-A"])
    patch = _run_git(
        ["-C", str(workdir), "diff", "--cached", "--binary", "--no-color", "--no-ext-diff"]
    )
    numstat = _run_git(["-C", str(workdir), "diff", "--cached", "--numstat"])
    changed_files = insertions = deletions = 0
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        changed_files += 1
        if parts[0] != "-":
            insertions += int(parts[0])
        if parts[1] != "-":
            deletions += int(parts[1])
    return patch, {
        "changed_files": changed_files,
        "insertions": insertions,
        "deletions": deletions,
    }


def archive_session(workdir: Path, sessions_dir: Path, instance_id: str) -> Path | None:
    omn_dir = workdir / ".omn"
    if not omn_dir.is_dir():
        return None
    databases = [path for path in omn_dir.glob("*.sqlite") if path.name != "acp.sqlite"]
    if not databases:
        return None
    sessions_dir.mkdir(parents=True, exist_ok=True)
    target = sessions_dir / f"{instance_id}.sqlite"
    shutil.copy2(max(databases, key=lambda path: path.stat().st_mtime), target)
    return target


def _usage_payload(
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    reasoning_tokens: int,
    model_turns: int,
    tool_calls: int | None,
    prices: tuple[float, float, float] = DEFAULT_PRICES,
) -> dict[str, Any]:
    input_price, output_price, cache_price = prices
    uncached = max(input_tokens - cache_read_tokens, 0)
    cost = (
        uncached * input_price
        + cache_read_tokens * cache_price
        + output_tokens * output_price
    ) / 1_000_000
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "reasoning_tokens": reasoning_tokens,
        "total_tokens": input_tokens + output_tokens,
        "model_turns": model_turns,
        "tool_calls": tool_calls,
        "cost_usd": round(cost, 8),
    }


def parse_omn_usage(
    sqlite_path: Path | None,
    prices: tuple[float, float, float] = DEFAULT_PRICES,
) -> dict[str, Any]:
    empty = _usage_payload(0, 0, 0, 0, 0, 0, prices)
    if sqlite_path is None or not sqlite_path.is_file():
        return empty
    connection: sqlite3.Connection | None = None
    try:
        from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

        connection = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
        rows = connection.execute(
            "select type, value from writes where channel='messages' order by rowid"
        ).fetchall()
    except Exception:  # noqa: BLE001 - best effort usage parsing
        return empty
    finally:
        if connection is not None:
            connection.close()

    serde = JsonPlusSerializer()
    seen: dict[str, Any] = {}
    for msg_type, value in rows:
        try:
            messages = serde.loads_typed((msg_type, value))
        except Exception:  # noqa: BLE001, S112 - skip malformed checkpoint rows
            continue
        if isinstance(messages, list):
            for message in messages:
                message_id = getattr(message, "id", None)
                if message_id:
                    seen[message_id] = message

    input_tokens = output_tokens = cache_read = reasoning = turns = tool_calls = 0
    provider_cost = allowance = 0.0
    for message in seen.values():
        if type(message).__name__ != "AIMessage":
            continue
        metadata = getattr(message, "usage_metadata", None) or {}
        if not metadata:
            continue
        input_tokens += int(metadata.get("input_tokens", 0) or 0)
        output_tokens += int(metadata.get("output_tokens", 0) or 0)
        cache_read += int((metadata.get("input_token_details") or {}).get("cache_read", 0) or 0)
        reasoning += int((metadata.get("output_token_details") or {}).get("reasoning", 0) or 0)
        turns += 1
        tool_calls += len(getattr(message, "tool_calls", None) or [])
        response_metadata = getattr(message, "response_metadata", {}) or {}
        token_usage = response_metadata.get("token_usage") or {}
        opencode = token_usage.get("opencode") if isinstance(token_usage, dict) else None
        if isinstance(opencode, dict):
            provider_cost += float(opencode.get("list_cost") or 0.0)
            allowance += float(opencode.get("allowance") or 0.0)
    payload = _usage_payload(
        input_tokens, output_tokens, cache_read, reasoning, turns, tool_calls, prices
    )
    if provider_cost > 0:
        payload["cost_usd"] = round(provider_cost, 8)
        payload["provider_cost_usd"] = round(provider_cost, 8)
        payload["allowance_usd"] = round(allowance, 8)
    return payload


def parse_claude_output(
    stdout: str, prices: tuple[float, float, float] = DEFAULT_PRICES
) -> tuple[dict[str, Any], str | None]:
    payload: dict[str, Any] = {}
    for line in reversed(stdout.splitlines()):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            payload = parsed
            break
    usage = payload.get("usage") or {}
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_creation = int(usage.get("cache_creation_input_tokens") or 0)
    input_tokens = (
        int(usage.get("input_tokens") or 0) + cache_creation + cache_read
    )
    output_tokens = int(usage.get("output_tokens") or 0)
    reasoning = int((usage.get("output_tokens_details") or {}).get("thinking_tokens") or 0)
    metrics = _usage_payload(
        input_tokens,
        output_tokens,
        cache_read,
        reasoning,
        int(payload.get("num_turns") or 0),
        None,
        prices,
    )
    error = None
    if payload.get("is_error"):
        error = str(payload.get("result") or "claude reported is_error")[:1000]
    return metrics, error


def _claude_env(run_dir: Path, model: str, effort: str) -> dict[str, str]:
    env = os.environ.copy()
    token = env.get("ANTHROPIC_AUTH_TOKEN") or env.get("OPENCODE_GO_API_KEY") or ""
    if token:
        env["ANTHROPIC_AUTH_TOKEN"] = token
    env.setdefault("ANTHROPIC_BASE_URL", "https://opencode.ai/inference/go/anthropic")
    env["CLAUDE_CONFIG_DIR"] = str((run_dir / ".claude-config").resolve())
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["CLAUDE_CODE_EFFORT_LEVEL"] = effort
    env["ANTHROPIC_MODEL"] = model
    env["ANTHROPIC_SMALL_FAST_MODEL"] = model
    for alias in ("OPUS", "SONNET", "HAIKU"):
        env[f"ANTHROPIC_DEFAULT_{alias}_MODEL"] = model
    return env


def _claude_command(model: str) -> list[str]:
    executable = shutil.which("claude")
    if not executable:
        raise RuntimeError("claude executable not found")
    return [
        executable,
        "-p",
        "--model",
        model,
        "--bare",
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
    ]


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
            *shlex.split(args.omn_cmd),
            "--path",
            str(workdir.resolve()),
            "--session",
            instance_id,
            "--task",
            task,
            "--yes",
        ]
        env = os.environ.copy()
        stdin_text = None
    else:
        command = _claude_command(args.model)
        env = _claude_env(run_dir, args.model, args.effort)
        stdin_text = task
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if stdin_text is None:
            with log_path.open("w", encoding="utf-8", errors="replace") as log_file:
                result = subprocess.run(
                    command,
                    cwd=workdir,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    check=False,
                )
            return result.returncode, False, None, ""
        result = subprocess.run(
            command,
            cwd=workdir,
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        log_path.write_text(
            f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}\n",
            encoding="utf-8",
            newline="\n",
        )
        return result.returncode, False, None, result.stdout
    except subprocess.TimeoutExpired:
        return None, True, f"timeout after {timeout:g}s", ""
    except OSError as exc:
        return None, False, f"failed to launch {args.agent}: {exc}", ""


def _append_jsonl(path: Path, item: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(item, ensure_ascii=False) + "\n")
        handle.flush()


def _read_completed(results_path: Path) -> set[str]:
    if not results_path.is_file():
        return set()
    completed: set[str] = set()
    for line in results_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("instance_id") and item.get("finished_at"):
            completed.add(item["instance_id"])
    return completed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run a coding agent on SWE-bench.")
    parser.add_argument("--agent", choices=("omn", "claude"), default="omn")
    parser.add_argument("--dataset", default="verified", help="verified, lite, HF id, or JSONL path")
    parser.add_argument("--split", default="test")
    parser.add_argument("--instance-id", action="append", help="only run this instance (repeatable)")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--omn-cmd", default="omn", help="omn command (default: omn)")
    parser.add_argument("--model", default="hy4-flash", help="Claude Code model id")
    parser.add_argument("--effort", default="none", help="Claude Code effort level (default: none)")
    parser.add_argument("--price-input", type=float, default=PRICE_INPUT_PER_M)
    parser.add_argument("--price-output", type=float, default=PRICE_OUTPUT_PER_M)
    parser.add_argument("--price-cache-read", type=float, default=PRICE_CACHE_READ_PER_M)
    parser.add_argument("--timeout", type=float, default=1800.0)
    parser.add_argument("--model-name", help="model_name_or_path in predictions (default: agent)")
    parser.add_argument("--resume", action="store_true")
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
        key_env = os.environ.get("OMN_API_KEY_ENV", "OPENCODE_GO_API_KEY")
        has_key = bool(os.environ.get(key_env))
        missing_key = key_env
    else:
        has_key = bool(os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("OPENCODE_GO_API_KEY"))
        missing_key = "ANTHROPIC_AUTH_TOKEN or OPENCODE_GO_API_KEY"
    if not has_key:
        print(f"error: {missing_key} is not set", file=sys.stderr)
        return 2

    run_dir = Path(args.run_dir).resolve()
    patches_dir = run_dir / "patches"
    logs_dir = run_dir / "logs"
    sessions_dir = run_dir / "sessions"
    for directory in (run_dir, patches_dir, logs_dir, sessions_dir):
        directory.mkdir(parents=True, exist_ok=True)
    if args.agent == "claude":
        (run_dir / ".claude-config").mkdir(parents=True, exist_ok=True)
    predictions_path = run_dir / "predictions.jsonl"
    results_path = run_dir / "results.jsonl"
    work_root = run_dir / "work"
    repo_cache = Path(".cache/swebench/repos").resolve()
    model_name = args.model_name or args.agent

    try:
        rows = load_instances(args.dataset, args.split)
        instances = select_instances(rows, args.instance_id, args.limit)
    except DatasetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    completed = _read_completed(results_path) if args.resume else set()
    if not args.resume:
        predictions_path.write_text("", encoding="utf-8")
        results_path.write_text("", encoding="utf-8")

    run_metadata = {
        "agent": args.agent,
        "dataset": args.dataset,
        "split": args.split,
        "instance_ids": [row["instance_id"] for row in instances],
        "repos": sorted({row["repo"] for row in instances}),
        "model_name_or_path": model_name,
        "omn_cmd": args.omn_cmd if args.agent == "omn" else None,
        "omn_model_env": os.environ.get("OMN_MODEL", ""),
        "reasoning_effort_env": os.environ.get("OMN_REASONING_EFFORT", ""),
        "recursion_limit_env": os.environ.get("OMN_RECURSION_LIMIT", ""),
        "claude_model": args.model if args.agent == "claude" else None,
        "claude_effort": args.effort if args.agent == "claude" else None,
        "timeout_seconds": args.timeout,
        "pricing_usd_per_million_tokens": {
            "input": args.price_input,
            "output": args.price_output,
            "cache_read": args.price_cache_read,
        },
        "started_at": _now(),
        "finished_at": None,
    }
    (run_dir / "run.json").write_text(
        json.dumps(run_metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    for index, row in enumerate(instances, start=1):
        instance_id = row["instance_id"]
        if instance_id in completed:
            print(f"[{index}/{len(instances)}] skip {instance_id} (resume)")
            continue
        started_at = _now()
        clock = time.perf_counter()
        patch = ""
        patch_stats = {"changed_files": 0, "insertions": 0, "deletions": 0}
        session_path: Path | None = None
        workdir = work_root / instance_id
        bare: Path | None = None
        exit_code: int | None = None
        timed_out = False
        error: str | None = None
        stdout = ""
        try:
            bare = ensure_bare_repo(row["repo"], repo_cache)
            prepare_workdir(bare, workdir, row["base_commit"])
            exit_code, timed_out, error, stdout = run_agent(
                args,
                run_dir,
                workdir,
                instance_id,
                row["problem_statement"],
                logs_dir / f"{instance_id}.log",
                args.timeout,
            )
            session_path = archive_session(workdir, sessions_dir, instance_id)
            try:
                patch, patch_stats = collect_patch(workdir)
            except RuntimeError as exc:
                error = error or str(exc)
        except Exception as exc:  # noqa: BLE001 - keep batch running after one failure
            error = error or str(exc)
        finally:
            if bare is not None:
                cleanup_workdir(bare, workdir)

        duration = round(time.perf_counter() - clock, 3)
        if args.agent == "omn":
            metrics = parse_omn_usage(session_path, prices)
        else:
            metrics, claude_error = parse_claude_output(stdout, prices)
            error = error or claude_error
        if timed_out:
            status = "timeout"
        elif error or exit_code != 0:
            status = "error"
        else:
            status = "completed"
        (patches_dir / f"{instance_id}.diff").write_text(
            patch, encoding="utf-8", newline="\n"
        )
        _append_jsonl(
            predictions_path,
            {
                "instance_id": instance_id,
                "model_name_or_path": model_name,
                "model_patch": patch,
            },
        )
        result = {
            "instance_id": instance_id,
            "repo": row["repo"],
            "base_commit": row["base_commit"],
            "difficulty": row.get("difficulty"),
            "status": status,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "duration_seconds": duration,
            "has_patch": bool(patch.strip()),
            "patch_bytes": len(patch.encode("utf-8")),
            **patch_stats,
            **metrics,
            "started_at": started_at,
            "finished_at": _now(),
            "error": (error[:1000] if error else None),
        }
        _append_jsonl(results_path, result)
        print(
            f"[{index}/{len(instances)}] {instance_id} {status} "
            f"{duration:.1f}s patch={patch_stats['changed_files']}f "
            f"turns={metrics['model_turns']} cost=${metrics['cost_usd']:.4f}",
            flush=True,
        )

    run_metadata["finished_at"] = _now()
    (run_dir / "run.json").write_text(
        json.dumps(run_metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
