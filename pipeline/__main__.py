"""The whole flow in one command: task builder -> orchestrator (coding agent + grading) -> reporter.

    python -m pipeline config.yaml --tasks b3f5db3728 --models scripted        # free test
    python -m pipeline config.yaml --tasks b3f5db3728 --models gpt-oss-20b     # one real model
    python -m pipeline config.yaml                                             # everything

--agent-model sets the model for the task builder and the reporter too (use `scripted` for a
run that costs nothing). Each step can be rerun on its own (python -m task_builder / orchestrator
/ reporter); the orchestrator skips attempts that are already graded.

Needs the LiteLLM proxy running with the MCP servers (gateway/README.md) and Docker.
"""
from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline", description=__doc__.splitlines()[0])
    p.add_argument("config", nargs="?", default="config.yaml")
    p.add_argument("--tasks", nargs="+", help="only these task ids")
    p.add_argument("--models", nargs="+", help="coding models (default: run_models)")
    p.add_argument("--agent-model", help="model for the task builder and the reporter "
                                          "(default: each one's model in the config)")
    p.add_argument("--skip-task-builder", action="store_true",
                   help="use the repository's task.md files instead of building them from GitHub")
    a = p.parse_args(argv)

    from orchestrator.__main__ import main as orchestrate
    from reporter.__main__ import main as report
    from task_builder.__main__ import main as build_tasks

    tasks = ["--tasks", *a.tasks] if a.tasks else []
    agent = ["--model", a.agent_model] if a.agent_model else []

    if not a.skip_task_builder:
        print("=== 1/3 Task builder: GitHub (MCP) -> task.md ===", flush=True)
        if build_tasks([a.config, *tasks, *agent]) != 0:
            print("Task builder failed for some tasks; the orchestrator falls back to the "
                  "repository's task.md for those.")
    print("\n=== 2/3 Orchestrator: coding agent in the sandbox, graded through MCP ===", flush=True)
    code = orchestrate([a.config, *tasks, *(["--models", *a.models] if a.models else [])])
    if code == 130:  # stopped (Ctrl+C or Stop in the console): no report step
        print(f"Report on the attempts that finished with: python -m reporter {a.config}")
        return code
    print("\n=== 3/3 Reporter: numbers (MCP) + summary -> report ===", flush=True)
    code = report([a.config, *agent]) or code
    return code


if __name__ == "__main__":
    sys.exit(main())
