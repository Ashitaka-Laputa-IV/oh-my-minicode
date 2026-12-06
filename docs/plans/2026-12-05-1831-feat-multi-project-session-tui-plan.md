---
title: Multi-Project Session TUI - Plan
type: feat
date: 2026-12-05
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Multi-Project Session TUI - Plan

## Goal Capsule

- **Objective:** A developer can manage several code-agent projects and sessions from one terminal screen, run a task in any session, and read its live progress and final answer without typing the `omn` invocation or losing earlier output.
- **Means:** A Textual app under `script/tui/` with a project/session tree, one active transcript pane, a local catalog, and a subprocess runner that calls `uv run --quiet omn` (KTD1-KTD8).
- **Authority:** The user's request, then this plan, then `AGENTS.md` and repository conventions.
- **Execution profile:** One PR on `feat/tui`, based on `main`. No new TUI console entry point; `omn` already exists. No changes to `src/oh_my_minicode/`.
- **Stop conditions:** An unknown state schema stops startup without overwriting the file. A missing `omn` entry point, missing key, invalid path, or spawn failure becomes a visible failed run, not a retry loop. A cancel that cannot confirm process death says so instead of reporting success.
- **Finishing:** The implementing agent runs the gates, performs the Windows smoke including live `omn` runs, opens the PR, and keeps CI green. Review is separate.

---

## Product Contract

### Summary

Build a terminal control surface for `omn`: projects on the left, sessions under each project, one task composer and transcript on the right. Each run is one `uv run --quiet omn --session=... --path=... --task=...` subprocess with extra flags passed through. Projects, sessions, and local transcripts survive restart. The TUI never owns the agent's conversation history.

### Problem Frame

`omn` is a one-shot CLI. Every task means remembering a workspace path, a session name, and a task string, then reading interleaved terminal output that disappears on the next command. When several projects and several conversations per project are in play, the CLI gives no overview, no way to switch, and no local record of what ran.

`omn` now exists on `main` with a small, stable command contract. The interface around it is missing: no overview, no retained output, and no way to keep several projects and sessions in view. Building the shell now gives the CLI a usable face and keeps future flags out of the widget code. The cost of waiting is another round of ad-hoc terminal commands and lost runs.

### Key Decisions

- KD1. The TUI is a human management client. `omn` remains the only execution interface and the future agent interface; the TUI adds no control API, MCP server, socket, URL scheme, or imported agent package. Governs R8, R20.
- KD2. A session name is the exact `omn` thread ID and is immutable. The TUI catalog is a convenience, not the source of truth; adding a session with an existing backend name opens that thread. Governs R2, R15.
- KD3. Removing a project or session deletes only TUI metadata and TUI transcripts. Nothing under `<project>/.omn/` is read, written, or deleted. Existing sessions are opened by adding their exact name. Governs R5, R18.
- KD4. Future CLI flags stay usable through persisted extra argv tokens, not a per-flag UI. (session-settled: user-directed — chosen over typed per-flag controls: the flag set is expected to grow.) Governs R6, R8.
- KD5. Runs are concurrent per session. Different sessions, including sessions in the same project, may run at once; the same session cannot run twice. The backend gives each session its own SQLite file under `<path>/.omn/`, so same-project sessions do not share a database. The TUI does not serialize and adds no project-busy state. Governs R10.
- KD6. Projects, sessions, collapse state, the last selection, and transcripts persist locally across restart. Governs R3, R15, R16, R17.

### Requirements

#### Project and session catalog

- R1. Add a project by an absolute directory path. Expand a leading `~` and strip matching surrounding quotes. Reject a relative path, a missing path, a non-directory, a path already registered after case-normalization, or a path that equals, contains, or sits inside the resolved TUI data directory. Two projects with the same basename stay distinct: the tree appends the minimal trailing path segments that make their labels unique, and the detail header shows the full path.
- R2. Add a session whose trimmed name is the exact `--session` value. Reject an empty name, a name with control characters or newlines, a name over 100 characters, or a case-insensitive duplicate inside the same project. Warn that a name matching an existing `omn` thread resumes history the TUI cannot display. Never rename a session.
- R3. The sidebar lists projects with total session counts, expands and collapses project groups, and opens the selected session in the right pane. Every session leaf carries a status token that updates for background runs; a collapsed project shows the number of its sessions currently running. Collapsing or expanding a project never changes the open session. Collapse state and the last selection survive restart.
- R4. Filter projects and sessions by a case-insensitive substring over project label, canonical path, and session name. During an active filter, a matching project renders expanded with all its sessions; clearing the filter restores the saved collapse state. Keep the current selection and show an explicit no-match state.
- R5. Remove a project or session after a confirmation that names it and states that only TUI data is deleted, that `<project>/.omn/` remains, and that re-adding the same session name resumes history the TUI cannot display. Block removal while a run is active. Delete only TUI metadata and TUI transcripts; never touch the project directory or `<project>/.omn/`.
- R6. Edit extra argv tokens for a project or session, one token per line. Persist the list and apply it to the next run. Reject reserved tokens that would override the three core arguments.
- R7. A saved project whose path is missing or is no longer a directory stays listed with a missing badge, keeps its transcripts readable, and cannot run until the path returns.

#### Run execution

- R8. Compose `uv run --quiet omn --session=<session> --path=<project> --task=<task>` and append project extra tokens, then session extra tokens. Pass an argument vector, never a shell string. Pass the task verbatim.
- R9. Run `omn` from the repository root that defines the entry point, not from the selected project. The selected project travels only through `--path`.
- R10. Allow one active run per session. Different sessions, including sessions in the same project, may run concurrently; the same session cannot run twice. When the selected session's own run is active, submit is disabled and the composer shows "This session is already running"; any attempted submit path repeats the message. No queue and no project-level block.
- R11. Stream stderr as live progress and stdout as the final answer, visually distinct. Show `starting`, `running`, `succeeded`, `failed`, `rejected`, `cannot_start`, `canceled`, and `interrupted`. Map exit 0 to succeeded, 1 to failed, 2 to rejected, and other codes to failed.
- R12. Cancel terminates the whole process tree, waits briefly, force-kills if needed, and marks the run canceled only when the user asked and the process did not already finish. A kill that cannot be confirmed reports `kill_unconfirmed` and leaves a persistent warning; it is never reported as a clean cancel.
- R13. Quit with active runs shows a confirmation that names the count. Confirming terminates only the trees still running, flushes the transcripts, marks interrupted only runs without a terminal exit, and exits. Window close gets the same best-effort cleanup.
- R14. A missing `uv` or `omn`, a missing `OPENCODE_GO_API_KEY`, a spawn error, an invalid path, an over-long task, or an empty successful stdout produces an actionable message and leaves the app usable. The TUI checks only whether the key is present; it never reads, displays, or persists the value. The backend redacts its own output.
- R15. Each run records its task, start and end times, status, exit code, stdout, and stderr in a per-session log. On startup, an unterminated run becomes interrupted, its session is marked "previous run may still be running," and new runs in that session are blocked until the user confirms the old process stopped. The TUI never auto-runs or auto-kills a stale PID.

#### History and safety

- R16. Persist projects, sessions, extra tokens, collapse state, and last selection in a versioned JSON file written atomically. On corrupt JSON, preserve the file and require explicit acknowledgement before starting empty. On an unknown version, refuse to overwrite and quit.
- R17. Persist transcripts as append-only per-session JSONL under the TUI data directory, keyed by opaque IDs. Restore a bounded tail. Never use a user-entered name as a file path.
- R18. Keep all TUI data outside every managed project and outside the repository. On POSIX, create the data root with mode 0700 and files with mode 0600, and tighten existing paths at startup; on Windows, rely on the user-profile ACL and document it. Document the data path and that transcripts are sensitive plaintext.
- R19. Never persist the environment as a map. Per R14, the TUI does not add a second redaction layer. The child still inherits the environment; the unsandboxed-shell warning states that the agent can read and print inherited variables, so the user should not launch it with secrets they would not expose to the agent.
- R20. The TUI is terminal-only: no listening socket, HTTP endpoint, Textual serve mode, or agent control API. The child keeps its normal outbound network access; the TUI does not sandbox it.

#### Usability

- R21. Actions are visible buttons: a toolbar for Add project, Add session, Edit args, and Delete; Send and Cancel in the composer. V1 adds no custom shortcuts; Textual's default focus traversal (Tab/Shift+Tab), button activation, and modal Escape apply. Escape never cancels a run.
- R22. Empty, missing, filtered, and no-history states each show one actionable line. Run and Cancel reflect the selected session. Run is disabled only when that session has its own active run, its path is missing, the key is absent, or the task is invalid. Cancel is enabled only for that session's own active run.
- R23. Submit trims and rejects an empty task. On acceptance the input clears and the task appears in the transcript. Each session keeps its own draft: switching saves the current draft and restores the target session's draft. On a cannot-start failure only the originating session's draft returns, even if another session is now selected. Submit is disabled while the selected session's own run is active or pre-spawn validation fails.
- R24. Only one TUI instance may own the data directory. Acquire an OS file lock before loading or writing state; a second instance shows "another TUI is running" and exits without writing. The OS releases the lock on process exit; no stale-PID logic.

### Success Criteria

- A developer can register two projects, create sessions, run one task per session (including two sessions in one project) concurrently, switch while they stream, cancel one, quit, restart, and find the catalog and transcripts intact.
- A test asserts the exact argv for a run. A task containing quotes, semicolons, a leading dash, or Chinese characters stays one argument.
- A manual Windows check after cancel and quit finds no leftover `uv`, `omn`, Python, or shell child.
- `uv run ruff check .`, `uv run pytest -q`, and `uv sync --frozen` pass in CI.
- No file under a managed project is created or deleted by the TUI. A sentinel under `<project>/.omn/` survives project removal.

### Key Flows

- F1. Register and open.
  - **Trigger:** First launch or `p`.
  - **Steps:** Validate the path, save the project, create the first session, select it, render its pane.
  - **Outcome:** A ready task composer for the selected session.
  - **Covers:** R1, R2, R3, R7.
- F2. Run and stream.
  - **Trigger:** Submit a task.
  - **Steps:** Validate path, key, and task; build argv; start a worker; spawn; stream stderr and stdout; append the log; record the exit.
  - **Outcome:** A truthful final status and a readable transcript.
  - **Covers:** R8, R9, R11, R14, R15.
- F3. Cancel or quit.
  - **Trigger:** the Cancel button, quit, or a window close with a run active.
  - **Steps:** Confirm on quit, cancel workers, terminate process trees, flush logs, mark canceled or interrupted.
  - **Outcome:** No managed process left running; the UI says whether the stop was confirmed.
  - **Covers:** R12, R13.
- F4. Restart.
  - **Trigger:** Launch with saved state.
  - **Steps:** Load state, validate paths, reconcile unterminated runs, restore selection, replay a bounded transcript tail.
  - **Outcome:** No auto-run; prior output is visible and marked interrupted where needed.
  - **Covers:** R3, R15, R16, R17.
- F5. Add a future flag.
  - **Trigger:** Edit extra tokens.
  - **Steps:** Enter one token per line, validate reserved tokens, save, run again.
  - **Outcome:** The new flag reaches `omn` unchanged, with no shell interpretation.
  - **Covers:** R6, R8.

### Acceptance Examples

- AE1. First run.
  - **Given:** No saved state and a valid project directory.
  - **When:** The user adds the project, creates `default`, enters `fix the failing test`, and submits.
  - **Then:** The command contains exactly the session, path, and task; stderr appears as progress; exit 0 shows succeeded and the stdout answer.
  - **Covers:** R1, R2, R8, R9, R11.
- AE2. Two sessions at once, same project.
  - **Given:** One project with two sessions.
  - **When:** The user starts a run in each and switches between them.
  - **Then:** Both runs continue, each pane shows only its own output, and a second run in either session is disabled with "This session is already running."
  - **Covers:** R10, R11.
- AE3. Cancel and quit.
  - **Given:** One run active.
  - **When:** The user cancels it, then starts another and quits.
  - **Then:** Cancel marks canceled; quit asks first; confirming kills the tree and marks the second run interrupted.
  - **Covers:** R12, R13.
- AE4. Restart after a crash.
  - **Given:** A transcript whose last run has a start and no exit.
  - **When:** The app starts.
  - **Then:** The run is marked interrupted, the session is blocked until the user confirms the old process stopped, no task runs, and the prior output is visible.
  - **Covers:** R15, R16, R17.
- AE5. Future flag.
  - **Given:** A project with extra tokens `--model` and `my-model`.
  - **When:** The user runs a task.
  - **Then:** Both tokens are appended after `--task`, one argv element each, and the command is not passed through a shell.
  - **Covers:** R6, R8.
- AE6. Remove a project.
  - **Given:** A project with sessions and a sentinel file under `<project>/.omn/`.
  - **When:** The user removes the project and confirms.
  - **Then:** The TUI entry and its transcripts are gone; the sentinel and the project directory remain.
  - **Covers:** R5, R18.
- AE7. Missing path or key.
  - **Given:** A saved project whose directory was deleted, or no `OPENCODE_GO_API_KEY`.
  - **When:** The app starts or the user tries to run.
  - **Then:** The project is marked missing or the key banner appears, Run is refused with an actionable message, and the app remains usable.
  - **Covers:** R7, R14, R19.

### Scope Boundaries

#### Deferred to Follow-Up Work

- Session discovery from `checkpoints.sqlite` or a future `omn --list-sessions`. V1 is a manual catalog; adding a session with an existing backend name reopens it.
- Transcript rotation, retention limits, search, and export.
- Renaming or relocating projects and sessions. Remove and re-add, which loses the TUI transcripts but not backend history.
- A typed per-session model picker. Extra tokens cover flags until the CLI exposes a typed catalog.
- A Windows CI job. The live Windows smoke is manual before the PR; CI stays Ubuntu-only.

#### Outside this product's identity

- Implementing, fixing, or vendoring `omn`.
- Importing `oh_my_minicode` or running the agent in-process.
- Web, remote, team, or authenticated access. No Textual serve mode.
- Sandboxing the agent or restricting the child's network/filesystem access. The TUI is a client; the CLI's unsandboxed shell and network access remain.
- Interactive PTY chat. Every run is one shot, matching the CLI.

#### Considered and not built

- Per-session reset of the SQLite history: unsafe without a backend flag; removal stays metadata-only.
- Auto-resume of an interrupted run: starts unsandboxed work without a fresh human action.
- A per-run extras editor: project and session extras cover the stated need with one editor.
- Parsing stderr text to classify errors: exit codes own the classification; text parsing mislabels tool output.
- A per-project run queue: the user chose concurrent sessions and refused same-session duplicates; no queue.
- A minimal child-environment allowlist: the CLI and its shell tools rely on the inherited environment. The TUI keeps CLI parity and warns that the agent can read inherited variables; the backend handles output redaction.

---

## Planning Contract

### Key Technical Decisions

- KTD1. **Sidebar:** one `Tree` with project nodes and session leaves; pass `rich.text.Text` labels, not strings, because user names may contain markup characters. Cursor movement opens the session after a 150 ms debounce; `NodeSelected` handles click or Enter; after a programmatic switch the cursor moves to the open session. Project-node activation only expands or collapses and never changes the open session. Rebuild on filter with matching projects expanded; clearing the filter restores saved expanded IDs and selection. Every session leaf shows a status token updated in place for background runs; a collapsed project shows its running-session count. The right pane is one active `RichLog` plus one task composer, not one widget set per session. A per-session in-memory line buffer, per-session draft, and the JSONL log back replay on switch.
- KTD2. **Command:** a pure `build_argv(request)` returns `["uv", "run", "--quiet", "omn", f"--session={session}", f"--path={path}", f"--task={task}", *project_extra, *session_extra]`. The `=` forms keep values that start with `-` from being parsed as flags. Reserved-token validation lives in `models.py`: reject `--`, any token beginning with `-h`, and any token whose option part (before `=`) is a prefix of `--path`, `--session`, `--task`, or `--help`. This catches argparse abbreviations such as `--sess=other`, `--pa=<other>`, `--ta=...`, `--hel`, and `-help`. No shell.
- KTD3. **Runner:** a small `RunRequest`/`RunEvent` protocol with `SubprocessRunner` and a test fake. Spawn with `cwd=repo_root`; read stdout and stderr as two concurrent byte streams; decode with an incremental UTF-8 decoder (`errors="replace"`); split complete lines and flush the remainder at EOF; normalize CRLF and strip ANSI. Force `PYTHONUNBUFFERED=1`, `PYTHONIOENCODING=utf-8`, `NO_COLOR=1`, and `UV_NO_PROGRESS=1` for the child. The child inherits the rest of the environment, matching CLI behavior. The runner does not read or log the environment.
- KTD4. **Scheduling:** a persistent manager on the app starts one Textual async worker per run with `group=f"session:{session_id}"`, `exclusive=True`, `exit_on_error=False`. The session-level worker map enforces one run per session; there is no project-level lock, so same-project sessions run concurrently. Store the worker per session; Cancel requests termination and keeps that session blocked until the runner's cleanup result confirms the process tree is gone. Clearing the slot on `worker.cancel()` alone is a bug. Workers live on the app, so switching or collapsing never cancels a run.
- KTD5. **Cancel and shutdown:** on Windows, `taskkill /PID <uv_pid> /T /F`, wait up to 5 seconds, then `proc.kill()`. On POSIX, start a new session and signal the process group, then force-kill after the grace period. The runner's `finally` always attempts cleanup and exposes a per-run cleanup result so the app can await confirmation instead of inferring it from cancellation. If cleanup cannot confirm death, `kill_unconfirmed` reaches the app; it keeps a persistent warning and does not claim a clean cancel. Quit is an async action: capture the active run IDs, cancel only workers still running, await cleanup, mark interrupted only runs without a terminal exit, flush logs, then exit. `on_unmount` is the fallback. A stale PID is never adopted or killed on startup; an unterminated log blocks new runs in that session until the user confirms the old process stopped.
- KTD6. **Persistence and lock:** `~/.oh-my-minicode/tui/state.json` holds the catalog (schema version, projects, sessions, extra tokens, collapsed IDs, last selection). Per-session logs live under `~/.oh-my-minicode/tui/logs/<project.id>/<session.id>.jsonl`. Create the data root 0700 and files 0600 on POSIX; tighten existing paths at startup; document the Windows profile-ACL assumption. Hold an OS file lock on `instance.lock` for the app lifetime (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows), acquired before state load; a second instance exits without writing. State writes go to a temporary file in the same directory, then `os.replace`. Logs append one JSON object per event with a `run_id`. Session names and project paths never become filenames. The environment map is never persisted; output is stored as the backend sends it after its own redaction. Corrupt JSON is renamed to a visible backup only after the user chooses "start fresh"; an unknown schema refuses startup.
- KTD7. **Packaging and tests:** `script/` is an importable package (`script/__init__.py`, `script/tui/`), launched with `uv run python -m script.tui`. Add `pythonpath = ["."]`, `asyncio_mode = "auto"`, and `asyncio_default_fixture_loop_scope = "function"` to pytest. Add `textual>=8.2.8,<9` to `[project] dependencies` alongside the existing deepagents/langchain/langgraph set, and `pytest-asyncio>=1.5` to `[dependency-groups] dev`; update `uv.lock`. Keep the existing `[project.scripts] omn` entry; do not add a TUI console script. The wheel still packages only `src/oh_my_minicode`.
- KTD8. **Display and controls:** `RichLog(max_lines=5000, markup=False, auto_scroll=True)`; write `Text` objects; stderr dim, stdout normal; pass `scroll_end=at_bottom` so a user reading older output is not pulled down. Split lines over 4,000 characters. A 16,000-character task limit stays under the Windows command-line ceiling. Actions are buttons, not custom bindings: a toolbar with Add project, Add session, Edit args, and Delete; Send and Cancel in the composer. The filter is an `Input`; `TextArea` Enter inserts a newline and Send is the only submit. Textual's default quit remains. No footer keymap. The minimum supported size is 80x24; the header truncates the path and the composer keeps its controls visible.

### High-Level Technical Design

Components and ownership:

```mermaid
flowchart TB
  subgraph TUI["script/tui (Textual)"]
    App["OmnTuiApp\ncatalog + active runs"]
    Tree["SessionTree\nprojects, sessions, filter"]
    Pane["SessionPane\nRichLog + TextArea + buttons"]
    Screens["Add / Edit / Confirm screens"]
  end
  Store[("state.json")]
  Logs[("per-session JSONL")]
  Runner["SubprocessRunner"]
  CLI["uv run --quiet omn"]
  Tree --> App
  Pane --> App
  Screens --> App
  App --> Store
  App --> Runner
  App --> Logs
  Runner --> CLI
```

One run, end to end:

```mermaid
sequenceDiagram
  participant U as User
  participant A as App
  participant W as Worker
  participant R as SubprocessRunner
  participant O as omn
  participant L as Log
  U->>A: submit task
  A->>A: check path, key, task, session running
  A->>W: start worker
  W->>R: run RunRequest
  R->>O: spawn uv run omn
  O-->>R: stderr chunks
  R-->>A: stderr line events
  A->>L: append dim line
  A->>L: append to JSONL
  O-->>R: stdout chunks
  R-->>A: stdout line events
  A->>L: append final-answer line
  O-->>R: exit code
  R-->>A: exited event
  A->>A: map status, clear session run after terminal event
```

Run and session states:

```mermaid
stateDiagram-v2
  [*] --> idle
  idle --> starting: submit
  starting --> running: spawned
  starting --> cannot_start: spawn or setup error
  running --> succeeded: exit 0
  running --> failed: exit 1 or unknown
  running --> rejected: exit 2
  running --> canceled: user cancel
  running --> interrupted: quit or next start
  succeeded --> running: rerun
  failed --> running: rerun
  rejected --> running: rerun
  cannot_start --> running: rerun
  canceled --> running: rerun
  interrupted --> running: explicit rerun
```

### Assumptions

- `omn` is available on `main` with the documented contract: `--path` is an absolute existing directory, `--session` is the thread ID, `--task` is required, stdout is the final answer, stderr is progress, and each session has its own SQLite file under `<path>/.omn/`. If the entry point or cwd changes, only the runner configuration changes.
- Creating a session with an existing backend name resumes that thread. The TUI does not need to read the checkpoint database to open it.
- The backend accepts arbitrary session strings and creates history lazily.
- Child output is line-oriented UTF-8 text. A final line without a newline is still flushed.
- V1 enforces a single TUI instance with an OS file lock; a second process exits before loading state.
- Same-project concurrency is allowed. Each session has its own SQLite file, so concurrent same-project sessions do not share a database. A direct CLI run with the same session can still overlap; the TUI cannot see it.
- The child inherits the TUI's environment, including venv `PATH` entries and any secrets. The backend redacts its output; the TUI does not add a second redaction layer. The warning names the inherited-environment exposure.
- There is no cross-process writer guarantee. A direct `uv run omn` in the same project can run alongside a TUI run and write the same checkpointer; the TUI cannot see or lock that process.
- A hard terminal close is best-effort. The app's async quit and `on_unmount` cancel workers, but a forced process kill can orphan children.
- The Windows `taskkill /T /F` path was probed successfully on this machine; CI remains Ubuntu-only, so the Windows smoke is manual.

### Risks and Dependencies

- `omn` is on `main`; CI still uses a fake runner plus a real Python subprocess stub, and the live run/cancel check is manual on Windows.
- Each session has its own SQLite file. A direct CLI run with the same session can overlap the TUI run and lock that file; the TUI cannot see it.
- Windows process-tree termination and hard-close cleanup are manual-only checks; CI is Ubuntu. `taskkill /T` follows parent links, so a descendant can be orphaned if `uv` exits before the kill; the normal cancel path is covered, a hard close is best effort.
- Textual adds `rich`, `platformdirs`, and `markdown-it-py`; `uv.lock` must be updated or `uv sync --frozen` fails.
- Transcripts are sensitive plaintext. The backend redacts its own output; the TUI stores what it receives. The data directory is owner-only on POSIX and protected by the profile ACL on Windows.
- A project path that contains the data directory is rejected; a path that moves later is marked missing and cannot run.

### Implementation Constraints

- Keep `src/oh_my_minicode/` unchanged. The TUI is a development surface under `script/`.
- Keep the existing `omn` entry point. Do not add a TUI console script; launch the TUI with `uv run python -m script.tui`.
- Rebase on `origin/main` before the PR. `main` already has the `omn` entry point and the agent dependency set; keep them and add Textual without removing anything.
- Use the repo's Python style: standard-library imports first, built-in generics, `Path`, small module-level functions, no docstrings.
- No secret, token, `.env`, or key content in code, logs, commits, or the PR. The TUI checks only whether `OPENCODE_GO_API_KEY` is present; it never reads or prints the value.

### Sources

- `pyproject.toml`: Python 3.12+, deepagents/langchain/langgraph dependencies, the `omn` console script, pytest, ruff line length 100, hatch wheel limited to `src/oh_my_minicode`.
- `.github/workflows/ci.yml`: Ubuntu, `uv sync --frozen`, ruff, pytest.
- `AGENTS.md`: worktree/branch rules, gates, commit and PR conventions, secret rules.
- `src/oh_my_minicode/cli.py` and `src/oh_my_minicode/agent.py` on `main` define the command contract, the per-session SQLite checkpointer under `<path>/.omn/`, and the backend output redaction.
- Textual 8.2.8: `Tree`, `RichLog`, `TextArea`, workers, `run_test`, `taskkill` behavior. Official docs at `https://textual.textualize.io/` and the 8.2.8 source in the local probe environment.

---

## Implementation Units

### U1. Catalog and transcript persistence

- **Goal:** A tested, Textual-free persistence layer for projects, sessions, extra tokens, and per-session event logs.
- **Requirements:** R1, R2, R3, R5, R6, R15, R16, R17, R18, R24.
- **Dependencies:** None.
- **Files:** `script/__init__.py`, `script/tui/__init__.py`, `script/tui/models.py`, `script/tui/store.py`, `tests/test_tui_store.py`.
- **Approach:**
  - Define `Project`, `Session`, `TuiState`, and `StateLoadResult` as dataclasses. Give every project an opaque UUID at add time and persist it; the resolved absolute path is the duplicate key and display detail, never a filename. Session identity for storage is an opaque UUID, while the exact name is the CLI value.
  - Normalize project paths with `Path.resolve()` and compare with `os.path.normcase` on Windows. Strip matching quotes and expand `~`; do not expand environment variables or create directories. Reject a path that equals, contains, or sits inside the resolved TUI data directory.
  - Validate session names: trim, non-empty, at most 100 characters, no control characters or newlines, case-insensitive uniqueness inside the project.
  - Parse extra tokens as one token per line; drop blank lines; preserve spaces inside a line. The reserved-token validator lives in `models.py`; U2's builder and U5's editor call it.
  - Load `state.json`; missing file returns an empty versioned state. Corrupt JSON returns an error result with the path and a backup suggestion. Unknown version raises a typed error.
  - Save through a temporary file in the same directory plus `os.replace`; on `OSError`, return the error so the UI can show a persistent banner. Create the data root 0700 and files 0600 on POSIX; tighten existing paths at startup.
  - Acquire an exclusive OS lock on `instance.lock` before state load: `fcntl.flock` on POSIX, `msvcrt.locking` on Windows. Keep the handle open for the app lifetime; return a clear "another TUI is running" result when the lock is held. No stale-PID check.
  - Append events to `logs/<project.id>/<session.id>.jsonl` with `run_id`, UTC timestamp, type, channel, text, and exit code. Read only the last N events for display. Keep run reconciliation separate: stream the full file for start and exit event types, then append one synthetic interrupted exit for every unterminated run. Persist the active run IDs in state as a second safety net.
  - Delete only the TUI log directory on removal. Never join a user name into a path.
- **Patterns to follow:** Standard-library only; `Path`, `json`, `dataclasses`, `uuid`, `os.replace`; pytest functions with `tmp_path`.
- **Test scenarios:**
  - Save and load two projects with Unicode names, sessions, extra tokens, collapse state, and last selection; every value survives.
  - Missing state file returns an empty state with no error.
  - Corrupt JSON returns an error and leaves the original bytes untouched; the explicit "start fresh" path renames it once.
  - Unknown schema version raises and does not write.
  - Duplicate project paths with different case or a trailing separator are rejected on Windows; two same-basename projects with different paths are accepted and get distinct project IDs.
  - A project path that is an ancestor or descendant of the TUI data directory is rejected.
  - Session names `default` and `Default` collide; the same name in different projects is allowed.
  - Reserved-token validation rejects `--sess=other`, `--pa=<other>`, `--ta=...`, `--hel`, `-help`, `-h`, and `--`; `--model` and `gpt-5` pass.
  - On POSIX, the data root is 0700 and state/log files are 0600 after create and after a restart.
  - The first instance lock succeeds; a second acquire fails with the "another TUI is running" result and writes no state; after releasing the first, acquire succeeds again.
  - A session name with `/`, `\`, or `..` never appears in a file path; the log path uses the opaque ids.
  - Append three events, read a two-event tail, and get the last two in order; malformed JSONL lines are skipped.
  - A start event without an exit becomes one interrupted exit on load and does not duplicate on a second load, even when the start is older than the display tail and more than N stream events follow it.
  - Project removal deletes the TUI log directory and leaves a sentinel file under `<project>/.omn/` untouched.
  - Atomic save leaves no `.tmp` sibling after success.
- **Verification:** Store tests pass with no Textual import; a temporary state root contains only `state.json` and the expected log tree.

### U2. Command builder and subprocess runner

- **Goal:** Turn a run request into an exact argv and stream its output as typed events, with cancellation that kills the process tree.
- **Requirements:** R8, R9, R11, R12, R14, R15, R19.
- **Dependencies:** U1 for models and validation helpers.
- **Files:** `script/tui/runner.py`, `tests/test_tui_runner.py`.
- **Approach:**
  - `RunRequest` carries the resolved project path, exact session name, task, project extra tokens, and session extra tokens.
  - `build_argv` is pure and returns the list in KTD2 order. Validate reserved tokens and reject a relative path before spawn.
  - `RunEvent` kinds: `started`, `stdout`, `stderr`, `exited`, `cannot_start`, `kill_unconfirmed`. `exited` carries the code; `cannot_start` and `kill_unconfirmed` carry messages. `started` carries the PID and marks the transition out of `starting`.
  - `SubprocessRunner` accepts an injectable argv builder and repo root so tests can run a real Python stub without `omn`. Production uses the `uv run --quiet omn` builder.
  - Spawn with two pipes, two concurrent reader tasks, per-stream incremental UTF-8 decoders, line buffers, and a queue. Flush a final partial line. Normalize CRLF and strip ANSI. Emit lines with their channel.
  - On Windows use `taskkill /PID <pid> /T /F`; on POSIX use a new process group and terminate/kill. Always await the process after the kill attempt. Expose a per-run cleanup result so cancellation can confirm tree death before the app clears the project slot. If death cannot be confirmed, surface `kill_unconfirmed`. Catch spawn `OSError` and emit `cannot_start`.
  - Map exit codes; do not parse output text.
- **Patterns to follow:** `asyncio.create_subprocess_exec`, `asyncio.Queue`, `codecs.getincrementaldecoder`, no shell.
- **Test scenarios:**
  - Exact argv order for a normal request; task with quotes, semicolons, Chinese, and a leading `-` stays one element.
  - Project extras appear before session extras; an empty list adds nothing.
  - Reserved token `--session=x`, `--path`, `--task`, `--help`, `-h`, `--`, `-help`, and the abbreviations `--sess=other`, `--pa=<other>`, `--ta=...`, and `--hel` are rejected; `--model` and `gpt-5` pass.
  - A relative project path is rejected before spawn.
  - A real Python stub writes one stdout line, one stderr line, and exits 0; events carry the correct channel and order per stream.
  - Two real Python stubs run concurrently with different delays; their events, decoders, and exits do not mix, and canceling one leaves the other running.
  - Exit 1 and 2 map to `failed` and `rejected`; an unknown code maps to `failed`.
  - A spawn failure (missing executable) emits `cannot_start`, not a traceback.
  - A canceled sleeping stub is terminated and the runner ends without leaking a task.
  - A stubbed failed `taskkill` reports `kill_unconfirmed` through the cleanup result, and the app keeps a persistent warning.
  - Split UTF-8 bytes across two reads decode to the original text; CRLF becomes one newline; ANSI escapes are removed.
  - A 5,000-character line is split into display chunks without losing or reordering bytes.
- **Verification:** `build_argv` tests need no process. The real stub test leaves no child process. A manual Windows cancel probe kills the `uv` tree.

### U3. App shell, sidebar, filter, and recovery

- **Goal:** Launch a Textual app that loads the catalog, renders the project/session tree, filters it, restores selection, and handles corrupt or unknown state.
- **Requirements:** R3, R4, R7, R16, R18, R21, R22.
- **Dependencies:** U1.
- **Files:** `script/tui/app.py`, `script/tui/widgets.py`, `script/tui/app.tcss`, `tests/test_tui_app.py`.
- **Approach:**
  - `OmnTuiApp` takes an injectable state root, runner, and repo root. Compose a header, a toolbar with Add project, Add session, Edit args, and Delete buttons, a filter `Input`, `SessionTree`, and a right `SessionPane` placeholder. No footer keymap.
  - `SessionTree.rebuild(projects, query, expanded, selected)` clears the tree, adds project nodes with `Text` labels and counts, and adds session leaves. Restore `expand=True` from persisted IDs. `show_root` is set false after construction.
  - Filter on a debounced `Input.Changed`; a project match shows all sessions, a session match shows only those. Keep the selection and the right pane even if the row is hidden; show a "hidden by filter" hint.
  - Validate project paths in a background task (`asyncio.to_thread(Path.is_dir)`), update missing badges, and never block the first paint. A missing path keeps its transcript readable but disables Run.
  - On corrupt state, push a recovery screen with "Start fresh" and "Quit"; "Start fresh" renames the corrupt file first. On unknown version, only Quit and an "open data folder" instruction.
  - Show a non-blocking banner when `OPENCODE_GO_API_KEY` is absent. Check presence only; never read, display, or persist the value.
  - Empty states: no projects, project with no sessions, no selection, no history, no filter match. Each names the next button or action.
- **Patterns to follow:** Textual `App`, `compose`, `Tree`, `Input`, `Button`, `ModalScreen`; `Text` for user data; CSS in `app.tcss`.
- **Test scenarios:**
  - Launch with an empty state root shows the add-project prompt and no right-pane actions.
  - Pre-seed two projects; the tree shows both with correct counts; collapse one and assert the session row is off screen; expand and select.
  - Arrowing to another session opens its pane after the debounce, before Enter; clicking or pressing Enter on a project node only toggles it and does not change the open session.
  - Two same-basename projects show disambiguating parent segments in the tree.
  - Filter by project name shows all its sessions expanded; filter by session name shows only matches; clearing the filter restores the saved collapse state; a no-match query shows the empty result.
  - Filtering preserves the selected session and its pane; clearing the filter restores the row.
  - A session name containing `[` and `]` renders literally and does not raise a markup error.
  - A missing path gets a badge and Run is disabled; restoring the directory re-enables it after selection.
  - At 80x24 the tree, header, log, and composer render without overlapping; the full path truncates; the run and cancel controls stay visible.
  - Corrupt state shows the recovery screen; "Start fresh" preserves the original under a backup name; "Quit" exits without a write.
  - An unknown version shows no "start fresh" action.
  - A missing key shows the banner; the app does not read or display the value.
- **Verification:** Pilot tests at 80x24 and 120x40 show the tree, filter, cursor-open, selection, and recovery flows. No subprocess is spawned.

### U4. Session pane, task input, and run lifecycle

- **Goal:** Select a session, compose a task, run it, watch both channels stream, cancel it, and see a truthful status.
- **Requirements:** R8, R9, R10, R11, R12, R14, R15, R19, R23.
- **Dependencies:** U2, U3.
- **Files:** `script/tui/app.py`, `script/tui/widgets.py`, `script/tui/app.tcss`, `tests/test_tui_app.py`.
- **Approach:**
  - `SessionPane` holds a header (project, session, full path, status), one `RichLog`, a `TaskInput(TextArea)`, and Send and Cancel buttons. There are no custom key bindings.
  - On selection, save the current session's draft, replay the target session's in-memory line buffer (or log tail), restore its draft, and set the header and button states.
  - Start a run only after path, key, task length, and session-running checks. Clear the input on acceptance; on `cannot_start`, restore only the originating session's draft. A session that is already running disables submit and shows "This session is already running"; any attempted submit path repeats the message.
  - Use the persistent run manager from KTD4. Update every session's status label with `node.set_label(Text(...))` for background runs; do not rebuild the tree.
  - Append every event to the per-session buffer and JSONL log unconditionally. Write to the visible `RichLog` only when that session is selected. Style stderr dim and stdout normal. Check `is_vertical_scroll_end` before writing and pass `scroll_end` accordingly. The backend has already redacted its output; do not add a second layer.
  - On a terminal event, write the exit, map the status, and clear the session's run slot. Keep the session blocked while cleanup is still running. Exit 0 with no stdout shows "completed without output"; nonzero exits show the code and the command.
  - Cancel requests termination, awaits the runner's cleanup result, keeps the session blocked until then, and writes a canceled exit. A `kill_unconfirmed` result adds a persistent warning. Quit uses the guarded async action from KTD5 and re-checks each run's terminal state before marking interrupted.
  - On startup, an unterminated run blocks its session with "previous run may still be running" and a "Confirm stopped" action; no new run starts in that session until the user confirms.
  - A failed state write shows a persistent banner; the app does not claim the catalog is saved.
- **Patterns to follow:** Textual workers, `RichLog`, `TextArea`, `Button`, `Tree.set_label`, custom messages or direct async updates on the app loop.
- **Test scenarios:**
  - Submit a task with a fake runner that emits stderr, stdout, and exit 0; the log shows both styles, status becomes succeeded, and the input clears.
  - Exit 1 and 2 show failed and rejected with the code; exit 0 with no stdout shows the warning.
  - A second run in the same session is disabled with "This session is already running"; two sessions in the same project start concurrently.
  - Switching sessions while a fake run streams keeps both buffers and drafts separate and does not cancel either worker.
  - A background session's output is appended to its buffer and JSONL log while another session is selected; its status token updates.
  - Cancel a fake run that blocks on an event; the session stays blocked until the cleanup event, then status becomes canceled and the worker is finished.
  - A stubbed failed cleanup shows the persistent `kill_unconfirmed` warning and does not claim a clean cancel.
  - A spawn failure restores only the originating session's draft and shows cannot_start.
  - A missing key or missing path refuses the run before spawn.
  - A 16,001-character task is rejected before spawn; 16,000 is accepted.
  - The toolbar and composer buttons remain clickable while the task composer has focus.
  - Quit with an active run shows the confirmation; if a fake run finishes while the modal is open, confirming does not overwrite its succeeded status.
  - Restart with a start-only log shows interrupted, blocks the session until the "Confirm stopped" action, and does not auto-run.
- **Verification:** Pilot tests with a fake runner cover success, failure, busy, cancel, and restart. A real-subprocess test covers the runner seam.

### U5. Project and session management dialogs

- **Goal:** Add, edit, and remove projects and sessions without editing JSON by hand.
- **Requirements:** R1, R2, R5, R6, R19, R21.
- **Dependencies:** U1, U2, U3, U4.
- **Files:** `script/tui/screens.py`, `script/tui/app.py`, `script/tui/app.tcss`, `tests/test_tui_screens.py`.
- **Approach:**
  - `AddProjectScreen`: path input, first-session input defaulting to `default`, a static warning that tasks run unsandboxed with the user's permissions and can read inherited environment variables, and a note that the first session may resume backend history the TUI cannot display. Validate on submit; keep the dialog open with an inline error.
  - `AddSessionScreen`: name input and a note that the name is the `--session` value, cannot be renamed, and may resume backend history the TUI cannot display.
  - `EditExtrasScreen`: a `TextArea` with one token per line, current values prefilled, reserved-token validation, and a hint to use `--flag=value` for values that start with `-`.
  - `ConfirmScreen`: names the item and count; for removal, states that TUI transcripts are deleted, `<project>/.omn/` remains, and re-adding the same session name resumes backend history the TUI cannot display.
  - On save, update the in-memory state, write atomically, rebuild the tree, and select the new item. On failure, keep the dialog open and show the error.
  - Block removal of a running session or a project with an active run. Select the next sibling after removal; clear the pane when none remain.
- **Patterns to follow:** `ModalScreen`, `Input`, `TextArea`, `Button`, `Static`; the same validation functions as U1/U2.
- **Test scenarios:**
  - Add a project with a valid absolute path; it appears with the default session selected.
  - A relative, missing, duplicate, or data-directory-containing path keeps the dialog open with a specific error.
  - Add a session with a duplicate name or a newline; it is rejected. A valid Chinese name is accepted, and the reuse warning is visible.
  - Extra tokens with one per line persist; `--session=other` and `--sess=other` are rejected; `--model` and `my model` are accepted as two tokens.
  - Remove a project: the confirmation mentions `<project>/.omn/` and backend history; after confirm, a sentinel under that directory remains and the TUI log is gone.
  - Remove is blocked while a run is active.
  - Removing the last session clears the right pane and shows the empty state.
- **Verification:** Pilot tests complete every dialog by button and with default focus traversal. A sentinel test proves the project directory is untouched.

### U6. Launch, shutdown, docs, and integration

- **Goal:** Make the app launchable, safe to quit, restartable, documented, and green in CI.
- **Requirements:** R13, R16, R18, R20, R24.
- **Dependencies:** U1-U5.
- **Files:** `script/tui/__main__.py`, `script/tui/app.py`, `tests/test_tui_app.py`, `README.md`, `pyproject.toml`, `uv.lock`.
- **Approach:**
  - `__main__.py` acquires the instance lock first; on failure it prints "another TUI is running" and exits without constructing the app or writing state. On success it constructs the app and runs it. `uv run python -m script.tui` is the supported launch.
  - Implement the async quit action from KTD5, plus `on_unmount` fallback. Do not leave workers or children when the app exits.
  - On startup, restore the last selection, replay its tail, reconcile interrupted runs from the full log, block affected sessions until acknowledgement, and never auto-run.
  - Add a Chinese README section: launch command, toolbar and composer buttons, data path, sensitive-plaintext warning, delete behavior, backend requirement, and the single-instance behavior.
  - Add `textual>=8.2.8,<9` to `[project] dependencies` and `pytest-asyncio>=1.5` to `[dependency-groups] dev`; add `pythonpath`, `asyncio_mode`, and the fixture loop scope. Update `uv.lock` with `uv lock`.
  - Keep the app terminal-only. No `textual serve`, no listener, no new TUI console script.
- **Patterns to follow:** `if __name__ == "__main__"` in `__main__.py`; pytest-asyncio; `uv add`/`uv lock`; README in Chinese.
- **Test scenarios:**
  - `python -m script.tui` imports and constructs the app; a Pilot test can start and quit it.
  - Quit with two active fake runs asks once, cancels both, marks both interrupted, and exits.
  - A run that completes while the quit confirmation is open keeps succeeded and is not overwritten with interrupted.
  - Restart with the same state root restores projects, sessions, selection, and the last transcript tail; no run starts.
  - A start-only log whose start is older than the display tail still blocks its session until acknowledgement.
  - A second app launch with the lock held exits with the "another TUI is running" message and leaves state unchanged.
  - `uv sync --frozen` succeeds after the lock update; `uv run ruff check .` and `uv run pytest -q` pass.
  - A hard app unmount cancels workers and awaits cleanup; a manual terminal close is checked for orphans.
  - The app module has no network listener or `serve` mode.
- **Verification:** Full gates plus a manual Windows smoke: add two projects, run one task per project, cancel one, quit, restart, and inspect Task Manager.

---

## Verification Contract

| Check | Command | Applies |
|---|---|---|
| Full test suite | `uv run pytest -q` | All units |
| Targeted store tests | `uv run pytest tests/test_tui_store.py -q` | U1 |
| Targeted runner tests | `uv run pytest tests/test_tui_runner.py -q` | U2 |
| Targeted app tests | `uv run pytest tests/test_tui_app.py -q` | U3, U4, U6 |
| Targeted dialog tests | `uv run pytest tests/test_tui_screens.py -q` | U5 |
| Lint | `uv run ruff check .` | All units |
| Lock consistency | `uv sync --frozen` | Packaging, CI |
| Import smoke | `uv run python -c "import script.tui.app"` | U6 |

Manual Windows smoke before the PR:

1. Run `uv run python -m script.tui` in Windows Terminal at 80x24 and 120x40.
2. Add two projects and one session in each with the toolbar; filter, collapse, switch, and confirm the toolbar and composer buttons work while the task composer has focus.
3. Run a task in each project. Start two sessions in one project concurrently; confirm both stream, and a second run in either session is disabled with "This session is already running."
4. Cancel one run; confirm the session returns to idle only after cleanup and Task Manager shows no `uv`, `omn`, Python, or shell child from it. Start another run, quit, confirm the quit prompt, and check Task Manager again.
5. Restart; confirm the catalog, selection, and transcript tail are back and nothing auto-runs. Launch a second instance while the first is open; confirm it exits with the single-instance message.
6. Remove a project with a sentinel under `<project>/.omn/`; confirm the sentinel survives.
7. Run `uv run ruff check .` and `uv run pytest -q`.

Automated tests use a stub subprocess for speed; this manual smoke is the live `omn` check. CI stays Ubuntu-only.

---

## Definition of Done

Global:

- Every R is implemented or explicitly deferred in Scope Boundaries.
- `uv run ruff check .`, `uv run pytest -q`, and `uv sync --frozen` pass.
- The exact argv test passes, including a task with quotes, semicolons, a leading dash, and Chinese.
- The live Windows run/cancel/orphan smoke passes before the PR.
- No TUI code writes or deletes anything under a managed project; a sentinel test proves it.
- The TUI never reads, displays, or persists the `OPENCODE_GO_API_KEY` value; the environment map is never persisted. The backend owns output redaction, and the unsandboxed warning names inherited-environment exposure.
- No network listener, web serve mode, new TUI console entry point, or imported agent package.
- POSIX data-root and file modes are 0700 and 0600.
- A second TUI instance exits on the instance lock without writing state.
- Background runs persist their output even when another session is selected, and a `kill_unconfirmed` result leaves a warning.
- Abandoned experiment code is removed from the diff before the PR.

Per unit:

| Unit | Done when |
|---|---|
| U1 | Round-trip, duplicate, data-directory containment, corrupt, version, interrupted, full-scan, permissions, tail, and sentinel tests pass. |
| U2 | Exact argv, reserved and abbreviated tokens, two concurrent real stubs, exit mapping, spawn failure, cancel, and kill-unconfirmed tests pass. |
| U3 | Tree, cursor-open, same-basename labels, filter expansion, 80x24, missing path, key banner, empty states, and recovery tests pass. |
| U4 | Success, failure, same-session refusal, same-project concurrency, per-session drafts, background logging, cancel cleanup, quit re-check, restart block, and task-limit tests pass. |
| U5 | Add, edit, remove, duplicate, data-directory, reuse warning, reserved-token, and sentinel dialog tests pass. |
| U6 | Launch, instance lock, quit guard, hard-unmount cleanup, restart block, README, dependency lock, full gates, and the pre-PR Windows smoke pass. |
