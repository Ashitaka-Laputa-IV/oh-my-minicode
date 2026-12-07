---
title: Rich CLI Output - Plan
type: feat
date: 2026-12-07
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Rich CLI Output - Plan

## Goal Capsule

- **Objective:** 在终端运行 `omn` 时，工具调用、工具结果、审批提示和最终回答按 MiniCode 的视觉层次呈现；把输出重定向到文件或管道时，文本不带样式，最终回答仍是可读原文。
- **Means:** 用 `rich` 的 `Console` 复刻 MiniCode 的箭头、暗色参数和 Markdown 回答，同时保留现有单次 CLI、输出流向和重定向时的原文回答（KD1–KD2、KTD1–KTD3）。
- **Authority:** 本次会话确认的范围；`AGENTS.md` 的分支、验证与 PR 规则；`MiniCode/src/minicode/cli.py` 的呈现方式。
- **Execution profile:** 一个 PR，base `main`，当前分支 `feat/tui-2`；三个实现单元按顺序落地。
- **Stop conditions:** rich 在 Windows 非 UTF-8 终端下破坏现有中文输出；呈现改动需要新增 CLI 参数或改动审批语义；测试捕获方式无法在不重写现有测试的前提下工作。
- **Who finishes:** `ce-work` 实现、跑测试、更新文档，并按 `AGENTS.md` 开 PR。

## Product Contract

### Summary

把 `omn` 的纯文本进度换成 MiniCode 风格的 rich 输出：工具调用 `->`、工具结果 `<-`、彩色审批、终端内渲染的 Markdown 最终回答。进度和最终回答写 stdout；审批提示、启动提示和错误写 stderr。审批、退出码和脱敏边界不变。

### Problem Frame

现在的进度行统一是 `tool: <name> <json>`，调用和结果混在一起，长参数和结果很难扫读；最终回答无论终端还是管道都按原文打印。MiniCode 用箭头区分方向、用暗色压低细节、在终端渲染 Markdown，读起来更快。这个计划只搬呈现方式，不搬 MiniCode 的 REPL、reasoning 输出或 stderr 分流。

### Requirements

**进度输出**

- R1. 模型发起工具调用时输出一行 `-> <tool> <args>`：箭头和工具名高亮，参数暗色并做 JSON 语法高亮；参数展示截断到 160 字符，保留 API key 脱敏。
- R2. 工具返回时输出一行 `<- <tool> <summary>`：箭头绿色、工具名高亮、摘要暗色；摘要压成单行并截断到 200 字符，保留脱敏。
- R3. 审批提示和决定写 stderr，使用 rich 着色（“需要批准”、参数与预览、决定结果），保留 `[i/N]`、字段名、预览截断、脱敏和 `批准执行？[y/N]` 的读取方式；模型/工具文本先转义控制字符。
- R4. 最终回答在终端用 Markdown 渲染；非终端（管道、重定向）直接输出原文，包括制表符和 emoji shortcode。

**错误与兼容性**

- R5. 启动提示和错误信息使用 rich 着色，文本内容、stderr 去向和退出码不变。
- R6. 进度和最终回答写 stdout，审批提示、启动提示和错误写 stderr；不新增进度分流、REPL、thinking 输出或 CLI 参数。
- R7. 进度、审批、错误和非终端最终回答里的模型/工具文本不得被当作 rich 标记解析；方括号和 emoji shortcode 按原样显示。终端最终回答是例外，按 R4 渲染 Markdown。

### Key Decisions

- KD1. **保留进度和最终回答的 stdout 流向，审批提示改走 stderr**（chosen over 审批继续写 stdout：stdout 被管道时提示不可见却会阻塞输入；也 chosen over MiniCode 的全部进度走 stderr：现有脚本按 stdout 读取进度）。Governs R6.
- KD2. **进度行从 `tool:` 改为 `->` / `<-` 是本次有意的呈现变更**（chosen over 保留旧前缀或增加兼容模式：请求就是复刻 MiniCode 的输出，兼容层会新增无人要求的复杂度）。保留的契约是流向、审批、退出码和重定向时的原文回答，不包含旧进度行前缀。Governs R1, R2.

### Success Criteria

- 终端里一次运行能看到箭头进度、彩色审批和渲染后的最终回答。
- `omn --task ... > out.txt` 的 `out.txt` 不含 ANSI，并保留最终回答原文（含制表符和 `:rocket:` 这类 shortcode）。
- `uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing` 全绿且覆盖率不低于 90%；`uv run ruff check .` 通过。

### Scope Boundaries

- 不做：stderr 进度分流、交互式 REPL、reasoning/thinking 输出与 `--no-thinking`、模型或 provider 选择参数、Tracekit 输出的样式改造。
- 不改：审批语义、审批字段、截断上限、脱敏规则、退出码和会话行为。

### Sources

- `MiniCode/src/minicode/cli.py`：`print_update`、`print_final`、`ask_approval` 的箭头、颜色和 Markdown 处理。
- `src/oh_my_minicode/cli.py`、`src/oh_my_minicode/agent.py`：现有输出路径、审批循环和测试接缝。
- `tests/test_cli.py`、`tests/test_approval.py`、`tests/test_agent.py`、`tests/agent_fakes.py`：现有输出断言与 stdout 捕获方式。

## Planning Contract

### Key Technical Decisions

- KTD1. **`Console` 在每次调用时创建，生命周期局部**（chosen over 模块级单例：不需要共享可变状态，也避免缓存的终端/颜色判断跨调用残留；rich 默认会动态读取 `sys.stdout`，`capsys` 和 `redirect_stdout` 两种捕获都有效）。
- KTD2. **外部文本用 `markup=False` / `escape`，终端开启 highlight，保持 emoji shortcode 字面，非终端最终回答直接写流**（chosen over 直接拼 rich 标记或统一走 `Console.print`：工具参数常含 `[...]`；highlight 只加颜色，不改文本；非终端最终回答必须逐字保留）。
- KTD3. **终端判断基于实际流并显式传 `force_terminal`**（chosen over 依赖 `Console.is_terminal`：`FORCE_COLOR` 或 `TTY_COMPATIBLE` 会让重定向输出被判成终端，破坏 R4）。

## Implementation Units

### U1. 引入 rich 并改造进度与审批输出

- **Goal:** 让 `run` 的进度行和审批输出使用 MiniCode 风格的 rich 呈现。
- **Requirements:** R1, R2, R3, R7
- **Dependencies:** 无
- **Files:** `pyproject.toml`, `uv.lock`, `src/oh_my_minicode/agent.py`, `tests/test_approval.py`, `tests/test_agent.py`
- **Approach:**
  - 在 `pyproject.toml` 增加 `rich` 依赖，更新锁文件。
  - 给 `run` 增加可选 `console: rich.console.Console` 参数；未传入时在调用内创建 `Console(soft_wrap=True, highlight=True, emoji=False)`（KTD1、KTD2），并把它传给 `_stream_once`、`_print_progress`、`_build_resume`、`_decisions_for`。
  - `_print_progress` 的模型分支输出 `->` 行，工具分支输出 `<-` 行；工具结果把连续空白压成单行。沿用 160/200 展示截断、`_redact` 和 `_truncate`。
  - 审批相关文本用 rich 着色，原始参数和预览用 `markup=False`；模型/工具文本先经 `_sanitize_display` 把控制字符转成 `\xNN`，保留 `[i/N]`、`需要批准：`、`参数：`、`内容预览：`、`替换前：`、`替换后：`、`全部替换：`、`approved:`、`rejected:` 等现有文案（KTD2）。
- **Patterns to follow:** `MiniCode/src/minicode/cli.py` 的 `print_update`、`ask_approval`；本仓库现有的 `_redact`、`_truncate`、`_preview`。
- **Test scenarios:**
  - 工具调用渲染一行 `->`，包含工具名和参数 JSON；secret 仍被替换为 `[redacted]`。
  - 多行工具结果渲染为一行 `<-`，换行变成空格，超过 200 字符时带省略号。
  - 参数或结果包含 `[red]x[/red]` 时按字面输出，不抛异常、不丢字符。
  - 两个待审批动作仍输出 `[1/2]`、`[2/2]` 和 `需要批准：`，批准与拒绝文案保持不变。
  - 非交互拒绝仍输出 `rejected (non-interactive): <tool>`。
  - `tests/test_agent.py` 里 `tool: write_file` 和 `tool: execute` 的旧进度断言改为 `->` / `<-`；`tool: execute success` 的否定断言同步改成新格式。
  - `run_with_stdout` 的 `redirect_stdout` 能捕获默认 Console 的全部输出。
  - `:rocket:` 这类 emoji shortcode 在工具参数、结果和审批预览里按字面保留。
- **Verification:** 新增测试和更新后的输出断言全部通过；默认捕获路径无回归。

### U2. 改造 CLI 的最终回答、错误和审批提示

- **Goal:** 让 `omn` 在终端渲染 Markdown 回答，并让错误、启动提示和审批提示走 rich。
- **Requirements:** R3, R4, R5, R7
- **Dependencies:** U1
- **Files:** `src/oh_my_minicode/cli.py`, `tests/test_cli.py`
- **Approach:**
  - `main` 在调用时创建两个 `Console(soft_wrap=True, highlight=True, emoji=False)`：stdout Console 传给 `run` 的 `console`，stderr Console 传给 `approval_console` 并用于提示和错误；按实际流传入 `force_terminal`（KTD1、KTD3）。
  - 提取小的 `_print_final(text, console)`：先转义控制字符，再在实际 stdout 是终端时打印 `Markdown(text)`；否则写到 `console.file` 并补换行、flush，不经过 `Console.print`（KTD2、KTD3）。
  - `_make_decider` 接收 stderr Console，提示用 `console.print(..., markup=False, end="")` 输出，仍用 `sys.stdin.readline` 读取；`_is_interactive` 同时要求 stdin 和 stderr 是 TTY，避免 stdout 被管道时提示不可见却阻塞。
  - 错误和启动提示用 stderr Console 着色，保留 `error: <text>`、`非交互环境` 等现有文案、单行形态和退出码。
  - 更新测试替身的 `run` 签名，接收并记录传入的 Console。
- **Patterns to follow:** `MiniCode/src/minicode/cli.py` 的 `print_final`、`print_error`；本仓库现有 `_is_interactive` 和 `_make_decider`。
- **Test scenarios:**
  - 终端 Console 渲染 `# Head` 时不出现字面 `#`，文本内容保留。
  - 非终端 Console 原样输出 `# Head`，超过 80 字符的行不被换行。
  - `FORCE_COLOR=1` 或 `TTY_COMPATIBLE=1` 且输出被重定向时，仍按非终端处理，不输出 ANSI。
  - 非终端最终回答里的制表符和 `:rocket:` 保持原样。
  - `main` 把 Console 传给 `run`，现有进度与最终回答断言仍通过。
  - 交互审批提示仍显示 `批准执行？[y/N]`，写 stderr，`y` 批准，其他输入拒绝。
  - stdin 是 TTY、stderr 是管道时按非交互处理，不读 stdin，受控工具被拒绝。
  - 审批预览里的换行和 ANSI 序列转成 `\x0a` / `\x1b` 字面文本，不能伪造 CLI 行。
  - 运行异常仍输出单行 `error: <text>` 到 stderr，长错误不折行，退出码 1。
- **Verification:** `tests/test_cli.py` 与 `tests/test_approval.py` 全部通过。

### U3. 更新 README 的输出说明

- **Goal:** 文档描述新的进度样式、终端 Markdown 回答和 stdout 行为。
- **Requirements:** R4, R6
- **Dependencies:** U1, U2
- **Files:** `README.md`
- **Approach:** 改写“每次命令只跑一轮……”一段，说明 `->` / `<-` 进度、审批着色、终端 Markdown 与管道原文；明确进度和最终回答写 stdout，审批提示、启动提示和错误写 stderr，旧 `tool:` 前缀已被箭头取代。
- **Test expectation:** none -- 纯文档改动，不影响运行行为。
- **Verification:** README 描述与实现一致。

## Verification Contract

| 检查 | 命令 | 作用 |
|---|---|---|
| Lint | `uv run ruff check .` | 代码风格与未使用导入 |
| 测试与覆盖率 | `uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing` | 行为回归与 90% 覆盖率下限 |
| 依赖锁定 | `uv sync --frozen` | 确认 `uv.lock` 与 `pyproject.toml` 一致 |

## Definition of Done

- U1–U3 完成，`run` 与 `cli` 的输出路径都走 rich Console。
- 更新后的测试套件全绿，包括 `tests/test_agent.py` 的新进度断言；新增覆盖默认 Console 捕获、字面方括号/emoji、终端/非终端最终回答和 `FORCE_COLOR` 重定向。
- lint、测试、覆盖率全部通过，未降低 `pyproject.toml` 的覆盖率下限。
- 没有新增 CLI 参数、stderr 进度分流、REPL 或 thinking 输出。
- README 与实现一致；diff 只包含本计划的 Files 列表。
