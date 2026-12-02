"""Reporter agent (part 6): the report for a run, through the report MCP server.

    python -m reporter config.yaml                 # numbers + a short written summary
    python -m reporter config.yaml --no-summary    # numbers only (no model call)

1. report.run_summary (MCP): the numbers, computed from the run folder by code.
2. One model call (reporter.model, default gpt-oss-20b): a short summary of those numbers only.
3. report.write_report (MCP): report/report.md, report/report.html (charts), report/results.csv.
"""
from __future__ import annotations

import argparse
import json
import sys

SYSTEM = (
    "You summarize benchmark results for a team report. Use only the numbers given; do not "
    "invent any. In at most 120 words: which model solved the most tasks, how cost and time "
    "compare, and anything notable in how attempts ended. Plain prose, no headings, no lists."
)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m reporter", description=__doc__.splitlines()[0])
    p.add_argument("config", nargs="?", default="config.yaml")
    p.add_argument("--model", help="model for the summary (default: reporter.model in the config)")
    p.add_argument("--no-summary", action="store_true", help="numbers only, no model call")
    a = p.parse_args(argv)

    from gateway import GatewayError, load_gateway
    from gateway.mcp import McpGateway

    gateway = load_gateway(a.config)
    cfg = gateway.config
    from pathlib import Path
    folder = {"run_folder": str(Path(cfg.get("run_dir", "runs/run-01")).resolve())}
    try:
        mcp = McpGateway(cfg, agent="reporter")
        numbers = mcp.call("report", "run_summary", folder)
    except GatewayError as e:
        print(f"FAILED: {e}", file=sys.stderr)
        return 1
    print(f"{numbers['attempts']} attempts, ${numbers['total_cost_usd']:.4f} spent")
    for name, m in numbers["models"].items():
        print(f"  {name}: solved {m['solved_strict']}/{m['attempts']}, ${m['cost_usd']:.4f}, "
              f"{m['avg_minutes']} min on average")

    summary = ""
    if not a.no_summary and numbers["attempts"]:
        model = a.model or (cfg.get("reporter") or {}).get("model") or "gpt-oss-20b"
        try:
            reply = gateway.get_client(model).chat(
                [{"role": "system", "content": SYSTEM},
                 {"role": "user", "content": json.dumps(numbers)}], [])
            summary = (reply.message.get("content") or "").strip()
            summary += f"\n\n(Summary written by {model}; every number comes from the run folder.)"
            print(f"Summary written by {model} (${reply.cost_usd:.5f})")
        except GatewayError as e:
            print(f"No summary ({e}); writing the numbers only.")
    try:
        files = mcp.call("report", "write_report", {"summary_text": summary, **folder})
    except GatewayError as e:
        print(f"FAILED: {e}", file=sys.stderr)
        return 1
    print(f"Report: {files['report_html']}\n        {files['report_md']}\n        {files['results_csv']}")
    if files.get("console_html"):
        print(f"Console: {files['console_html']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
