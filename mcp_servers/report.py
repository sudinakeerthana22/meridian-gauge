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
    from orchestrator.infra import infrastructure_failure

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
            # lost to the model host, not the model: kept, not counted, re-run (orchestrator/infra.py)
            "infrastructure_failure": infrastructure_failure(folder),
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
    """Per model and per task. Attempts lost to a hosting error are not counted as the model's
    attempts (rates, averages); they are counted on their own, and their cost is in the total."""
    all_rows, rows = rows, [r for r in rows if not r.get("infrastructure_failure")]
    lost = [r for r in all_rows if r.get("infrastructure_failure")]
    models: dict[str, dict] = {}
    for r in all_rows:
        models.setdefault(r["model"], {"attempts": 0, "solved_strict": 0, "solved_wording_ignored": 0,
                                       "cost_usd": 0.0, "minutes": 0.0, "steps": 0,
                                       "tokens_in": 0, "tokens_out": 0, "ended": {}})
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
    for name, m in models.items():
        n = m["attempts"]
        mine = [r for r in lost if r["model"] == name]
        m["infrastructure_failures"] = len(mine)
        m["infrastructure_cost_usd"] = round(sum(r["cost_usd"] or 0 for r in mine), 6)
        m["solve_rate"] = round(m["solved_strict"] / n, 3) if n else 0
        m["solve_rate_wording_ignored"] = round(m["solved_wording_ignored"] / n, 3) if n else 0
        m["cost_usd"] = round(m["cost_usd"], 6)
        m["cost_per_task"] = round(m["cost_usd"] / n, 6) if n else 0
        m["cost_per_solved"] = round(m["cost_usd"] / m["solved_strict"], 6) if m["solved_strict"] else None
        m["avg_minutes"] = round(m["minutes"] / n, 2) if n else 0
        m["avg_steps"] = round(m["steps"] / n, 1) if n else 0
        del m["minutes"], m["steps"]
    for name, m in models.items():
        m["indicators"] = indicator_summary([r for r in rows if r["model"] == name])
    tasks: dict[str, dict] = {}
    for r in all_rows:
        tasks.setdefault(r["task_id"], {})[r["model"]] = (
            INFRA_LABEL if r.get("infrastructure_failure") else "solved" if r["solved_strict"] else
            "wording only" if r["solved_wording_ignored"] else "not solved")
    return {"attempts": len(rows), "infrastructure_failures": len(lost), "models": models, "tasks": tasks,
            "total_cost_usd": round(sum(r["cost_usd"] or 0 for r in all_rows), 6)}


INFRA_LABEL = "infrastructure: needs a re-run"


def host_check(run: Path) -> dict:
    """Our numbers against the host's own, per model, from every model call in the run
    (gateway_calls.jsonl, earlier tries included): which model the host says answered, and what
    it says it charged next to what we worked out from the config prices."""
    models: dict[str, dict] = {}
    path = run / "gateway_calls.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    for line in lines:
        try:
            c = json.loads(line)
        except ValueError:
            continue
        if "model_requested" not in c:
            continue
        m = models.setdefault(c["model_requested"], {"calls": 0, "cost_ours": 0.0, "cost_host": 0.0,
                                                     "calls_with_host_cost": 0, "served": {}, "unverified": 0,
                                                     "rejected_wrong_model": 0, "wrong_models": []})
        m["calls"] += 1
        m["cost_ours"] += c.get("cost_usd") or 0
        if c.get("cost_host") is not None:
            m["cost_host"] += c["cost_host"]
            m["calls_with_host_cost"] += 1
        if c.get("model_served"):
            m["served"][c["model_served"]] = m["served"].get(c["model_served"], 0) + 1
        m["unverified"] += bool(c.get("served_unverified"))
        if "answered; the reply was rejected" in (c.get("error") or ""):
            m["rejected_wrong_model"] += 1
            if c.get("model_served") and c["model_served"] not in m["wrong_models"]:
                m["wrong_models"].append(c["model_served"])
    warnings = []
    for name, m in models.items():
        m["cost_ours"], m["cost_host"] = round(m["cost_ours"], 6), round(m["cost_host"], 6)
        if m["rejected_wrong_model"]:
            others = ", ".join(m["wrong_models"])
            warnings.append(f"{name}: the host answered with a different model ({others or 'another model'}) on "
                            f"{m['rejected_wrong_model']} call(s); those attempts were stopped and not counted.")
        if m["unverified"]:
            warnings.append(f"{name}: {m['unverified']} of {m['calls']} calls did not say which model answered "
                            f"(run made before this check, or the proxy hid it).")
        if m["calls_with_host_cost"]:
            if m["calls_with_host_cost"] < m["calls"]:
                warnings.append(f"{name}: the host reported its cost on {m['calls_with_host_cost']} of "
                                f"{m['calls']} calls only.")
            ours, host = m["cost_ours"], m["cost_host"]
            if host and abs(ours - host) > max(0.10 * host, 0.01):
                warnings.append(f"{name}: our cost ${ours:.4f} differs from the host's ${host:.4f} "
                                f"({(ours - host) / host * 100:+.0f}%). Check the prices in config.yaml "
                                f"(price_in_per_m, price_out_per_m, price_cached_per_m).")
        elif m["calls"]:
            warnings.append(f"{name}: the host did not report its cost; costs are worked out from the "
                            f"prices in config.yaml only.")
    return {"models": models, "warnings": warnings}


def _host_rows(s: dict) -> list[tuple]:
    rows = []
    for name, m in (s.get("host_check") or {}).get("models", {}).items():
        served = ", ".join(f"{k} ({v})" for k, v in m["served"].items()) or "not reported"
        host = f"${m['cost_host']:.4f}" if m["calls_with_host_cost"] else "not reported"
        rows.append((name, served, m["calls"], f"${m['cost_ours']:.4f}", host))
    return rows


def _lost_note(s: dict) -> str:
    n = s.get("infrastructure_failures") or 0
    return (f" {n} more attempt{'s were' if n > 1 else ' was'} lost to hosting errors and "
            f"{'are' if n > 1 else 'is'} not counted (see Data warnings).") if n else ""


def infra_warnings(run: Path) -> list[str]:
    """Attempts lost to the host, and earlier tries that were run again, with what they cost."""
    from orchestrator.infra import earlier_failures, infrastructure_failure
    out = []
    for folder in sorted(run.glob("tasks/*/attempts/*")):
        if folder.is_dir() and infrastructure_failure(folder):
            cost = (json.loads((folder / "attempt.json").read_text()).get("cost_usd") or 0)
            out.append(f"{folder.parent.parent.name} / {folder.name}: lost to a hosting error, not counted "
                       f"as the model's (${cost:.4f}). Start this run again (same run name) to re-run it.")
    earlier = earlier_failures(run)
    out += [f"{f['task_id']} / {f['model']}: re-run after a hosting error; the earlier try cost "
            f"${f['cost_usd']:.4f} ({f['steps']} steps; {(f['error'] or 'error not recorded')[:110]}) and is kept "
            f"in {Path(f['folder']).relative_to(run)}" for f in earlier]
    if earlier:
        out.append(f"Earlier tries lost to hosting errors cost ${sum(f['cost_usd'] for f in earlier):.4f} "
                   f"in all; this is not in the attempts' costs above.")
    return out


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


# ---------- review: Varsha's checks (reporter/offline.py) ----------

OUTCOME_ORDER = ["passed", "wording only", "failed tests", "broke existing tests", "ran out of budget",
                 "runtime/setup error — needs review", "infrastructure", "needs review"]


def review(run: Path, cfg: dict | None = None) -> dict:
    """Outcomes per model, cost coverage, paired savings against a baseline model, what was not
    measured, dropped tasks and data warnings. Never stops the report: on any problem it
    returns the problem as a data warning."""
    try:
        from reporter.offline import LIMITS, collect as review_collect, summarize as review_summarize
        rows, dropped, warnings = review_collect(run)
        baseline = ((cfg or {}).get("reporter") or {}).get("baseline") or None
        if baseline and baseline not in {r["model"] for r in rows}:
            warnings.append(f"baseline model {baseline!r} has no attempts in this run; no savings shown")
            baseline = None
        s = review_summarize(rows, baseline)
        warnings = warnings + infra_warnings(run) + host_check(run)["warnings"]
        return {
            "baseline": baseline,
            "models": {n: {"outcomes": m["failures"], "cost_records": m["cost_records"],
                           "attempts": m["attempts"], "cost_per_solved": m["cost_per_solved"],
                           "time_records": m["time_records"]} for n, m in s["models"].items()},
            "savings": s["savings"],
            "limitations": list(LIMITS) + [INDICATOR_NOTE],
            "dropped_tasks": dropped,
            "warnings": warnings,
        }
    except Exception as e:  # noqa: BLE001 - the main report must still be written
        return {"baseline": None, "models": {}, "savings": {}, "limitations": [INDICATOR_NOTE],
                "dropped_tasks": [], "warnings": [f"review checks could not run: {type(e).__name__}: {e}"]
                + _safe_infra_warnings(run)}


def _safe_infra_warnings(run: Path) -> list[str]:
    try:
        return infra_warnings(run)
    except Exception as e:  # noqa: BLE001
        return [f"hosting-error check could not run: {type(e).__name__}: {e}"]


def _pct(v) -> str:
    return "–" if v is None else f"{v:.1f}%"


def _usd(v) -> str:
    return "–" if v is None else f"${v:.4f}"


def review_markdown(rv: dict) -> list[str]:
    if not rv:
        return []
    lines = []
    if rv["models"]:
        cats = [c for c in OUTCOME_ORDER if any(c in m["outcomes"] for m in rv["models"].values())]
        cats += sorted({c for m in rv["models"].values() for c in m["outcomes"]} - set(cats))
        lines += ["", "## How attempts ended", "",
                  "| Model | " + " | ".join(cats) + " | Cost known | Cost per solved task |",
                  "|---|" + "---|" * (len(cats) + 2)]
        for n, m in rv["models"].items():
            lines.append(f"| {n} | " + " | ".join(str(m["outcomes"].get(c, 0)) for c in cats)
                         + f" | {m['cost_records']}/{m['attempts']} | {_usd(m['cost_per_solved'])} |")
    lines += ["", "## Savings against a baseline", ""]
    if rv["baseline"]:
        lines += [f"Baseline: {rv['baseline']}. Only tasks both models solved, with known costs, are compared.", "",
                  "| Model | Tasks compared | Baseline cost | Model cost | Saved | Saved % |", "|---|---|---|---|---|---|"]
        for n, v in rv["savings"].items():
            pct = _pct(v["savings_percent"])
            lines.append(f"| {n} | {v['paired_tasks']} | {_usd(v['baseline_cost'])} | {_usd(v['candidate_cost'])} "
                         f"| {_usd(v['savings_usd'])} | {pct} |")
    else:
        lines.append("No baseline model in this run. Set `reporter.baseline` in the config to the name of a "
                     "model in the run (for example a commercial reference) to compare costs.")
    lines += ["", "## What was not measured", ""] + [f"- {x}" for x in rv["limitations"]]
    if rv["dropped_tasks"]:
        lines += ["", "## Dropped tasks", ""] + [f"- {d['task_id']}: {d['reason']}" for d in rv["dropped_tasks"]]
    lines += ["", "## Data warnings", ""] + ([f"- {w}" for w in rv["warnings"]] or ["None."])
    return lines


def review_html(rv: dict) -> str:
    if not rv:
        return ""
    e = html.escape
    out = ""
    if rv["models"]:
        cats = [c for c in OUTCOME_ORDER if any(c in m["outcomes"] for m in rv["models"].values())]
        cats += sorted({c for m in rv["models"].values() for c in m["outcomes"]} - set(cats))
        rows = "".join(f"<tr><td>{e(n)}</td>" + "".join(f"<td>{m['outcomes'].get(c, 0)}</td>" for c in cats)
                       + f"<td>{m['cost_records']}/{m['attempts']}</td><td>{e(_usd(m['cost_per_solved']))}</td></tr>"
                       for n, m in rv["models"].items())
        out += ("<h2>How attempts ended</h2><table><tr><th>Model</th>" + "".join(f"<th>{e(c)}</th>" for c in cats)
                + f"<th>Cost known</th><th>Cost per solved task</th></tr>{rows}</table>")
    out += "<h2>Savings against a baseline</h2>"
    if rv["baseline"]:
        rows = "".join(
            f"<tr><td>{e(n)}</td><td>{v['paired_tasks']}</td><td>{e(_usd(v['baseline_cost']))}</td>"
            f"<td>{e(_usd(v['candidate_cost']))}</td><td>{e(_usd(v['savings_usd']))}</td>"
            f"<td>{_pct(v['savings_percent'])}</td></tr>"
            for n, v in rv["savings"].items())
        out += (f"<p>Baseline: {e(rv['baseline'])}. Only tasks both models solved, with known costs, are compared.</p>"
                "<table><tr><th>Model</th><th>Tasks compared</th><th>Baseline cost</th><th>Model cost</th>"
                f"<th>Saved</th><th>Saved %</th></tr>{rows}</table>")
    else:
        out += ("<p>No baseline model in this run. Set <code>reporter.baseline</code> in the config to the name "
                "of a model in the run (for example a commercial reference) to compare costs.</p>")
    out += "<h2>What was not measured</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in rv["limitations"]) + "</ul>"
    if rv["dropped_tasks"]:
        out += "<h2>Dropped tasks</h2><ul>" + "".join(
            f"<li>{e(str(d['task_id']))}: {e(str(d['reason']))}</li>" for d in rv["dropped_tasks"]) + "</ul>"
    out += "<h2>Data warnings</h2><ul>" + ("".join(f"<li>{e(w)}</li>" for w in rv["warnings"]) or "<li>None.</li>") + "</ul>"
    return out


def render_markdown(s: dict, summary_text: str, when: str) -> str:
    lines = [f"# Meridian Gauge results", "", f"Generated {when}. {s['attempts']} attempts, "
             f"${s['total_cost_usd']:.4f} in total.{_lost_note(s)}", ""]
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
    hr = _host_rows(s)
    if hr:
        lines += ["", "## Model and cost check (the host's own figures)", "",
                  "| Model | Model the host says answered (calls) | Calls | Our cost | Host's cost |",
                  "|---|---|---|---|---|"] + [f"| {a} | {b} | {c} | {d} | {f} |" for a, b, c, d, f in hr]
    lines += review_markdown(s.get("review"))
    return "\n".join(lines) + "\n"


def host_html(s: dict) -> str:
    hr = _host_rows(s)
    if not hr:
        return ""
    e = html.escape
    rows = "".join("<tr>" + "".join(f"<td>{e(str(x))}</td>" for x in r) + "</tr>" for r in hr)
    return ("<h2>Model and cost check (the host's own figures)</h2><table><tr><th>Model</th>"
            "<th>Model the host says answered (calls)</th><th>Calls</th><th>Our cost</th><th>Host's cost</th></tr>"
            f"{rows}</table>")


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
<p>Generated {html.escape(when)}. {s['attempts']} attempts, ${s['total_cost_usd']:.4f} in total.{html.escape(_lost_note(s))}</p>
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
{host_html(s)}
{review_html(s.get("review"))}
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
            "reasoning": lines(folder / "reasoning.jsonl"),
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
    s["review"] = review(run, cfg)
    s["host_check"] = host_check(run)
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
    try:  # Varsha's standalone report, in its own folder so it never replaces the files above
        from reporter.offline import write as offline_write
        offline_write(run, out / "offline", s["review"]["baseline"])
        files["offline_html"] = str(out / "offline" / "report.html")
    except Exception as e:  # noqa: BLE001
        files["offline_error"] = f"{type(e).__name__}: {e}"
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
    run = run_dir(cfg, run_folder)
    s = summarize(collect(run, cfg))
    s["review"] = review(run, cfg)
    s["host_check"] = host_check(run)
    return s


@mcp.tool()
def write_report(summary_text: str = "", run_folder: str = "") -> dict:
    """Write report/report.md, report/report.html (with charts), report/results.csv and
    report/console.html (the interactive console) in the run folder. summary_text: an optional short written summary to put at the top."""
    cfg = load_config()
    return write(run_dir(cfg, run_folder), summary_text[:4000], cfg)


if __name__ == "__main__":
    mcp.run()
