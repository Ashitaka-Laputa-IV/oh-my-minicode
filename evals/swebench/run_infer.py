"""Run omn on SWE-bench instances and write official predictions JSONL."""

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


class DatasetError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


def load_instances(dataset: str, split: str) -> list[dict[str, Any]]:
    """Load a local JSON/JSONL file or fetch a Hugging Face SWE-bench split."""
    path = Path(dataset)
    if path.is_file():
        return _load_local_instances(path)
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


def _load_local_instances(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if stripped.startswith("["):
        data = json.loads(text)
        return list(data)
    return [json.loads(line) for line in text.splitlines() if line.strip()]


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


def _run_git(args: list[str], cwd: Path | None = None, timeout: int | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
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
    url = f"https://github.com/{repo}.git"
    try:
        _run_git(["clone", "--bare", url, str(bare)])
    except RuntimeError:
        shutil.rmtree(bare, ignore_errors=True)
        raise
    return bare


def _remove_tree(path: Path) -> None:
    def clear_readonly(func: Any, target: str, _exc: Any) -> None:
        os.chmod(target, 0o700)
        func(target)

    for attempt in range(5):
        if not path.exists():
            return
        try:
            shutil.rmtree(path, onexc=clear_readonly)
            return
        except OSError:
            if attempt == 4:
                raise
            time.sleep(0.5)


def prepare_workdir(bare: Path, workdir: Path, base_commit: str) -> None:
    if workdir.exists():
        _remove_tree(workdir)
    workdir.mkdir(parents=True)
    _run_git(["-C", str(workdir), "init", "-q"])
    _run_git(["-C", str(workdir), "fetch", "-q", str(bare), base_commit])
    _run_git(["-C", str(workdir), "checkout", "-q", "--detach", "FETCH_HEAD"])


def cleanup_workdir(bare: Path, workdir: Path) -> None:
    del bare
    try:
        _remove_tree(workdir)
    except OSError:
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


def parse_usage(
    sqlite_path: Path | None,
    prices: tuple[float, float, float] = (
        PRICE_INPUT_PER_M,
        PRICE_OUTPUT_PER_M,
        PRICE_CACHE_READ_PER_M,
    ),
) -> dict[str, Any]:
    usage: dict[str, Any] = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 0,
        "model_turns": 0,
        "tool_calls": 0,
        "cost_usd": 0.0,
        "provider_reported_cost_usd": 0.0,
    }
    if sqlite_path is None or not sqlite_path.is_file():
        return usage
    connection: sqlite3.Connection | None = None
    try:
        from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

        connection = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
        rows = connection.execute(
            "select type, value from writes where channel='messages' order by rowid"
        ).fetchall()
    except Exception:  # noqa: BLE001 - best effort usage parsing
        return usage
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
        if not isinstance(messages, list):
            continue
        for message in messages:
            message_id = getattr(message, "id", None)
            if message_id:
                seen[message_id] = message

    for message in seen.values():
        if type(message).__name__ != "AIMessage":
            continue
        metadata = getattr(message, "usage_metadata", None) or {}
        response_metadata = getattr(message, "response_metadata", {}) or {}
        token_usage = response_metadata.get("token_usage") or {}
        if not metadata and not token_usage:
            continue
        input_tokens = int(metadata.get("input_tokens", token_usage.get("prompt_tokens", 0)) or 0)
        output_tokens = int(
            metadata.get("output_tokens", token_usage.get("completion_tokens", 0)) or 0
        )
        input_details = metadata.get("input_token_details") or {}
        output_details = metadata.get("output_token_details") or {}
        cache_read = int(input_details.get("cache_read", 0) or 0)
        reasoning = int(output_details.get("reasoning", 0) or 0)
        opencode = token_usage.get("opencode") if isinstance(token_usage, dict) else None
        if isinstance(opencode, dict):
            opencode_tokens = opencode.get("tokens") or {}
            cache_read = max(cache_read, int(opencode_tokens.get("cache_read", 0) or 0))
            reasoning = max(reasoning, int(opencode_tokens.get("reasoning", 0) or 0))
            provider_cost = float(opencode.get("list_cost", 0.0) or 0.0)
        else:
            provider_cost = float(response_metadata.get("response_cost", 0.0) or 0.0)
        usage["input_tokens"] += input_tokens
        usage["output_tokens"] += output_tokens
        usage["cache_read_tokens"] += cache_read
        usage["reasoning_tokens"] += reasoning
        usage["model_turns"] += 1
        usage["provider_reported_cost_usd"] += provider_cost
        tool_calls = getattr(message, "tool_calls", None) or []
        usage["tool_calls"] += len(tool_calls)

    uncached = max(usage["input_tokens"] - usage["cache_read_tokens"], 0)
    usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
    input_price, output_price, cache_price = prices
    usage["cost_usd"] = round(
        (
            uncached * input_price
            + usage["cache_read_tokens"] * cache_price
            + usage["output_tokens"] * output_price
        )
        / 1_000_000,
        8,
    )
    usage["provider_reported_cost_usd"] = round(usage["provider_reported_cost_usd"], 8)
    return usage


def run_omn(
    omn_cmd: str,
    workdir: Path,
    instance_id: str,
    task: str,
    log_path: Path,
    timeout: float,
) -> tuple[int | None, bool, str | None]:
    command = [
        *shlex.split(omn_cmd),
        "--path",
        str(workdir.resolve()),
        "--session",
        instance_id,
        "--task",
        task,
        "--permission",
        "trusted-auto",
    ]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["OMN_DISABLE_NETWORK"] = "1"
    with log_path.open("w", encoding="utf-8", errors="replace") as log_file:
        try:
            result = subprocess.run(
                command,
                cwd=workdir,
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
            return result.returncode, False, None
        except subprocess.TimeoutExpired:
            return None, True, f"timeout after {timeout:g}s"
        except OSError as exc:
            return None, False, f"failed to launch omn: {exc}"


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
    parser = argparse.ArgumentParser(description="Run omn on SWE-bench and write predictions.")
    parser.add_argument("--dataset", default="verified", help="verified, lite, HF id, or JSONL path")
    parser.add_argument("--split", default="test", help="dataset split (default: test)")
    parser.add_argument("--instance-id", action="append", help="only run this instance (repeatable)")
    parser.add_argument("--limit", type=int, help="run at most N instances")
    parser.add_argument("--run-dir", required=True, help="directory for predictions, logs, and results")
    parser.add_argument("--omn-cmd", default="omn", help="omn executable/command (default: omn)")
    parser.add_argument("--timeout", type=float, default=1800.0, help="per-instance timeout seconds")
    parser.add_argument("--model-name", default="omn", help="model_name_or_path in predictions")
    parser.add_argument("--price-input", type=float, default=PRICE_INPUT_PER_M)
    parser.add_argument("--price-output", type=float, default=PRICE_OUTPUT_PER_M)
    parser.add_argument("--price-cache-read", type=float, default=PRICE_CACHE_READ_PER_M)
    parser.add_argument("--resume", action="store_true", help="skip instances in results.jsonl")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.limit is not None and args.limit <= 0:
        print("error: --limit must be positive", file=sys.stderr)
        return 2
    if args.timeout <= 0:
        print("error: --timeout must be positive", file=sys.stderr)
        return 2
    prices = (args.price_input, args.price_output, args.price_cache_read)
    if any(price < 0 for price in prices):
        print("error: prices must be non-negative", file=sys.stderr)
        return 2

    api_key_env = os.environ.get("OMN_API_KEY_ENV", "OPENCODE_GO_API_KEY")
    if not os.environ.get(api_key_env):
        print(f"error: {api_key_env} is not set", file=sys.stderr)
        return 2

    run_dir = Path(args.run_dir).resolve()
    patches_dir = run_dir / "patches"
    logs_dir = run_dir / "logs"
    sessions_dir = run_dir / "sessions"
    for directory in (run_dir, patches_dir, logs_dir, sessions_dir):
        directory.mkdir(parents=True, exist_ok=True)
    predictions_path = run_dir / "predictions.jsonl"
    results_path = run_dir / "results.jsonl"
    work_root = run_dir / "work"
    repo_cache = Path(".cache/swebench/repos").resolve()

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
        "dataset": args.dataset,
        "split": args.split,
        "instance_ids": [row["instance_id"] for row in instances],
        "repos": sorted({row["repo"] for row in instances}),
        "model_name_or_path": args.model_name,
        "omn_cmd": args.omn_cmd,
        "omn_model_env": os.environ.get("OMN_MODEL", ""),
        "reasoning_effort_env": os.environ.get("OMN_REASONING_EFFORT", ""),
        "recursion_limit_env": os.environ.get("OMN_RECURSION_LIMIT", ""),
        "permission_mode": "trusted-auto",
        "network": "disabled",
        "timeout_seconds": args.timeout,
        "pricing_usd_per_million_tokens": {
            "input": prices[0],
            "output": prices[1],
            "cache_read": prices[2],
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
        try:
            bare = ensure_bare_repo(row["repo"], repo_cache)
            prepare_workdir(bare, workdir, row["base_commit"])
            exit_code, timed_out, launch_error = run_omn(
                args.omn_cmd,
                workdir,
                instance_id,
                row["problem_statement"],
                logs_dir / f"{instance_id}.log",
                args.timeout,
            )
            if launch_error:
                error = launch_error
            session_path = archive_session(workdir, sessions_dir, instance_id)
            try:
                patch, patch_stats = collect_patch(workdir)
            except RuntimeError as exc:
                error = str(exc)
        except Exception as exc:  # noqa: BLE001 - keep batch running after one failure
            error = str(exc)
        finally:
            if bare is not None:
                cleanup_workdir(bare, workdir)

        duration = round(time.perf_counter() - clock, 3)
        usage = parse_usage(session_path, prices)
        if timed_out:
            status = "timeout"
        elif error or exit_code != 0:
            status = "error"
        else:
            status = "completed"
        (patches_dir / f"{instance_id}.diff").write_text(patch, encoding="utf-8", newline="\n")
        prediction = {
            "instance_id": instance_id,
            "model_name_or_path": args.model_name,
            "model_patch": patch,
        }
        _append_jsonl(predictions_path, prediction)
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
            **usage,
            "started_at": started_at,
            "finished_at": _now(),
            "error": (error[:1000] if error else None),
        }
        _append_jsonl(results_path, result)
        print(
            f"[{index}/{len(instances)}] {instance_id} {status} "
            f"{duration:.1f}s patch={patch_stats['changed_files']}f "
            f"tokens={usage['total_tokens']} cost=${usage['cost_usd']:.4f}",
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
