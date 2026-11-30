"""MCP server: test changes to xarray in the Docker sandbox and show the output.

Tools
    list_tasks()                         the tasks and whether each has an answer key
    build_answer_key(task_id)            run the hidden tests before/after the real change
    grade_patch(task_id, model, patch)   grade a saved change in a fresh locked container
    show_attempt(task_id, model)         attempt.json, result.json, the change and the test output

Who may call it (config.yaml, mcp.agents): the orchestrator, the reporter and people (for
example from Claude Desktop through LiteLLM). Never the coding agent: running the hidden tests
would show it the answer key.

Run by LiteLLM:  python -m mcp_servers.xarray_sandbox   (stdio)
"""
from __future__ import annotations

import json
from pathlib import Path

from .common import MCPServer, ROOT, ToolError, load_config, pytest_summary, run_dir, safe_name, tail

mcp = MCPServer("xarray_sandbox", instructions=(
    "Runs xarray's hidden tests on a change inside a locked Docker container (no network) and "
    "shows the results of attempts. Task ids look like b3f5db3728."))

MAX_PATCH = 400_000


def _task(cfg: dict, task_id: str):
    from sandbox import Task

    short = safe_name(task_id, "task id").split("-")[-1]
    repo = Path(cfg.get("repo_path", "../xarray")).name
    folder = ROOT / "tasks" / repo / short
    if not (folder / "task.json").exists():
        raise ToolError(f"no task {task_id!r} (looked in {folder})")
    return Task.load(folder)


def _task_dir(cfg: dict, task, folder: str = "") -> Path:
    return run_dir(cfg, folder) / "tasks" / task.full_id


@mcp.tool()
def list_tasks(run_folder: str = "") -> dict:
    """List the tasks, with the number of hidden tests and whether the answer key is built.
    run_folder: optional run folder (default: the config's run_dir)."""
    cfg = load_config()
    repo = Path(cfg.get("repo_path", "../xarray")).name
    out = []
    for folder in sorted((ROOT / "tasks" / repo).glob("*/task.json")):
        meta = json.loads(folder.read_text())
        key = run_dir(cfg, run_folder) / "tasks" / f"{repo}-{folder.parent.name}" / "answer_key.json"
        out.append({"task_id": folder.parent.name, "hidden_tests": len(meta.get("hidden_tests", [])),
                    "answer_key_built": key.exists()})
    return {"repo": repo, "tasks": out}


@mcp.tool()
def build_answer_key(task_id: str, run_folder: str = "") -> dict:
    """Run the hidden tests on the starting code and on the real change (takes a few minutes).
    Keeps the tests that fail before and pass after."""
    from sandbox import Settings, build_answer_key as build

    cfg = load_config()
    task = _task(cfg, task_id)
    out = _task_dir(cfg, task, run_folder)
    try:
        key = build(task, Settings.from_config(cfg), out)
    except RuntimeError as e:   # SandboxError: Docker or git failed
        raise ToolError(f"the sandbox failed: {e}") from e
    return {"task_id": task.full_id, "usable": key.usable, "problems": key.problems,
            "hidden_tests": key.hidden_tests, "keep_passing": len(key.keep_passing),
            "answer_key": str(out / "answer_key.json")}


@mcp.tool()
def grade_patch(task_id: str, model: str, patch: str = "", output_lines: int = 40,
                run_folder: str = "") -> dict:
    """Grade a change in a fresh locked container and return the result and the test output.

    task_id: e.g. b3f5db3728. model: the attempt's name (a model name, or any label for your own
    change). patch: a unified diff to test; if empty, the attempt's saved patch.diff is used.
    run_folder: optional run folder (default: the config's run_dir).
    """
    from sandbox import Settings, grade_patch as grade, load_answer_key

    cfg = load_config()
    task = _task(cfg, task_id)
    model = safe_name(model, "model name")
    tdir = _task_dir(cfg, task, run_folder)
    key_path = tdir / "answer_key.json"
    if not key_path.exists():
        raise ToolError(f"no answer key for {task.full_id} yet: call build_answer_key first")
    out = tdir / "attempts" / model
    if patch:
        if len(patch) > MAX_PATCH:
            raise ToolError("the patch is too large")
    else:
        saved = out / "patch.diff"
        if not saved.exists():
            raise ToolError(f"no saved patch at {saved}; pass the change as `patch`")
        patch = saved.read_text(encoding="utf-8", errors="replace")
    try:
        result = grade(task, Settings.from_config(cfg), load_answer_key(key_path), patch, model, out)
    except RuntimeError as e:   # SandboxError: Docker or git failed
        raise ToolError(f"the sandbox failed: {e}") from e
    return {"result": result, "tests_summary": pytest_summary(out / "grade.log"),
            "test_output": tail(out / "grade.log", output_lines), "files": str(out)}


@mcp.tool()
def show_attempt(task_id: str, model: str, output_lines: int = 40, run_folder: str = "") -> dict:
    """Show one attempt: attempt.json, result.json, the change it made and the end of the test
    output."""
    cfg = load_config()
    task = _task(cfg, task_id)
    out = _task_dir(cfg, task, run_folder) / "attempts" / safe_name(model, "model name")
    if not out.exists():
        raise ToolError(f"no attempt at {out}")

    def read_json(name: str):
        p = out / name
        return json.loads(p.read_text()) if p.exists() else None

    patch = (out / "patch.diff").read_text(errors="replace") if (out / "patch.diff").exists() else ""
    messages = 0
    last = ""
    if (out / "transcript.jsonl").exists():
        for line in (out / "transcript.jsonl").read_text(errors="replace").splitlines():
            messages += 1
            m = json.loads(line)
            if m.get("role") == "assistant" and m.get("content"):
                last = m["content"]
    return {"attempt": read_json("attempt.json"), "result": read_json("result.json"),
            "patch": patch[:20_000], "patch_truncated": len(patch) > 20_000,
            "transcript_messages": messages, "last_model_message": last[:2000],
            "tests_summary": pytest_summary(out / "grade.log"),
            "test_output": tail(out / "grade.log", output_lines)}


if __name__ == "__main__":
    mcp.run()
