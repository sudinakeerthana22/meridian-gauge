"""MCP server: numbers and the report for a run. Everything is computed here, from the files in
the run folder; nothing leaves this machine (the charts are drawn as SVG in the page).

Tools
    run_summary()                 per model: solved, cost, time, steps, tokens; per task: who solved it
    write_report(summary_text)    report/report.md, report/report.html (charts), report/results.csv,
                                  report/console.html (the interactive console, ui/)

Run by LiteLLM:  python -m mcp_servers.report   (stdio)
"""
from __future__ import annotations

import csv
import html
import json
from datetime import datetime, timezone
from pathlib import Path

from .common import MCPServer, ROOT, ToolError, load_config, run_dir

mcp = MCPServer("report", instructions="Numbers and the written report for a Meridian Gauge run.")


# ---------- reading the run folder ----------

def collect(run: Path, cfg: dict | None = None) -> list[dict]:
    """One row per attempt that has a result.json. With the config, also each attempt's quality
    and performance indicators (mcp_servers/indicators.py: not scored)."""
    from .indicators import for_attempt

    repo = Path((cfg or {}).get("repo_path", "../xarray"))
    rows = []
    for result_path in sorted(run.glob("tasks/*/attempts/*/result.json")):
        folder = result_path.parent
        result = json.loads(result_path.read_text())
        attempt_path = folder / "attempt.json"
        attempt = json.loads(attempt_path.read_text()) if attempt_path.exists() else {}
        rows.append({
            "task_id": result.get("task_id") or folder.parent.parent.name,
            "model": folder.name,
            "solved_strict": bool(result.get("solved_strict")),
            "solved_wording_ignored": bool(result.get("solved_wording_ignored")),
            "hidden_passed": result.get("hidden_tests", {}).get("passed", 0),
            "hidden_total": result.get("hidden_tests", {}).get("total", 0),
            "existing_broken": len(result.get("existing_tests_broken", [])),
            "ended": attempt.get("ended", ""),
            "steps": attempt.get("steps", 0),
            "minutes": attempt.get("minutes", 0.0),
            "tokens_in": attempt.get("tokens_in", 0),
            "tokens_out": attempt.get("tokens_out", 0),
            "cost_usd": attempt.get("cost_usd", 0.0),
            "host": attempt.get("host", ""),
        })
        if cfg is not None:
            tid = rows[-1]["task_id"].split("-", 1)[-1]
            ind = for_attempt(folder, ROOT / "tasks" / repo.name / tid / "task.json", repo) or {}
            rows[-1].update({
                "lines_changed": ind.get("lines_changed"), "size_vs_fix": ind.get("size_vs_fix"),
                "unrelated_files": len(ind["unrelated_files"]) if ind.get("unrelated_files") is not None else None,
                "edited_tests": ind.get("edited_tests"), "complexity_added": ind.get("complexity_added"),
                "complexity_vs_fix": ind.get("complexity_vs_fix"), "new_lint_issues": ind.get("new_lint_issues"),
                "test_seconds": ind.get("test_seconds"), "test_time_vs_fix": ind.get("test_time_vs_fix")})
    return rows


def summarize(rows: list[dict]) -> dict:
    models: dict[str, dict] = {}
    for r in rows:
        m = models.setdefault(r["model"], {"attempts": 0, "solved_strict": 0, "solved_wording_ignored": 0,
                                           "cost_usd": 0.0, "minutes": 0.0, "steps": 0,
                                           "tokens_in": 0, "tokens_out": 0, "ended": {}})
        m["attempts"] += 1
        m["solved_strict"] += r["solved_strict"]
        m["solved_wording_ignored"] += r["solved_wording_ignored"]
        m["cost_usd"] += r["cost_usd"] or 0
        m["minutes"] += r["minutes"] or 0
        m["steps"] += r["steps"] or 0
        m["tokens_in"] += r["tokens_in"] or 0
        m["tokens_out"] += r["tokens_out"] or 0
        m["ended"][r["ended"]] = m["ended"].get(r["ended"], 0) + 1
    for m in models.values():
        n = m["attempts"]
        m["solve_rate"] = round(m["solved_strict"] / n, 3)
        m["solve_rate_wording_ignored"] = round(m["solved_wording_ignored"] / n, 3)
        m["cost_usd"] = round(m["cost_usd"], 6)
        m["cost_per_task"] = round(m["cost_usd"] / n, 6)
        m["cost_per_solved"] = round(m["cost_usd"] / m["solved_strict"], 6) if m["solved_strict"] else None
        m["avg_minutes"] = round(m["minutes"] / n, 2)
        m["avg_steps"] = round(m["steps"] / n, 1)
        del m["minutes"], m["steps"]
    for name, m in models.items():
        m["indicators"] = indicator_summary([r for r in rows if r["model"] == name])
    tasks: dict[str, dict] = {}
    for r in rows:
        tasks.setdefault(r["task_id"], {})[r["model"]] = "solved" if r["solved_strict"] else (
            "wording only" if r["solved_wording_ignored"] else "not solved")
    return {"attempts": len(rows), "models": models, "tasks": tasks,
            "total_cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 6)}


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    mid = len(xs) // 2
    return round(xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2, 2)


def indicator_summary(rows: list[dict]) -> dict | None:
    """Per-model indicators (not scored). Size and complexity over attempts that changed code;
    test time only over solved attempts, where it is comparable with the real fix."""
    if not rows or "size_vs_fix" not in rows[0]:
        return None
    changed = [r for r in rows if r.get("lines_changed")]
    lint = [r["new_lint_issues"] for r in changed if r.get("new_lint_issues") is not None]
    return {
        "attempts_with_changes": len(changed),
        "size_vs_fix": _median([r["size_vs_fix"] for r in changed]),
        "unrelated_files": sum(1 for r in changed if r.get("unrelated_files")),
        "edited_tests": sum(1 for r in rows if r.get("edited_tests")),
        "complexity_added": _mean([r["complexity_added"] for r in changed]),
        "complexity_vs_fix": _mean([r["complexity_vs_fix"] for r in changed]),
        "new_lint_issues": sum(lint) if lint else None,
        "test_time_vs_fix": _median([r["test_time_vs_fix"] for r in rows if r["solved_strict"]]),
        "solved_timed": sum(1 for r in rows if r["solved_strict"] and r.get("test_time_vs_fix") is not None),
    }


INDICATOR_NOTE = ("Indicators, not scored. Pass/fail on the hidden tests is the only score; calibrated "
                  "quality, maintainability and performance scoring is outside the MVP. Size is the "
                  "median of the change's lines over the real fix's (1.0 = same size); complexity is "
                  "cyclomatic complexity added per change; test time is the median of the task's test run "
                  "against the real fix's, over solved attempts only (broken code changes what tests do).")


def _x(v, unit=""):
    return "–" if v is None else f"{v}{unit}"


# ---------- writing the report ----------

def bar_chart(title: str, values: dict[str, float], fmt: str, max_value: float | None = None) -> str:
    """A small horizontal bar chart as inline SVG (no libraries, nothing loaded from the web)."""
    names = list(values)
    top = max_value if max_value else max([v for v in values.values()] + [1e-9])
    row, label_w, bar_w = 28, 150, 360
    h = row * len(names) + 34
    parts = [f'<svg role="img" aria-label="{html.escape(title)}" width="{label_w + bar_w + 90}" '
             f'height="{h}" style="font:13px system-ui,sans-serif">',
             f'<text x="0" y="16" font-weight="600">{html.escape(title)}</text>']
    for i, name in enumerate(names):
        y = 30 + i * row
        w = 0 if top <= 0 else bar_w * values[name] / top
        parts.append(f'<text x="0" y="{y + 15}">{html.escape(name)}</text>')
        parts.append(f'<rect x="{label_w}" y="{y + 3}" width="{w:.1f}" height="16" rx="3" fill="#3b6fb6"/>')
        parts.append(f'<text x="{label_w + w + 6:.1f}" y="{y + 15}">{fmt.format(values[name])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def render_markdown(s: dict, summary_text: str, when: str) -> str:
    lines = [f"# Meridian Gauge results", "", f"Generated {when}. {s['attempts']} attempts, "
             f"${s['total_cost_usd']:.4f} in total.", ""]
    if summary_text:
        lines += ["## Summary", "", summary_text.strip(), ""]
    lines += ["## By model", "",
              "| Model | Solved | Solved (wording ignored) | Cost | Cost per task | Avg minutes | Avg steps |",
              "|---|---|---|---|---|---|---|"]
    for name, m in s["models"].items():
        lines.append(f"| {name} | {m['solved_strict']}/{m['attempts']} | {m['solved_wording_ignored']}/{m['attempts']} "
                     f"| ${m['cost_usd']:.4f} | ${m['cost_per_task']:.4f} | {m['avg_minutes']} | {m['avg_steps']} |")
    if any(m.get("indicators") for m in s["models"].values()):
        lines += ["", "## Quality and performance indicators (not scored)", "",
                  "| Model | Changes | Size vs real fix | Unrelated files | Edited tests | Complexity added | vs real fix | New lint issues | Test time vs real fix (solved) |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for name, m in s["models"].items():
            i = m.get("indicators") or {}
            lines.append(f"| {name} | {i.get('attempts_with_changes', '–')} | {_x(i.get('size_vs_fix'), '×')} | "
                         f"{_x(i.get('unrelated_files'))} | {_x(i.get('edited_tests'))} | {_x(i.get('complexity_added'))} | "
                         f"{_x(i.get('complexity_vs_fix'))} | {_x(i.get('new_lint_issues'))} | {_x(i.get('test_time_vs_fix'), '×')} |")
        lines += ["", INDICATOR_NOTE]
    models = list(s["models"])
    lines += ["", "## By task", "", "| Task | " + " | ".join(models) + " |",
              "|---|" + "---|" * len(models)]
    for task, per in s["tasks"].items():
        lines.append(f"| {task} | " + " | ".join(per.get(m, "-") for m in models) + " |")
    return "\n".join(lines) + "\n"


def indicator_html(s: dict) -> str:
    if not any(m.get("indicators") for m in s["models"].values()):
        return ""
    rows = ""
    for name, m in s["models"].items():
        i = m.get("indicators") or {}
        rows += (f"<tr><td>{html.escape(name)}</td><td>{i.get('attempts_with_changes', '–')}</td>"
                 f"<td>{_x(i.get('size_vs_fix'), '×')}</td><td>{_x(i.get('unrelated_files'))}</td>"
                 f"<td>{_x(i.get('edited_tests'))}</td><td>{_x(i.get('complexity_added'))}</td>"
                 f"<td>{_x(i.get('complexity_vs_fix'))}</td><td>{_x(i.get('new_lint_issues'))}</td>"
                 f"<td>{_x(i.get('test_time_vs_fix'), '×')}</td></tr>")
    return ("<h2>Quality and performance indicators (not scored)</h2><table><tr><th>Model</th><th>Changes</th>"
            "<th>Size vs real fix</th><th>Unrelated files</th><th>Edited tests</th><th>Complexity added</th>"
            "<th>vs real fix</th><th>New lint issues</th><th>Test time vs real fix (solved)</th></tr>"
            f"{rows}</table><p style=\"color:#666;font-size:13px;max-width:80ch\">{html.escape(INDICATOR_NOTE)}</p>")


def render_html(s: dict, summary_text: str, when: str) -> str:
    rates = {n: m["solve_rate"] * 100 for n, m in s["models"].items()}
    costs = {n: m["cost_per_task"] for n, m in s["models"].items()}
    minutes = {n: m["avg_minutes"] for n, m in s["models"].items()}
    models = list(s["models"])
    rows = "".join(
        f"<tr><td>{html.escape(n)}</td><td>{m['solved_strict']}/{m['attempts']}</td>"
        f"<td>{m['solved_wording_ignored']}/{m['attempts']}</td><td>${m['cost_usd']:.4f}</td>"
        f"<td>${m['cost_per_task']:.4f}</td><td>{m['avg_minutes']}</td><td>{m['avg_steps']}</td></tr>"
        for n, m in s["models"].items())
    task_rows = "".join(
        f"<tr><td>{html.escape(t)}</td>" + "".join(
            f'<td class="{html.escape(per.get(m, "-").replace(" ", "-"))}">{html.escape(per.get(m, "-"))}</td>'
            for m in models) + "</tr>"
        for t, per in s["tasks"].items())
    summary = f"<h2>Summary</h2><p>{html.escape(summary_text.strip())}</p>" if summary_text else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Meridian Gauge results</title>
<style>
body{{font:15px/1.5 system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;color:#1d1d1f}}
table{{border-collapse:collapse;margin:1rem 0}} td,th{{border:1px solid #ddd;padding:4px 10px;text-align:left}}
th{{background:#f4f4f6}} .solved{{background:#e3f4e6}} .not-solved{{background:#fbe7e7}} .wording-only{{background:#fff6dc}}
.charts svg{{display:block;margin:1rem 0}}
</style></head><body>
<h1>Meridian Gauge results</h1>
<p>Generated {html.escape(when)}. {s['attempts']} attempts, ${s['total_cost_usd']:.4f} in total.</p>
{summary}
<h2>By model</h2>
<table><tr><th>Model</th><th>Solved</th><th>Solved (wording ignored)</th><th>Cost</th><th>Cost per task</th><th>Avg minutes</th><th>Avg steps</th></tr>{rows}</table>
<div class="charts">
{bar_chart("Solved (% of tasks)", rates, "{:.0f}%", 100)}
{bar_chart("Cost per task (USD)", costs, "${:.4f}")}
{bar_chart("Average minutes per task", minutes, "{:.1f}")}
</div>
{indicator_html(s)}
<h2>By task</h2>
<table><tr><th>Task</th>{"".join(f"<th>{html.escape(m)}</th>" for m in models)}</tr>{task_rows}</table>
</body></html>
"""


def full_records(run: Path) -> list[dict]:
    """Everything stored about each attempt, merged into one record: attempt.json, details.json,
    result.json and indicators.json (each under its own key), plus the per-call and per-tool
    files. Written to report/attempts.jsonl so new reports can start from one file."""
    def load(path: Path):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    def lines(path: Path) -> list[dict]:
        try:
            return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
        except (OSError, ValueError):
            return []

    out = []
    for result_path in sorted(run.glob("tasks/*/attempts/*/result.json")):
        folder = result_path.parent
        out.append({
            "task_id": folder.parent.parent.name, "model": folder.name, "folder": str(folder),
            "attempt": load(folder / "attempt.json"), "details": load(folder / "details.json"),
            "result": load(result_path), "indicators": load(folder / "indicators.json"),
            "calls": lines(folder / "calls.jsonl"), "tools": lines(folder / "tools.jsonl"),
            "patch_lines": sum(1 for x in (folder / "patch.diff").read_text(errors="replace").splitlines()
                               if x[:1] in "+-" and x[:3] not in ("+++", "---"))
                           if (folder / "patch.diff").exists() else None,
        })
    return out


def flat_row(rec: dict) -> dict:
    """One flat row per attempt for spreadsheets: every scalar field, prefixed by its file."""
    row = {"task_id": rec["task_id"], "model": rec["model"], "patch_lines": rec["patch_lines"]}
    for part in ("attempt", "details", "result", "indicators"):
        for k, v in (rec.get(part) or {}).items():
            if isinstance(v, dict):
                for k2, v2 in v.items():
                    if not isinstance(v2, (dict, list)):
                        row[f"{part}.{k}.{k2}"] = v2
            elif isinstance(v, list):
                row[f"{part}.{k}.count"] = len(v)
            else:
                row[f"{part}.{k}"] = v
    row["calls.count"] = len(rec["calls"])
    row["tools.count"] = len(rec["tools"])
    return row


def write(run: Path, summary_text: str = "", cfg: dict | None = None) -> dict:
    rows = collect(run, cfg)
    if not rows:
        raise ToolError(f"no results yet in {run} (run the orchestrator first)")
    s = summarize(rows)
    out = run / "report"
    out.mkdir(parents=True, exist_ok=True)
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    (out / "report.md").write_text(render_markdown(s, summary_text, when), encoding="utf-8")
    (out / "report.html").write_text(render_html(s, summary_text, when), encoding="utf-8")
    with open(out / "results.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (out / "summary.json").write_text(json.dumps(s, indent=1) + "\n")
    records = full_records(run)
    with open(out / "attempts.jsonl", "w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")
    flat = [flat_row(r) for r in records]
    fields = list(dict.fromkeys(k for r in flat for k in r))
    with open(out / "attempts_full.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(flat)
    files = {"report_md": str(out / "report.md"), "report_html": str(out / "report.html"),
             "results_csv": str(out / "results.csv"), "attempts_jsonl": str(out / "attempts.jsonl"),
             "attempts_full_csv": str(out / "attempts_full.csv"), "attempts": len(rows)}
    if cfg is not None:  # the interactive console (ui/), from the same run folder
        from ui.build_console import build
        files["console_html"] = build(cfg, [run], out / "console.html")["console_html"]
    return files


# ---------- tools ----------

@mcp.tool()
def run_summary(run_folder: str = "") -> dict:
    """Numbers for the run: per model (solved, solve rate, cost, cost per task and per solved
    task, average minutes and steps, tokens, how attempts ended, and quality and performance
    indicators, which are not scored) and per task (who solved it)."""
    cfg = load_config()
    return summarize(collect(run_dir(cfg, run_folder), cfg))


@mcp.tool()
def write_report(summary_text: str = "", run_folder: str = "") -> dict:
    """Write report/report.md, report/report.html (with charts), report/results.csv and
    report/console.html (the interactive console) in the run folder. summary_text: an optional short written summary to put at the top."""
    cfg = load_config()
    return write(run_dir(cfg, run_folder), summary_text[:4000], cfg)


if __name__ == "__main__":
    mcp.run()
