# SWE-bench 接入

用 `omn` 跑 SWE-bench Verified / Lite 的推理，产出官方 `swebench eval` 可以直接判分的
`predictions.jsonl`，并可生成汇总的 JSON / Markdown / HTML 报告。

这套脚本不修改 `omn` 的运行时行为；推理在宿主机的工作区运行，判分交给官方
`swebench` harness 或云端 `sb-cli`。

## 依赖

- 项目本身：`uv sync`
- 判分：单独安装官方 harness，例如 `uv tool install "swebench==5.0.2"`
- 运行推理时设置模型密钥，例如 `OPENCODE_GO_API_KEY`（不会写入任何输出文件）
- 需要关闭思考时设置 `OMN_REASONING_EFFORT=none`；该变量会通过
  `extra_body.reasoning_effort` 透传给模型

## 推理

```bash
export OMN_REASONING_EFFORT=none
export OPENCODE_GO_API_KEY="..."

uv run python evals/swebench/run_infer.py \
  --dataset verified \
  --instance-id psf__requests-1142 \
  --limit 5 \
  --run-dir .cache/swebench/runs/verified-5 \
  --model-name omn-hy4flash-none
```

常用参数：

- `--dataset verified|lite|<HF dataset id>|<本地 JSON/JSONL 路径>`
- `--split test`
- `--instance-id <id>` 可重复，或使用 `--limit N`
- `--timeout` 单题超时秒数，默认 1800
- `--omn-cmd` 指定 `omn` 启动命令，默认 `omn`
- `--resume` 跳过 `results.jsonl` 里已完成的实例

每个实例会：

1. 在 `.cache/swebench/repos/` 缓存仓库 bare clone，用独立 git worktree 检出
   `base_commit`
2. 以非交互方式运行
   `omn --path <work> --session <instance_id> --task "<problem_statement>" --yes`
3. 归档 `.omn/*.sqlite` 后删除工作区的 `.omn/`，再用 `git add -A` +
   `git diff --cached` 收集 patch（包含新建文件，不包含 `.omn/`）
4. 写入 `predictions.jsonl`、`results.jsonl`、`patches/<instance_id>.diff` 和日志

输出目录示例：

```text
<run-dir>/
  run.json
  predictions.jsonl
  results.jsonl
  patches/<instance_id>.diff
  logs/<instance_id>.log
  sessions/<instance_id>.sqlite
```

- `predictions.jsonl` 是官方判分输入：`instance_id`、`model_name_or_path`、`model_patch`
- `results.jsonl` 记录退出码、是否超时、耗时、patch 统计、token、模型轮数、工具调用数和按
  OpenCode Go Hy4 flash 公开价计算的费用
- token 和费用从 `.omn` 的 LangGraph checkpoint 中读取；`cost_usd` 按输入
  $0.07/M、输出 $0.281/M、缓存读 $0.003/M 计算，并与 provider 返回的 `list_cost` 对照记录
- `sessions/` 是明文对话归档，只在 `.cache` 下，不要提交；提交结果时只拷贝报告和 patch

## 判分

在 inference 的 run 目录里运行官方 harness，避免日志散落在仓库根目录：

```bash
cd <run-dir>
swebench eval verified -p predictions.jsonl --run-id omn-hy4flash-none-5 -j 2
```

判分会在 `logs/run_evaluation/<run_id>/<model>/<instance_id>/report.json` 写逐题报告，
并在当前目录生成 `<model>.<run_id>.json` 作为总报告。

不想配置本地 Docker 时，也可以用云端 `sb-cli`：

```bash
sb-cli submit swe-bench_verified test \
  --predictions_path predictions.jsonl --run_id omn-hy4flash-none-5
```

## 生成报告

```bash
uv run python evals/swebench/report.py \
  --run-dir <run-dir> \
  --eval-report <run-dir>/<model>.<run_id>.json \
  --eval-reports-dir <run-dir>/logs/run_evaluation/<run_id>/<model> \
  --eval-seconds <判分墙钟秒数>
```

会生成 `summary.json`、`summary.md` 和自包含的 `report.html`，包含：

- 官方 `resolved` 数量和解决率
- FAIL_TO_PASS 通过率（过程分参考）和 PASS_TO_PASS 回归通过率
- patch 可应用率、空 patch 数量、失败原因
- 单题和总耗时、token、缓存命中率、模型轮数、工具调用数、费用
- 逐题明细以及可展开查看的 diff

`resolved` 是官方判定；FAIL_TO_PASS 通过数只用于观察部分进展，不改变解决率口径。

## 5 题试跑结果

`results/verified-5-hy4flash-none/` 保存了 2026-12-20 的一次 5 题冒烟（只用于验证接入，
不代表性）：从 SWE-bench Verified 的 `psf/requests` 实例中选了
`psf__requests-1142`、`psf__requests-1766`、`psf__requests-1921`、`psf__requests-2317`、
`psf__requests-2931`，使用 OpenCode Go Hy4 flash 且 `OMN_REASONING_EFFORT=none`，
`swebench==5.0.2` 官方判分。

- 官方 resolved：**1/5（20.00%）**；5 题 patch 都能被官方容器应用，无 infra/error/空 patch
- 过程分：FAIL_TO_PASS 平均通过率 **97.50%**，PASS_TO_PASS 平均通过率 **97.61%**
  （4 题未 resolved 是因为旧测试里的无关用例失败/回归，不是 patch 无法应用）
- 推理：墙钟 **430.43s**，单题平均 **85.97s**、中位 **57.23s**（范围 51.16–180.41s）
- 官方判分：墙钟 **295s**（`-j 2`，Docker Desktop + WSL；首次拉镜像另外花了约 5 分钟）
- 费用：按 Hy4 flash 公开价合计 **$0.0122**，平均每题 **$0.0024**
- tokens：输入 1,231,608 / 输出 9,219 / 缓存读 1,144,064（缓存命中率 92.89%），
  118 个模型轮次，118 次工具调用
- 明细见 `results/verified-5-hy4flash-none/summary.md`、`report.html` 和 `summary.json`

### 在 Windows 上判分

官方 `swebench==5.0.2` 在 Windows 直接运行时会把生成的 `eval.sh` 写成 CRLF，容器里
bash 解析失败，导致所有 patch 都被判成不可应用。应在 WSL / Linux 里运行
`swebench eval`，并让它使用同一个 Docker daemon；例如在 WSL 中设置
`DOCKER_HOST=unix:///mnt/wsl/docker-desktop/shared-sockets/guest-services/docker.proxy.sock`
并把 Docker Desktop 的 Linux CLI 目录加入 `PATH`（`docker` 要在 `PATH` 里，harness 清理容器时
会调用它）。上面的 5 题结果就是这样判出来的。

## 已知限制

- 推理在宿主机工作区运行，未安装 SWE-bench 实例的依赖，`omn` 无法在题内运行完整测试
  套件；它只能靠读代码/改文件产出 patch，判分在官方容器里进行。
- 当前是一次性顺序执行；全量 500 题耗时较长，建议先用 `--limit` 小样本验证。
- 示例结果放在 `evals/swebench/results/` 下，只包含不含密钥的预测、运行元数据和官方报告。
