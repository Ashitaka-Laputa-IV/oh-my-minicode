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

`execute` 工具直接在你的机器上运行 shell，继承你的环境（包括 API key）。执行前会经过 `ShellPolicyMiddleware`：命令名必须在固定的允许列表里，`seatbelt-guard` 负责解析管道、compound command、删除目标、秘密路径和丢弃修改；不在允许列表的命令一律拒绝。`rm -rf build` 这类工作区相对子目录放行；绝对工作区删除会被保守拒绝。Windows 的 `del`、`Remove-Item`、`type` 和 PowerShell 内置命令不在允许列表，请用文件工具的 `delete`/`read_file`。拒绝作为 `ToolMessage(status="error")` 返回，agent 可以换一种做法或说明限制。

文件工具另有一层最小的 `FilesystemPermission`：根目录和子目录里的 `.env`/`.env.*`/`.git` 读取会被拒绝，根目录 `.env`/`.git` 的写入和 `delete("/")` 也会被拒绝；`.env.example` 等模板放行。`.env.*` 的写入/删除仍未拦，其他密钥文件仍可能被读取。

这不是沙箱：允许列表里的 `python`、`uv`、`node` 仍可执行任意代码；嵌套 shell、解释器和脚本可以绕过字符串和 AST 检查。命令文本里出现 `.env`、`.pem`、`token.js`、`.git` 等路径时也会被拒绝，即使只是搜索或提交信息，这是有意的保守误报。`env`/`command`/`nohup`/`time` 这类简单包装由 seatbelt 解析，带选项的包装直接拒绝；`git push` 的 main/强推另有检查。`write_file` 写入的脚本仍可能被 `execute` 运行。规则固定在代码里，没有 CLI 开关。需要更强隔离时，用 VM 或 sandbox backend。

## 开发

```bash
uv run ruff check .
uv run pytest -q
uv sync --frozen
```
