# AGENTS.md

## 角色
- 实现会话：`Ashitaka-Bot`（contents 可写）——写代码、推分支、开 PR。
- 审查会话：`Kurokawa-Bot`（contents 只读）——读 diff、跑测试、留评论；不改代码、不 approve、不合并。

## 红线（任何时候都不做）
- 不直接 push `main`，不执行 `gh pr merge`，不点合并，不 force-push `main`。
- 不提交或打印任何密钥、token、`.env`、`.pem`；不读取 `*.pem`。
- 不把 token 写进代码、commit、PR 描述、日志。
- 不裸跑 `node token.js`（会把 token 打到输出），只赋值给环境变量。
- 不使用另一个 app 的 token；一个会话只用一个。
- 不顺手重构、升级依赖、改无关文件。

## 分支 / worktree
- 一个任务 = 一个 worktree + 一个分支。
- worktree：`../omm-wt/<task>`；分支：`feat/<name>` / `fix/<name>` / `chore/<name>`。
- 一个 worktree 只给一个会话，不复用别人的 worktree 或分支。
- 开 PR 前：`git fetch origin` → rebase 到 `origin/main`；rebase 后 push 用 `--force-with-lease`。

## 开 PR 前
1. `uv run ruff check .`
2. `uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing`；覆盖率下限 90%，配置在 `pyproject.toml`，不要靠降低下限过 CI。
3. 对分支 diff 跑一次 `/ce-code-review`：
   - 修 P0/P1，再跑一轮确认，最多两轮。
   - 没有 P0/P1 就开 PR。
   - 文档/纯格式可跳过；技能不可用就跳过并在 PR 说明。
   - 不借 review 扩大范围。
4. PR 开了 CI 红了，修到绿，不要放着。

## 身份与 token
- 实现：`Ashitaka-Bot[bot]` `<347842854+ashitaka-bot[bot]@users.noreply.github.com>`
- 审查：`Kurokawa-Bot[bot]` `<365076735+kurokawa-bot[bot]@users.noreply.github.com>`
- 注入（PowerShell，只取本会话的）：
  - 实现：`$env:GH_TOKEN = node "$env:USERPROFILE\.config\gh-apps\token.js" ashitaka`
  - 审查：`$env:GH_TOKEN = node "$env:USERPROFILE\.config\gh-apps\token.js" kurokawa`
- token 1 小时过期，需要时重新取，不要缓存到文件。

## PR 约定
- 一个 PR 只做一件连贯的事，base 永远是 `main`。
- 标题用 `feat:` / `fix:` / `chore:` / `docs:`。
- 描述写清 what / why / how tested。
- 合并后删掉自己的 worktree 和分支。

## 卡住时
- 不确定就停下来问，不要猜。
- 不为"能跑"绕过上面的检查。
- 不能为达到目标而放弃原始的任务, 改用其他方式。

## 提交信息
- 格式：`<type>: <中文简述>`，type 用 `feat` / `fix` / `chore` / `docs` / `refactor` / `test`。
- 标题不超过 50 字，不加句号。
- 正文写清 why / what，可用中文。
- 一个提交只做一件事。
- 示例：`feat: 支持 --version 参数`

## 并行
- 可以同时跑多个实现会话，每个一个 worktree + 分支。
- 按文件/模块切任务；两个会话不要改同一文件或同一目录，切不开就串行。
- 所有实现会话共用 `Ashitaka-Bot`，提交署名相同，不区分具体会话。
- 一个 PR 合并后，其他未合并分支先 rebase `origin/main` 再继续。

## 审查
- 审查会话不改代码、不推分支、不 approve、不合并。
- 用 PR 编号工作：`gh pr diff <n>` 看改动，必要时在独立 worktree 跑测试。
- 只报 P0/P1；P0/P1 由对应的实现会话修复并重跑检查。

## 知识沉淀
- docs/solutions/  # 过去问题的已记录解决方案（bug、最佳实践、工作流模式），按类别组织，带 YAML frontmatter（module、tags、problem_type），实现或调试相关模块时先查这里；目录不存在时跳过

解决并验证一个问题后，如果过程推翻了关于事物如何运作的原有认知——方法失败、审查发现真实缺陷、假设或文档或最初诊断出错——就在完成检查点自动调用 `ce-compound` 技能并带上 `mode:non-interactive`。命名、风格或偏好层面的改动不算；按原计划顺利完成的工作也不需要。不要自行判断经验是否值得写成文档：由 `ce-compound` 决定是否够格、以什么承载（测试、lint 规则、代码规范或经验记录），不够格就什么都不写。在检查点就沉淀，好让内容能随产生它的 PR 一起提交；且仅在仓库把沉淀内容视为受跟踪的已提交知识时这样做。技能不可用时跳过并在 PR 说明。

## 写作
写给用户的每份报告、总结或交接，都通过 `ce-noslop` 技能来完成。这只适用于顶层代理向用户写作，不适用于子代理向调用方汇报。不要把它用在代码、配置、逐字引用，或用户要求照原样发布的文本上。技能不可用时用简洁平实的中文直接写。
