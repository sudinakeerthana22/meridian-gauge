"""manifest.json: what each orchestrator session of a run used, so a report can say exactly what
was measured (code version, config, tasks, models and prices, sandbox image, tool versions).

A run folder can be continued several times (after a stop, or to add models); each time adds one
entry to "sessions". Nothing here holds a key: keys come from the environment, never the config.
"""
from __future__ import annotations

import json
import platform
import subprocess
import sys
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("litellm", "openai", "mcp", "pyyaml", "ruff")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _out(cmd: list[str], cwd: Path | None = None) -> str:
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _version(pkg: str) -> str:
    try:
        return metadata.version(pkg)
    except metadata.PackageNotFoundError:
        return ""


def environment(cfg: dict, settings) -> dict:
    repo = Path(cfg.get("repo_path", "../xarray")).expanduser()
    image = getattr(settings, "image", "") or ""
    return {
        "meridian_gauge_commit": _out(["git", "rev-parse", "HEAD"], ROOT),
        "meridian_gauge_uncommitted_changes": bool(_out(["git", "status", "--porcelain"], ROOT)),
        "repo_path": str(repo),
        "repo_head": _out(["git", "rev-parse", "HEAD"], repo) if repo.exists() else "",
        "sandbox_image": image,
        "sandbox_image_id": _out(["docker", "image", "inspect", "-f", "{{.Id}}", image]) if image else "",
        "docker_version": _out(["docker", "version", "-f", "{{.Server.Version}}"]),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "packages": {p: v for p in PACKAGES if (v := _version(p))},
    }


def start_session(run_dir: Path, cfg: dict, config_path: str, folders: list[Path], models: list[str],
                  settings, grading: str) -> dict:
    path = run_dir / "manifest.json"
    manifest = json.loads(path.read_text()) if path.exists() else {"run": run_dir.name, "sessions": []}
    specs = cfg.get("models") or {}
    tasks = []
    for f in folders:
        try:
            meta = json.loads((f / "task.json").read_text())
        except (OSError, ValueError):
            meta = {}
        tasks.append({"task_id": f.name, "repo": f.parent.name, "commit": meta.get("commit"),
                      "parent": meta.get("parent"), "hidden_tests": len(meta.get("hidden_tests") or [])})
    session = {
        "started_at": _now(), "finished_at": None, "status": "running",
        "config_file": str(config_path), "grading": grading,
        "tasks": tasks,
        "models": {m: {k: v for k, v in (specs.get(m) or {}).items() if k != "api_key_env"} for m in models},
        "budgets": cfg.get("budgets") or {},
        "sandbox": cfg.get("sandbox") or {},
        "environment": environment(cfg, settings),
    }
    manifest["sessions"].append(session)
    path.write_text(json.dumps(manifest, indent=1) + "\n")
    return session


def end_session(run_dir: Path, session: dict, status: str, summary: dict, failures: int = 0) -> None:
    path = run_dir / "manifest.json"
    try:
        manifest = json.loads(path.read_text())
    except (OSError, ValueError):
        return
    for s in manifest.get("sessions", []):
        if s.get("started_at") == session["started_at"] and s.get("status") == "running":
            done = [v for v in summary.values() if "solved_strict" in v]
            s.update(finished_at=_now(), status=status, failures=failures,
                     attempts_graded=len(done), solved=sum(bool(v["solved_strict"]) for v in done),
                     cost_usd=round(sum(v.get("cost_usd") or 0 for v in done), 6),
                     infrastructure_failures=sum(1 for v in done if v.get("infrastructure_failure")))
    path.write_text(json.dumps(manifest, indent=1) + "\n")
