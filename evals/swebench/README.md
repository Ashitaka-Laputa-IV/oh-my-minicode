# SWE-bench 接入

用 `omn` 或 Claude Code 跑 SWE-bench Verified / Lite，产出官方 `swebench eval` 可以直接判分的
`predictions.jsonl`，同时记录每题耗时、token、轮数和费用。

脚本只负责跑题和收集 patch，不做报告生成。

## 依赖

- 项目本身：`uv sync`
- 判分：单独安装官方 harness，例如 `uv tool install "swebench==5.0.2"`
- 模型密钥：`OPENCODE_GO_API_KEY`（不会写入任何输出文件）

## 推理

### omn

关闭思考：

```bash
export OMN_MODEL=opencode_go/hy4-flash
export OMN_REASONING_EFFORT=none
export OPENCODE_GO_API_KEY="..."
uv run python evals/swebench/run_infer.py \
  --agent omn \
  --dataset verified \
  --instance-id psf__requests-1142 \
  --run-dir .cache/swebench/runs/hy4flash-none \
  --model-name omn-hy4flash-none
```

DeepSeek V4.1 Flash，low 思考强度：

```bash
export OMN_MODEL=opencode_go/deepseek-v4.1-flash
export OMN_REASONING_EFFORT=low
uv run python evals/swebench/run_infer.py \
  --agent omn \
  --dataset verified \
  --instance-id psf__requests-1142 \
  --run-dir .cache/swebench/runs/ds-v4.1-flash-low \
  --model-name omn-ds-v4.1-flash-low \
  --price-input 0.15 --price-output 0.6 --price-cache-read 0.003
```

`omn` 的费用优先取 provider 返回的 `list_cost`，没有时按 `--price-*` 计算。

### Claude Code（同一模型对比）

Runner 会把 OpenCode Go 的 Anthropic 端点、模型别名和隔离的 `CLAUDE_CONFIG_DIR`
传给 Claude Code，不读取用户全局 `~/.claude` 配置：

```bash
uv run python evals/swebench/run_infer.py \
  --agent claude \
  --model hy4-flash \
  --effort none \
  --dataset verified \
  --instance-id psf__requests-1142 \
  --run-dir .cache/swebench/runs/claude-hy4flash-none \
  --model-name claude-code-hy4flash-none
```

常用参数：

- `--dataset verified|lite|<HF dataset id>|<本地 JSON/JSONL 路径>`
- `--split test`
- `--instance-id <id>` 可重复，或使用 `--limit N`
- `--timeout` 单题超时秒数，默认 1800
- `--resume` 跳过 `results.jsonl` 里已完成的实例
- `--omn-cmd` 指定 `omn` 启动命令，默认 `omn`

## 输出目录

```text
<run-dir>/
  run.json
  predictions.jsonl
  results.jsonl
  patches/<instance_id>.diff
  logs/<instance_id>.log
  sessions/<instance_id>.sqlite
```

- `predictions.jsonl`：官方判分输入（`instance_id`、`model_name_or_path`、`model_patch`）
- `results.jsonl`：退出码、是否超时、耗时、patch 统计、token、轮数、工具调用、费用
- 推理在宿主机工作区的独立 git worktree 中运行，仓库 bare clone 缓存在
  `.cache/swebench/repos/`
- 收集 patch 前会删除工作区的 `.omn/`，再执行 `git add -A` + `git diff --cached`，
  所以新文件会被包含，`.omn/` 不会进入 patch
- `sessions/` 是明文对话归档，只放在 `.cache` 下，不要提交

## 判分

在 inference 的 run 目录里运行官方 harness：

```bash
cd <run-dir>
swebench eval verified -p predictions.jsonl --run-id <run_id> -j 2
```

不想配置本地 Docker 时，也可以用云端 `sb-cli`：

```bash
sb-cli submit swe-bench_verified test \
  --predictions_path predictions.jsonl --run_id <run_id>
```

### Windows 判分注意

官方 `swebench==5.0.2` 在 Windows 直接运行会把生成的 `eval.sh` 写成 CRLF，容器里 bash
解析失败，导致所有 patch 都被判成不可应用。应在 WSL / Linux 中运行 `swebench eval`，
并让它使用同一个 Docker daemon。例如 WSL 里设置：

```bash
export DOCKER_HOST=unix:///mnt/wsl/docker-desktop/shared-sockets/guest-services/docker.proxy.sock
export PATH=/mnt/wsl/docker-desktop/cli-tools/usr/bin:$PATH
```

## 结果

`results/` 下保存原始 `predictions.jsonl`、`results.jsonl`、patch 和官方判分报告，
不包含密钥、会话 sqlite 或完整运行日志。
