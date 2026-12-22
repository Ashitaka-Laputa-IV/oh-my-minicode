# 贡献指南

## 开发环境

```bash
uv sync --frozen
```

需要 Python 3.12 及以上。运行时配置只通过环境变量覆盖，变量名和默认值以
`src/oh_my_minicode/config.py` 为准，示例见 `example.env` 和 README 的「环境变量」一节。

## 提交前检查

```bash
uv run ruff check .
uv run ruff format <改动的文件>
uv run pytest -q --cov=oh_my_minicode --cov-report=term-missing
```

覆盖率下限是 90%，配置在 `pyproject.toml`。新增行为要带测试，不要靠降低下限过 CI。

也可以安装 pre-commit，在提交时自动运行 ruff、格式化和私钥检测：

```bash
uvx pre-commit install
```

## 提交与 PR

- 从 `main` 切分支，一个 PR 只做一件连贯的事，base 是 `main`。
- 提交信息格式为 `<type>: <中文简述>`，type 用 `feat`/`fix`/`chore`/`docs`/`refactor`/`test`，标题不超过 50 字、不加句号；正文写清为什么和做了什么。
- 不要提交密钥、token、`.env` 或私钥；不建议直接修改生成的锁文件之外的大型无关文件。
- PR 描述写清做了什么、为什么、如何验证；CI 必须全绿。

## 发布

1. 更新 `src/oh_my_minicode/__init__.py` 里的 `__version__`，并在 `CHANGELOG.md` 记录本次变更。
2. 在 `main` 上创建并推送标签 `v<版本号>`（例如 `v0.1.0`）。
3. `release` workflow 会校验标签与包版本一致、运行检查和测试、用 `uv build` 构建，并用 `uvx`、`pipx` 安装构建产物冒烟 `omn --help`，最后创建 GitHub Release。
