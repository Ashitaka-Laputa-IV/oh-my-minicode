"""Summarize a SWE-bench inference run and official evaluation results."""

from __future__ import annotations

import argparse
import html
import json
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            items.append(json.loads(line))
    return items


def _read_json(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def load_instance_reports(reports_dir: Path | None) -> dict[str, dict[str, Any]]:
    reports: dict[str, dict[str, Any]] = {}
    if reports_dir is None or not reports_dir.is_dir():
        return reports
    for path in sorted(reports_dir.rglob("*.json")):
        payload = _read_json(path)
        for instance_id, report in payload.items():
            if isinstance(report, dict):
                reports[instance_id] = report
    return reports


def _test_counts(report: dict[str, Any] | None) -> dict[str, int | None]:
    if not report:
        return {"f2p_passed": None, "f2p_total": None, "p2p_passed": None, "p2p_total": None}
    status = report.get("tests_status") or {}
    result: dict[str, int | None] = {}
    for key, prefix in (("FAIL_TO_PASS", "f2p"), ("PASS_TO_PASS", "p2p")):
        section = status.get(key) or {}
        passed = len(section.get("success") or [])
        failed = len(section.get("failure") or [])
        result[f"{prefix}_passed"] = passed
        result[f"{prefix}_total"] = passed + failed
    return result


def _rate(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None:
        return None
    if denominator == 0:
        return 0.0 if numerator == 0 else None
    return round(numerator / denominator, 6)


def _duration_between(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    try:
        return round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds(), 3)
    except ValueError:
        return None


def build_summary(
    run_dir: Path,
    eval_report_path: Path | None = None,
    eval_reports_dir: Path | None = None,
    eval_seconds: float | None = None,
) -> dict[str, Any]:
    run = _read_json(run_dir / "run.json")
    results = _read_jsonl(run_dir / "results.jsonl")
    predictions = _read_jsonl(run_dir / "predictions.jsonl")
    final_report = _read_json(eval_report_path)
    instance_reports = load_instance_reports(eval_reports_dir)
    resolved_ids = set(final_report.get("resolved_ids") or [])
    unresolved_ids = set(final_report.get("unresolved_ids") or [])
    error_ids = set(final_report.get("error_ids") or [])
    failure_reasons = final_report.get("failure_reasons") or {}

    instances: list[dict[str, Any]] = []
    has_official = bool(final_report or instance_reports)
    for result in results:
        instance_id = result["instance_id"]
        report = instance_reports.get(instance_id)
        counts = _test_counts(report)
        if report is not None and "resolved" in report:
            resolved: bool | None = bool(report["resolved"])
        elif final_report:
            resolved = instance_id in resolved_ids
        else:
            resolved = None
        patch_applied = report.get("patch_successfully_applied") if report else None
        f2p_passed = counts["f2p_passed"]
        f2p_total = counts["f2p_total"]
        p2p_passed = counts["p2p_passed"]
        p2p_total = counts["p2p_total"]
        instances.append(
            {
                **result,
                "official_resolved": resolved,
                "patch_successfully_applied": patch_applied,
                "f2p_passed": f2p_passed,
                "f2p_total": f2p_total,
                "p2p_passed": p2p_passed,
                "p2p_total": p2p_total,
                "f2p_pass_rate": _rate(f2p_passed, f2p_total),
                "p2p_pass_rate": _rate(p2p_passed, p2p_total),
                "failure_reason": failure_reasons.get(instance_id),
                "in_error_ids": instance_id in error_ids if final_report else None,
                "in_unresolved_ids": instance_id in unresolved_ids if final_report else None,
            }
        )

    total = len(instances)
    durations = [float(item["duration_seconds"]) for item in instances]
    input_tokens = sum(int(item.get("input_tokens") or 0) for item in instances)
    output_tokens = sum(int(item.get("output_tokens") or 0) for item in instances)
    cache_read_tokens = sum(int(item.get("cache_read_tokens") or 0) for item in instances)
    total_tokens = sum(int(item.get("total_tokens") or 0) for item in instances)
    model_turns = sum(int(item.get("model_turns") or 0) for item in instances)
    tool_calls = sum(int(item.get("tool_calls") or 0) for item in instances)
    cost_usd = round(sum(float(item.get("cost_usd") or 0.0) for item in instances), 8)
    provider_cost = round(
        sum(float(item.get("provider_reported_cost_usd") or 0.0) for item in instances), 8
    )
    resolved_count = (
        sum(1 for item in instances if item["official_resolved"] is True) if has_official else None
    )
    f2p_rates = [item["f2p_pass_rate"] for item in instances if item["f2p_pass_rate"] is not None]
    p2p_rates = [item["p2p_pass_rate"] for item in instances if item["p2p_pass_rate"] is not None]
    applied = [item["patch_successfully_applied"] for item in instances]
    applied_count = sum(1 for value in applied if value is True) if has_official else None
    failure_counts: dict[str, int] = {}
    for item in instances:
        reason = item.get("failure_reason")
        if reason:
            failure_counts[reason] = failure_counts.get(reason, 0) + 1
    status_counts: dict[str, int] = {}
    for item in instances:
        status = str(item.get("status"))
        status_counts[status] = status_counts.get(status, 0) + 1

    return {
        "run": run,
        "total_instances": total,
        "submitted_instances": final_report.get("submitted_instances", len(predictions)),
        "status_counts": status_counts,
        "with_patch_instances": sum(1 for item in instances if item.get("has_patch")),
        "empty_patch_instances": sum(1 for item in instances if not item.get("has_patch")),
        "official_resolved_instances": resolved_count,
        "official_resolved_rate": _rate(resolved_count, total) if has_official else None,
        "patch_applied_instances": applied_count,
        "patch_applied_rate": _rate(applied_count, total) if has_official else None,
        "mean_f2p_pass_rate": round(statistics.fmean(f2p_rates), 6) if f2p_rates else None,
        "mean_p2p_pass_rate": round(statistics.fmean(p2p_rates), 6) if p2p_rates else None,
        "failure_reason_counts": failure_counts,
        "timing": {
            "inference_wall_seconds": _duration_between(
                run.get("started_at"), run.get("finished_at")
            ),
            "inference_task_seconds_sum": round(sum(durations), 3),
            "inference_task_seconds_mean": round(statistics.fmean(durations), 3)
            if durations
            else None,
            "inference_task_seconds_median": round(statistics.median(durations), 3)
            if durations
            else None,
            "inference_task_seconds_min": round(min(durations), 3) if durations else None,
            "inference_task_seconds_max": round(max(durations), 3) if durations else None,
            "eval_wall_seconds": eval_seconds,
        },
        "tokens": {
            "input": input_tokens,
            "output": output_tokens,
            "cache_read": cache_read_tokens,
            "total": total_tokens,
            "cache_hit_rate": _rate(cache_read_tokens, input_tokens),
            "model_turns": model_turns,
            "tool_calls": tool_calls,
        },
        "cost": {
            "total_usd": cost_usd,
            "provider_reported_usd": provider_cost,
            "mean_per_instance_usd": round(cost_usd / total, 8) if total else None,
            "per_resolved_usd": round(cost_usd / resolved_count, 8)
            if resolved_count
            else None,
        },
        "official_final_report": final_report,
        "instances": instances,
    }


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _fmt_int(value: Any) -> str:
    return f"{int(value):,}" if value is not None else "-"


def _fmt_option(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "是" if value else "否"
    return str(value)


def render_markdown(summary: dict[str, Any]) -> str:
    run = summary["run"]
    timing = summary["timing"]
    tokens = summary["tokens"]
    cost = summary["cost"]
    resolved_rate = summary["official_resolved_rate"]
    lines = [
        "# SWE-bench 5 题试跑结果",
        "",
        "## 运行信息",
        "",
        f"- 数据集：`{run.get('dataset', '-')}` ({run.get('split', '-')})",
        f"- 模型标签：`{run.get('model_name_or_path', '-')}`",
        f"- OMN_MODEL：`{run.get('omn_model_env') or '-'}`",
        f"- OMN_REASONING_EFFORT：`{run.get('reasoning_effort_env') or '-'}`",
        f"- 开始：{run.get('started_at', '-')}",
        f"- 结束：{run.get('finished_at', '-')}",
        "",
        "## 总分",
        "",
        "| 指标 | 数值 |",
        "| --- | ---: |",
        f"| 实例数 | {summary['total_instances']} |",
        f"| 已提交 | {summary['submitted_instances']} |",
        f"| 官方 resolved | {summary['official_resolved_instances']}/{summary['total_instances']} |",
        f"| 官方解决率 | {_fmt(resolved_rate * 100 if resolved_rate is not None else None)}% |",
        f"| patch 可应用率 | {_fmt(summary['patch_applied_rate'] * 100 if summary['patch_applied_rate'] is not None else None)}% |",
        f"| 平均 FAIL_TO_PASS 通过率（过程分） | {_fmt(summary['mean_f2p_pass_rate'] * 100 if summary['mean_f2p_pass_rate'] is not None else None)}% |",
        f"| 平均 PASS_TO_PASS 通过率（防回归） | {_fmt(summary['mean_p2p_pass_rate'] * 100 if summary['mean_p2p_pass_rate'] is not None else None)}% |",
        f"| 有 patch | {summary['with_patch_instances']}/{summary['total_instances']} |",
        f"| 空 patch | {summary['empty_patch_instances']} |",
        f"| 状态分布 | {summary['status_counts']} |",
        f"| 失败原因 | {summary['failure_reason_counts']} |",
        "",
        "## 时间与花费",
        "",
        "| 指标 | 数值 |",
        "| --- | ---: |",
        f"| 推理墙钟时间 | {_fmt(timing['inference_wall_seconds'])} s |",
        f"| 单题耗时（平均 / 中位） | {_fmt(timing['inference_task_seconds_mean'])} s / {_fmt(timing['inference_task_seconds_median'])} s |",
        f"| 单题耗时范围 | {_fmt(timing['inference_task_seconds_min'])}–{_fmt(timing['inference_task_seconds_max'])} s |",
        f"| 官方判分墙钟时间 | {_fmt(timing['eval_wall_seconds'])} s |",
        f"| 输入 tokens | {_fmt_int(tokens['input'])} |",
        f"| 输出 tokens | {_fmt_int(tokens['output'])} |",
        f"| 缓存读 tokens | {_fmt_int(tokens['cache_read'])} |",
        f"| 总 tokens | {_fmt_int(tokens['total'])} |",
        f"| 缓存命中率 | {_fmt(tokens['cache_hit_rate'] * 100 if tokens['cache_hit_rate'] is not None else None)}% |",
        f"| 模型轮数 / 工具调用 | {tokens['model_turns']} / {tokens['tool_calls']} |",
        f"| 总费用（按 OpenCode Go Hy4 flash 价格） | ${cost['total_usd']:.4f} |",
        f"| 平均每题费用 | ${cost['mean_per_instance_usd']:.4f} |",
        (
            "| 每个 resolved 题费用 | "
            + (
                f"${cost['per_resolved_usd']:.4f}"
                if cost["per_resolved_usd"] is not None
                else "-"
            )
            + " |"
        ),
        "",
        "## 逐题明细",
        "",
        "| 实例 | 难度 | resolved | F2P 通过 | P2P 通过 | patch 应用 | 状态 | 耗时(s) | 轮数 | 工具调用 | 输入/输出 tokens | 费用($) | 文件 +/- |",
        "| --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for item in summary["instances"]:
        f2p = (
            f"{item['f2p_passed']}/{item['f2p_total']}"
            if item["f2p_total"] is not None
            else "-"
        )
        p2p = (
            f"{item['p2p_passed']}/{item['p2p_total']}"
            if item["p2p_total"] is not None
            else "-"
        )
        lines.append(
            "| "
            + " | ".join(
                [
                    item["instance_id"],
                    str(item.get("difficulty") or "-"),
                    _fmt_option(item["official_resolved"]),
                    f2p,
                    p2p,
                    _fmt_option(item["patch_successfully_applied"]),
                    str(item.get("status")),
                    _fmt(item.get("duration_seconds"), 1),
                    _fmt_int(item.get("model_turns")),
                    _fmt_int(item.get("tool_calls")),
                    f"{_fmt_int(item.get('input_tokens'))}/{_fmt_int(item.get('output_tokens'))}",
                    f"{float(item.get('cost_usd') or 0):.4f}",
                    f"{item.get('changed_files', 0)} (+{item.get('insertions', 0)}/-{item.get('deletions', 0)})",
                ]
            )
            + " |"
        )
    if not summary["instances"]:
        lines.append("| - | - | - | - | - | - | - | - | - | - | - | - | - |")
    lines.extend(
        [
            "",
            (
                "说明：`resolved` 是 SWE-bench 官方判定；`F2P 通过` 是 FAIL_TO_PASS 测试通过数，"
                "仅作过程分参考；`P2P 通过` 是 PASS_TO_PASS 防回归测试通过数。"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def _patch_html(patch: str) -> str:
    if not patch.strip():
        return "<p class='muted'>无 patch</p>"
    rows = []
    for line in patch.splitlines():
        escaped = html.escape(line)
        if line.startswith("+") and not line.startswith("+++"):
            css = "add"
        elif line.startswith("-") and not line.startswith("---"):
            css = "del"
        elif line.startswith("@@"):
            css = "hunk"
        else:
            css = ""
        rows.append(f"<span class='{css}'>{escaped or ' '}</span>")
    return "<pre class='diff'>" + "\n".join(rows) + "</pre>"


def render_html(summary: dict[str, Any], patches: dict[str, str] | None = None) -> str:
    run = summary["run"]
    timing = summary["timing"]
    tokens = summary["tokens"]
    cost = summary["cost"]
    resolved_rate = summary["official_resolved_rate"]
    per_resolved = (
        f"${cost['per_resolved_usd']:.4f}" if cost["per_resolved_usd"] is not None else "-"
    )
    patch_map = patches or {}
    title = html.escape(f"SWE-bench — {run.get('model_name_or_path', 'omn')}")
    rows = []
    for item in summary["instances"]:
        resolved = item["official_resolved"]
        badge = (
            "<span class='badge pass'>PASS</span>"
            if resolved is True
            else ("<span class='badge fail'>FAIL</span>" if resolved is False else "-")
        )
        f2p_pct = (item["f2p_pass_rate"] or 0) * 100 if item["f2p_total"] else 0
        p2p_pct = (item["p2p_pass_rate"] or 0) * 100 if item["p2p_total"] else 0
        f2p_text = (
            f"{item['f2p_passed']}/{item['f2p_total']}" if item["f2p_total"] is not None else "-"
        )
        p2p_text = (
            f"{item['p2p_passed']}/{item['p2p_total']}" if item["p2p_total"] is not None else "-"
        )
        patch_html = _patch_html(patch_map.get(item["instance_id"], ""))
        rows.append(
            f"<tr><td><details><summary>{html.escape(item['instance_id'])}</summary>"
            f"{patch_html}<p class='muted'>原始 diff：<a href='patches/{html.escape(item['instance_id'])}.diff'>"
            f"patches/{html.escape(item['instance_id'])}.diff</a></p>"
            f"</details></td><td>{badge}</td>"
            f"<td><div class='bar'><span style='width:{f2p_pct:.1f}%'></span></div>{f2p_text}</td>"
            f"<td><div class='bar p2p'><span style='width:{p2p_pct:.1f}%'></span></div>{p2p_text}</td>"
            f"<td>{_fmt_option(item['patch_successfully_applied'])}</td>"
            f"<td>{html.escape(str(item.get('difficulty') or '-'))}</td>"
            f"<td>{html.escape(str(item.get('status')))}</td>"
            f"<td>{_fmt(item.get('duration_seconds'), 1)}</td>"
            f"<td>{_fmt_int(item.get('model_turns'))}</td>"
            f"<td>{_fmt_int(item.get('tool_calls'))}</td>"
            f"<td>{_fmt_int(item.get('input_tokens'))} / {_fmt_int(item.get('output_tokens'))}</td>"
            f"<td>${float(item.get('cost_usd') or 0):.4f}</td>"
            f"<td>{item.get('changed_files', 0)} (+{item.get('insertions', 0)}/-{item.get('deletions', 0)})</td>"
            f"</tr>"
        )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{ color-scheme: light dark; --bg:#fff; --fg:#1c2430; --muted:#667085; --line:#e5e7eb; --card:#f8fafc; --add:#dcfce7; --del:#fee2e2; --hunk:#dbeafe; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#0f172a; --fg:#e2e8f0; --muted:#94a3b8; --line:#334155; --card:#111827; --add:#123524; --del:#3b1722; --hunk:#172554; }} }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; padding: 28px; font-family: ui-sans-serif, system-ui, "Segoe UI", sans-serif; background: var(--bg); color: var(--fg); }}
h1 {{ margin: 0 0 6px; font-size: 26px; }}
h2 {{ margin: 28px 0 10px; font-size: 18px; }}
.muted {{ color: var(--muted); font-size: 13px; }}
.cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }}
.card {{ border: 1px solid var(--line); background: var(--card); border-radius: 10px; padding: 14px; }}
.card .label {{ color: var(--muted); font-size: 12px; }}
.card .value {{ font-size: 24px; font-weight: 650; margin-top: 4px; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
th, td {{ border-bottom: 1px solid var(--line); padding: 8px 6px; text-align: left; vertical-align: top; }}
th {{ color: var(--muted); font-weight: 600; white-space: nowrap; }}
.badge {{ padding: 2px 8px; border-radius: 999px; font-weight: 650; font-size: 12px; }}
.badge.pass {{ background: var(--add); }}
.badge.fail {{ background: var(--del); }}
.bar {{ width: 84px; height: 6px; border-radius: 99px; background: var(--line); margin-bottom: 4px; overflow: hidden; }}
.bar span {{ display: block; height: 100%; background: #16a34a; }}
.bar.p2p span {{ background: #2563eb; }}
details summary {{ cursor: pointer; color: #2563eb; }}
pre {{ overflow: auto; max-height: 460px; padding: 12px; border-radius: 8px; border: 1px solid var(--line); background: var(--card); font-size: 12px; line-height: 1.5; }}
pre.diff span {{ display: inline-block; min-width: 100%; }}
pre.diff .add {{ background: var(--add); }}
pre.diff .del {{ background: var(--del); }}
pre.diff .hunk {{ background: var(--hunk); }}
pre.raw {{ max-height: 180px; font-size: 11px; }}
a {{ color: #2563eb; }}
</style>
</head>
<body>
<h1>{title}</h1>
<p class="muted">{html.escape(str(run.get('dataset', '-')))} ({html.escape(str(run.get('split', '-')))})
· OMN_MODEL {html.escape(str(run.get('omn_model_env') or '-'))}
· OMN_REASONING_EFFORT {html.escape(str(run.get('reasoning_effort_env') or '-'))}
· {html.escape(str(run.get('started_at', '-')))} → {html.escape(str(run.get('finished_at', '-')))}
</p>
<div class="cards">
  <div class="card"><div class="label">官方 resolved</div><div class="value">{summary['official_resolved_instances'] if summary['official_resolved_instances'] is not None else '-'}/{summary['total_instances']}</div><div class="muted">解决率 {_fmt(resolved_rate * 100 if resolved_rate is not None else None)}%</div></div>
  <div class="card"><div class="label">平均 FAIL_TO_PASS 过程分</div><div class="value">{_fmt(summary['mean_f2p_pass_rate'] * 100 if summary['mean_f2p_pass_rate'] is not None else None)}%</div><div class="muted">防回归 PASS_TO_PASS {_fmt(summary['mean_p2p_pass_rate'] * 100 if summary['mean_p2p_pass_rate'] is not None else None)}%</div></div>
  <div class="card"><div class="label">推理时间</div><div class="value">{_fmt(timing['inference_task_seconds_mean'])} s</div><div class="muted">平均每题 · 墙钟 {_fmt(timing['inference_wall_seconds'])} s</div></div>
  <div class="card"><div class="label">费用</div><div class="value">${cost['total_usd']:.4f}</div><div class="muted">平均每题 ${cost['mean_per_instance_usd']:.4f} · 每个 resolved {per_resolved}</div></div>
  <div class="card"><div class="label">tokens</div><div class="value">{_fmt_int(tokens['total'])}</div><div class="muted">输入 {_fmt_int(tokens['input'])} · 输出 {_fmt_int(tokens['output'])} · 缓存 {_fmt_int(tokens['cache_read'])}</div></div>
  <div class="card"><div class="label">轮数 / 工具调用</div><div class="value">{tokens['model_turns']} / {tokens['tool_calls']}</div><div class="muted">有 patch {summary['with_patch_instances']}/{summary['total_instances']} · 判分墙钟 {_fmt(timing['eval_wall_seconds'])} s</div></div>
</div>
<h2>逐题明细</h2>
<table>
<thead><tr>
<th>实例（点开看 diff）</th><th>resolved</th><th>FAIL_TO_PASS</th><th>PASS_TO_PASS</th><th>patch 应用</th>
<th>难度</th><th>状态</th><th>耗时(s)</th><th>轮数</th><th>工具调用</th><th>输入 / 输出 tokens</th><th>费用</th><th>文件 +/-</th>
</tr></thead>
<tbody>
{''.join(rows) if rows else '<tr><td colspan="13">没有实例数据</td></tr>'}
</tbody>
</table>
<p class="muted">resolved 是 SWE-bench 官方判定；FAIL_TO_PASS 通过率仅作过程分参考；PASS_TO_PASS 用于检查回归。</p>
</body>
</html>
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build SWE-bench summary report.")
    parser.add_argument("--run-dir", required=True, help="inference run directory")
    parser.add_argument("--eval-report", help="official final report JSON (model.run_id.json)")
    parser.add_argument("--eval-reports-dir", help="directory with per-instance report.json files")
    parser.add_argument("--eval-seconds", type=float, help="official evaluation wall time in seconds")
    parser.add_argument("--out-dir", help="output directory (default: run dir)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    run_dir = Path(args.run_dir).resolve()
    out_dir = Path(args.out_dir).resolve() if args.out_dir else run_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = build_summary(
        run_dir,
        Path(args.eval_report).resolve() if args.eval_report else None,
        Path(args.eval_reports_dir).resolve() if args.eval_reports_dir else None,
        args.eval_seconds,
    )
    patches = {}
    for item in summary["instances"]:
        patch_path = run_dir / "patches" / f"{item['instance_id']}.diff"
        if patch_path.is_file():
            patches[item["instance_id"]] = patch_path.read_text(encoding="utf-8")
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (out_dir / "summary.md").write_text(
        render_markdown(summary), encoding="utf-8", newline="\n"
    )
    (out_dir / "report.html").write_text(
        render_html(summary, patches), encoding="utf-8", newline="\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
