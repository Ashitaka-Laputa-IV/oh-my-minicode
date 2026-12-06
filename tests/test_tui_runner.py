from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from script.tui.models import ValidationError
from script.tui.runner import RunEvent, RunRequest, SubprocessRunner, build_argv


def request(tmp_path: Path, task: str = "hello", **kwargs) -> RunRequest:
    return RunRequest(
        project_path=tmp_path,
        session="s",
        task=task,
        **kwargs,
    )


def test_build_argv_exact(tmp_path: Path) -> None:
    req = RunRequest(
        project_path=tmp_path,
        session="session one",
        task='say "hi"; echo -x 中文',
        project_extra=("--model", "hy4-flash"),
        session_extra=("--verbose",),
    )
    assert build_argv(req) == [
        "uv",
        "run",
        "--quiet",
        "omn",
        "--session=session one",
        f"--path={tmp_path}",
        '--task=say "hi"; echo -x 中文',
        "--model",
        "hy4-flash",
        "--verbose",
    ]


def test_build_argv_rejects_reserved(tmp_path: Path) -> None:
    for token in ["--sess=other", "--pa=other", "--ta=other", "--hel", "-help", "-h", "--"]:
        with pytest.raises(ValidationError):
            build_argv(request(tmp_path, project_extra=(token,)))


async def collect(runner: SubprocessRunner, req: RunRequest) -> list[RunEvent]:
    return [event async for event in runner.run(req)]


async def test_subprocess_strips_osc_escape(tmp_path: Path) -> None:
    runner = SubprocessRunner(
        tmp_path,
        lambda req: [
            sys.executable,
            "-u",
            "-c",
            "print('\\x1b]8;;http://example.test\\x07click\\x1b]8;;\\x07', flush=True)",
        ],
    )
    events = await collect(runner, request(tmp_path))
    text = " ".join(event.text for event in events if event.kind == "stdout")
    assert "click" in text
    assert "\x1b" not in text


async def test_subprocess_streams_both_channels(tmp_path: Path) -> None:
    code = (
        "import sys\n"
        "print('out', flush=True)\n"
        "print('err', file=sys.stderr, flush=True)\n"
    )
    runner = SubprocessRunner(tmp_path, lambda req: [sys.executable, "-u", "-c", code])
    events = await collect(runner, request(tmp_path))
    kinds = [event.kind for event in events]
    assert "started" in kinds
    assert "stdout" in kinds
    assert "stderr" in kinds
    assert events[-1].kind == "exit"
    assert events[-1].exit_code == 0
    assert any(event.text == "out" for event in events)
    assert any(event.text == "err" for event in events)


async def test_subprocess_exit_code(tmp_path: Path) -> None:
    runner = SubprocessRunner(
        tmp_path,
        lambda req: [sys.executable, "-u", "-c", "raise SystemExit(2)"],
    )
    events = await collect(runner, request(tmp_path))
    assert events[-1].kind == "exit"
    assert events[-1].exit_code == 2


async def test_spawn_failure_is_cannot_start(tmp_path: Path) -> None:
    runner = SubprocessRunner(
        tmp_path,
        lambda req: [str(tmp_path / "missing-executable")],
    )
    events = await collect(runner, request(tmp_path))
    assert len(events) == 1
    assert events[0].kind == "cannot_start"


async def test_cancel_terminates_process(tmp_path: Path) -> None:
    code = "import time\nprint('ready', flush=True)\ntime.sleep(30)\n"
    runner = SubprocessRunner(
        tmp_path,
        lambda req: [sys.executable, "-u", "-c", code],
    )
    events: list[RunEvent] = []

    async def consume() -> None:
        async for event in runner.run(request(tmp_path)):
            events.append(event)

    task = asyncio.create_task(consume())
    for _ in range(100):
        if any(event.kind == "started" for event in events):
            break
        await asyncio.sleep(0.02)
    assert any(event.kind == "started" for event in events)
    assert await runner.cancel() is True
    await asyncio.wait_for(task, timeout=10)
    assert any(event.kind == "exit" for event in events)


async def test_long_line_is_split(tmp_path: Path) -> None:
    runner = SubprocessRunner(
        tmp_path,
        lambda req: [sys.executable, "-u", "-c", "print('x' * 5000, flush=True)"],
    )
    events = await collect(runner, request(tmp_path))
    lines = [event.text for event in events if event.kind == "stdout"]
    assert len(lines) == 2
    assert all(len(line) <= 4000 for line in lines)
    assert "".join(lines) == "x" * 5000


async def test_cancel_kills_process_group(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX process-group test")
    pid_file = tmp_path / "grandchild.pid"
    code = (
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))\n"
        "print('ready', flush=True)\n"
        "time.sleep(30)\n"
    )
    runner = SubprocessRunner(
        tmp_path,
        lambda req: [sys.executable, "-u", "-c", code],
    )
    events: list[RunEvent] = []

    async def consume() -> None:
        async for event in runner.run(request(tmp_path)):
            events.append(event)

    task = asyncio.create_task(consume())
    for _ in range(100):
        if pid_file.exists() and any(event.kind == "started" for event in events):
            break
        await asyncio.sleep(0.02)
    assert pid_file.exists()
    grandchild = int(pid_file.read_text(encoding="utf-8"))
    assert await runner.cancel() is True
    await asyncio.wait_for(task, timeout=10)
    for _ in range(100):
        try:
            os.kill(grandchild, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.02)
    else:
        pytest.fail("grandchild survived process-group cancel")


async def test_two_runs_do_not_mix(tmp_path: Path) -> None:
    first = SubprocessRunner(
        tmp_path,
        lambda req: [
            sys.executable,
            "-u",
            "-c",
            "import time\nprint('first', flush=True)\ntime.sleep(0.2)\n",
        ],
    )
    second = SubprocessRunner(
        tmp_path,
        lambda req: [
            sys.executable,
            "-u",
            "-c",
            "import time\nprint('second', flush=True)\ntime.sleep(0.1)\n",
        ],
    )
    results = await asyncio.gather(
        collect(first, request(tmp_path)),
        collect(second, request(tmp_path)),
    )
    first_text = " ".join(event.text for event in results[0])
    second_text = " ".join(event.text for event in results[1])
    assert "first" in first_text and "second" not in first_text
    assert "second" in second_text and "first" not in second_text
    assert all(events[-1].kind == "exit" for events in results)
