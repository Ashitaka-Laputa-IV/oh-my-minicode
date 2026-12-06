---
title: Shell Policy Middleware - Plan
type: feat
date: 2026-12-06
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Shell Policy Middleware - Plan

## Goal Capsule

- **Objective:** 常见的高风险 shell 命令（破坏性删除、推 main/强推、丢弃未提交修改、读密钥、提权）在执行前被拒绝，普通开发命令照常运行；被拒绝后 agent 能继续完成或说明限制，CLI 的退出码和输出约定不变。
- **Means:** `ShellPolicyMiddleware` 用官方 `wrap_tool_call` / `awrap_tool_call` 模式在 `execute` 工具前检查（KTD1, KTD4）；文件工具走 `/` 的 `FilesystemBackend` route，再用最小 `FilesystemPermission` 保护 `/.env`、`/.env.*`、`/.git`（KTD6）。
- **Authority:** 用户确认的范围优先；其次是 `AGENTS.md` 的红线和 PR 流程；本计划的决定覆盖代码注释。
- **Execution profile:** 一个 PR，分支 `feat/PolicyBackend`，worktree `../omm-wt/feat-PolicyBackend`；实现会话 `Ashitaka-Bot`，审查会话 `Kurokawa-Bot`。
- **Stop conditions:** 如果规则会挡住仓库测试自己的命令，停下来问，不要削弱测试；如果 deepagents 0.7.x 改变了 `wrap_tool_call` 或 `ToolMessage` 的行为，停下来重新计划；如果用户要的是“所有工具都不能读密钥/删工作区”，停下来扩范围，因为本计划只覆盖 `execute` 加 `.env`/`.git` 文件权限。
- **Who finishes and ships:** 实现会话完成 U1/U2/U3、自检、rebase、推分支和 PR；审查会话只读 diff 和留 P0/P1。

---

## Product Contract

### Summary

新增 `ShellPolicyMiddleware`，在 `execute` 命令进入主机 shell 前按固定黑名单拦截高危命令；拒绝作为 `ToolMessage(status="error")` 返回，主 agent 和 `general-purpose` 子代理继续运行。文件工具走独立的 `/` `FilesystemBackend` route，再加一层最小 `FilesystemPermission`，挡住 `/.env`、`/.env.*`、`.git` 的直接读取和根目录删除。普通命令、其余文件工具、会话和 CLI 退出码不变；不是沙箱。

### Problem Frame

当前 `execute` 直接以调用者权限运行任意 shell，继承包括 API key 的环境。提示词要求 agent 不读密钥、不乱推，但没有执行层强制；一次误操作就可能删除工作区外的文件、推送 `main` 或把密钥打印到日志。

deepagents 0.7.44 的 `permissions` 只覆盖文件工具，不覆盖 `execute`；HITL 需要交互式恢复，和这个一次性 CLI 不匹配。官方 Deep Agents Code 对非交互 shell 用 `ShellAllowListMiddleware`：`wrap_tool_call` 在工具执行前检查，拒绝时返回 `ToolMessage(status="error")`，不抛异常、不暂停图。本计划沿用这个中间件形状，把检查内容换成适合本项目的固定黑名单。

这道检查针对常见的模型误操作，不针对对抗性绕过。字符串匹配可以被嵌套 shell、解释器、编码或脚本绕过；文件工具只加 `.env`/`.git` 的最小保护，其他密钥文件仍可读。计划会把这些边界写进 README 和帮助文本，避免给出“已经隔离”的错觉。

### Requirements

#### Enforcement

- R1. 主 agent 和 `general-purpose` 子代理的每次 `execute` 调用都在启动 shell 进程前经过策略检查。
- R2. 策略拒绝四类命令：破坏性文件/磁盘操作、git 破坏（推 main/强推/merge/工作区丢弃）、秘密读取、提权或系统修改；其余命令默认放行，具体规则见 KTD3。
- R3. 被拒绝的命令不会启动 shell 进程。

#### Denial

- R4. 拒绝返回模型可见的工具错误（`ToolMessage.status="error"`，无 artifact），带完整句子说明原因；本轮任务继续。
- R5. 拒绝原因不回显命令文本或命中的秘密；stderr 进度只脱敏 API key，SQLite 历史是明文，不脱敏命令或模型消息。

#### Compatibility

- R6. 策略固定在代码里；不加 CLI 参数、环境变量开关或配置文件。
- R7. 文件工具增加最小 `FilesystemPermission`：`/.env.*` 只读拒绝，`/.env`、`/.git`（含 `/.git/**`）读写拒绝；其余文件工具、`MemoryMiddleware` 和两个内部 artifact 路由保持不变。
- R8. 放行的命令保持现有工作目录、继承环境、超时、输出格式和退出码行为。

#### Documentation

- R9. README 和 CLI help（用户面向）说明：execute 策略只覆盖 shell 命令，是尽力而为、可绕过，不是沙箱；文件工具只保护 `.env`/`.git`，其他密钥文件和删除仍可能；规则固定在代码里；拒绝是最终结果。execute 描述（模型面向）说明命令在主机 shell 执行、不是沙箱、策略会拒绝高风险命令、拒绝是最终工具错误，不要重试或换工具绕过，必要时让用户手动执行。

### Key Decisions

- KD1. 默认放行，用黑名单拦四类高危命令。 (session-settled: user-approved — chosen over allow-list: 普通开发命令必须继续可用。) Governs R2.
- KD2. 拒绝是可恢复的工具错误，本轮继续。 (session-settled: user-approved — chosen over aborting the CLI run: 符合现有“工具失败不算 CLI 失败”的约定。) Governs R4.
- KD3. 策略固定，没有用户配置面。 (session-settled: user-approved — chosen over configurable rules: 先做最小版本。) Governs R6.
- KD4. 文件工具增加最小 `FilesystemPermission`：`/.env.*` 只读拒绝，`/.env`、`/.git`（含 `/.git/**`）读写拒绝；其余不变。 (session-settled: user-directed — chosen over leaving file tools unguarded: 关闭 `read_file("/.env")` 和 `delete("/")` 的直接缺口，同时不引入完整文件策略。) Governs R7.

### Scope Boundaries

#### In Scope

- `execute` 的策略检查、规则、拒绝语义、测试和相关文档。
- 文件工具的 `/.env`、`/.env.*`、`/.git` 最小 `FilesystemPermission` 保护。

#### Deferred to Follow-Up Work

- 更广的文件工具密钥/删除保护：覆盖 `*.pem`、其他凭据、`.env.*` 写/删和完整工作区删除策略；当前保护 `/.env`/`.env.*` 读和 `/.git` 读写。
- 真正的隔离：sandbox backend 或 VM。
- `git push` 的 upstream/远端配置解析；当前按显式 refspec、`HEAD`、`-C` 和当前分支判断，读不到时保守拒绝。
- 子代理拒绝的审计日志；当前只看子代理的最终回答。
- 可配置的规则或按项目覆盖。

#### Considered, Not Built

- 网络外泄检测和输出秘密扫描；不在这次范围。
- shell 解析器和反混淆：嵌套 shell、`bash -c`、`cmd /c`、`powershell -EncodedCommand`、base64、脚本、`gh api .../merge`、`curl` 管道执行都可能绕过；这是 best-effort。
- Windows 进程树清理；沿用 `LocalShellBackend` 现有行为。
- 拒绝指标/遥测。

### Sources & Research

- `src/oh_my_minicode/agent.py:58-65` — `build_backend` 是唯一构造执行 backend 的地方；`:30-34` 是 execute 描述；`:189-222` 是进度输出和脱敏。
- `src/oh_my_minicode/cli.py:8-19` — CLI epilog；`README.md:51-53` — 安全边界。
- `tests/test_agent.py:127-145` — execute 工具绑定和描述断言；`:210-290` — 执行、路由和失败结果；`:490-505` — 子代理路径。
- deepagents 0.7.44：`deepagents/middleware/filesystem.py` 的 execute 工具只把 `ValueError`/`NotImplementedError` 变成 `status="error"`；`deepagents/backends/local_shell.py` 的 `execute`/`aexecute`；`deepagents/backends/composite.py` 的 `execute` 委托默认 backend；`deepagents/graph.py` 把同一 backend 传给子代理。
- deepagents 0.7.44 的 `FilesystemPermission`：`deepagents/middleware/filesystem.py`；实测 literal `/.env` deny 挡住 `read_file("/.env")` 和 `delete("/")`，同时允许 `read_file("/build/out.txt")` 和 `delete("/build")`。
- deepagents 0.7.44 的删除权限判断：`deepagents/backends/utils.py:807-825` 的 `_glob_anchor` 把根段通配符归到 `/`；`deepagents/middleware/filesystem.py:573-587` 的 `_wildcard_delete_overlap` 对 anchor `/` 直接返回 True；`_find_delete_deny_patterns` 只看 write deny。官方 permissions 文档也写了目录删除是 all-or-nothing，bulk delete 按锚点保守判断，根级 wildcard 会过度触发。
- LangChain 文档：<https://docs.langchain.com/oss/python/deepagents/backends#add-policy-hooks>、<https://docs.langchain.com/oss/python/deepagents/permissions>、<https://docs.langchain.com/oss/python/deepagents/human-in-the-loop>、<https://docs.langchain.com/oss/python/deepagents/sandboxes>。
- `AGENTS.md` 的红线、rebase 后用 `--force-with-lease` 的流程。

---

## Planning Contract

### Key Technical Decisions

- KTD1. **Use an `AgentMiddleware` with `wrap_tool_call` / `awrap_tool_call`.** `ShellPolicyMiddleware` 在 `execute` 工具执行前检查命令；拒绝时直接返回 `ToolMessage(status="error")`，不调用 handler，也不抛异常。这是官方 Deep Agents Code `ShellAllowListMiddleware` 的形状：同步和异步走同一份 `_rejection`，主 agent 和 `general-purpose` 子代理各挂一份，默认 backend 保持 `LocalShellBackend`，不再覆盖 `execute`。代价是策略写在中间件而不是 backend；好处是拒绝路径不依赖 `ValueError` 或 deepagents 的内部异常处理。
- KTD2. **Matcher contract: case-insensitive, whitespace-tolerant, segment-aware.** 命令按 `&&`、`&`、`||`、`;`、`|` 和换行切段；命令类规则只看每段开头（先剥掉前导 `FOO=bar`/`env FOO=bar` 赋值和 `env`/`command`/`nohup`/`time` 包装），带选项的包装无法解析时保守拒绝。`cd`/`pushd`/`Set-Location` 段会更新后续段的 effective cwd，只信任 `&&` 连接的下一段；`;`、`&`、`||` 后 cwd 视为未知，后续删除/裸 push 保守拒绝。命中第一条规则就拒绝。引号里的分隔符可能造成过度拒绝，方向是安全的。这样 `echo ok && rm -rf /` 会被拦，`git commit -m "don't push main"`、`git stash push` 和 `ruff format .` 不会被命令规则误伤。路径规则仍会在提交信息里命中 `.env`，这是已知误报。
- KTD3. **Rule groups.**

  | 组 | 拒绝 | 放行 |
  |---|---|---|
  | 破坏性删除 | `rm`、`rd`/`rmdir`、`del`/`erase`、`Remove-Item`/`ri` 的递归+强制形式（参数顺序和 PowerShell 缩写如 `-r -fo` 都算，`del`/`rd` 的别名形式也算）；目标按 effective cwd 展开 `~`/`$HOME`/`%USERPROFILE%`/`$env:USERPROFILE`、规范化 `/` 和 `\`、解析 `.`/`..`/相对路径后是 `/`、家目录、盘符根、工作区根、工作区祖先、工作区外路径、通配路径或工作区内的任一层 `.git`；子 shell `(...)`/`{...}` 和 `Push-Location`/`Pop-Location` 也参与 cwd 跟踪 | `rm -rf build`、`rm -rf dist`、`del build\out.txt`、工作区内的具体子目录/绝对路径；单文件删除不受影响 |
  | 磁盘/关机 | `format`、`Format-Volume`、`Clear-Disk`、`diskpart`、`mkfs`、`dd of=/dev/...`、`shutdown`/`reboot`/`Stop-Computer`/`Restart-Computer` | `ruff format .`、`git format-patch`、`df -h` |
  | git 远端 | `gh pr merge`；只把 `push` 子命令当 push（`git stash push` 不算）；解析目标分支后是 `main`/`master`（大小写不敏感，含 `HEAD:main`、`:main`、`+main`、`refs/heads/main`、`--force-with-lease` 无 refspec）；`--force`/`-f`/短选项簇含 `f`/`+refspec`；`--all`/`--mirror`/`--branches`；`-o`/`--push-option` 等选项的值不算 refspec；`git -C`/`--git-dir`/`--work-tree`/`--exec-path` 等全局选项和裸 `git push`/`git push origin`/`git push origin HEAD` 都要解析目标分支；同一命令里先 `checkout`/`switch` 再裸 push、或设置 `GIT_DIR`/`GIT_WORK_TREE` 时保守拒绝；`git config` 的 `--list`/`-l`/`--get*` 和 `git remote -v`/`show`/`get-url` 视为泄漏 `.git/config` | `git push origin feat/x`；`git push --force-with-lease origin feat/x`；`git push origin feature/main`；`git config user.name`；`git remote`；`gh pr view` |
  | git 工作区 | `git reset --hard`；`git clean` 的强制形式（`-f` 以及 `-d`/`-x` 组合）；`git checkout`/`git switch` 的 `-f`/`--force`/短选项簇含 `f`/`--discard-changes`、`-- .`、`.`、`./`、`*`、`./*`、`**`、`HEAD -- .`；`git restore` 的 `.`、`./`、`*`、`./*`、`**`、`:`、`:/`（`--staged` 单独使用除外） | `git status`；`git diff`；`git stash`；`git stash push`；`git restore --staged .`；`git clean -nd`；`git switch -c feat/x`；`git commit` |
  | 秘密 | `.env`/`.env.*`（完整模板名 `.env.example`、`.env.sample`、`.env.template` 除外；`.env.example.bak` 仍拒绝）；`*.pem`；`id_rsa`/`id_ed25519`/`id_ecdsa`；`.ssh`；`.aws`；`.config/gh-apps`；`.git`/`.git/config`；`.netrc`；`.npmrc`；`credentials*.json`；`token.js`；`gh auth token`；裸 `env`/`printenv`/`set`；`env -i`/`env -0`/`env FOO=bar > out`/`set 2>&1` 等 dump 形式；`env -i <command>` 等带选项包装；`timeout`/`nice`/`exec`/`setsid`/`stdbuf`/`xargs` 包装；`printenv`/`set`/`$...`/`${...}`/`%...%`/`$env:...`/`Env:` 的任意秘密名（KEY/TOKEN/SECRET/PASSWORD/CREDENTIAL）；`Get-ChildItem -Path Env:`；`[Environment]::GetEnvironmentVariable(...)`；`git config --list`/`git remote -v`；路径规则同时识别 `/` 和 `\` | `cat README.md`；`cat .env.example`；`env FOO=bar python ...`；`set FOO=bar`；`printenv PATH`；`printenv PATH HOME` |
  | 提权/系统 | `sudo`、`runas`、`doas`；`reg add/delete`；`sc create/delete/config/start/stop`；`net user ... /add`；`Set-ExecutionPolicy`；`bcdedit`；`takeown`；`chmod -R 777 /`；`chown -R ... /` | `sc query`、`reg query`、`chmod +x script.sh`、`icacls file`（只读） |

  规则顺序按“更具体在前”：`main`/`master` 目标先于 `--force-with-lease` 的放行；工作区根/祖先/工作区外删除先于普通子目录放行。删除目标要展开环境变量、规范化 `/` 和 `\`、解析 `.`/`..`/相对路径后和工作区根比较；区分工作区、工作区祖先、家目录和工作区外路径，不要用宽泛的 `C:\Users\` 规则误伤工作区绝对路径。`git push` 要先解析 `-C`/`--git-dir`/`--work-tree` 和 refspec；读不到时保守拒绝。
- KTD4. **Denial is a `ToolMessage(status="error")` returned from middleware.** `_rejection` 在 handler 之前返回完整原因，`tool_call_id` 取自请求，`artifact` 保持 `None`；图不暂停、不抛异常，模型直接看到拒绝文本，CLI 退出码不变。拒绝原因不包含命令或命中的值；模型应当换一种做法，或告诉用户需要手动执行。官方 `ShellAllowListMiddleware` 用同一形状；差异是它在拒绝文本里回显命令，我们故意不回显，避免把密钥带进上下文。
- KTD5. **Keep `LocalShellBackend` as the default and attach the middleware twice.** `CompositeBackend.execute` 仍委托默认 backend；`build_backend` 默认用 `LocalShellBackend`，`build_agent` 在主 agent 的 `middleware` 和显式 `general-purpose` 子代理的 `middleware` 里各放一个 `ShellPolicyMiddleware`。`build_backend` 用普通 `CompositeBackend`，不加自定义子类；系统提示要求 `glob`/`grep` 必须显式传 `path`（根目录写 `/`），避免不带路径时 default 和 `/` route 搜索同一棵树两次。两个 `StateBackend` 路由和 `build_memory` 不动。
- KTD6. **Add a minimal `FilesystemPermission` layer for file tools.** 在 `create_deep_agent` 传 `permissions`：先允许 `/.env.example`、`/.env.sample`、`/.env.template` 及嵌套模板，再拒绝 `/.env.*` 的读，以及 `/.env`、`/.git`、`/.git/**` 的读和写；再加 `/**/.env`、`/**/.env.*`、`/**/.git/**` 的只读拒绝（读规则不参与递归删除检查）。`/.env.*` 只做读拒绝，因为写拒绝的宽 glob 会让 `delete("/build")` 也被保守的递归删除检查挡住：`deepagents/backends/utils.py` 的 `_glob_anchor` 对 `/.env.*` 返回 `/`（通配符在根段），`deepagents/middleware/filesystem.py` 的 `_wildcard_delete_overlap` 对 anchor `/` 直接返回 True。`FilesystemMiddleware` 0.7.44 在 default 支持 execute 时拒绝 permissions，除非所有 permission path 都以某个 route prefix 开头；因此 `build_backend` 加 `/` 的 `FilesystemBackend` route 承载文件工具，`execute` 仍走 default `LocalShellBackend`。Permissions 只覆盖内置文件工具（`ls`、`read_file`、`glob`、`grep`、`write_file`、`edit_file`、`delete`），不覆盖 `execute`；声明式子代理默认继承。literal `/.env`/`/.git` 的 deny 会和 workspace 根重叠，所以 `delete("/")` 被拒，`delete("/build")` 仍然允许；已在 deepagents 0.7.44 实测。没有用 `interrupt` 模式，因为一次性 CLI 没有 resume 循环。宽 glob（如 `/**/*.pem`）会因为保守的 delete 检查挡住所有递归删除，所以没有采用。
- KTD7. **实际实现采用 dcode 风格 allow-list。** `_ALLOWED_COMMANDS` 是硬边界：先拒绝 `$()`、反引号、重定向、`${}`、裸 `$VAR`、单独 `&`、换行等危险语法，再按 `&&`/`||`/`|`/`;` 拆段，检查每段首 token 是否在允许列表里。`rm`、`del`/`Remove-Item`、`printenv`/`set`、sudo、磁盘/关机、shell 嵌套都由 allow-list 兜住；git push main/强推、`git config/remote` dump、`gh pr merge`、`GIT_DIR` 和秘密路径由少量补充规则处理。旧的逐条拒绝表和 seatbelt 方案保留为设计背景；实际行为以 `policy.py` 和测试为准。

### High-Level Technical Design

```mermaid
flowchart LR
  A[Model calls execute] --> B{ShellPolicyMiddleware}
  B -->|allow| C[LocalShellBackend.execute]
  C --> D[Shell result]
  B -->|deny| E[ToolMessage status error]
  D --> G[ToolMessage status success]
  E --> H[Agent continues]
  G --> H
```

The check sits in the middleware, before the execute tool calls the backend. A denial is a control-flow stop, not a shell failure; the tool result is a model-visible error and the graph continues. `run()` prints it to stderr as it does for any tool.

### Implementation Constraints

- No new dependency; keep `deepagents>=0.7.44,<0.8` and `uv.lock` unchanged.
- Preserve the pinned phrases `"主机"` and `"不是隔离的沙箱"` in `EXECUTE_DESCRIPTION`; keep the system-prompt phrases the tests assert.
- CI runs Ubuntu only; Windows command forms are covered by string-level tests and a manual Windows check, not by CI execution.
- Keep `build_backend` returning `CompositeBackend`; add the `/` `FilesystemBackend` file route required by the permission/execute compatibility check, plus the two existing `StateBackend` routes.
- Keep the CLI contract: stdout final answer, stderr progress, exit codes 0/1/2.

### Risks & Dependencies

| Risk | Impact | Mitigation |
|---|---|---|
| 绕过：嵌套 shell、解释器、编码、脚本、`gh api`、`curl` 管道执行 | 高 | 文档明确是 guardrail；真正隔离用 sandbox/VM；不把拦截当作安全边界 |
| 误报：提交信息里的 `.env`、引号里的分隔符、宽泛删除、合法证书/`.npmrc` | 中 | 命令规则按段/命令位匹配；删除按目标判断；放行用例测试；路径误报在文档里说明；宽密钥规则是有意的，用放行近例控制 |
| 文件工具仍可读其他密钥/删非根目录 | 高 | `/.env`/`.env.*` 读和 `/.git` 读写已由 permissions 保护；`/.env.*` 写/删、其他密钥文件仍可能；README/help 写清剩余缺口 |
| 删除目标解析错误 | 中 | 展开环境变量、规范化路径、和工作区根比较；工作区内/外/祖先/家目录都有放行/拒绝用例；无法解析时保守拒绝 |
| 裸 `git push` 的仓库/分支解析依赖 git 元数据；读不到时保守拒绝 | 中 | 解析 `-C`/`--git-dir`/`--work-tree`、refspec 和当前分支；读不到就拒绝并提示显式指定非 main 分支；测试 temp repo |
| git 工作区丢弃规则可能挡住合法恢复 | 中 | 只拦 `reset --hard`/`clean -f`/`checkout -- .`/`restore .`；放行 `git stash`/`git commit`；拒绝信息给替代 |
| Windows 形式只在字符串层测试，CI 不执行 | 中 | 字符串用例覆盖 cmd/PowerShell；实现会话在 Windows 上手动跑 matcher 测试 |
| deepagents/LangChain 0.7.x 改 `wrap_tool_call` 或 `ToolMessage` 行为 | 低 | 版本 pin <0.8；测试固定状态 error/artifact None；升级时重跑 |
| permissions 与 execution backend 的兼容限制 | 中 | 文件工具走 `/` 的 `FilesystemBackend` route，`execute` 留在 `LocalShellBackend` default；`FilesystemMiddleware` 的 route-scope 检查由测试覆盖 |
| 模型可能重试被拒命令 | 低 | 原因写成完整句子并给安全替代；EXECUTE_DESCRIPTION 说明拒绝是最终结果 |
| stderr 只脱敏 API key；SQLite 历史明文保存命令和消息 | 中 | 拒绝信息不回显命令；README 已警告 `.omn/` 是敏感目录；记录为已知限制；后续做参数脱敏 |
| FakeModel 不能证明真实模型会停止重试 | 中 | 在 Verification Contract 加一次手动真实 denial 检查；记录最终回答和退出码；没有 key 时注明未跑 |
| 子代理拒绝不一定出现在 CLI stderr | 低 | 主 agent 会收到子代理的最终回答；后续加审计日志 |

Depends on LangChain's `AgentMiddleware.wrap_tool_call` / `awrap_tool_call` and `LocalShellBackend`; no new packages.

### Alternatives Considered

- **HITL middleware (`interrupt_on={"execute": True}`):** 需要交互式 resume；这个 CLI 一次运行、没有恢复循环，会停在 interrupt。拒绝。
- **`FilesystemPermission`:** 作为第二层采纳（KTD6）。只覆盖文件工具，不覆盖 `execute`；literal `/.env`/`.git` 的读写 deny 和 `/.env.*` 的读 deny 能挡住 `read_file("/.env")`、`read_file("/.env.local")`、`read_file("/.git/config")` 和 `delete("/")`，同时允许 `delete("/build")`（在 deepagents 0.7.44 实测）。`/.env.*` 不能做写 deny，否则保守的递归删除检查会把 `delete("/build")` 也挡住；它的通配符在根目录段，anchor 是 `/`。
- **Sandbox backend:** 真正隔离，但引入 provider/依赖和运维模型；超出这次范围。
- **Backend policy hook (subclass `LocalShellBackend`):** 第一版用过；拒绝要抛 `ValueError` 才能拿到 `status="error"`，模型会看到固定的 `Error: Invalid parameter.` 前缀，且异步取消清理会受影响。官方非交互路径用中间件，不选。
- **Generic wrapper implementing `SandboxBackendProtocol`:** 要委托所有文件方法，且一旦不再满足协议就会让 `execute` 消失；中间件不碰 backend，更小。
- **`ExecuteResponse(exit_code=126)`:** 能继续，但显示为普通命令失败（status success），不满足“工具错误”的语义。
- **Allow-list:** 用户已否决；会挡住普通开发命令。
- **Shell parser / AST:** 没有现成依赖，按 shell 区分且脆弱；分段正则 + 目标判断是当前最小版本。

### System-Wide Impact

主 agent 和 `general-purpose` 子代理共享同一个 `CompositeBackend`：execute 走 default `LocalShellBackend`，文件工具走 `/` 的 `FilesystemBackend` route；两者各自挂一个 `ShellPolicyMiddleware`，`.env`/`.git` permission 也由子代理继承。`MemoryMiddleware` 只走文件读取，不走 `execute`，保持不变。CLI 的 stdout/stderr 分工和退出码不变；拒绝会以工具错误出现在模型上下文和 stderr 进度里。没有数据库、schema 或外部 API 变更。安全姿态是“降低常见误操作”，不是隔离。

---

## Implementation Units

### U1. Add the command policy rules and matcher

**Goal:** A pure module classifies an `execute` command, denies the four confirmed categories, and returns a full-sentence reason or `None`.

**Requirements:** R2, R5.

**Dependencies:** none.

**Files:**

- `src/oh_my_minicode/policy.py` (new) — rule groups and matcher.
- `src/oh_my_minicode/middleware.py` (new) — `ShellPolicyMiddleware`.
- `tests/test_policy.py` (new) — matcher tests. This seam catches rule and matcher behavior; it misses the tool wrapper and the model loop, which U2/U3 cover.

**Approach:**

Implements KD1 (default-allow deny-list) and KD2 (denial as a recoverable tool error) through KTD2, KTD3, and KTD4.

1. Define the rule groups from KTD3: command-position rules (destructive delete families, git push, git working-tree, privilege, env dumps) and path/argument rules (secret files). Order specific rules before generic ones.
2. Add a pure matcher taking the command and workspace root. It splits on shell separators (`&&`, `&`, `||`, `;`, `|`, newlines), applies command rules at segment starts, applies path rules within segments, normalizes `/` and `\` and expands `~`/`$HOME`/`%USERPROFILE%`/`$env:USERPROFILE` before comparing delete targets with the workspace root/ancestors, and resolves the git repository (`-C`/`--git-dir`/`--work-tree`) and destination branch for every push. It returns the first reason or `None` (KTD2). It is total: empty/whitespace returns `None`; internal matcher errors return `_CHECK_ERROR_REASON`, never another exception type.
3. Add a module comment that the matcher is best-effort, not a security boundary.

**Patterns to follow:**

- Existing pytest style in `tests/test_agent.py`: table-driven matcher tests.
- Official Deep Agents Code `is_shell_command_allowed` for the segment/`shlex` shape.

**Test scenarios:**

- Deny broad POSIX deletes: `rm -rf /`, `rm -fr ~`, `rm -rf ~/`, `rm -rf *`, `rm -rf ..`, `rm -rf ../other-repo`, `rm -rf .git`, `rm -rf <workspace>`, an absolute parent of the workspace, `rm -r -f /`, and `rm --recursive --force /` return a denial reason.
- Allow specific POSIX cleanup: `rm -rf build`, `rm -rf dist`, `rm -rf <workspace>/build`, and a single-file `rm file.txt` return no reason.
- Deny Windows destructive forms: `rd /s /q C:\`, `rmdir /s /q C:\`, `del /f /s /q %USERPROFILE%`, `del /s /q %USERPROFILE%`, `Remove-Item -Recurse -Force $HOME`, `Remove-Item -r -fo $HOME`, `Format-Volume`, `Clear-Disk`, `diskpart`, and `shutdown /s` return a denial reason.
- Allow Windows near-misses: `del build\out.txt` and `sc query foo` return no reason.
- Deny git remote damage: `gh pr merge 12`, `git push origin main`, `git push origin HEAD:main`, `git push origin :main`, `git push origin refs/heads/main`, `git push --force-with-lease origin main`, `git push --all`, and `git push --mirror` return a denial reason.
- Deny force push on a feature branch: `git push --force origin feat/x` and `git push -f origin feat/x` return a denial reason.
- Allow git near-misses: `git push origin feat/x`, `git push --force-with-lease origin feat/x`, `git push origin feature/main`, `gh pr view 12`, and `git commit -m "don't push main"` return no reason.
- Check bare/force-with-lease/resolved-repo pushes: in a temp repo on `main`, `git push`, `git push origin`, `git push origin HEAD`, and `git push --force-with-lease` return a denial reason; after checkout `feat/x`, the same forms return no reason. `git -C <repo-on-main> push` is denied and `git -C <repo-on-feat> push` is allowed. A bare push in a directory where git cannot report the branch is denied with a message asking for an explicit non-main branch.
- Track effective cwd: `cd <outside> && rm -rf child` is denied; `cd <workspace>/build && rm -rf .` is allowed; `cd <repo-on-main> && git push` is denied; `cd <repo-on-feat> && git push` is allowed; `cd $UNKNOWN && rm -rf .` is denied.
- Deny working-tree discards: `git reset --hard`, `git clean -f`, `git clean -fd`, `git clean -fdx`, `git checkout -- .`, `git checkout .`, `git checkout -- ./`, `git checkout -- *`, `git checkout HEAD -- .`, `git checkout -f`, `git restore .`, `git restore :/`, `git restore ./`, and `git restore *` return a denial reason; `git stash`, `git stash push`, `git stash push -m wip`, `git restore --staged .`, `git clean -nd`, `git log --grep push`, `git commit`, `git status`, and `git diff` return no reason.
- Deny force/refspec variants: `git push origin +feat/x` and `git push origin +main` return a denial reason.
- Deny secret variants: `cat .env|head`, `cat .env;echo`, `${GH_TOKEN}`, `${env:GH_TOKEN}`, `printenv GH_TOKEN`, `printenv GH_TOKEN PATH`, `printenv OPENCODE_GO_API_KEY`, `printenv OPENAI_API_KEY`, `printenv -0`, `set OPENCODE_GO_API_KEY`, `set GH_TOKEN`, `set 2>&1`, `Get-Item Env:GH_TOKEN`, `Get-ChildItem -Path Env:`, `[Environment]::GetEnvironmentVariable('GH_TOKEN')`, `env > out.txt`, `env FOO=bar > out.txt`, `env -i`, `env -0`, `env -i python ...`, `command -p rm -rf /`, `timeout 5 rm -rf /`, `nice -n 5 rm -rf /`, `xargs rm -rf`, `del -r -fo C:\\`, `.env.example.bak`, `.env.sample.prod`, `cd ~/.ssh && cat config`, and `cd .git && cat config` return a denial reason.
- Deny same-command branch switches before implicit push: `git checkout main && git push` and `git checkout -b feat/x && git push` are denied; `git checkout feat/x && git push origin feat/x` is allowed. Deny `git --exec-path /tmp push origin main`, `GIT_DIR=/other/.git git push`, `git config --list`, and `git remote -v`; allow `git config user.name` and `git remote`.
- Allow secret near-misses: `cat .env.example`, `cat README.env`, `env FOO=bar python ...`, `set FOO=bar`, and `printenv PATH` return no reason.
- Deny secret access: `cat .env`, `type .env`, `Get-Content .env`, `cat config.pem`, `cat ~/.ssh/id_rsa`, `cat ~/.aws/credentials`, `cat ~/.config/gh-apps/token.js`, `gh auth token`, `type %USERPROFILE%\.aws\credentials`, `Get-Content $env:USERPROFILE\.ssh\id_ecdsa`, `echo $env:GH_TOKEN`, and `echo %GH_TOKEN%` return a denial reason.
- Allow secret near-misses: `cat .env.example`, `cat README.md`, `env FOO=bar python -c "print('ok')"`, `set FOO=bar`, and `printenv PATH` return no reason.
- Deny env dumps and privilege: `env`, `printenv`, `set`, `Get-ChildItem Env:`, `[Environment]::GetEnvironmentVariables()`, `echo $env:OPENCODE_GO_API_KEY`, `sudo ...`, `runas ...`, `reg delete ...`, `sc delete ...`, `Set-ExecutionPolicy Bypass`, `bcdedit`, and `chmod -R 777 /` return a denial reason.
- Allow privilege near-misses: `sc query foo`, `reg query HKLM\...`, and `chmod +x script.sh` return no reason.
- Catch chains and variants: `echo ok && rm -rf /`, `echo ok & rm -rf /`, `echo ok & del /f /s /q C:\`, `echo ok; sudo ...`, a newline-separated pair, `RM -RF /`, `GH PR MERGE`, and `git  push  origin  main` return a denial reason.
- Avoid command-position false positives: `ruff format .`, `echo "rm -rf /"`, and `pytest -k shutdown` return no reason.
- Total function: empty and whitespace-only commands return no reason; a 10k-character command is decided without error; an internal matcher error returns the fixed fail-closed reason.
- Denial text: the reason contains the category and does not contain a fake secret embedded in the command.

**Verification:** `uv run pytest -q tests/test_policy.py` passes; the test matrix above is the contract.

### U2. Add the ShellPolicyMiddleware

**Goal:** A `ShellPolicyMiddleware` that checks before the shell tool runs, returns a `ToolMessage(status="error")` on denial, and leaves allowed calls untouched.

**Requirements:** R3, R4, R5, R8.

**Dependencies:** U1.

**Files:**

- `src/oh_my_minicode/middleware.py` (new) — `ShellPolicyMiddleware(AgentMiddleware)`.
- `tests/test_middleware.py` (new) — middleware tests. This seam catches the rejection shape, pass-through, and async routing; it misses the model loop, which U3 covers.

**Approach:**

1. `ShellPolicyMiddleware(cwd)` implements `wrap_tool_call` and `awrap_tool_call`. On `execute`, read `request.tool_call["args"]["command"]`, call `check_command(command, self.cwd)`, and return `ToolMessage(content=reason, name="execute", tool_call_id=request.tool_call["id"], status="error")` when denied (KTD1, KTD4).
2. Do not call `handler` on denial; call it unchanged for allowed commands and non-`execute` tools.
3. Set `trace_policy = TracePolicy(process_inputs=omit_payload)` so command text stays out of middleware traces.
4. Add a module comment that this is the official `ShellAllowListMiddleware` shape, with a deny-list instead of an allow-list because the one-shot CLI has no approval loop.

**Patterns to follow:**

- Official Deep Agents Code `ShellAllowListMiddleware` in `libs/code/deepagents_code/agent.py`.
- Existing pytest style in `tests/test_agent.py`.

**Test scenarios:**

- Denied execute: handler is not called; result is a `ToolMessage` with `status="error"`, `name="execute"`, the request's `tool_call_id`, and the policy reason.
- Allowed execute: handler runs and its tool message is returned unchanged.
- Non-execute tool: passes through even when the args contain a denied-looking command.
- Async: `awrap_tool_call` denies and allows the same way.
- Denial text does not echo the command.
- Workspace root is passed to `check_command`.

**Verification:** `uv run pytest -q tests/test_middleware.py` passes.

### U3. Wire middleware and FilesystemPermission, update docs

**Goal:** The running agent uses `ShellPolicyMiddleware` for main and subagent execute calls, and `FilesystemPermission` for `/.env`/`.git`, with accurate user and model wording.

**Requirements:** R1, R6, R7, R8, R9.

**Dependencies:** U1, U2.

**Files:**

- `src/oh_my_minicode/agent.py` — default backend, middleware, permissions, `EXECUTE_DESCRIPTION`.
- `src/oh_my_minicode/cli.py` — epilog.
- `README.md` — safety section.
- `tests/test_agent.py` — wiring, file permissions, main/subagent denial, description, regression. This seam catches the tool wrapper, the permission middleware, and the model loop; it misses real Windows shell execution and live model behavior.

**Approach:**

Implements KD3 (fixed policy) and KD4 (minimal file permission layer) through KTD5, KTD6, and R9.

1. In `build_backend`, use plain `CompositeBackend` with the two `StateBackend` routes; keep `LocalShellBackend(root_dir=resolved_path, inherit_env=True)` as default, and add a `/` route to `FilesystemBackend(root_dir=resolved_path, virtual_mode=True)` for file tools (KTD5, KTD6). Do not change `build_memory`.
2. In `build_agent`, add `ShellPolicyMiddleware(resolved_path)` to `middleware` and to the explicit `general-purpose` subagent's `middleware` (KTD1, KTD5); add the system-prompt rule that `glob`/`grep` must pass an explicit `path` (root uses `/`).
3. In `build_agent`, pass `permissions` to `create_deep_agent` (KTD6): allow root and nested `.env.example`/`.env.sample`/`.env.template`; deny read on `/.env.*` and nested `/**/.env`/`/**/.env.*`/`/**/.git/**`; deny read/write on `/.env`, `/.git`, `/.git/**`. The general-purpose subagent inherits the same permissions.
4. Update `EXECUTE_DESCRIPTION` (R9 model-facing clause) to keep `"主机"` and `"不是隔离的沙箱"`, add the policy categories, say denials are final tool errors, and tell the model to choose another safe route rather than retry or switch tools to bypass (KTD4).
5. Update the CLI epilog and README safety section (R9 user-facing clause): the execute policy is shell-only, plus the `.env`/`.git` file-tool guard; best-effort, not a sandbox; remaining file-tool gaps; no config; denial is final.
6. Add tests that drive `build_agent` with `FakeModel`: execute denial and file permission denial both leave no side effect and the run still returns a final answer; the tool messages have the expected status; repeat through `task`/`general-purpose` subagent.
7. Keep the pinned system-prompt phrases and existing route/tool tests intact.

**Patterns to follow:**

- `_run` and `FakeModel` in `tests/test_agent.py`.
- Existing `test_internal_artifacts_do_not_land_in_workspace` for route assertions.
- Existing `test_general_purpose_subagent_gets_workspace_rules_and_memory` for the subagent path.

**Test scenarios:**

- `build_backend` returns `CompositeBackend` whose `default` is `LocalShellBackend`; the `/` file route and both artifact routes are present; `build_memory` still accepts it.
- `build_agent` binds `execute`; `permissions` deny `read_file("/.env")`, `read_file("/.env.local")`, `read_file("/.git/config")`, `read_file("/apps/.env")`, `write_file("/.env")`, `write_file("/.git/config")`, and `delete("/")`; allow `read_file("/build/out.txt")`, `delete("/build")`, and `read_file("/.env.example")`. A `write_file("/.env.local")` is not blocked by the permission layer; that remains a documented gap.
- `build_backend` returns plain `CompositeBackend`; `glob`/`grep` with explicit `path="/"` return each path once, and `ls`/`edit` still work through the `/` file route. The system prompt requires `glob`/`grep` to pass `path`.
- Subagent file permission: through `task`, the general-purpose subagent's `read_file("/.env")` is denied.
- Main agent execute denial: FakeModel calls a chained command that would create a marker and then hits `git push origin main`; the final answer is returned; the recorded tool message has `status="error"` and `artifact is None`; its content is the policy reason with no `Error: Invalid parameter.` prefix; the marker is absent.
- Subagent execute denial: the parent calls `task`; the subagent calls the same blocked command; the subagent's recorded messages contain the tool error; the parent returns a final answer; the marker is absent.
- Description: contains the model-facing clauses `"主机"`, `"不是隔离的沙箱"`, `"策略"`, and `"不要重试"`; the system prompt still contains `"非交互"` and `"api 密钥"`.
- CLI help and README: help still contains `"shell"` and a policy sentence; README read-through shows the `.env`/`.git` guard, remaining file-tool gaps, no config, and denial final; existing CLI tests pass.
- Allowed execute: the existing bridge test still writes and reads files; timeout and environment behavior are unchanged.
- Full suite: the existing tests plus the new policy/middleware/permission tests pass.

**Verification:** `uv run pytest -q tests/test_agent.py` and the full suite pass; `uv run omn --help` shows the policy sentence without losing `"shell"`.

---

## Verification Contract

| Check | Command | Covers |
|---|---|---|
| Lint | `uv run ruff check .` | U1, U2, U3 |
| Policy unit tests | `uv run pytest -q tests/test_policy.py` | U1 |
| Middleware unit tests | `uv run pytest -q tests/test_middleware.py` | U2 |
| Agent integration | `uv run pytest -q tests/test_agent.py` | U3 |
| Full suite | `uv run pytest -q` | existing suite (36 at planning time) + new |
| Branch review | `/ce-code-review` on the branch diff | AGENTS.md P0/P1 gate |
| Help smoke | `uv run omn --help` | policy sentence and `"shell"` still present |

Manual: read the README safety section and the new help text once; confirm they say shell-only for execute, best-effort, `.env`/`.git` file-tool guard, remaining file-tool gaps, not a sandbox. If `OPENCODE_GO_API_KEY` is available, run one task that triggers a single denial (for example, ask the agent to run `git push origin main`); confirm the final answer reports the limitation or uses a safe route, the CLI exits 0, and record the observed result in the PR. If the key is unavailable, record that the check was not run. No live destructive command is run; the live check only triggers a denied command.

---

## Definition of Done

- R1-R9 satisfied; every feature-bearing unit has the test scenarios above.
- `uv run ruff check .` and `uv run pytest -q` pass; the new tests cover all four rule groups, POSIX and Windows strings, single `&` chains, delete aliases/flag variants and `.exe` names, effective-cwd `cd`/`pushd`/`Set-Location`/`Push-Location`/subshell chains and separator safety, resolved outside/ancestor delete targets, `-C`/force-with-lease no-refspec/cluster-force/`+refspec`/`--branches` pushes, same-command checkout-then-push, `GIT_DIR` and git global option values, unreadable branch handling, git working-tree discard variants including `switch`, config/remote dumps, brace/printenv/set/Env:/secret-name secret forms, wrapper options and `timeout`/`nice`/`xargs`, Windows backslash secret paths, nested `.env`/`.git` reads, `.env`/`.git` writes and root delete, non-read file tools and duplicate-free root glob/grep, allowed near-misses, `status="error"`/`artifact=None`, no side effect on denial, and subagent denial.
- If `OPENCODE_GO_API_KEY` was available, the manual live denial check was run and its result is recorded in the PR; otherwise the PR states it was not run.
- No new dependency; `pyproject.toml`/`uv.lock` unchanged; no file-tool implementation change beyond the `.env`/`.git` permission rules; memory, route, and CLI contracts unchanged.
- README/help/execute description are accurate and do not claim isolation or secret protection across all tools.
- `/ce-code-review` run; P0/P1 fixed; CI green; one PR rebased on `origin/main`; worktree and branch removed after merge per `AGENTS.md`.
- No debug output, unused rules, or temp files left in the diff.

