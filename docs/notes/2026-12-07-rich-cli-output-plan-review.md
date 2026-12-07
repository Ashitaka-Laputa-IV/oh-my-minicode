# Rich CLI 输出计划审阅稿

计划原文：`docs/plans/2026-12-07-1925-feat-rich-cli-output-plan.md`

## 一句话

把 `omn` 的工具进度、审批提示和最终回答改成 MiniCode 的 rich 样式，不引入 MiniCode 的其他功能，也不改审批与退出码。

## 会看到的变化

- 工具调用从 `tool: <name> <json>` 变成 `-> <name> <args>`：箭头和工具名高亮，参数变暗。
- 工具结果变成 `<- <name> <summary>`：绿色箭头，摘要压成一行并变暗。
- 审批提示加颜色，`[i/N]`、参数预览、截断和脱敏文案保持不变。
- 终端里的最终回答渲染成 Markdown；管道或重定向时输出原文。
- 进度和最终回答在 stdout；审批提示、启动提示和错误在 stderr。

## 不做的事

不搬 MiniCode 的 REPL、reasoning/thinking 输出、`--no-thinking`、provider 选择参数，也不把进度分流到 stderr。审批提示改到 stderr，避免 stdout 被管道时提示不可见却阻塞；审批语义、截断上限、脱敏规则、退出码和会话行为都不动。

## 需要你判断的地方

1. **旧 `tool:` 前缀会被替换。** 这是有意的格式变化，仓库内没有找到依赖旧前缀的脚本；如果你在仓库外有解析 stdout 的脚本，现在需要保留兼容标记。
2. **终端判断按实际流做。** 用 `sys.stdout.isatty()` 一类判断并显式传 `force_terminal`，避免 `FORCE_COLOR=1` 把重定向输出误判成终端。
3. **非终端最终回答绕过 rich。** 这样制表符和 `:rocket:` 原样保留。工具参数和审批预览仍走 rich，制表符会被展开成空格，这是已知的小差异。审批预览里的换行和 ANSI 控制字符会转成 `\xNN` 字面文本，防止伪造提示或清屏。

## 三个实现单元

- **U1 进度与审批**：加 `rich` 依赖；`run` 接收可选 `Console`，改造工具行和审批行；更新 `tests/test_approval.py` 与 `tests/test_agent.py` 的旧进度断言。
- **U2 CLI 收尾**：创建 stdout/stderr 两个 Console；终端渲染 Markdown，非终端直写原文；错误单行、长行不折行；审批提示改用 Console 输出。
- **U3 文档**：更新 README，说明箭头进度、终端 Markdown、管道原文和 stdout/stderr 边界。

## 验证方式

- `uv run ruff check .`
- `uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing`，覆盖率下限 90%
- `uv sync --frozen`
- 新增测试覆盖：旧断言迁移、终端/非终端回答、`FORCE_COLOR` 重定向、长行不折行、emoji shortcode 与制表符。

## 已知风险

- rich 在 Windows 非 UTF-8 控制台下的中文输出没有自动测试，计划把它留作停止条件。
- `rich` 是新增运行时依赖，`uv.lock` 会一起更新。
- 工具预览里的制表符会显示成空格，文件实际写入内容不受影响。

## 审阅重点

先看“需要你判断的地方”三点，再看 U2 的终端判断和非终端直写；这两处决定管道输出是否真的保持原文。
