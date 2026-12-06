# Shell Policy 精简版（审批用）

完整计划：`docs/plans/2026-12-06-1123-feat-policy-backend-plan.md`

这份只用于快速审阅，不替代完整计划。

## 命名

按你的意见拆开：`policy.py` 放规则和 matcher，`middleware.py` 放 `ShellPolicyMiddleware`，`backend.py` 删除，直接用普通 `CompositeBackend`。策略放在中间件，和官方 Deep Agents Code 的 `ShellAllowListMiddleware` 同一个形状。

## 一句话

在 `execute` 进 shell 前用 `wrap_tool_call` 跑 dcode 风格 allow-list，拦破坏性删除、推 main/强推、丢弃未提交修改、读密钥、提权；文件工具走独立的 `/` `FilesystemBackend` route，再用 `FilesystemPermission` 挡住 `/.env`、`/.env.*`、`.git` 的直接读取和根目录删除。拒绝变成 `ToolMessage(status="error")`，任务继续，其他行为不变。

## 会不会被其他中间件绕过

- `execute` 走 `LocalShellBackend` default；主 agent 和显式 `general-purpose` 子代理各挂一个 `ShellPolicyMiddleware`，所以子代理也经过同一检查。
- 文件工具走 `/` 的 `FilesystemBackend` route，不走 execute。deepagents 0.7.44 的 `FilesystemMiddleware` 不允许 permissions 和 execution-capable default 直接共存，除非所有 permission path 都在 route 下；所以文件工具单独走 `/` route，execute 留在 default。系统提示要求 `glob`/`grep` 必须显式传 `path`（根目录写 `/`），避免不带路径时搜两遍；`read_file("/.env")`、`read_file("/.env.local")`、`read_file("/.git/config")`、`read_file("/apps/.env")`、`write_file("/.env")` 和 `delete("/")` 会被拒；`read_file("/build/out.txt")`、`delete("/build")`、`read_file("/.env.example")` 放行（deepagents 0.7.44 实测）。`write_file("/.env.local")` 仍可，脚本写入再执行仍可能，这部分靠 sandbox 才能真隔离。

## 改哪里

- 新增 `src/oh_my_minicode/policy.py`：dcode 风格 allow-list 和少量 git/秘密补充规则。
- 新增 `src/oh_my_minicode/middleware.py`：`ShellPolicyMiddleware(AgentMiddleware)`。
- 删除 `src/oh_my_minicode/backend.py`，直接用普通 `CompositeBackend`。
- `build_backend` 默认 backend 换成 `LocalShellBackend`，加 `/` 的 `FilesystemBackend` 文件 route；`build_agent` 加 `permissions`、中间件和“显式传 path”的系统提示；memory 不动。
- 更新 execute 描述、CLI help、README；加 `tests/test_policy.py`、`tests/test_middleware.py`，补 `tests/test_agent.py`。

## 拦什么

- 先拒绝 dcode 定义的 dangerous patterns：`$()`、反引号、`$'`、重定向、`${}`、裸 `$VAR`、单独 `&`、换行/制表符、here-doc/process substitution。
- 再按 `&&`/`||`/`|`/`;` 拆段，每段首 token 必须在 `_ALLOWED_COMMANDS` 里；`rm`、`del`/`Remove-Item`、`printenv`/`set`、sudo、磁盘/关机、shell 嵌套都由 allow-list 兜住。
- `git push` main/强推、`git config`/`remote` dump、`gh pr merge`、`GIT_DIR` 和秘密路径用少量补充规则。
- 删除和读取文件请用文件工具；Windows 的 `del`/`Remove-Item`/`type` 不在允许列表。
- git 远端：`gh pr merge`、推 main/master、`--force`/`-f`/短选项簇含 `f`/`+refspec`、`--all`/`--mirror`/`--branches`；`-C`、`--git-dir`/`--work-tree`/`--exec-path`、当前分支和 `cd` 后的目录都解析，`-o` 等选项的值不算 refspec；同一命令里先 `checkout`/`switch` 再裸 push、或设置 `GIT_DIR`/`GIT_WORK_TREE` 时保守拒绝；`git config --list`/`git remote -v` 视为泄漏 `.git/config`。`git stash push` 不算 push；功能分支的 `--force-with-lease` 放行。
- git 工作区：`git reset --hard`、`git clean -f`/`-fd`/`-fdx`、`git checkout -- .`/`-- ./`/`-- *`/`HEAD -- .`/`-f`/`-qf`、`git restore .`/`:/`/`./`/`*`/`./*`/`**`/`:`、`git switch -f`/`--force`/`--discard-changes`/`-qf` 拒绝；`git stash`、`git stash push`、`git restore --staged .`、`git clean -nd`、`git switch -c feat/x`、`git commit` 放行。
- 密钥：`.env`（完整模板名除外；`.env.example.bak` 仍拒绝）、`*.pem`、SSH/AWS/gh-apps、`.git`/`.git/config`、`token.js`、`gh auth token`、裸 `env`/`printenv`/`set`、`env -i`/`env -0`/`env FOO=bar > out`/`set 2>&1`、任意 KEY/TOKEN/SECRET/PASSWORD/CREDENTIAL 变量的 `printenv`/`$...`/`${...}`/`%...%`/`$env:...`/`Env:` 形式。带选项的 `env`/`command`/`nohup`/`time` 和 `timeout`/`nice`/`exec`/`setsid`/`stdbuf`/`xargs` 包装保守拒绝。宽规则按你的“拒绝”保留。
- 文件工具：`FilesystemPermission` 拒绝 `/.env.*` 读，以及 `/.env`、`/.git`、`/.git/**` 读写；模板文件放行。`/.env.*` 不做写拒绝，否则 `delete("/build")` 也会被挡住。
  原因：deepagents 的递归删除检查只保守判断“write deny 的 pattern 是否可能覆盖被删子树”。`/.env.*` 的通配符在根目录段，锚是 `/`，它会被当成可能覆盖 `/build`，于是 `delete("/build")` 被拒。读拒绝不参与 delete 检查，所以 `.env.*` 只做读拒绝。源码依据：`_glob_anchor` 对 `/.env.*` 返回 `/`，`_wildcard_delete_overlap` 对 anchor `/` 直接返回 True；官方 permissions 文档也写了目录删除是 all-or-nothing，bulk delete 按锚点保守判断。
- 提权：`sudo`/`runas`、`reg add/delete`、`sc create/delete/...`、`Set-ExecutionPolicy`、`bcdedit`、`chmod -R 777 /`。
- 命令按 `&&`、`&`、`||`、`;`、`|`、换行切段；命令规则看段首，路径规则看段内。大小写不敏感，空白容忍。

## 拒绝怎么表现

`ShellPolicyMiddleware._rejection` 在 `execute` 工具执行前返回 `ToolMessage(status="error", artifact=None)`，内容是中文原因；命令不执行，不回显命令，本轮继续。这是官方 `ShellAllowListMiddleware` 的中间件形状，不再依赖 `ValueError` 或 `Error: Invalid parameter.` 前缀。

## 官方文档调研：更好的安全

1. `permissions`：文件工具路径级 allow/deny。已采用最小 `.env`/`.env.*`/`.git` 规则（`.env.*` 只做读拒绝）；不覆盖 execute。deepagents 0.7.44 要求 permissions 和 execution backend 共存时所有 path 都在 route 下，所以文件工具走 `/` 的 `FilesystemBackend` route。`interrupt` 模式需要交互式 resume，当前一次性 CLI 不适用。
2. HITL `interrupt_on`：同样需要 resume。要做就得先加 CLI 审批循环，属于更大改动。
3. sandbox backend：LangSmith/Daytona/E2B/Modal 等，真正隔离。需要 provider、凭据和远程环境，适合下一步。
4. 结论：`ShellPolicyMiddleware` 加最小 `FilesystemPermission` 是当前“不错的安全”的组合；真隔离用 sandbox。

## 验收

`uv run ruff check .`、`uv run pytest -q`；policy、backend、agent 三层测试；有 key 时跑一次真实 denial；一个 PR。

## 你的决定

- 拆分 `policy.py` / `middleware.py`：已按“对，这样分开”更新。
- `FilesystemPermission`：已加 `/.env.*` 读拒绝，以及 `/.env`、`/.git`、`/.git/**` 读写拒绝。`/.env.*` 写/删仍是已知缺口。
- git working-tree discards：已加进计划。
- 宽密钥规则：按“拒绝”理解为保留一律拒绝；如果你是想收窄，告诉我。

没有其他待定项。看完直接说改哪里，或者让我开始 `ce-work`。
