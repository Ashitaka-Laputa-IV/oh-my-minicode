---
title: HITL 工具审批 - Plan
type: feat
date: 2026-12-06
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
deepened: 2026-12-06
---

# HITL 工具审批 - Plan

## Goal Capsule

- **Objective:** 用户在 `omn` 运行中能看到任何有副作用的工具调用将要做什么，并在执行前决定放行或拒绝；无人值守时行为明确：没有 `--yes` 就拒绝，有 `--yes` 才放行。
- **Means:** 用 deepagents 0.7.44 的 `interrupt_on` 接出现有 SQLite checkpointer 的中断，由 CLI 注入审批策略（KTD1、KTD2）。
- **Authority:** 2026-12-06 会话确认的范围；`AGENTS.md` 的分支、验证与 PR 规则；LangChain 官方文档与安装包源码。
- **Execution profile:** 一个 PR，base `main`，当前分支 `feat/Trace`；四个实现单元按顺序落地。
- **Stop conditions:** 发现已定决策不可行；需要新增依赖或升级 deepagents；审批无法在现有 checkpointer 上恢复。
- **Who finishes:** `ce-work` 实现、跑测试、更新文档，并按 `AGENTS.md` 开 PR。

## Product Contract

### Summary

给 `omn` 加工具审批：`execute`、`write_file`、`edit_file`、`delete` 在执行前暂停；终端里逐项批准或拒绝，脚本里默认拒绝，`--yes` 全放行。只读工具不受影响，进度和最终回答都直接输出。

### Problem Frame

当前 `omn` 的 execute 直接以调用者权限运行 shell，文件写入和删除也没有确认。模型判断错一次，代价是真实命令和真实文件。用户需要看到即将执行的内容并保留最终决定权，同时不能破坏现有的脚本、管道和退出码契约。

### Requirements

**工具审批**

- R1. `execute`、`write_file`、`edit_file`、`delete` 在执行前必须暂停并取得本次调用的批准；`ls`、`read_file`、`glob`、`grep` 不暂停。
- R2. 终端模式（stdin 是 TTY）逐项显示工具名和参数；只有 `y`/`yes`（忽略大小写和首尾空白）批准，其他输入拒绝。
- R3. 非终端模式且没有 `--yes` 时，所有受控调用自动拒绝，并给出启动提示和逐项拒绝记录。
- R4. `--yes` 在终端和非终端都自动批准受控调用，不读取 stdin；只对本次调用有效。
- R5. 拒绝作为工具结果返回模型，并明确要求不要重试；模型可以改用不绕过审批的替代做法，或给出最终回答。

**批处理与生命周期**

- R6. 一次暂停包含多个受控调用时，逐项收集决定；只有收集齐全部决定才恢复，绝不提交部分批次。
- R7. 一次运行可以有多次暂停；必须循环到流结束，不设次数上限。
- R8. 多个并行中断必须全部收集，并按中断 ID 一次恢复。
- R9. EOF 或 Ctrl-C 发生在审批提示时，放弃本次调用：不执行任何受控工具，退出码 1，输出一行说明。
- R10. 进程在暂停中退出后，同一 session 的下一次运行可以继续；遗留调用由 deepagents 标记为未完成，不需要恢复参数。

**输出与安全**

- R11. 进度、审批提示、参数、决定和最终回答都写 stdout；错误信息写 stderr。
- R12. 审批显示必须脱敏 API key；内容型参数使用带标记的预览。
- R13. 文档体系必须覆盖审批、非终端行为、`--yes` 和退出码：系统提示描述模型侧的审批和拒绝行为，`--help` 描述参数和退出码摘要，README 提供完整说明。
- R14. 拒绝且最终回答存在时退出码 0；没有最终回答、审批中止或中断结构非法时退出码 1；启动前错误仍为 2。

### Key Decisions

- KD1. **审批覆盖四个有副作用工具**（session-settled: user-approved — chosen over execute-only: 文件写入和删除同样会改用户工作区）。Governs R1.
- KD2. **只提供批准或拒绝**（session-settled: user-approved — chosen over edit/respond and approve-all-for-session: CLI 保持最小且决定可审计）。Governs R2.
- KD3. **非终端默认拒绝，`--yes` 显式放行**（session-settled: user-directed — chosen over non-TTY auto-approve: 无人值守时默认安全）。Governs R3, R4.
- KD4. **拒绝是工具结果，不是 CLI 失败**；有最终回答时退出 0。Governs R5, R14.

### Key Flows

- F1. 交互式审批
  - **Trigger:** 模型提出受控工具调用。
  - **Steps:** 流里出现中断；CLI 显示逐项 `[i/N]` 动作；用户输入 `y` 或拒绝；全部决定收齐后一次恢复。
  - **Outcome:** 批准的工具执行；拒绝的调用收到 ToolMessage，模型继续。
  - **Covered by:** R1, R2, R5, R6, R11.
- F2. 非交互或 `--yes`
  - **Trigger:** stdin 不是 TTY，或者传了 `--yes`。
  - **Steps:** 不读 stdin；没有 `--yes` 时全部拒绝并记录，有 `--yes` 时全部批准并记录；循环到最终回答。
  - **Outcome:** 行为可预测，进度和最终回答都可见。
  - **Covered by:** R3, R4, R7, R14.
- F3. 审批中途退出
  - **Trigger:** 提示时 EOF 或 Ctrl-C。
  - **Steps:** 丢弃已收集的决定；不恢复，不执行受控工具。
  - **Outcome:** 退出 1；下一次同 session 运行会修补遗留调用。
  - **Covered by:** R9, R10.

### Acceptance Examples

- AE1. 给定终端里有一个待批准的 `execute`，当用户输入 `n`，那么命令不执行，输出显示 `rejected: execute`，模型收到拒绝结果，最终回答存在时退出 0。Covers R2, R5, R14.
- AE2. 给定非终端且没有 `--yes`，当模型调用 `write_file`，那么文件不写入，输出显示非交互提示和 `rejected (non-interactive): write_file`，运行仍可给出最终回答并退出 0。Covers R3, R14.
- AE3. 给定同一模型回合里有两个受控调用，当用户批准第一个、拒绝第二个，那么只有第一个执行，一次恢复携带恰好两个决定。Covers R6.

### Success Criteria

- 四个受控工具在真实图中各触发一次暂停；只读工具不触发。
- 审批、拒绝、`--yes`、非终端和多动作批处理都有自动化测试，且进度和最终回答都可见。
- 非终端无 `--yes` 时不读取 stdin、不执行受控工具，并留下可审计的输出记录。
- 现有测试和 CI 通过，不新增依赖。

### Scope Boundaries

- 不做：恢复上一次进程的待审批调用、`--resume`、会话级“全部批准”、编辑参数或 `respond`、TUI 或分页器。
- 不做：把审批当沙箱；不承诺 exactly-once；不覆盖 `execute` 内部再发起的子进程。
- 不给 `task` 单独加 gate；声明式子代理继承顶层配置。
- **Deferred to Follow-Up Work:** 更长的内容预览或分页、并发 session 锁、审批历史审计文件。
- **Considered and not built:** 对只读工具也审批（无风险且噪音大）；给 `task` 单独加 gate（会覆盖继承配置）；审批参数编辑（CLI 复杂度和测试面过大）。

### Dependencies

- 现有 `SqliteSaver` checkpointer、deepagents 0.7.44、langchain 1.5.2、langgraph 1.2.25；不升级。
- `AGENTS.md` 规定的 ruff、pytest 和 PR 流程。

### Sources

- LangChain 文档：deepagents HITL（https://docs.langchain.com/oss/python/deepagents/human-in-the-loop）、LangChain HITL（https://docs.langchain.com/oss/python/langchain/human-in-the-loop）、LangGraph interrupts（https://docs.langchain.com/oss/python/langgraph/interrupts）。
- 安装包源码：`deepagents/graph.py` 的 `interrupt_on` 与子代理继承；`langchain/agents/middleware/human_in_the_loop.py` 的决定处理；`langgraph/pregel/_loop.py` 的恢复规则。
- 仓库：`src/oh_my_minicode/agent.py`、`src/oh_my_minicode/cli.py`、`tests/test_agent.py`、`tests/test_cli.py`、`README.md`。

## Planning Contract

### Key Technical Decisions

- KTD1. 用 `create_deep_agent(interrupt_on=...)`，每个受控工具显式配置 `allowed_decisions=["approve", "reject"]`。理由：内置中间件、现有 checkpointer 可用、声明式子代理自动继承；传 `True` 会开放 `edit`/`respond`，违反 KD2。
- KTD2. `run()` 负责收集所有中断、显示审批、验证决定；单个中断按官方示例用 `{"decisions": [...]}` 恢复，多个中断才按 ID 映射。CLI 注入一个返回布尔值的决定回调，`None` 表示没有审批人。理由：流和恢复逻辑集中在一处，CLI 只处理终端策略。
- KTD3. `build_agent` 默认安装 gate；测试可以通过参数显式关闭；gate 存在但没有 checkpointer 时构建即报错。理由：失败关闭，避免产生无法恢复的暂停。
- KTD4. 审批展示里，`execute` 和 `delete` 显示完整参数；`write_file`、`edit_file` 的内容字段显示带长度标记的预览；参数沿用现有 API key 脱敏。现有的工具进度和工具结果保持现有输出，不做额外转义。非交互和 `--yes` 不显示审批动作。理由：审批要让人看清关键命令，但不把显示层做成第二个安全系统。
- KTD5. 交互判定只要求 stdin 是 TTY；`--yes` 优先于 TTY；非交互且没有 `--yes` 时使用拒绝回调。理由：没人输入时继续等待会假死。
- KTD6. 保持退出码 0/1/2 契约：拒绝且有最终回答为 0；审批中止或非法中断为 1；启动错误为 2。理由：与 README 和现有测试一致。

### High-Level Technical Design

```mermaid
sequenceDiagram
  participant M as Model
  participant G as DeepAgent graph
  participant R as run()
  participant C as CLI decider
  participant U as User
  M->>G: 受控工具调用
  G-->>R: __interrupt__（HITLRequest）
  R->>R: 收集本轮所有中断
  loop 每个动作
    R->>U: 输出 [i/N] 动作详情
    R->>C: decide(action)
    C->>U: 输出 [y/N]
    U-->>C: y / n / EOF / Ctrl-C
    C-->>R: True / False / 中止
    R->>U: 输出 approved/rejected
  end
  R->>R: 校验决定数量与类型
  R->>G: Command(resume={decisions}) 或按 ID 映射
  G->>G: 执行批准的工具或生成拒绝 ToolMessage
  G-->>R: 下一轮更新或最终回答
```

### System-Wide Impact

- **输出契约:** 审批提示、动作、决定、进度和最终回答都写 stdout；错误信息写 stderr。现有 CLI 测试和管道用法需要相应调整。
- **Session 与 checkpointer:** 暂停状态写进现有 SQLite；进程退出后下一次同 session 运行会修补遗留调用，但历史里会留下“did not complete”。`.omn/` 里的明文历史可能包含审批参数，安全说明不能放松。
- **子代理:** 声明式 `general-purpose` 继承顶层 gate，父流负责暂停和恢复；审批提示拿不到可靠子代理来源，最多依赖前一行 `tool: task` 进度。
- **脚本与 CI:** 非 TTY 且没有 `--yes` 时，受控动作全部拒绝；随后有最终回答则退出 0，没有最终回答则退出 1。启动提示和逐项拒绝记录是脚本唯一的可见信号，非交互拒绝不打印参数。`--yes` 是显式、单次的选择。
- **安全边界:** 审批是人工复查点，不是沙箱；交互式显示参数时会沿用现有 API key 脱敏，但预览可能被截断，`execute` 仍以调用者权限运行。非交互和 `--yes` 不显示审批动作。不承诺 exactly-once，崩溃可能留下部分副作用。
- **并发:** 一个打开的审批提示算一次正在运行的 `omn`；同 session 再启动会丢弃待审批调用。SQLite 锁不能当作协调机制。
- **文档一致性:** 系统提示、`--help`、README 和实际退出码必须同时更新，否则模型会请求文本审批或用户会误解脚本行为。

### Risks & Dependencies

- **批处理恢复写坏状态:** 决定数必须与动作数一致，并且只在全部收集完后调用恢复；否则待审批状态会被坏值污染，后续正确恢复也可能继续报错。U2 的校验必须在恢复之前执行。
- **无暂停上限:** 每次恢复都会重置单次流的 recursion limit；模型持续调用受控工具时可能一直暂停，需要用户 Ctrl-C 或外部超时终止。
- **审批显示误导:** 截断、未脱敏 secret 或超长内容都可能让用户批准没看清的动作。U2 负责完整显示关键命令、带标记预览和现有脱敏；README 说明预览不是执行副本。
- **脱敏不是防泄漏:** 现有脱敏只替换字面 API key；模型可以把其他凭据或编码后的值放进参数。交互式审批提示应按敏感信息处理，非交互和 `--yes` 不显示动作；README 不承诺数据防泄漏。
- **控制字符未额外处理:** 审批提示和普通工具输出都只做 API key 脱敏，不转义控制字符，恶意内容仍可能干扰终端。这是按用户要求接受的简化。
- **版本假设:** 当前依赖固定 deepagents `<0.8`，批处理模式和 `HITLRequest` 结构按 0.7.44 设计；升级前需要重新验证中断和恢复形状。本计划不升级依赖。
- **无 checkpointer 的死路:** 有 gate 但没有 checkpointer 时暂停无法恢复。U1 在构建阶段失败关闭。
- **中断后继续:** 下一次运行能修补遗留调用，但旧动作可能已经产生部分副作用；README 保留“把 `.omn/` 当敏感目录、必要时换新 session”的警告。

### Assumptions

- 模型可能连续多次调用受控工具；不设暂停上限，由用户或外部超时终止。
- 在 `<0.8` 的版本约束内，`HITLRequest` 的 `action_requests` 和 `review_configs` 结构保持稳定。
- `write_file`/`edit_file` 的预览不是执行内容的完整副本；真正执行的是模型参数，README 会说明这一点。
- 一个批次的审批只在全部动作都有决定后才生效。

### Implementation Constraints

- 新增的用户可见文字保持中文，与 README 和 `--help` 一致。
- 不新增依赖；不用 `input(prompt)`；审批输出不能用会吞掉 I/O 错误的进度写入函数。
- 审批提示经过 API key 脱敏；不额外转义控制字符，普通工具进度和结果保持现有输出。
- 非交互和 `--yes` 不显示审批动作，直接按策略处理。
- 保留现有最终回答检测和 `NoFinalAnswerError`。
- 进度、审批提示、参数、决定和最终回答都直接输出；错误信息写 stderr。
- 不改无关文件。

## Implementation Units

### U1. 启用默认审批 gate 并更新系统提示

- **Goal:** 让真实 agent 默认对四个有副作用工具暂停，同时把新的审批契约写进系统提示。
- **Requirements:** R1, R13.
- **Dependencies:** 无。
- **Files:** `src/oh_my_minicode/agent.py`, `tests/test_agent.py`.
- **Approach:**
  - 定义受控工具集合和默认 gate；每个工具只允许 `approve`/`reject`，每次构建返回新的映射。
  - `build_agent` 默认安装 gate；保留一个参数让不测试审批的用例显式关闭；gate 存在但没有 checkpointer 时立即报错，不生成无法恢复的图。
  - 只把 gate 传给顶层 `create_deep_agent`，不在子代理配置里覆盖。
  - 系统提示保留“命令是非交互式的”，补充：受控工具由外层 CLI 审批；被拒绝时不要重试，也不要用另一个工具绕过。系统提示负责模型行为，不承担 README 的完整退出码说明。
  - 更新现有测试里所有未传 checkpointer 的 `build_agent` 调用：不测试审批的传关闭参数；测试 gate 配 checkpointer。
- **Patterns to follow:** 现有 `build_agent`、`build_system_prompt` 和 `tests/test_agent.py` 的 `FakeModel` 用法。
- **Test scenarios:**
  - 默认配置加 checkpointer 后，图里存在 `HumanInTheLoopMiddleware.after_model` 节点。
  - gate 的键恰好是 `execute`、`write_file`、`edit_file`、`delete`，值是批准/拒绝。
  - gate 存在但没有 checkpointer 时构建抛错；显式关闭 gate 时可以不带 checkpointer 构建。
  - 系统提示包含审批、拒绝后不重试和“非交互”约束。
- **Verification:** 聚焦的 agent 测试通过；现有只读工具测试不需要 checkpointer。

### U2. 在 run() 中收集中断、显示审批并恢复

- **Goal:** 让一次运行能跨任意多次暂停继续，逐项收集决定，并拒绝不完整或非法的恢复。
- **Requirements:** R1, R2, R5, R6, R7, R8, R9, R11, R12.
- **Dependencies:** U1.
- **Files:** `src/oh_my_minicode/agent.py`, `tests/test_agent.py`.
- **Approach:**
  - 在流循环里收集每个 `__interrupt__` 更新中的全部中断，等当前流结束后再恢复，不在生成器中途跳出。
  - 交互模式下，对每个中断的每个动作显示 `[i/N]`、工具名、脱敏后的参数；`execute`/`delete` 显示完整参数，文件内容显示带长度标记的预览。非交互或 `--yes` 不显示动作。
  - 每个动作调用 CLI 注入的决定回调；回调缺失时拒绝。收集齐本轮所有决定后，单个中断用 `{"decisions": [...]}`，多个中断按 ID 组成一次恢复请求。
  - 恢复前校验：每个中断都有决定、决定数与动作数一致、类型只有批准/拒绝、且被 `review_configs` 允许；任一失败在调用流之前报错。
  - 决定确定后、恢复之前，输出一行 `approved: <tool>`、`rejected: <tool>` 或 `rejected (non-interactive): <tool>`；不写参数。
  - 拒绝时给模型明确反馈：未执行、不要重试；可以改用不绕过审批的替代做法，或给出最终回答。
  - 现有 `model`/`tools` 进度和工具结果保持现有输出和截断方式。
  - 中断结构不是预期的 `HITLRequest` 时失败关闭，绝不自动批准或发送空决定。
- **Patterns to follow:** 现有 `run()` 的 `model`/`tools` 进度输出、`_format_args`、`_redact`、`_truncate` 和 `NoFinalAnswerError`。
- **Test scenarios:**
  - 四个受控工具各触发一次暂停；`read_file` 不触发，也不调用决定回调。
  - 批准后工具执行；拒绝后没有副作用，模型收到“不要重试”的结果。
  - 同一回合两个受控调用：两次提问，一次恢复恰好携带两个决定；只执行批准的那个。
  - 动作与审阅配置不匹配时，在恢复前抛错，不触发中间件的 `ValueError`。
  - 单个中断用官方 `{"decisions": [...]}` 恢复；两个中断按 ID 一次性恢复；同一运行里第二次暂停会再次询问。
  - 子代理里的受控调用在父流里暂停；批准和拒绝都能回到父级最终回答。
  - 参数里的 API key 被脱敏；长 `execute` 命令不被 500 字截断；长文件内容显示预览和总长度。
  - 每次决定后输出出现 `approved: <tool>` 或 `rejected: <tool>`；非交互拒绝出现 `rejected (non-interactive): <tool>`。
  - 子代理里的拒绝也让子代理收到“不要重试”，父级仍能给出最终回答。
  - 未知中断结构时失败退出，不恢复。
- **Verification:** 批准路径产生真实文件/命令结果；拒绝路径没有副作用；进度、审批和最终回答都出现在输出里。

### U3. CLI 审批策略：TTY、--yes、中止

- **Goal:** 把终端判断、`--yes`、提示读取和退出码映射接到 `run()` 的决定回调上。
- **Requirements:** R3, R4, R9, R13, R14.
- **Dependencies:** U2.
- **Files:** `src/oh_my_minicode/cli.py`, `tests/test_cli.py`.
- **Approach:**
  - 增加 `--yes`，在帮助和 epilog 里说明它会跳过审批、只对本次运行有效，并列出退出码。
  - 决定策略：`--yes` 返回批准；stdin 是 TTY 时逐项提示并读取一行，只有 `y`/`yes` 批准；否则返回空策略并先打印一次非交互提示。
  - 提示写入后刷新；读取遇到 EOF、Ctrl-C 或 I/O 失败时抛出审批中止，不恢复、不执行受控工具。
  - 把审批中止、非法中断映射到退出 1，并给出简洁错误；保留 0/1/2 的其余语义。
- **Patterns to follow:** 现有 `build_parser`、`_reconfigure_streams`、`main` 的参数校验和异常映射；`tests/test_cli.py` 的 monkeypatch 风格。
- **Test scenarios:**
  - `--yes` 的策略对所有动作返回批准，且不读取 stdin。
  - 非 TTY 且没有 `--yes` 时策略为空，输出有启动提示。
  - 模拟 TTY 输入 `y`、`yes`、`Y` 批准；空行、`n`、`no`、其他文本拒绝。
  - 模拟 TTY 的 EOF 和 Ctrl-C：抛出审批中止，CLI 退出 1，没有最终回答。
  - 交互式拒绝且有最终回答时退出 0；没有最终回答时退出 1。
  - `--help` 包含 `--yes` 和审批说明。
- **Verification:** CLI 测试不依赖真实终端；`fake_run` 记录收到的决定策略；输出同时包含进度和最终回答。

### U4. 更新文档并加遗留暂停回归

- **Goal:** 让用户知道审批怎么工作、脚本里会发生什么、退出码代表什么，并证明中断后的 session 可以继续。
- **Requirements:** R10, R13.
- **Dependencies:** U2, U3.
- **Files:** `README.md`, `tests/test_agent.py`.
- **Approach:**
  - README 是完整参考：增加 `--yes` 用法、审批章节（TTY/非 TTY/`--yes`）、批量规则、退出码、session 中断后的行为、并发限制和安全边界。
  - 明确审批不是沙箱、预览不是执行内容的完整副本、不承诺 exactly-once；`--yes` 会移除人工复查。审批内容按敏感信息处理；脱敏只覆盖字面 API key，不承诺阻止其他凭据或编码后的泄漏。
  - 系统提示负责模型行为，`--help` 负责参数和退出码摘要，README 负责完整说明；三者在重叠主题上保持一致。
  - 新增回归测试：在真实 checkpointer 上暂停、关闭、用同一 session 开新任务；旧调用不产生副作用，历史里出现“did not complete”，新任务可以继续。
- **Patterns to follow:** README 现有的退出码、session 和安全边界章节；`build_checkpointer` 的临时目录测试。
- **Test scenarios:**
  - 暂停后关闭 checkpointer，旧文件没有写入；重新打开同一 session 跑新任务成功。
  - 新任务的历史里能看到遗留调用被标记为未完成。
  - 新任务自己的受控调用仍然会暂停。
- **Verification:** 回归测试通过；README 与 `--help`、系统提示的描述一致。

## Verification Contract

| 检查 | 命令 | 适用 |
|---|---|---|
| Lint | `uv run ruff check .` | 全部改动 |
| 测试 | `uv run pytest -q` | 全部改动 |
| 聚焦 agent 测试 | `uv run pytest tests/test_agent.py -q` | U1、U2、U4 |
| 聚焦 CLI 测试 | `uv run pytest tests/test_cli.py -q` | U3 |
| 代码审查 | `/ce-code-review` 分支 diff | 开 PR 前，按 `AGENTS.md` 修 P0/P1 |
| 手工冒烟 | 真实终端批准/拒绝；管道无 `--yes`；管道 `--yes`；提示时 Ctrl-C；同 session 中断后重跑；两个并行子任务都触发审批 | U2、U3、U4 |

手工冒烟需要记录实际观察到的输出和退出码；不能只看单元测试。

## Definition of Done

- R1-R14 全部满足，四个实现单元的描述和测试场景都落地。
- `uv run ruff check .` 和 `uv run pytest -q` 通过；不新增依赖。
- 审批提示、进度和最终回答都直接输出；错误信息写 stderr。
- 文档体系覆盖 R13：系统提示说明模型侧的审批和拒绝行为，`--help` 说明参数与退出码，README 是审批、非终端、`--yes` 和退出码的完整参考；重叠部分不矛盾。
- 没有遗留的实验代码、临时探针或死分支；审批显示和恢复逻辑没有重复实现。
- 按 `AGENTS.md` 开 PR，CI 绿，审查发现的 P0/P1 已修复。
