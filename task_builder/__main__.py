"""python -m task_builder config.yaml [--tasks ID ...] [--model NAME]   (see task_builder/agent.py)"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m task_builder",
                                description="Write task.md for each task from GitHub, through MCP.")
    p.add_argument("config", nargs="?", default="config.yaml")
    p.add_argument("--tasks", nargs="+", help="only these task ids")
    p.add_argument("--model", help="model name (default: task_builder.model in the config)")
    a = p.parse_args(argv)

    from gateway import GatewayError, load_gateway
    from gateway.mcp import McpGateway
    from orchestrator.__main__ import task_folders
    from sandbox import Task

    from .agent import build_one

    gateway = load_gateway(a.config)
    cfg = gateway.config
    model = a.model or (cfg.get("task_builder") or {}).get("model") or "gpt-oss-20b"
    try:
        mcp = McpGateway(cfg, agent="task_builder")
        client = gateway.get_client(model)
    except GatewayError as e:
        p.error(str(e))
    run_dir = Path(cfg.get("run_dir", "runs/run-01"))
    failed = 0
    for folder in task_folders(cfg, a.tasks):
        task = Task.load(folder)
        print(f"{task.full_id}: reading GitHub through MCP, writing task.md with {model}")
        try:
            meta = build_one(task, cfg, mcp, client, run_dir / "tasks" / task.full_id)
        except GatewayError as e:
            failed += 1
            print(f"    FAILED: {e}")
            continue
        extra = f" ({meta['drop_reason']})" if meta["drop_reason"] else ""
        print(f"    {meta['status']}: PR #{meta['pull_request']}, issues {meta['issues'] or 'none'}, "
              f"${meta['cost_usd']:.5f}{extra}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
