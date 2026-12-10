---
title: ACP 编辑器接入 - Plan
type: feat
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
deepened: 2026-12-10
---

# ACP 编辑器接入 - Plan

## Goal Capsule

- **Objective:** 用户能在支持 ACP 的编辑器里直接使用 `omn` 的编码代理；对话、工具进度和审批都发生在编辑器里，服务重启后会话还能接着用。
- **Means:** 新增 `omn --acp`，用 `langchain-acp`（以 2.14.2 为锁定基线）把现有 Deep Agents 图暴露为 ACP server；`AsyncSqliteSaver` 存图状态，`FileSessionStore` 存 ACP 会话（KTD1、KTD2）。
- **Authority:** 本次会话确认的适配器与会话范围；`AGENTS.md` 的分支、验证与 PR 规则；`langchain-acp` 2.14.2 的源码与文档。
- **Execution profile:** 一个 PR，base `main`，当前分支 `feat/feat-acp`；按 U1 → U2 → U5 → U3 → U4 的顺序落地。
- **Stop conditions:** 发现 `AsyncSqliteSaver` 无法与适配器一起工作；需要升级 `deepagents`/`langchain`/`langgraph`；ACP 无法在不污染 stdout 的情况下运行；单工作区约束被证明不可行。
- **Who finishes:** `ce-work` 实现、跑测试、更新文档，并按 `AGENTS.md` 开 PR。

## Product Contract

### Summary

给 `omn` 增加 ACP server 模式。编辑器通过 stdio 启动 `omn --acp`，用 ACP 的 `session/new`、`session/prompt`、权限请求和 `session/load` 驱动现有代理。代理的工具、shell 策略、文件权限和 HITL 审批 gate 保持不变；审批从终端提示换成编辑器权限卡。一个 server 进程只服务一个工作区，会话记录和图状态都落在该工作区的 `.omn/` 下。

### Problem Frame

`omn` 目前只有一次性任务和终端 REPL。支持 ACP 的编辑器（Zed、JetBrains、Neovim）无法把它当成编码代理使用，用户只能在终端和编辑器之间来回切换。已有的 HITL 审批只认终端 stdin，ACP 需要标准的权限请求与恢复流程；已有的 SQLite 历史只服务 CLI，ACP 需要按编辑器会话恢复上下文。这个改动要把这些能力接到同一条代理路径上，而不是再造一个代理。

### Requirements

**启动与 CLI**

- R1. `omn --acp` 启动一个基于 stdio 的 ACP agent server；它与 `--task`、`-i/--interactive` 互斥，其余 CLI 行为不变。
- R2. ACP 模式要求 `OPENCODE_GO_API_KEY`，并要求 `--path` 是绝对且存在的工作区目录；启动前错误退出 2，只写 stderr。
- R3. `--acp` 与 `--yes`、`--trace` 同时使用时报参数错误并退出 2；`--session` 在 ACP 模式下被忽略；`--help` 说明 ACP 模式及其限制。

**工作区与会话**

- R4. 一个 server 进程只服务一个工作区（`--path`）。`session/new`、`load`、`resume`、`fork` 的 `cwd` 必须是绝对路径，解析后等于该工作区；不一致或带 `additional_directories` 的会话在写会话文件或 checkpoint 前以 ACP invalid-params 错误拒绝，不留下会话文件，也不构建代理。
- R5. ACP 会话记录写到 `<workspace>/.omn/acp-sessions`，图状态写到 `<workspace>/.omn/acp.sqlite`；服务重启后 `session/load` 恢复模型上下文；`session/delete` 删除会话记录并清理对应 checkpoint；适配器提供的 fork/resume/list 遵循同一套校验和清理规则。
- R6. `.omn` 的创建在现有 symlink 拒绝之外还要拒绝 junction，并保留 `.gitignore` 行为；`acp.sqlite` 与 `acp-sessions/` 也要拒绝预先存在的 symlink/junction，任何会话数据都不能写到工作区外。
- R7. ACP 传入的 MCP server 描述符不建立连接、不暴露 MCP 工具，也不写入持久化会话文件；`initialize` 不广告未支持的 MCP 或 `additional_directories` 能力。

**代理与审批**

- R8. 每个会话构建现有的 Deep Agent，工具集合、shell 策略、文件权限和 HITL gate 与 CLI 一致；不新增工具。
- R9. `execute`、`write_file`、`edit_file`、`delete` 在执行前触发 ACP `session/request_permission`；批准后执行，拒绝作为工具结果返回并让模型继续。只提供一次性批准/拒绝，不提供 always-allow。
- R10. 文本、思考、工具调用和工具结果通过 `DeepAgentsProjectionMap` 转成 ACP 更新；最终回答以 `end_turn` 结束本轮。
- R11. `session/close` 取消当前轮但保留会话历史，server 进程继续运行；客户端断开或 EOF 才退出。取消行为按适配器 2.14.2 的现有语义实现；已知的 stray cancel 吞消息问题记录在 README 和测试中，不阻塞首版。

**输出与文档**

- R12. stdout 只承载 ACP JSON-RPC；所有诊断、错误和启动提示写 stderr；ACP 路径不产生 Rich、tracekit 或普通 `print` 输出。
- R13. README 覆盖编辑器配置（Zed 示例）、单工作区规则、审批、会话持久化、`.omn` 敏感数据、限制和退出码；`--help` 说明 ACP 模式、`--path`、`--yes`/`--trace` 限制和退出码。
- R14. 测试覆盖 CLI 分发、工作区校验、会话文件脱敏/删除、重启恢复、审批、stdout 纯净；覆盖率保持 `pyproject.toml` 的 90% 下限。

### Key Decisions

- KD1. **采用 `langchain-acp` 作为 ACP 适配层** (session-settled: user-directed — chosen over `deepagents-acp`: 用户选择 ACP Kit 适配器，它的兼容基线正好匹配当前锁定版本，并自带会话、审批和工具投影接线). Governs R8, R9, R10.
- KD2. **一个 server 进程只服务一个工作区** (session-settled: user-directed — chosen over multi-workspace: 单工作区让会话存储和 checkpointer 的归属明确，也符合编辑器按项目启动 server 的方式). Governs R4.
- KD3. **ACP 会话和图状态都持久化** (session-settled: user-directed — chosen over in-memory/transcript-only: 重启后 `session/load` 必须恢复模型上下文，而不只是重放界面记录). Governs R5.
- KD4. **审批保持一次一项，不提供 always-allow**，与 CLI 的逐次审批一致，避免一次授权覆盖后续所有命令. Governs R9.
- KD5. **ACP MCP server 描述符不接入**，首版只暴露 `omn` 自己的工具；描述符在持久化前剥离，避免把 `env`/`headers` 写进会话文件. Governs R7.

### Key Flows

- F1. 新会话与提问
  - **Trigger:** 编辑器通过 stdio 启动 `omn --acp` 并发送 `session/new`。
  - **Steps:** 校验 cwd 与工作区一致；构建带共享 `AsyncSqliteSaver` 的代理；接收 `session/prompt`；流式返回文本/工具更新；最终回答以 `end_turn` 结束。
  - **Outcome:** 编辑器看到完整回答和工具过程，图状态写入 `.omn/acp.sqlite`。
  - **Covered by:** R4, R5, R8, R10, R12.
- F2. 工具审批
  - **Trigger:** 模型调用受控工具，图产生 HITL interrupt。
  - **Steps:** 适配器发出 `session/request_permission`；编辑器选择 `allow_once` 或 `reject_once`；批准则执行，拒绝则返回工具结果；图继续到最终回答。
  - **Outcome:** 受控操作只在用户批准后发生，拒绝不会中断整轮。
  - **Covered by:** R9.
- F3. 重启后恢复
  - **Trigger:** 编辑器在 server 重启后发送 `session/load`。
  - **Steps:** 从 `FileSessionStore` 重放 ACP transcript；从 `AsyncSqliteSaver` 读取图状态；下一次 prompt 带着之前的模型上下文继续。
  - **Outcome:** 编辑器显示历史，模型也能看到历史；进行中的审批不恢复。
  - **Covered by:** R5, R11.

### Acceptance Examples

- AE1. 给定 Zed 配置指向 `omn --acp --path <workspace>`，当用户新建线程并输入“看看这个仓库的结构”，那么编辑器收到流式回答和工具卡片，turn 以 `end_turn` 结束，stdout 没有非 JSON 行。Covers R1, R4, R10, R12.
- AE2. 给定模型要执行 `echo hi`，当用户在权限卡选择拒绝，那么命令不执行，模型收到拒绝结果并继续给出最终回答；选择批准时命令执行。Covers R9.
- AE3. 给定一个已完成的 ACP 会话，当 server 重启后编辑器 `session/load` 再提问，那么模型能看到上一轮的对话内容，而不是只看到新消息。Covers R5.
- AE4. 给定编辑器传入的 cwd 不是 `--path`，当它发送 `session/new`，那么请求以 invalid-params 错误失败，不留下会话文件，代理不会用错误的工作区构建。Covers R4.

### Success Criteria

- 在至少一个真实 ACP 客户端（Zed 或 Toad）里完成新会话、工具调用、批准/拒绝、重启后 `session/load` 的手工冒烟。
- 现有 CLI 测试全部通过，`omn --task`、`-i`、退出码和历史文件行为不变。
- ACP 模式下 stdout 的每一行都能被 JSON-RPC 解析；没有 Rich、tracekit 或普通打印混入。
- `session/load` 的重启测试证明模型能看到上一轮消息；`session/delete` 清理会话文件和 checkpoint 行。
- `uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing` 通过，覆盖率不低于 90%。

### Scope Boundaries

- 不做：ACP MCP server 转发、模型/模式切换、ACP slash commands、`--trace` 接入、多工作区、always-allow 审批、子代理 ACP 子会话。适配器内置的 `/tools`/`/mcp-servers` 和 subagent 扩展可能仍被广告，但不纳入首版契约，不测试、不承诺。
- 不做：把 ACP 当沙箱；工具仍以调用者权限运行，shell 策略和文件权限只提供现有边界。
- **Deferred to Follow-Up Work:** 给 `FileSessionStore` 做防抖写入；ACP 专属系统提示；适配器上游 stray cancel 修复后的清理；按命令/路径细分的审批策略；ACP web transport；同会话编辑 `skills/` 后的即时刷新；ACP 权限卡的脱敏/截断；统一 `.omn` 的 POSIX 0700/0600 权限（Windows 依赖用户 ACL）。
- **Outside this product's identity:** 不替代编辑器自身的终端、文件树或 Git UI；不承诺跨机器同步会话；不对 `session/fork`/`resume`/`list` 增加编辑器 UI 以外的产品语义。
- **Considered and not built:** always-allow 审批（一次授权会覆盖后续所有 `execute`，风险不匹配）；模型/模式选择器（首版没有产品需求）；MCP 描述符接入（需要额外连接和工具注册，超出当前范围）；多工作区（存储与 checkpointer 归属会复杂化）；跨进程 store 锁（首版把“一个工作区一个 server”写成边界）。

### Dependencies

- 新增 `langchain-acp[deepagents]>=2.14.2,<3` 和 `agent-client-protocol==1.1.0`；`aiosqlite` 已随 `langgraph-checkpoint-sqlite` 存在。
- 现有 `deepagents 0.7.44`、`langchain 1.5.2`、`langgraph 1.2.25`、`pydantic 2.14.4`、`langchain-openai 1.8.7`；不升级这些版本。
- `AGENTS.md` 规定的 ruff、pytest、覆盖率和 PR 流程。

### Sources

- LangChain ACP 文档：`https://docs.langchain.com/oss/python/deepagents/acp`（官方文档覆盖 `deepagents-acp`；本计划采用单独的 `langchain-acp` 包）。
- `langchain-acp` 文档与包：`https://vcoderun.github.io/acpkit/langchain-acp/`、`https://pypi.org/project/langchain-acp/2.14.2/`。
- ACP 协议：`https://agentclientprotocol.com/`。
- 仓库：`src/oh_my_minicode/agent.py`、`src/oh_my_minicode/cli.py`、`tests/test_agent.py`、`tests/test_approval.py`、`tests/test_cli.py`、`docs/plans/2026-12-06-1116-feat-hitl-tool-approval-plan.md`。

## Planning Contract

### Key Technical Decisions

- KTD1. **以 `langchain-acp` 2.14.2 为锁定基线（声明 `>=2.14.2,<3`，由 `uv.lock` 固定），`agent-client-protocol==1.1.0`；用公开的 `LangChainAcpAgent`/`FactoryGraphSource` + `acp.run_agent`，不用 `run_acp` 便利函数。** 理由：`run_acp` 把 `asyncio.run` 和 stdio 写死，测试无法注入；`run_agent` 负责真实 stdio；直接构造公开类还能在 `delete_session` 上 await checkpoint 清理。Cites KD1.
- KTD2. **图状态用 `AsyncSqliteSaver`，不用同步 `SqliteSaver` 或共享 `MemorySaver`。** 理由：`SqliteSaver` 的异步方法在 `langgraph 1.2.25` 里直接抛 `NotImplementedError`；`MemorySaver` 只能进程内恢复，重启后模型看不到历史。Saver 在 `serve()` 里打开一次，工厂只复用。 (session-settled: user-directed — chosen over shared MemorySaver: 只有持久化的异步 saver 能在重启后恢复模型上下文). Cites KD3, R5.
- KTD3. **用 `FileSessionStore` 保存 ACP 会话，外面包一层同步 store 包装。** 包装在每次写入（`save` 和 `fork`）前校验 `cwd` 等于工作区、拒绝非空 `additional_directories`、清空 `mcp_servers`；`delete` 只委托内部 store，checkpoint 清理由 agent 子类负责（KTD9）。理由：适配器在 `new_session` 里先写 store 再调工厂，只在工厂校验会留下错误 cwd 的会话文件；MCP 描述符含 `env`/`headers`，不能落盘；附加目录会改变工作区归属，必须在持久化边界就拒绝。Cites KD3, KD5, R4, R5, R7.
- KTD4. **一个 `graph_factory` 负责所有会话构建。** 工厂校验 `session.cwd` 与工作区一致、拒绝 `additional_directories`、忽略 MCP 描述符、用 `session.session_id` 生成模型 header，并把共享 saver 传给 `build_agent`。适配器会在 `session/new`、每次 prompt、load/resume/fork 时调用工厂；不要在工厂里创建 saver 或连接。Cites KD2, R4, R8.
- KTD5. **图线程身份固定为适配器的 `session.session_id`。** 适配器用自己的 config 设置 `thread_id`；工厂不覆盖 config，`build_agent` 编译时保留现有 recursion limit。两个 prompt 必须命中同一线程；`session/delete` 用同一 id 清理。Cites R5, R11.
- KTD6. **CLI 在 key/path 校验之后、TTY 提示和 decider 之前分发 ACP。** `--acp` 加入现有的 required 互斥组；`--yes`/`--trace` 在分发前报参数错误；`acp_server` 延迟导入；`asyncio.run(serve(...))`。理由：ACP 客户端用管道，不能打印非 TTY 提示；现有 CLI 的 monkeypatch 路径不被新代码污染。Cites R1, R2, R3, R12.
- KTD7. **复用 `build_agent` 和现有系统提示，只抽 `.omn` 准备函数。** `ensure_omn_dir` 从 `build_checkpointer` 提取，供同步 checkpointer 和 ACP 共用；不改 `build_agent` 签名、不改 prompt 文本，避免现有约 40 处调用和 prompt 断言回归。Cites R6, R8.
- KTD8. **适配器配置显式写死产品边界。** `agent_name="omn"`、`projection_maps=[DeepAgentsProjectionMap()]`、`approval_bridge=NativeApprovalBridge(enable_persistent_choices=False)`、`replay_history_on_load=True`、`prompt_capabilities` 关闭 image/audio。理由：默认值可能随版本变化；一次性审批和工具投影是首版契约。Cites R9, R10.
- KTD9. **用一个薄的 `LangChainAcpAgent` 子类覆盖 `initialize`、`delete_session` 和 `fork_session`。** `initialize` 移除未支持的 `mcpCapabilities` 和 `additionalDirectories` 广告；`delete_session` 先 `await AsyncSqliteSaver.adelete_thread`，成功后再 `super().delete_session`，清理失败返回 ACP 错误并保留会话文件；`fork_session` 在 `super()` 之前校验 cwd/additional_directories，拒绝时不留下 forked session 或 checkpoint。`session/close` 不触发删除。Cites R4, R5, R7, R11.

### High-Level Technical Design

```mermaid
flowchart LR
  Editor[ACP 编辑器] -->|stdio JSON-RPC| Serve[omn --acp\nserve]
  Serve --> Adapter[langchain-acp\nLangChainAcpAgent]
  Serve --> Store[AcpSessionStore\n.omn/acp-sessions]
  Serve --> Saver[AsyncSqliteSaver\n.omn/acp.sqlite]
  Adapter -->|graph_factory| Builder[build_agent]
  Adapter --> Store
  Adapter -->|delete_session| Saver
  Builder --> Graph[Deep Agents 图]
  Graph --> Tools[文件 / Shell / task 工具]
  Graph --> Gate[HITL 审批 gate]
```

```mermaid
sequenceDiagram
  participant E as Editor
  participant S as serve
  participant A as Adapter
  participant F as graph_factory
  participant G as Deep Agent
  E->>S: session/new(cwd)
  S->>A: new_session
  A->>F: build graph
  F-->>A: graph (reuses saver)
  E->>A: session/prompt
  A->>G: astream
  G-->>A: text / tool updates
  A-->>E: session/update
  G-->>A: __interrupt__
  A->>E: session/request_permission
  E-->>A: allow_once / reject_once
  A->>G: Command(resume=decisions)
  G-->>A: final
  A-->>E: end_turn
```

```mermaid
sequenceDiagram
  participant E as Editor
  participant A as Adapter
  participant St as AcpSessionStore
  participant Sa as AsyncSqliteSaver
  E->>A: session/load
  A->>St: get(session_id)
  A->>Sa: aget_state(thread_id)
  A-->>E: replay transcript
  E->>A: session/delete
  A->>St: delete(session_id)
  A->>Sa: await adelete_thread(session_id)
  A-->>E: deleted
```

```mermaid
stateDiagram-v2
  [*] --> New: session/new
  New --> Active: prompt
  New --> Closed: close
  Active --> AwaitingApproval: HITL interrupt
  AwaitingApproval --> Active: approve/reject
  AwaitingApproval --> Closed: close
  Active --> Active: next prompt
  Active --> Closed: close
  Closed --> Active: load/resume
  Active --> Deleted: delete
  Closed --> Deleted: delete
  Deleted --> [*]
```

### System-Wide Impact

- **CLI:** 只增加一个互斥模式；`--task`、`-i`、退出码、历史文件和 tracekit 路径不变。现有 CLI 测试的 monkeypatch seam 不应被 ACP 代码触碰。
- **stdout/stderr:** ACP 模式下 stdout 是协议线，任何 Rich、日志或子进程输出都可能破坏 JSON-RPC。启动提示和错误必须写 stderr；ACP 路径不调用 `run()`。
- **存储:** `.omn/` 新增 `acp.sqlite` 和 `acp-sessions/`，都被现有 `.omn/.gitignore` 覆盖。会话文件是明文，包含 prompt、工具参数/输出和思考内容；按敏感目录处理。
- **安全边界:** 审批仍是人工复查点，不是沙箱；shell 策略和文件权限继续生效。MCP 描述符不接入且不落盘；不启用 always-allow。ACP 权限卡显示原始参数，不走 CLI 的 API key 脱敏/截断。
- **编辑器体验:** 一个 server 只对应一个项目；切换项目要启动新的 server 进程。并发 ACP server 不要共享同一个 `.omn`/store；Windows 上 `FileSessionStore` 没有跨进程锁，这是文档化的产品边界。
- **依赖:** 新增第三方 ACP 适配器和精确的 `agent-client-protocol` pin；`uv.lock` 必须一起提交，CI 使用 `uv sync --frozen`。

### Risks & Dependencies

- **上游 cancel bug:** `langchain-acp` 2.14.2 在无活动轮次收到 `session/cancel` 时，会把下一次 prompt 直接标记为 cancelled。首版不修上游；用测试固定行为并在 README 给“重启会话”的 workaround。若实现前发现新版本已修复，可升级并删掉说明。
- **权限卡取消:** 编辑器在权限请求中取消会抛 ACP invalid-request，可能留下 pending interrupt。U4 要覆盖该路径；如果无法恢复，README 明确“取消审批后重启会话”，不承诺自动恢复。
- **审批信任客户端:** ACP server 只能把权限决定交给连接的编辑器；无头或被攻陷的客户端可以自动批准。README 说明审批是编辑器侧的人类复查点，不是服务端强制隔离。
- **`FileSessionStore` 写放大:** 每来一个流式更新都会重写并 fsync 整个会话 JSON；长会话会变慢。首版接受，防抖写入放 deferred。
- **明文会话:** 会话 JSON 和 `acp.sqlite` 都含敏感内容；`.omn` 已被 git 忽略，但用户要按敏感目录管理。MCP 描述符在包装层剥离，避免额外 secret sink。ACP 新路径沿用 `.omn` 的进程 umask；在共享 POSIX 主机上其他本地用户可能读取，统一 0700/0600 权限放 deferred，Windows 依赖用户 profile ACL。
- **审批卡与 CLI 显示差异:** ACP 权限卡显示工具原始参数，不走 CLI 的 API key 脱敏和预览截断；敏感内容可能出现在编辑器里。README 明确这是客户端显示边界，模型侧仍受 shell 策略、文件权限和“不要读取密钥”提示约束。
- **同工作区并发:** `FileSessionStore` 在 Windows 没有跨进程锁，同一工作区同时跑两个 ACP server 可能互相覆盖会话 JSON。首版把“一个工作区一个 ACP server”写成产品边界，README 明确；不新增跨进程锁。
- **fork/resume/list:** 适配器默认广告并实现这些生命周期操作；它们会调用工厂和 store。R4 的校验和 KTD9 的清理必须覆盖这些入口；`fork_session` 在适配器写入前由子类校验，U4 验证 fork 复制、拒绝 fork 无残留、delete→load/list。
- **skills 刷新:** 适配器每轮只发送 `messages`，不重置 `skills_metadata`；同会话编辑 `skills/` 后可能仍用旧快照。首版记录为已知差异，新会话生效。
- **半轮状态不一致:** `FileSessionStore` 的 transcript 和 `AsyncSqliteSaver` 的图状态是两次独立写入；进程在轮次中崩溃时，编辑器可能重放模型状态里没有的消息。首版只保证完成一轮后的 `session/load` 恢复，README 说明半轮状态不保证。
- **适配器版本:** 2.14.2 依赖 `agent-client-protocol==1.1.0`，且没有 2.14.1/2.14.2 的公开 changelog。pin 到 `<3`，升级前重跑 ACP 测试和手工冒烟。
- **工厂每轮重建:** 适配器在 `session/new`、每次 prompt、load/resume/fork 都调用工厂；图编译有成本。共享 saver 在工厂外创建，工厂内不打开连接。若实测明显慢，再考虑按 session 缓存。
- **Windows:** `FileSessionStore` 没有跨进程文件锁；一个工作区只运行一个 ACP server。`AsyncSqliteSaver` 的并发由 SQLite 自身处理，CLI 和 ACP 使用不同数据库文件。
- **覆盖率:** 新模块和 CLI 分支都计入覆盖率；用 `build_acp_agent`/`OmnAcpAgent` + fake client 覆盖核心路径，避免依赖真实编辑器。
- **依赖升级:** `uv lock` 可能顺手升级无关包；只接受新增依赖及其必要传递依赖，其他版本变化要回退。

### Assumptions

- ACP 客户端按项目启动 server，并把项目根目录作为 `session/new` 的 `cwd`；客户端使用本机路径格式；同一工作区只运行一个 ACP server。
- 客户端支持 `session/request_permission`，并能处理 `allow_once`/`reject_once`。
- 现有模型端点和工具调用行为不变；ACP 不引入新的模型能力。
- `langchain-acp` 2.14.x 的公开 API 在 pin 范围内稳定；`AsyncSqliteSaver` 与 `create_deep_agent` 的异步图兼容。
- `.omn` 的明文存储是可接受的现有产品边界；用户会按敏感目录管理。

### Implementation Constraints

- stdout 在 ACP 模式下只能有协议帧；不在 ACP 路径调用 `run()`、Rich `Console`、tracekit 或 `print`。
- 不使用 `run_acp` 便利函数；它把 stdio 和事件循环写死。
- `AsyncSqliteSaver` 只在 `serve()` 里用 `async with` 打开一次；不在 `graph_factory` 里创建 saver、连接或事件循环。
- 不使用同步 `SqliteSaver` 作为 ACP checkpointer；它的异步方法不可用。
- `FileSessionStore` 的 `root` 必须传 `Path`，不能传 `str`。
- 会话写入前在 store 层校验 cwd/additional_directories，不能只依赖 `graph_factory`；适配器会先写 store 再调工厂。
- `AcpSessionStore` 只做同步校验/脱敏/委托，不调度异步清理；checkpoint 清理放在 `OmnAcpAgent.delete_session` 里 await，且先清理 checkpoint 再删会话文件，失败可重试。
- `OmnAcpAgent.initialize` 必须移除未支持的 `mcpCapabilities` 和 `additionalDirectories`；不能只靠 README 说明。
- `acp.sqlite` 和 `acp-sessions/` 的 symlink/junction 检查在 `serve` 里、构造 store/打开 saver 之前完成。
- 不新增工具、不改系统提示、不改变 `build_agent` 的现有位置参数和 gate/checkpointer 不变量。
- 新用户可见文字保持中文，与 README 和 `--help` 一致。
- 不升级无关依赖；`pyproject.toml`/`uv.lock` 的变化必须逐项检查。
- `.omn` 的 symlink/junction 拒绝和 `.gitignore` 行为必须与现有 `build_checkpointer` 一致。

## Implementation Units

### U1. 增加 ACP 依赖并抽取 `.omn` 准备逻辑

- **Goal:** 让项目能导入 ACP 适配器，并把 `.omn` 的安全创建逻辑抽成 CLI 和 ACP 共用的函数。
- **Requirements:** R6, R14.
- **Dependencies:** 无.
- **Files:** `pyproject.toml`, `uv.lock`, `src/oh_my_minicode/agent.py`, `tests/test_agent.py`.
- **Approach:**
  - 在 `[project].dependencies` 增加 `langchain-acp[deepagents]>=2.14.2,<3` 和 `agent-client-protocol==1.1.0`；用 `uv add`/`uv lock` 生成 lock，检查是否只新增必要包。
  - 从 `build_checkpointer` 提取 `ensure_omn_dir(resolved_path) -> Path`：拒绝 symlink 或 junction，解析后确认真实目录仍在工作区内，创建 `.omn/`、写 `.gitignore`（不存在时），返回目录；`build_checkpointer` 改为调用它。
  - 不改 `build_agent`、`build_system_prompt`、`run` 的签名或文本。
- **Patterns to follow:** 现有 `build_checkpointer` 的 symlink 检查和 gitignore 写入；`tests/test_agent.py` 的 checkpointer 生命周期测试。
- **Test scenarios:**
  - 给定 `.omn` 是指向工作区外的 symlink 或 Windows junction，当调用 `ensure_omn_dir`，那么抛错且不写任何文件；Windows 优先创建真实 junction（`mklink /J`），创建失败才用 monkeypatch 或 skip。
  - 给定 `.omn` 解析后的真实目录落在工作区外，当调用 `ensure_omn_dir`，那么拒绝，即使路径本身看起来在工作区内。
  - 给定 `.omn` 不存在，当调用 `ensure_omn_dir`，那么创建目录并写入 `*\n` 的 `.gitignore`。
  - 给定 `.omn/.gitignore` 已有自定义内容，当调用 `ensure_omn_dir`，那么内容保持不变。
  - 给定现有 `build_checkpointer` 用例，当运行它们，那么数据库文件名、忽略规则和跨 session 恢复行为不变。
- **Verification:** 聚焦 `tests/test_agent.py` 通过；`uv sync --frozen` 在 lock 更新后成功。

### U2. 实现安全的 ACP 会话存储

- **Goal:** 让 ACP 会话在写入前完成工作区校验和 MCP 脱敏。
- **Requirements:** R4, R5, R7, R14.
- **Dependencies:** U1.
- **Files:** `src/oh_my_minicode/acp_server.py`, `tests/test_acp_server.py`.
- **Approach:**
  - 新增 `acp_server.py` 中的同步 `AcpSessionStore`，内部持有 `FileSessionStore(Path(root))`。
  - 所有写入（`save` 和 `fork`）先校验：`cwd` 必须是绝对路径且解析后等于工作区，否则抛 ACP invalid-params；非空 `additional_directories` 抛 invalid-params；`mcp_servers` 置空后写盘。适配器在 `new_session` 里先写 store 再调工厂，所以这一步必须拦住错误 cwd，不能只靠工厂。
  - `get`/`list_sessions`/`fork`/`delete` 直接委托内部 store；checkpoint 清理不在这里，交给 U5 的 agent 子类。
- **Patterns to follow:** `FileSessionStore` 的 `Path` root 和同步方法；`build_checkpointer` 的 symlink 拒绝；`tests/test_agent.py` 的临时目录测试。
- **Test scenarios:**
  - 给定 cwd 是另一个目录，当 `save`，那么抛 ACP invalid-params 且不写会话文件。
  - 给定 `load_session` 把已存在会话的 cwd 改成其他目录，当 `save`，那么拒绝并保留原来的会话文件。
  - 给定相对 cwd 或 `additional_directories` 非空，当 `save`/`fork`，那么拒绝且不持久化。
  - 给定会话带 MCP 描述符，当 `save`，那么 JSON 里 `mcp_servers` 为空，且不包含 `env`/`headers` 内容。
  - 给定 `save`/`get`/`list_sessions`/`fork`/`delete` 调用，那么都委托内部 store，返回值不变。
- **Verification:** 聚焦 `tests/test_acp_server.py` 通过；没有真实编辑器或网络调用。

### U5. 实现 ACP 图工厂与适配器配置

- **Goal:** 用共享 `AsyncSqliteSaver` 和现有 `build_agent` 组装一个可测试的 ACP agent。
- **Requirements:** R4, R5, R7, R8, R10, R14.
- **Dependencies:** U2.
- **Files:** `src/oh_my_minicode/acp_server.py`, `tests/test_acp_server.py`.
- **Approach:**
  - `build_acp_agent(workspace, api_key, saver, store, model_factory=None)` 保持纯构建：接收 saver/store，不打开 saver、不创建 `.omn`。
  - `graph_factory(session)` 再次校验 `session.cwd` 是绝对路径且解析后等于工作区、`additional_directories` 为空；用 `session.session_id` 构建模型；返回 `build_agent(..., checkpointer=saver)`。客户端 cwd 只用于校验，不作为后端根目录。
  - `AdapterConfig` 显式设置 `agent_name="omn"`、`agent_title="oh-my-minicode"`、`projection_maps=[DeepAgentsProjectionMap()]`、`approval_bridge=NativeApprovalBridge(enable_persistent_choices=False)`、`session_store=store`、`replay_history_on_load=True`；image/audio capability 关闭。
  - 新增薄的 `OmnAcpAgent(LangChainAcpAgent)`，覆盖 `initialize`、`delete_session`、`fork_session`：`initialize` 调用 super 后把 `agent_capabilities.mcp_capabilities` 和 `session_capabilities.additional_directories` 置空；`delete_session` 先 `await saver.adelete_thread(session_id)`，成功后再 `await super().delete_session(...)`，失败返回 ACP 错误并保留会话文件；`fork_session` 在 `super()` 之前校验 cwd 是绝对路径且等于工作区、`additional_directories` 为空，拒绝时不写 forked session/checkpoint。用公开的 `FactoryGraphSource(graph_factory)` + `OmnAcpAgent` 构造，不调用 `run_acp`。模型构建放在可注入的 `model_factory` seam 上，测试用 `FakeModel`，不改 `build_agent`。
- **Patterns to follow:** `build_agent` 的 gate/checkpointer 契约；`tests/test_approval.py` 的真实图夹具；`tests/agent_fakes.py` 的 `FakeModel`。
- **Test scenarios:**
  - 给定 cwd 等于工作区，当工厂构建，那么返回的图带 `HumanInTheLoopMiddleware.after_model` 节点，且 `graph.checkpointer is saver`。
  - 给定 cwd 是另一个目录或 `additional_directories` 非空，当工厂构建，那么抛 ACP invalid-params。
  - 给定 AdapterConfig，当检查，那么 agent name、projection map、approval bridge、session store、replay 设置符合 KTD8。
  - 给定两次 prompt，当检查图配置，那么两次使用同一个 `thread_id=session.session_id`，模型 header 也随 session id。
  - 给定 `model_factory`，当工厂构建，那么测试注入的模型被使用，`build_agent` 的 gate/checkpointer 不变量不变。
  - 给定 `initialize`，当检查响应，那么 `mcp_capabilities` 和 `session_capabilities.additional_directories` 为空，其余 load/close/delete/fork/list/resume 能力保留。
  - 给定 `session/delete`，当 `OmnAcpAgent.delete_session` 返回，那么 `adelete_thread` 已经完成；清理失败时返回 ACP 错误、保留会话文件，可重试。
  - 给定 `fork_session` 带非空 `additional_directories` 或 cwd 不匹配，当调用，那么在 `super()` 前拒绝，不留下 forked session JSON 或 checkpoint。
- **Verification:** 聚焦 `tests/test_acp_server.py` 通过；没有真实编辑器或网络调用。

### U3. 实现 `serve` 并接入 `omn --acp`

- **Goal:** 让 ACP server 真正跑在 stdio 上，并让 CLI 在正确的时机进入/退出该模式。
- **Requirements:** R1, R2, R3, R6, R11, R12, R14.
- **Dependencies:** U1, U2, U5.
- **Files:** `src/oh_my_minicode/acp_server.py`, `src/oh_my_minicode/cli.py`, `tests/test_acp_server.py`, `tests/test_cli.py`.
- **Approach:**
  - `async def serve(workspace, api_key) -> int`：先 `ensure_omn_dir`，检查 `acp-sessions`/`acp.sqlite` 不是 symlink/junction，再 `async with AsyncSqliteSaver.from_conn_string(<workspace>/.omn/acp.sqlite)`；构造 store/agent；`await run_agent(agent)`；正常 EOF 返回 0。`session/delete` 的 checkpoint 清理已在 agent 子类内 await，不需要额外 drain。
  - `cli.main` 在 `--path` 和 key 校验之后、TTY 提示/decider/trace 之前处理 `args.acp`：用 `from oh_my_minicode import acp_server` 延迟导入模块并调用 `acp_server.serve`，这样测试可以 monkeypatch 模块属性；`asyncio.run(...)` 放在现有 `try` 内（或把 `try` 提前），异常仍映射到 1；`KeyboardInterrupt` 仍为 1。
  - `build_parser` 把 `--acp` 加入现有 required 互斥组；epilog/help 说明 ACP 模式、`--path` 和限制；`--yes`/`--trace` 在 ACP 分支报 `parser.error`；`--session` 忽略。
  - ACP 路径只复用 key/path 校验；不构造 Rich `Console` 输出，不调用 `build_checkpointer`/`run`，不启动 tracekit；错误只写 stderr。
- **Patterns to follow:** `cli.main` 现有校验顺序、退出码和 broad except；`tests/test_cli.py` 的 monkeypatch 风格和 `capsys` 断言。
- **Test scenarios:**
  - 给定 `--acp --task ...` 或 `--acp -i`，当解析参数，那么退出 2。
  - 给定 `--acp --yes` 或 `--acp --trace`，当调用 `main`，那么报参数错误并退出 2。
  - 给定缺少 `OPENCODE_GO_API_KEY`，当调用 `main(["--acp", "--path", ...])`，那么返回 2，stdout 为空，stderr 有错误。
  - 给定相对路径或不存在的 `--path`，当调用 `main(["--acp", "--path", ...])`，那么退出 2，stdout 为空。
  - 给定 `acp-sessions` 或 `acp.sqlite` 是预先存在的 symlink/junction，当 `serve` 启动，那么拒绝启动；Windows 无法创建链接时用 monkeypatch 模拟。
  - 给定合法的 ACP 调用，当 `main` 分发，那么 monkeypatch 的 `acp_server.serve` 收到解析后的工作区和 key，且不调用 `build_checkpointer`/`run`，stdout 为空。
  - 给定 `serve` 抛异常，当 `main` 捕获，那么返回 1，错误写 stderr，stdout 为空。
  - 给定 `serve` 正常返回，当 `main` 返回，那么退出 0。
  - 给定 `--help`，当输出，那么包含 `--acp`、`OPENCODE_GO_API_KEY`、`.omn/` 和 ACP 限制。
- **Verification:** 聚焦 `tests/test_cli.py` 和 ACP 分发测试通过；手工用管道检查 stdout 只有协议帧。

### U4. 端到端 ACP 测试、恢复测试与文档

- **Goal:** 证明 prompt、审批和重启恢复在真实图上工作，并把编辑器接入方式写清楚。
- **Requirements:** R5, R9, R10, R11, R13, R14.
- **Dependencies:** U2, U5, U3.
- **Files:** `tests/test_acp_server.py`, `tests/acp_fakes.py`, `README.md`.
- **Approach:**
  - 用 `build_acp_agent`/`OmnAcpAgent` + 记录型 fake client（实现 `session_update`、`request_permission` 和 ACP client 必需方法）驱动 `new_session`/`prompt`，避免真实编辑器。
  - 用 `FakeModel` 和真实 `build_agent` 验证：普通 prompt 的文本流、`execute` 的权限卡选项 `allow_once`/`reject_once`、批准/拒绝后的图恢复、`write_file`/`edit_file` 的投影标题。
  - 用 `AsyncSqliteSaver` + `FileSessionStore` 做重启测试：第一个 adapter 完成一轮，关闭 saver；第二个 adapter 用同一 workspace 打开，`load_session` 后 prompt，断言模型看到上一轮消息。
  - 取消/关闭/EOF 用 fake client 和任务取消测试；若上游 stray cancel 行为复现，用 `xfail` 或明确断言当前语义，并在 README 记录 workaround。
  - README 增加 ACP 章节：Zed `agent_servers` 配置示例、`--path` 单工作区要求、审批行为、`session/load`、`.omn/acp-sessions`/`acp.sqlite` 敏感数据、禁用 `--yes`/`--trace`、MCP 不接入、退出码和已知限制。
- **Patterns to follow:** `langchain-acp` 的 `tests/langchain/support.py` 记录型 client 形状；仓库现有 `FakeModel`、`test_approval.py` 真实图夹具；README 现有章节结构。
- **Test scenarios:**
  - 给定 FakeModel 返回一个最终回答，当 `new_session` + `prompt`，那么 client 收到文本更新，响应 `stop_reason="end_turn"`。
  - 给定模型调用 `execute`，当 client 返回 `allow_once`，那么命令执行，工具结果完成；返回 `reject_once` 时命令不执行，模型收到拒绝结果并继续。
  - 给定同一个 `AIMessage` 里有两个受控调用，当 client 批准第一个、拒绝第二个，那么只执行第一个，一次恢复携带两个决定。
  - 给定 `task` 子代理里调用受控工具，当父流暂停，那么 ACP 权限卡出现，批准/拒绝都能回到父级最终回答。
  - 给定模型调用 `write_file` 或 `edit_file`，当投影更新，那么 client 看到对应的 `Write`/`Edit` 标题和 diff/内容。
  - 给定完成一轮后关闭并重开 saver，当第二个 adapter `load_session` 并 prompt，那么 FakeModel 的输入包含上一轮用户消息。
  - 给定 `session/close`，当检查 checkpoint，那么线程仍存在；给定 `session/delete`，当调用返回，那么 ACP 会话文件和 checkpoint 行都不存在；delete 后 `load` 返回未知会话。
  - 给定 `session/delete` 的 checkpoint 清理失败，当调用，那么返回 ACP 错误且会话文件仍存在，重试可以继续删除。
  - 给定 `session/fork`，当新会话 prompt，那么 fork 复制最新 checkpoint，且 delete fork 后只清理 fork 的线程。
  - 给定 `session/fork` 带非空 `additional_directories` 或 cwd 不匹配，当调用，那么返回 invalid-params，且不留下 forked session JSON 或 checkpoint。
  - 给定 `session/resume`/`session/list`，当调用，那么它们走同一工作区校验和 store 规则。
  - 给定在 turn 中取消，当 prompt 返回，那么 `stop_reason="cancelled"`；给定无活动轮次的取消，测试固定当前上游行为或标记已知限制。
  - 给定权限请求中 client 取消，当 prompt 返回，那么记录 ACP 错误或 README 中的“重启会话”路径，不留下未处理的异常。
  - 给定子进程 stdout 捕获，当跑一次 `serve`（monkeypatch `run_agent` 或真实 stdio），那么 stdout 只有 JSON-RPC 行或为空，没有 Rich/日志文本。
  - 给定 README 的 Zed 配置，当按文档启动，那么命令、参数和 key 环境变量完整。
- **Verification:** `tests/test_acp_server.py` 全绿；真实编辑器/Toad 手工冒烟通过并记录输出和退出码。

## Verification Contract

| 检查 | 命令 | 适用 |
|---|---|---|
| Lint | `uv run ruff check .` | 全部改动 |
| 测试与覆盖率 | `uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing` | 全部改动，覆盖率 >=90 |
| 聚焦 ACP 测试 | `uv run pytest tests/test_acp_server.py -q` | U2、U3、U4、U5 |
| 聚焦 CLI 测试 | `uv run pytest tests/test_cli.py -q` | U3 |
| 聚焦 agent 测试 | `uv run pytest tests/test_agent.py -q` | U1 |
| Lock 一致性 | `uv sync --frozen` | U1 及开 PR 前 |
| 代码审查 | `/ce-code-review` 分支 diff | 开 PR 前，按 `AGENTS.md` 修 P0/P1 |
| 手工冒烟 | Zed 或 Toad：新建会话、普通回答、`execute` 批准/拒绝、`write_file` 投影、取消、重启后 `session/load`、cwd 不一致、断开退出 | U3、U4 |

手工冒烟需要记录实际观察到的 stdout 是否只有 JSON-RPC、工具卡片、权限卡和退出码；不能只看单元测试。

## Definition of Done

- R1-R14 全部满足，U1、U2、U5、U3、U4 的描述和测试场景都落地。
- `uv run ruff check .`、`uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing` 和 `uv sync --frozen` 通过；覆盖率不低于 90%。
- ACP 模式下 stdout 只有协议帧；README 和 `--help` 与实现一致。
- `.omn` 的 symlink/junction 拒绝和 `.gitignore` 行为在 ACP 路径同样生效；会话文件和 `acp.sqlite` 被说明为敏感数据。
- 现有 CLI 行为、退出码和测试不变；没有无关依赖升级。
- 没有遗留的实验代码、临时探针或死分支；`session/delete` 的清理路径有测试。
- 按 `AGENTS.md` 开 PR，CI 绿，审查发现的 P0/P1 已修复。
