# oh-my-minicode

一个使用 deepagents 构建的最小 code-agent。命令名是 `omn`。

## 安装

```bash
uv sync
```

需要设置 OpenCode Go 的 API key（默认模型用）：

```powershell
$env:OPENCODE_GO_API_KEY = "..."
```

## 模型配置

模型通过 [LiteLLM](https://docs.litellm.ai/) 接入，`OMN_MODEL` 使用它的 `provider/model` 格式。以下环境变量全部可选：

| 变量 | 默认值 | 作用 |
|---|---|---|
| `OMN_MODEL` | `opencode_go/hy4-flash` | LiteLLM 模型名，格式 `provider/model` |
| `OMN_REQUEST_TIMEOUT` | `300` | 请求超时秒数 |

空字符串和全空白按未设置处理。不设置任何变量时，模型、端点、密钥来源和超时都与原来一致。

密钥和端点按 LiteLLM 的 provider 规则读取：

- OpenCode Go 使用 `OPENCODE_GO_API_KEY` 或 `OPENCODE_API_KEY`；端点由 LiteLLM 按模型选择，通常不用设置。
- 其他 provider 使用各自的标准变量，例如 `OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`DEEPSEEK_API_KEY`。
- 需要覆盖 OpenCode Go 端点时设置 `OPENCODE_GO_API_BASE`；其他 provider 用它自己的 base 变量。

例如：

```powershell
$env:OMN_MODEL = "anthropic/claude-sonnet-4-5"
$env:ANTHROPIC_API_KEY = "..."
```

- `OMN_MODEL` 必须带 provider 前缀；不带前缀 LiteLLM 无法路由。
- `opencode_go/...` 模型才会检查 OpenCode 密钥；换 provider 后不要求它。
- `OMN_REQUEST_TIMEOUT` 不是正整数时退出 2，错误发生在 trace、checkpointer 和模型构建之前。
- CLI 的错误输出会用环境里 `*_API_KEY`、`*_TOKEN` 的值做脱敏，避免 provider 把 key 回显到 stderr。
- 自定义端点会收到对应 provider 的 API key；只使用可信的 HTTPS 端点。

## 使用

```bash
omn --path "C:\Users\you\repos\other-repo" --session "fix-tests" --task "修一下类型错误"
```

- `--path` 必须是绝对路径，默认当前目录。
- `--task` 是任务，和 `-i`、`--acp` 三选一。
- `-i` / `--interactive` 进入交互式 REPL。
- `--session` 是会话名，默认 `default`。
- `--yes` 自动批准需要审批的工具调用；只对本次运行有效。

不带 `-i` 时每次命令只跑一轮，过程中可以多次暂停等待审批。过程（工具名、参数、结果摘要）、审批提示和最终回答都直接输出。

## 交互模式

```bash
omn --path "C:\Users\you\repos\other-repo" --session "fix-tests" -i
```

每行输入一个任务，回车执行；同一个 `--session` 会保留上下文。输入 `/help` 查看命令，`/reset` 清空当前会话历史，`/exit` 或 `/quit` 退出。

在一轮执行中按 Ctrl-C 会中断该轮并清空当前会话历史；在 `omn>` 提示符按 Ctrl-C 或 Ctrl-D 退出。`-i` 需要 stdin 和 stderr 都是终端，非终端环境会直接报错。审批提示仍然逐项询问；`--yes` 自动批准。加 `--trace` 时，正常退出 REPL 会导出一次本次会话的记录。

## ACP 编辑器

`--acp` 启动一个基于 stdio 的 ACP server，底层使用官方 `deepagents-acp` 适配器，供 Zed、JetBrains、Neovim 等支持 ACP 的编辑器使用。一个 server 进程只服务一个工作区；启动前设置 `OPENCODE_GO_API_KEY`，并用 `--path` 指定工作区绝对路径。

Zed 的 `settings.json` 示例（按实际路径替换）：

```json
{
  "agent_servers": {
    "omn": {
      "type": "custom",
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "C:\\path\\to\\oh-my-minicode",
        "omn",
        "--acp",
        "--path",
        "C:\\path\\to\\workspace"
      ]
    }
  }
}
```

也可以先安装 `omn`，然后把 `command` 直接设为 `omn`，`args` 只保留 `--acp --path <工作区>`。编辑器传入的 `cwd` 必须等于 `--path`；`additional_directories` 和 ACP 传入的 MCP server 描述符会被忽略，不会连接或写进会话文件。`--yes`、`--trace` 不能与 `--acp` 同用，`--session` 会被忽略。stdout 只输出 ACP 协议，诊断写 stderr。

ACP 模式复用现有工具、shell 策略、文件权限和审批。工作区 `.omn/mcp.json` 里的 HTTP MCP 工具会照常加载；权限卡由 `deepagents-acp` 提供，支持批准和拒绝，也提供适配器自带的 always-allow（按工具或精确命令）。权限卡显示原始工具参数，不走 CLI 的 API key 脱敏或预览截断。

会话 checkpoint 保存在 `<workspace>/.omn/acp.sqlite`，由现有 `.omn/.gitignore` 忽略；`session/load` 在 server 重启后恢复模型上下文并重放对话。文件是明文，可能包含对话、工具参数/输出和思考内容，按敏感目录管理。POSIX 下 `.omn` 收紧到 0700、`acp.sqlite` 为 0600；Windows 继承工作区的 ACL。

已知限制：

- `deepagents-acp` 0.1.0 仍是早期版本；本 PR 验证了 `session/new`、prompt 和 `session/load`，没有真实编辑器冒烟，cancel 也未做专项测试。cancel 只在流式 chunk 之间检查，正在执行的工具或待审批的权限卡不会被立即中断。
- 依赖 elicitation 的 MCP 工具没有接入 ACP 回调；遇到时可能重复提示或卡住，移除该 server 或重启会话。
- `.omn/mcp.json` 在 server 启动时加载；修改后需要重启 server。
- 同一会话内修改 `skills/` 后需要新会话或重启 server 才生效。
- 同一工作区只运行一个 ACP server；Windows 没有跨进程会话锁。
- 不承诺 `session/delete`、fork 或 list；适配器未广告这些能力。
- 权限卡显示原始参数，按敏感信息处理。

ACP 模式退出码：0 正常 EOF，1 运行失败，2 启动前错误（缺 key、路径无效、参数冲突）。

## 工具审批

以下工具在执行前会暂停：

- `execute`
- `write_file`
- `edit_file`
- `delete`

终端里会逐个显示工具名和参数。输入 `y` 或 `yes` 批准；其他输入都算拒绝。`write_file` 和 `edit_file` 显示文件路径和内容预览，`delete` 显示要删的路径。

非终端环境（stdin 不是终端）默认拒绝所有受控调用，并给出启动提示和逐项拒绝记录。加 `--yes` 则全部批准，不读输入。`--yes` 只对本次运行有效。

一次暂停里有多个动作时，逐个问完才恢复；少一个决定就不提交。提示时按 Ctrl-C 或 EOF，会放弃本次调用，不执行受控工具，退出 1。

审批提示会复用现有的 API key 脱敏，但预览可能被截断，控制字符不额外转义，其他凭据也不保证被隐藏。不要把审批提示当成数据防泄漏工具。

## 退出码

- `0`：正常结束，有最终回答。拒绝工具但模型仍给出最终回答时也是 0。
- `1`：已经开始跑，但没跑完（异常、没有最终回答、审批中止或中断结构非法，或 API key 被端点拒绝）。
- `2`：还没开始跑（缺 `--task`、`--path` 不是绝对路径或无效、模型配置非法、没有 key）。

命令或工具本身失败不算 CLI 失败，它只是工具结果，agent 可以继续处理。

## 对话历史

对话保存在 `<path>/.omn/<session>.sqlite`。每个 session 使用独立数据库，`.omn/` 里有 `.gitignore`，数据库不会被 git 跟踪。

同一个 `--session` 会接着上次的对话；换一个 `--session` 就是新对话。`AGENTS.md` 会在会话第一次运行时快照；一次性运行里改了文件要换新 session 才会生效。REPL 里的 `/reset` 会清空当前会话的对话历史，下一轮会重新读取 `AGENTS.md`。

同一个 session 不要并发跑多个 `omn`；SQLite 会锁。不同 session 使用不同数据库。一个打开的审批提示也算正在运行，同 session 再启动会丢弃待审批调用。

如果进程在暂停中退出，下一次同 session 运行会把遗留调用标记为未完成并继续。旧动作可能已经产生部分副作用；想要干净重试，换一个 `--session`。

SQLite 里是明文对话，可能包含工具读到的内容和审批参数。把 `.omn/` 当敏感目录，不要提交；删除它可以清历史。

## 可追溯记录

默认不启用。加 `--trace` 时，本次运行会用 [Tracekit](https://github.com/Cygnux-Labs/Tracekit) 启动（或复用）本机 dev signer，记录并签名每个工具调用；成功结束后自动执行 `tracekit last -o "<工作区>\.omn\last.tkb"`，把 `.tkb` 和 `trust.json` 写到工作区的 `.omn/`（已被 git 忽略），校验结果打到 stderr。导出失败只警告，不影响任务结果。不加 `--trace` 时不启动 signer，也不产生记录。

```bash
omn --path "C:\Users\you\repos\other-repo" --task "修一下类型错误" --trace
tracekit view --dev  # 查看所有运行

# 需要手动重跑导出时：
tracekit last -o "C:\Users\you\repos\other-repo\.omn\last.tkb"
```

自动导出取最新一条 run；并行跑多个会话时用 `tracekit export --v2 --run <id>` 指定。签名记录本身保存在本机 Tracekit 数据目录（Windows 是 `%LOCALAPPDATA%\tracekit`），不写进工作区。被策略 hold 的调用需要人工批准；一次性 `omn` 不会等待，会以退出码 1 结束。dev signer 与 agent 同用户，能发现记录被改动，但不能防同一用户改写；需要更强保证时把 signer 放到 agent 够不到的地方。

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

## Skills

在 `--path` 下建 `skills/<name>/SKILL.md` 就会启用 skills；没有 `skills/` 目录时不加载，也不会出现在提示词里。启动时只把每个 skill 的 `name` 和 `description`（YAML frontmatter）列进系统提示词，agent 判断相关时再用 `read_file` 读完整内容。skill 目录里的脚本和参考文件也按需读取。

```markdown
---
name: release-check
description: 发布前检查版本号、变更日志和测试。用户提到发布或 release 时使用。
---

# Release check

1. 检查版本号。
2. 更新 CHANGELOG。
3. 跑测试。
```

`name` 必须和目录名一致，只能用小写字母、数字和连字符。每次 `omn` 运行都会重新扫描，同一个 session 里新增或修改的 skill 下次运行就生效。主 agent 和 general-purpose 子代理看到同一组 skills，并通过 `/skills/...` 虚拟路径读取。Skills 是仓库提供的指令，和 `AGENTS.md` 一样只在你信任的仓库里运行。

## MCP 工具

在 `--path` 下建 `.omn/mcp.json` 就会加载 MCP server。`omn` 首次运行时会写 `.omn/.gitignore`，但仓库仍可能自带这个文件；不要把配置提交到仓库。示例见 [`docs/mcp.example.json`](docs/mcp.example.json)，复制为 `<path>/.omn/mcp.json` 后按需修改。

- 只支持 `url`（http/https，streamable HTTP）；不支持 stdio 或 `transport` 配置。
- 工具名加 `<server>_` 前缀，例如 `docs_search_docs_by_lang_chain`，避免和内置工具重名。
- 所有 MCP 工具调用前都会暂停审批，和 `execute` 等工具一样；非终端没有 `--yes` 时默认拒绝。
- 启动时连接并发现工具。任一 server 失败或工具重名，`omn` 会在开始任务前退出 2。
- MCP 调用串行执行；需要用户输入的 MCP 请求会自动 decline，调用继续。
- 启动时会连接配置里的 URL；只在你信任的仓库里使用。工具描述会进入模型上下文。

## 上下文压缩

`create_deep_agent` 默认在接近模型上下文上限时自动摘要旧消息，被压缩的历史会卸载到 `/conversation_history/` 后端。agent 另有 `compact_conversation` 工具，可在任务切换或长输出之后主动压缩，不必等到自动阈值；它不会关闭自动摘要。压缩会保留最近的消息，摘要以带 `summarization` 标记的 `HumanMessage` 出现在后续模型调用中。

## 安全边界

`execute` 工具直接在你的机器上运行 shell，只继承 allowlist 内的运行变量（`PATH`、`HOME`、`TEMP`、`HTTP_PROXY`、`PIP_INDEX_URL` 等）；API key 等密钥变量不会传入子进程，但代理或镜像 URL 若带凭据会被子进程读到。`SSH_AUTH_SOCK` 不在 allowlist 内，execute 里的 `git` 不能使用 SSH agent 认证远端。执行前会经过 `ShellPolicyMiddleware`：先按 dcode 的规则拒绝命令替换、重定向、变量展开、后台执行和换行，再检查每个子命令的首 token 是否在固定允许列表里。不在列表的命令一律拒绝，所以 `rm`、`del`、`Remove-Item`、`type`、`printenv`、`set`、`sudo`、磁盘/关机和 shell 嵌套都不可用；删除和读取请用文件工具。拒绝作为 `ToolMessage(status="error")` 返回，agent 可以换一种做法或说明限制。

文件工具另有一层最小的 `FilesystemPermission`：根目录和子目录里的 `.env`/`.env.*`/`.git` 读取会被拒绝，根目录 `.env`/`.git` 的写入和 `delete("/")` 也会被拒绝；`.env.example` 等模板放行。`.env.*` 的写入/删除仍未拦，其他密钥文件仍可能被读取。

审批是执行前的人工复查点；`--yes` 会跳过复查，非终端环境默认拒绝受控工具。提示词会要求 agent 不读取 API key、token、`.env` 和私钥，但这是提示词约束，不是强制隔离。

这不是沙箱：允许列表里的 `python`、`uv`、`node`、`git`、`make` 仍可执行任意代码；嵌套 shell、解释器和脚本可以绕过字符串检查。命令里出现 `.env`、`.pem`、`token.js`、`.git` 等路径时会被拒绝，即使只是搜索或提交信息，这是有意的保守误报。`git push` 只允许显式非 main 分支，裸 push、强推和丢弃修改另有检查。`write_file` 写入的脚本仍可能被 `execute` 运行。规则固定在代码里，没有 CLI 开关。需要更强隔离时，用 VM 或 sandbox backend。

## 开发

```bash
uv run ruff check .
uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing
uv sync --frozen
```

覆盖率下限 90%，配置在 `pyproject.toml`；新增代码自带测试，不要靠降低下限过 CI。
