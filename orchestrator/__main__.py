"""Run every task for every model, in order, and resume where it stopped. No AI in it.

    python -m orchestrator config.yaml                                  # everything
    python -m orchestrator config.yaml --tasks b3f5db3728 --models gpt-oss-20b

Tasks come from tasks/<repo>/<id>/ (or `tasks:` in the config); models from `run_models:`.
For each task: build the answer key once. For each model: a fresh sandbox, the coding agent, the
change saved, the sandbox removed, then the grade in a fresh sandbox. A model/task pair whose
result.json exists is skipped. The task text is the task builder's task.md in the run folder
when there is one, else the repository's tasks/<repo>/<id>/task.md.

With MCP set up (config.yaml `mcp:` and `proxy:`), the answer key and the grade go through the
xarray_sandbox MCP server behind LiteLLM; without it, the same sandbox code runs in this process.

Files, under run_dir (README.md, "How the parts connect"):
    tasks/<task-id>/answer_key.json
    tasks/<task-id>/attempts/<model>/transcript.jsonl, attempt.json, patch.diff, grade.log, result.json
    summary.json   one line per pair, rewritten after every attempt
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def task_folders(cfg: dict, wanted: list[str] | None) -> list[Path]:
    """Task folders, in a fixed order. `tasks:` in the config (ids) narrows the list, and so
    does --tasks; ids may be short ("b3f5db3728") or full ("xarray-b3f5db3728")."""
    repo = Path(cfg.get("repo_path", "../xarray")).name
    base = ROOT / "tasks" / repo
    folders = sorted(p for p in base.iterdir() if (p / "task.json").exists()) if base.exists() else []
    for ids in (cfg.get("tasks"), wanted):
        if ids:
            short = {str(i).split("-")[-1] for i in ids}
            folders = [f for f in folders if f.name in short]
            missing = short - {f.name for f in folders}
            if missing:
                raise SystemExit(f"no task folder for: {', '.join(sorted(missing))} (looked in {base})")
    return folders


def attempt_json(task_id: str, host: str, result) -> dict:
    """attempt.json in the shared format (examples/attempt.json)."""
    fields = result.attempt_fields()
    return {"task_id": task_id, "model_requested": fields["model_requested"],
            "model_served": fields["model_served"], "host": host, "ended": fields["ended"],
            "steps": fields["steps"], "minutes": fields["minutes"], "tokens_in": fields["tokens_in"],
            "tokens_out": fields["tokens_out"], "cost_usd": fields["cost_usd"], "gpu_hours": 0.0}


def write_details(out: Path, task, model: str, client, gateway, limits, result,
                  task_source: str) -> None:
    """details.json, calls.jsonl and tools.jsonl: everything about the attempt beyond the shared
    attempt.json, so reports added later can use it without running the attempt again."""
    from dataclasses import asdict
    spec = dict((gateway.config.get("models") or {}).get(model) or {})
    spec.pop("api_key_env", None)
    details = {
        "task_id": task.full_id, "commit": task.commit, "parent": task.parent,
        "model": model, "model_config": spec,           # api id, host url, prices, temperature
        "host": client.host, "model_served": result.model_served,
        "price_in_per_m": spec.get("price_in_per_m"), "price_out_per_m": spec.get("price_out_per_m"),
        "price_cached_per_m": spec.get("price_cached_per_m"),
        "cost_uses_cached_price": True,   # cost_usd already charges cached input at its own rate
        "limits": asdict(limits), "task_source": task_source,
        **result.details(),
    }
    (out / "details.json").write_text(json.dumps(details, indent=1) + "\n")
    with open(out / "calls.jsonl", "w", encoding="utf-8") as fh:
        for c in result.calls:
            fh.write(json.dumps(c) + "\n")
    with open(out / "tools.jsonl", "w", encoding="utf-8") as fh:
        for u in result.tool_uses:
            fh.write(json.dumps(u) + "\n")
    if result.reasoning:  # the model's thinking, per step, when the host sent it
        with open(out / "reasoning.jsonl", "w", encoding="utf-8") as fh:
            for r in result.reasoning:
                fh.write(json.dumps(r) + "\n")


def task_text(task, tdir: Path) -> tuple[str, str]:
    """The task builder's task.md if it wrote one, else the repository's."""
    built = tdir / "task.md"
    path = built if built.exists() else task.folder / "task.md"
    return path.read_text(encoding="utf-8"), str(path)


def run_one(task, model: str, gateway, settings, key: dict, out: Path, limits, task_md: str,
            grader, log=print, task_source: str = "") -> dict:
    """One model on one task: fresh sandbox, agent, change saved, sandbox removed (even on
    Ctrl+C), then `grader` grades the saved change in a fresh sandbox."""
    from coding_agent.loop import run_attempt
    from coding_agent.model_client import message_to_json
    from coding_agent.sandbox import DockerSandbox
    from sandbox import save_patch, start, stop

    out.mkdir(parents=True, exist_ok=True)
    client = gateway.get_client(
        model, on_retry=lambda e, wait: log(f"    {type(e).__name__}; waiting {wait:.0f}s"))
    client.attempt = f"{task.full_id} / {model}"
    (out / "task.md").write_text(task_md, encoding="utf-8")  # the exact text the model was given
    attempt = start(task, settings, model)
    try:
        with open(out / "transcript.jsonl", "w", encoding="utf-8") as fh:
            def save(message: dict) -> None:
                fh.write(message_to_json(message) + "\n")
                fh.flush()
            result = run_attempt(task_md, DockerSandbox(attempt.name), client, limits, on_message=save)
        (out / "attempt.json").write_text(
            json.dumps(attempt_json(task.full_id, client.host, result), indent=2) + "\n")
        write_details(out, task, model, client, gateway, limits, result, task_source)
        log(f"    agent: {result.ended} after {result.steps} steps, {result.minutes:.1f} min, "
            f"${result.cost_usd:.4f}" + (f" ({result.error})" if result.error else ""))
        (out / "patch.diff").write_text(save_patch(attempt))
    finally:
        stop(attempt)
    return grader(task, model, key, out)


class Grader:
    """Answer keys and grades: through the xarray_sandbox MCP server when MCP is set up, in this
    process otherwise. Same sandbox code either way."""

    def __init__(self, cfg: dict, settings, log=print):
        self.cfg, self.settings, self.log = cfg, settings, log
        self.mcp = None
        agents = ((cfg.get("mcp") or {}).get("agents")) or {}
        if cfg.get("proxy") and "xarray_sandbox" in (agents.get("orchestrator") or []):
            from gateway.mcp import McpGateway
            self.mcp = McpGateway(cfg, agent="orchestrator")
        self.how = "xarray_sandbox MCP server (through LiteLLM)" if self.mcp else "in this process (no MCP)"
        self.run_folder = str(Path(cfg.get("run_dir", "runs/run-01")).resolve())

    def answer_key(self, task, tdir: Path) -> None:
        if self.mcp:
            self.mcp.call("xarray_sandbox", "build_answer_key",
                          {"task_id": task.task_id, "run_folder": self.run_folder})
        else:
            from sandbox import build_answer_key
            build_answer_key(task, self.settings, tdir)

    def __call__(self, task, model: str, key: dict, out: Path) -> dict:
        if self.mcp:
            reply = self.mcp.call("xarray_sandbox", "grade_patch",
                                  {"task_id": task.task_id, "model": model, "output_lines": 1,
                                   "run_folder": self.run_folder})
            if reply.get("tests_summary"):
                self.log(f"    tests: {reply['tests_summary'][:160]}")
            return reply["result"]
        from sandbox import grade_patch
        patch = (out / "patch.diff").read_text(encoding="utf-8", errors="replace")
        return grade_patch(task, self.settings, key, patch, model, out)


def _mark_attempt_start(log: Path, label: str) -> None:
    """A line in the call log where an attempt starts, so the console's live step and cost count
    only this try, not an earlier one of the same task and model."""
    try:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "attempt_start", "attempt": label,
                                 "time": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())}) + "\n")
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m orchestrator", description=__doc__.splitlines()[0])
    p.add_argument("config", nargs="?", default="config.yaml")
    p.add_argument("--tasks", nargs="+", help="only these task ids")
    p.add_argument("--models", nargs="+", help="only these models (default: run_models)")
    a = p.parse_args(argv)

    import yaml
    from coding_agent.loop import Limits
    from gateway import GatewayError, load_gateway
    from sandbox import SANDBOX_ENV, Settings, Task, load_answer_key, running_containers

    gateway = load_gateway(a.config)
    cfg = gateway.config
    models = a.models or list(cfg.get("run_models") or [])
    if not models:
        p.error("no models: add run_models: to the config or pass --models")
    for m in models:
        if m not in gateway.models:
            p.error(f"no model called '{m}' in the config. Valid names: {', '.join(gateway.names())}")
    settings = Settings.from_config(cfg)
    limits = Limits.from_config(cfg.get("budgets"))
    run_dir = Path(cfg.get("run_dir", "runs/run-01"))
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))  # what this run used
    folders = task_folders(cfg, a.tasks)
    try:
        grader = Grader(cfg, settings)
    except GatewayError as e:
        p.error(str(e))
    print(f"{len(folders)} task(s) x {len(models)} model(s) -> {run_dir}; grading {grader.how}")
    from orchestrator.manifest import start_session, end_session
    from orchestrator.infra import infrastructure_failure, set_aside
    session = start_session(run_dir, cfg, a.config, folders, models, settings, grader.how)

    summary_path = run_dir / "summary.json"
    summary: dict = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    t0 = time.monotonic()
    failures = 0
    try:
        for folder in folders:
            task = Task.load(folder)
            tdir = run_dir / "tasks" / task.full_id
            key_path = tdir / "answer_key.json"
            if key_path.exists() and load_answer_key(key_path).get("sandbox_env") != SANDBOX_ENV:
                if any((tdir / "attempts").glob("*/result.json")):
                    print(f"{task.full_id}: WARNING: its answer key and graded attempts come from an older "
                          f"sandbox; use a new run name so every model is measured the same way")
                else:
                    key_path.unlink()  # nothing graded against it yet: rebuild it in the current sandbox
            if not key_path.exists():
                print(f"{task.full_id}: building the answer key")
                try:
                    grader.answer_key(task, tdir)
                except (GatewayError, RuntimeError, OSError) as e:
                    failures += 1
                    print(f"    FAILED: {e}")
                    continue
            key = load_answer_key(key_path)
            if not key.get("usable", True):
                print(f"{task.full_id}: SKIPPED, answer key not usable: {'; '.join(key.get('problems', []))}")
                continue
            task_md, task_source = task_text(task, tdir)
            print(f"{task.full_id}: task text from {task_source}")
            for model in models:
                out = tdir / "attempts" / model
                label = f"{task.full_id} / {model}"
                if (out / "result.json").exists() and infrastructure_failure(out):
                    kept = set_aside(out)   # lost to the host, not the model: run it again
                    print(f"{label}: the last try was lost to a hosting error; running it again "
                          f"(the earlier try is kept in {kept.relative_to(run_dir)})")
                if (out / "result.json").exists():
                    print(f"{label}: done already, skipping")
                    r = json.loads((out / "result.json").read_text())
                else:
                    print(f"{label}: running")
                    _mark_attempt_start(run_dir / "gateway_calls.jsonl", label)
                    try:
                        r = run_one(task, model, gateway, settings, key, out, limits, task_md, grader,
                                    task_source=task_source)
                    except (GatewayError, RuntimeError, OSError) as e:
                        failures += 1
                        print(f"    FAILED: {e}")
                        summary[label] = {"error": str(e)}
                        summary_path.write_text(json.dumps(summary, indent=1) + "\n")
                        continue
                    print(f"    grade: hidden {r['hidden_tests']['passed']}/{r['hidden_tests']['total']}, "
                          f"solved={r['solved_strict']}")
                    if infrastructure_failure(out):
                        print("    the host failed (not the model): this attempt is not counted, and "
                              "runs again when this run is started again")
                att = json.loads((out / "attempt.json").read_text()) if (out / "attempt.json").exists() else {}
                summary[label] = {"infrastructure_failure": infrastructure_failure(out),
                                  "solved_strict": r["solved_strict"],
                                  "solved_wording_ignored": r["solved_wording_ignored"],
                                  "ended": att.get("ended"), "cost_usd": att.get("cost_usd"),
                                  "minutes": att.get("minutes")}
                summary_path.write_text(json.dumps(summary, indent=1) + "\n")
    except KeyboardInterrupt:
        print("\nStopped. The current sandbox was removed; run the same command again to continue.")
        end_session(run_dir, session, "stopped", summary)
        return 130

    graded = [v for v in summary.values() if "solved_strict" in v]
    done = [v for v in graded if not v.get("infrastructure_failure")]
    lost = len(graded) - len(done)
    cost = sum(v.get("cost_usd") or 0 for v in graded)
    print(f"\nFinished in {(time.monotonic() - t0) / 60:.1f} min: {sum(v['solved_strict'] for v in done)}"
          f"/{len(done)} solved, ${cost:.4f} spent, {failures} failed this time. See {summary_path}")
    if lost:
        print(f"{lost} attempt(s) lost to hosting errors are not counted; start this run again (same run "
              f"name) to run them again.")
    left = running_containers()
    end_session(run_dir, session, "finished", summary, failures=failures)
    if left:
        print(f"WARNING: containers still running: {' '.join(left)} (python -m sandbox cleanup)")
    return 0 if not failures and not left else 1


if __name__ == "__main__":
    sys.exit(main())
