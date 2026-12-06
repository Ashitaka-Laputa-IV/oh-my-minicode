# oh-my-minicode

一个使用 deepagents 构建的最小 code-agent。命令名是 `omn`。

## 安装

```bash
uv sync
```

需要设置 OpenCode Go 的 API key：

```powershell
$env:OPENCODE_GO_API_KEY = "..."
```

## 使用

```bash
omn --path "C:\Users\you\repos\other-repo" --session "fix-tests" --task "修一下类型错误"
```

- `--path` 必须是绝对路径，默认当前目录。
- `--task` 是任务，必填。
- `--session` 是会话名，默认 `default`。

每次命令只跑一轮。过程（工具名、参数、结果摘要）写到 stderr，最终回答只写 stdout，所以可以直接把 stdout 交给别的命令。

## TUI

```bash
uv run python -m script.tui
```

左栏按项目分组列出会话；工具栏有 `+ Project`、`+ Session`、`Args`、`Delete`，右侧有 `Send` 和 `Cancel`。v1 不加自定义快捷键，用按钮和 Textual 默认的 Tab/Enter 导航。

界面字体由终端决定。要与效果图一致，可使用 opencode 的 OpenMono，或 Cascadia Mono / JetBrains Mono 这类等宽字体。

TUI 数据放在 `~/.oh-my-minicode/tui/`：`state.json` 和每个会话一个 JSONL 日志。类 Unix 下目录 `0700`、文件 `0600`；一次只允许一个 TUI 实例。删除项目或会话只删 TUI 的元数据和日志，不会动 `<path>/.omn/` 里的后端历史。日志是明文，可能包含工具输出，按敏感文件处理；后端输出的脱敏由 `omn` 负责。

## 退出码

- `0`：正常结束，stdout 有最终回答。
- `1`：已经开始跑，但没跑完（异常、没有最终回答，或 API key 被端点拒绝）。
- `2`：还没开始跑（缺 `--task`、`--path` 不是绝对路径或无效、没有 key）。

命令或工具本身失败不算 CLI 失败，它只是工具结果，agent 可以继续处理。

## 对话历史

对话保存在 `<path>/.omn/<session>.sqlite`。每个 session 使用独立数据库，`.omn/` 里有 `.gitignore`，数据库不会被 git 跟踪。

同一个 `--session` 会接着上次的对话；换一个 `--session` 就是新对话。`AGENTS.md` 会在会话第一次运行时快照，改了文件后要换新 session 才会生效。

同一个 session 不要并发跑多个 `omn`；SQLite 会锁。不同 session 使用不同数据库。失败或中断后，当前任务可能已经写进 session；重试前可以换一个 `--session`。

SQLite 里是明文对话，可能包含工具读到的内容。把 `.omn/` 当敏感目录，不要提交；删除它可以清历史。

## 可追溯记录

默认不启用。加 `--trace` 时，本次运行会用 [Tracekit](https://github.com/Cygnux-Labs/Tracekit) 启动（或复用）本机 dev signer，记录并签名每个工具调用；成功结束后自动执行 `tracekit last -o "<工作区>\.omn\last.tkb"`，把 `.tkb` 和 `trust.json` 写到工作区的 `.omn/`（已被 git 忽略），校验结果打到 stderr。导出失败只警告，不影响任务结果。不加 `--trace` 时不启动 signer，也不产生记录。

```bash
omn --path "C:\Users\you\repos\other-repo" --task "修一下类型错误" --trace
tracekit view --dev  # 查看所有运行

# 需要手动重跑导出时：
tracekit last -o "C:\Users\you\repos\other-repo\.omn\last.tkb"
```

自动导出取最新一条 run；并行跑多个会话时用 `tracekit export --v2 --run <id>` 指定。签名记录本身保存在本机 Tracekit 数据目录（Windows 是 `%LOCALAPPDATA%\tracekit`），不写进工作区。被策略 hold 的调用需要人工批准；一次性 `omn` 不会等待，会以退出码 1 结束。dev signer 与 agent 同用户，能发现记录被改动，但不能防同一用户改写；需要更强保证时把 signer 放到 agent 够不到的地方。

## AGENTS.md

`--path` 下的 `AGENTS.md` 通过 deepagents 的 `MemoryMiddleware` 加载进系统提示词。它被视为该仓库的指令；只在你信任的仓库里运行。

## 安全边界

`execute` 工具直接在你的机器上运行 shell，继承你的环境（包括 API key），没有审批，没有沙箱。提示词会要求 agent 不读取 API key、token、`.env` 和私钥，但这是提示词约束，不是强制隔离。建议在临时 worktree 或 VM 里使用。

## 开发

```bash
uv run ruff check .
uv run pytest -q
uv sync --frozen
```
