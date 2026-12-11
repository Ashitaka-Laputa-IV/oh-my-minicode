# ACP 编辑器接入 - 审阅版

完整计划：`docs/plans/2026-12-10-1711-feat-acp-editor-integration-plan.md`。

这份文件是审阅用的摘要，不是第二份计划；两者冲突时以完整计划为准。计划已过一轮文档评审，12 个修复已合并；剩 1 个 FYI：POSIX 下 `.omn` 的 0700/0600 权限收紧放到了后续。你确认前不会写代码。

## 目标

编辑器通过 ACP 启动 `omn --acp`，使用现有的 Deep Agents 代理、工具、shell 策略、文件权限和 HITL 审批。一个 server 进程对应一个工作区；会话记录和图状态都落在 `.omn`，重启后 `session/load` 能恢复模型上下文。

## 范围

做：stdio ACP server，`session/new`、`prompt`、权限请求、`load`、`close`、`delete`、`fork`、`resume`、`list`，`.omn` 持久化，CLI `--acp`，Zed/Toad 手工冒烟。

不做：ACP MCP server 转发、模型/模式切换、slash commands、`--trace` 接入、多工作区、always-allow 审批、子代理 ACP 子会话。适配器内置的 `/tools`、`/mcp-servers` 和 subagent 扩展可能仍被广告，但不纳入首版契约。

## 关键决定

- 用 `langchain-acp`，以 2.14.2 为锁定基线，依赖声明 `>=2.14.2,<3`，由 `uv.lock` 固定；`agent-client-protocol==1.1.0`。
- 图状态用 `AsyncSqliteSaver`，ACP 会话用 `FileSessionStore`。同步 `SqliteSaver` 的异步方法不可用，不能用于 ACP。
- `OmnAcpAgent` 子类覆盖三个入口：`initialize` 不广告未支持的 MCP/附加目录；`delete_session` 先清 checkpoint 再删会话文件，失败返回 ACP 错误；`fork_session` 在写入前校验 cwd/附加目录。
- 复用现有 `build_agent` 和系统提示；只把 `.omn` 的安全创建抽成 `ensure_omn_dir`，加 symlink/junction 拒绝和真实路径包含检查。CLI 其他行为不变。

## 实现顺序

- U1：加依赖，抽 `.omn` 准备函数。
- U2：`AcpSessionStore`，写入前校验工作区、剥离 MCP 描述符。
- U5：图工厂、`AdapterConfig`、`OmnAcpAgent` 子类。
- U3：`serve` 和 `omn --acp` 的 CLI 分发、stdout/退出码契约。
- U4：prompt/审批/重启恢复/删除/fork 的端到端测试，README。

## 建议重点看

- R4/AE4：`cwd` 必须是绝对路径且等于 `--path`；store 在适配器调用工厂之前就拒绝，避免留下错误会话文件。
- R5/KTD9：`session/delete` 的清理顺序和失败语义；`session/close` 只关闭、保留历史。
- R7：`initialize` 不广告 MCP 和 `additional_directories`；MCP 描述符不落盘。
- R12：ACP 模式下 stdout 只能有 JSON-RPC；Rich、tracekit、普通 `print` 都不能进入这条路径。
- 依赖：`langchain-acp` 和 lock 的变化；不接受无关升级。
- 会话数据：`.omn` 下是明文；POSIX 权限收紧 deferred，Windows 依赖用户 ACL；一个工作区只跑一个 ACP server。

## 已知风险

上游 `session/cancel` 在无活动轮次时会吞掉下一次 prompt；权限卡取消可能留下 pending interrupt；`FileSessionStore` 每个流式更新都重写整个 JSON；半轮崩溃时 transcript 和图状态可能不一致；Windows 没有跨进程 store 锁；同会话编辑 `skills/` 可能要新会话才生效；ACP 审批只能信任连接的编辑器。

## 验证

`uv run ruff check .`；`uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing`（覆盖率不低于 90%）；`uv sync --frozen`；Zed 或 Toad 手工冒烟新会话、审批、删除、重启 `session/load`、cwd 不一致和断开退出。

当前 worktree 是 `feat-acp`，分支 `feat/feat-acp`，未改代码。直接在这份文件或完整计划上评论；我按评论改，确认后才开始实现。
