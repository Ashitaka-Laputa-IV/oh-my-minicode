from __future__ import annotations

import asyncio
import codecs
import os
import re
import signal
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .models import ValidationError, validate_extra_args

ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-_])")
MAX_LINE = 4000


@dataclass(frozen=True)
class RunRequest:
    project_path: Path
    session: str
    task: str
    project_extra: tuple[str, ...] = ()
    session_extra: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunEvent:
    kind: str
    text: str = ""
    exit_code: int | None = None


class Runner(Protocol):
    async def run(self, request: RunRequest) -> AsyncIterator[RunEvent]: ...

    async def cancel(self) -> bool: ...


def build_argv(request: RunRequest) -> list[str]:
    extras = [*request.project_extra, *request.session_extra]
    validate_extra_args(extras)
    return [
        "uv",
        "run",
        "--quiet",
        "omn",
        f"--session={request.session}",
        f"--path={request.project_path}",
        f"--task={request.task}",
        *extras,
    ]


def _split_line(line: str) -> list[str]:
    if not line:
        return [""]
    return [line[index : index + MAX_LINE] for index in range(0, len(line), MAX_LINE)]


class SubprocessRunner:
    def __init__(
        self,
        repo_root: Path,
        argv_builder: Callable[[RunRequest], Sequence[str]] = build_argv,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.argv_builder = argv_builder
        self._process: asyncio.subprocess.Process | None = None
        self._spawn_task: asyncio.Task | None = None
        self._cleanup_result: bool | None = None
        self._terminate_lock = asyncio.Lock()

    async def run(self, request: RunRequest) -> AsyncIterator[RunEvent]:
        try:
            argv = list(self.argv_builder(request))
        except ValidationError as exc:
            yield RunEvent("cannot_start", str(exc))
            return

        env = {
            **os.environ,
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
            "NO_COLOR": "1",
            "UV_NO_PROGRESS": "1",
        }
        kwargs: dict = {}
        if os.name == "posix":
            kwargs["start_new_session"] = True
        spawn = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *argv,
                cwd=str(self.repo_root),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                **kwargs,
            )
        )
        self._spawn_task = spawn
        try:
            process = await spawn
        except asyncio.CancelledError:
            try:
                process = await asyncio.shield(spawn)
            except (OSError, asyncio.CancelledError):
                process = None
            if process is not None:
                self._process = process
                self._cleanup_result = await self._terminate(process)
            else:
                self._cleanup_result = True
            raise
        except OSError as exc:
            yield RunEvent("cannot_start", str(exc))
            return
        finally:
            self._spawn_task = None

        self._process = process
        yield RunEvent("started", text=str(process.pid))
        queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()

        async def read(stream: asyncio.StreamReader | None, kind: str) -> None:
            if stream is None:
                return
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            buffer = ""
            while True:
                chunk = await stream.read(4096)
                if not chunk:
                    break
                buffer += decoder.decode(chunk)
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = ANSI_RE.sub("", line.rstrip("\r"))
                    for part in _split_line(line):
                        await queue.put((kind, part))
            buffer += decoder.decode(b"", final=True)
            if buffer:
                line = ANSI_RE.sub("", buffer.rstrip("\r"))
                for part in _split_line(line):
                    await queue.put((kind, part))

        tasks = [
            asyncio.create_task(read(process.stdout, "stdout")),
            asyncio.create_task(read(process.stderr, "stderr")),
        ]

        async def finish() -> None:
            await asyncio.gather(*tasks)
            await queue.put(None)

        watcher = asyncio.create_task(finish())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                kind, text = item
                yield RunEvent(kind, text)
            code = await process.wait()
            yield RunEvent("exit", exit_code=code)
        finally:
            watcher.cancel()
            for task in tasks:
                task.cancel()
            await asyncio.gather(watcher, *tasks, return_exceptions=True)
            if process.returncode is None:
                self._cleanup_result = await self._terminate(process)
            else:
                self._cleanup_result = True
            if self._process is process:
                self._process = None

    async def cancel(self) -> bool:
        spawn = self._spawn_task
        if spawn is not None:
            try:
                process = await asyncio.shield(spawn)
            except (OSError, asyncio.CancelledError):
                process = None
            if process is not None:
                self._process = process
                result = await self._terminate(process)
                self._cleanup_result = result
                return result
            self._cleanup_result = True
            return True
        process = self._process
        if process is None:
            return True if self._cleanup_result is None else self._cleanup_result
        result = await self._terminate(process)
        self._cleanup_result = result
        return result

    async def _terminate(self, process: asyncio.subprocess.Process) -> bool:
        async with self._terminate_lock:
            if process.returncode is not None:
                return True
            if os.name == "nt":
                try:
                    killer = await asyncio.create_subprocess_exec(
                        "taskkill",
                        "/PID",
                        str(process.pid),
                        "/T",
                        "/F",
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    returncode = await asyncio.wait_for(killer.wait(), timeout=5)
                except TimeoutError:
                    killer.kill()
                    await killer.wait()
                    returncode = -1
                except OSError:
                    returncode = -1
                if returncode != 0:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                    return False
            else:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                if os.name == "nt":
                    process.kill()
                else:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        process.kill()
                await process.wait()
            if os.name == "nt":
                return process.returncode is not None
            for _ in range(50):
                try:
                    os.killpg(process.pid, 0)
                except ProcessLookupError:
                    return True
                await asyncio.sleep(0.02)
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                return True
            return False
