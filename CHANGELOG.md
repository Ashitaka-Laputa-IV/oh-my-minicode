# Changelog

本项目的显著变更都记录在这里。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

## [Unreleased]

## [0.2.0] - 2027-01-01

### Added

- 三种权限运行模式：`read-only`、`standard`、`trusted-auto`。
- 审批拒绝支持附带拒绝理由。
- 中断后保留会话历史并支持转向。

### Changed

- 移除固定 shell 命令策略与文件路径权限，受控工具统一走人工审批。
- 重构编码代理提示词体系，按权限模式、交互方式和角色渲染。
- 重构内部模块划分（`agent`、`approval`、`runner`、`render`、`repl`、`session` 等）并精简 README。

### Removed

- 移除 `--yes` 自动审批开关。
- 移除 ACP server 支持、`--acp` 参数、相关依赖和工作区跨进程锁。
- 移除 Tracekit 可追溯记录（`--trace`）功能及相关依赖。

### Fixed

- 文件工具拒绝读写工作区的 `.omn/` 目录。

## [0.1.0] - 2026-12-21

### Added

- 一次性任务、交互式 REPL 和 ACP server。
- 工具审批、shell 命令策略与文件权限边界、MCP 工具、Skills 和上下文压缩。
- 可选的 Tracekit 运行记录与签名导出。
- `--version` 输出版本号。
- 标签触发的发布流程，以及 `uvx`/`pipx` 安装 `omn --help` 冒烟检查。
- 贡献指南、PR/issue 模板、Dependabot、pre-commit 配置。

### Changed

- 对齐文档与配置：修复 README 重复章节和会话文件名说明，`example.env` 改用实际的 `OMN_MODEL`/`OMN_API_KEY_ENV`，并增加一致性测试。
- 补齐 `pyproject.toml` 的 license、URLs 和 classifiers 元数据。
