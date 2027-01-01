# oh-my-minicode

使用 deepagents 构建的最小 code-agent，命令名 `omn`。支持一次性任务和交互式 REPL。

## 安装

```bash
uv sync
```

默认使用 OpenCode Go，需要设置 API key：

```powershell
$env:OPENCODE_GO_API_KEY = "..."
```

运行时配置只通过环境变量覆盖：

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `OMN_MODEL` | `opencode_go/hy4-flash` | 传给 `ChatLiteLLM(model=...)` 的模型名 |
| `OMN_API_KEY_ENV` | `OPENCODE_GO_API_KEY` | 从这里指定的环境变量读取密钥 |
| `OMN_REQUEST_TIMEOUT` | 未设置 | 传给 `ChatLiteLLM` 的 `request_timeout`，必须为正数 |
| `OMN_RECURSION_LIMIT` | `100` | 运行配置的 `recursion_limit`，必须为正整数 |

`OMN_REQUEST_TIMEOUT` 和 `OMN_RECURSION_LIMIT` 非法时在运行前报错并返回退出码 2；`--help` 不受影响。

## 使用

```bash
omn --path "C:\Users\you\repos\other-repo" --session "fix-tests" --task "修一下类型错误"
omn --path "C:\Users\you\repos\other-repo" --session "fix-tests" -i
```

- `--path`：工作区绝对路径，默认当前目录。
- `--task` 与 `-i` / `--interactive` 二选一；不带 `-i` 时每次只跑一轮。
- `--session`：会话名，默认 `default`。
- `--permission`：`read-only`、`standard`（默认）或 `trusted-auto`。
- `--version`：打印版本号并退出。

REPL 每行输入一个任务，同一个 `--session` 保留上下文；`/help` 查看命令，`/reset` 清空历史，`/exit` 或 `/quit` 退出。一轮中按 Ctrl-C 会中断该轮但保留历史，可继续输入新指令转向；在 `omn>` 提示符按 Ctrl-C 或 Ctrl-D 退出。`-i` 需要 stdin 和 stderr 都是终端。

## 权限与审批

| 模式 | 行为 |
| --- | --- |
| `read-only` | 只允许只读文件工具；`execute`、`write_file`、`edit_file`、`delete` 和 MCP 直接拒绝，不进入审批 |
| `standard` | 默认模式；`execute`、写/改/删和 MCP 执行前等待人工审批 |
| `trusted-auto` | 所有工具调用自动批准，不进入审批 |

`read-only` 只按工具类型限制，没有敏感路径黑白名单。`standard` 下会逐个显示受控工具的参数：输入 `y` 或 `yes` 批准，`n`、`no` 或空输入拒绝，其他文本作为拒绝理由回传给模型。一次暂停有多个动作时逐个问完才恢复；提示时按 Ctrl-C 或 EOF 放弃本次调用（一次性运行退出 1，REPL 回到提示符并保留历史）。非终端环境默认拒绝所有受控调用。审批预览复用 API key 脱敏，但不保证隐藏其他凭据。

## 退出码

- `0`：正常结束并有最终回答；拒绝工具但模型仍给出最终回答也是 0。
- `1`：开始运行但没跑完（异常、没有最终回答、审批中止或中断结构非法等）。
- `2`：还没开始跑（缺 `--task`、`--path` 无效、配置非法或没有 key）。

命令或工具本身失败只是工具结果，不算 CLI 失败。

## 会话历史

对话保存在 `<path>/.omn/` 下，每个 session 独立 SQLite 数据库。文件名格式为 `<安全化会话名>-<8位哈希>.sqlite`，会话名只保留 `[A-Za-z0-9._-]`，哈希取原始会话名 SHA-256 前 8 位；例如 `fix-tests` 对应 `fix-tests-8cee8848.sqlite`。`.omn/.gitignore` 已忽略数据库。

同一个 `--session` 会接着上次的对话；`AGENTS.md` 在会话第一次运行时快照，修改后需换新 session 或 `/reset`。同一 session 不要并发运行；进程在审批暂停中退出后，下次同 session 会把遗留调用标记为未完成并继续，旧动作可能已产生副作用，干净重试请换 `--session`。SQLite 是明文，可能包含工具读到的内容和审批参数，请把 `.omn/` 当敏感目录管理，删除它可以清历史；文件工具会拒绝读写 `.omn/`。

## 仓库配置与工具

- `AGENTS.md`：通过 deepagents 的 `MemoryMiddleware` 加载为仓库指令，只在你信任的仓库里运行。
- `skills/<name>/SKILL.md`：启动时把 `name` 和 `description`（YAML frontmatter）列进提示词，agent 按需用 `read_file` 读取完整内容。`name` 必须与目录名一致，只能用小写字母、数字和连字符；每次运行重新扫描，主 agent 和 general-purpose 子代理共享同一组 skills。
- `.omn/mcp.json`：配置 HTTP MCP server，示例见 [`docs/mcp.example.json`](docs/mcp.example.json)。只支持 `url`（streamable HTTP），不支持 stdio 或 `transport`；工具名加 `<server>_` 前缀；启动时连接发现，任一失败或重名则在任务开始前退出 2；调用串行执行，需要用户输入的请求自动 decline；`read-only` 不连接，`standard` 调用前审批。不要把配置提交到仓库。
- 上下文压缩：接近模型上下文上限时自动摘要旧消息并卸载到 `/conversation_history/`；agent 也可用 `compact_conversation` 工具主动压缩。

## 安全边界

`execute` 直接在你的机器上以你的权限运行 shell，只继承 allowlist 内的变量（`PATH`、`HOME`、`TEMP`、`HTTP_PROXY`、`PIP_INDEX_URL` 等）；API key 不会传入子进程，但带凭据的代理或镜像 URL 会被子进程读到，`SSH_AUTH_SOCK` 不在 allowlist 内。

这不是沙箱：审批通过后 `execute` 可以运行任意命令，文件工具也可以读写工作区内的任意路径（包括 `.env` 和 `.git`，但拒绝 `.omn/`）；`trusted-auto` 相当于预先批准全部调用，`read-only` 也只是工具门禁，不保护敏感文件内容。提示词要求 agent 不读取密钥和 `.env`，但这只是提示词约束。需要更强隔离时使用 VM 或 sandbox backend。

## 开发

```bash
uv sync --frozen
uv run ruff check .
uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing
```

覆盖率下限 90%，配置在 `pyproject.toml`；新增代码要带测试，不要靠降低下限过 CI。贡献流程和发布步骤见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。
