"""Build the Meridian Gauge console: one self-contained page from the pipeline's own files.

    python -m ui.build_console config.yaml                         # the config's run_dir
    python -m ui.build_console config.yaml --runs runs/run-01 runs/gpt20-4tasks
    python -m ui.build_console config.yaml --out runs/run-01/report/console.html

Reads only what the pipeline already wrote, so it costs nothing and needs no gateway:
  - tasks/<repo>/<id>/task.json            the tasks
  - task_builder/candidates.jsonl          each task's title, date and files (the commit finder)
  - <run>/tasks/<task>/answer_key.json     hidden and keep-passing test counts, usable or not
  - <run>/tasks/<task>/attempts/<model>/   attempt.json, result.json, patch.diff
  - config.yaml                            models (host, prices, temperature) and budgets

With several run folders, a later folder's attempt replaces an earlier one for the same task and
model. The page replays the recorded attempts; it never calls a model.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = Path(__file__).resolve().parent / "console.tpl.html"


def _json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


INFRA_LABEL = "infrastructure: needs a re-run"


def category(result: dict, patch_empty: bool) -> str:
    """Why an attempt failed, from what grading recorded (the same words in every view)."""
    if result.get("solved_strict"):
        return "solved"
    if patch_empty:
        return "made no code changes"
    if result.get("runtime_errors"):
        return "broke the code (tests could not load)"
    if result.get("existing_tests_broken"):
        return "broke existing behaviour"
    if result.get("solved_wording_ignored"):
        return "only an error message's wording differed"
    return "incomplete or incorrect fix"


def cell(folder: Path) -> dict | None:
    """One attempt as the console draws it."""
    attempt = _json(folder / "attempt.json")
    result = _json(folder / "result.json")
    if attempt is None and result is None:
        return None
    attempt = attempt or {}
    base = {"usd": round(float(attempt.get("cost_usd") or 0), 6),
            "sec": round(float(attempt.get("minutes") or 0) * 60),
            "ti": int(attempt.get("tokens_in") or 0), "to": int(attempt.get("tokens_out") or 0),
            "end": attempt.get("ended") or "unknown", "steps": int(attempt.get("steps") or 0)}
    if result is None:  # the agent ran but grading did not finish (an outage or a crash)
        return {"s": "unscored", **base}
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from orchestrator.infra import infrastructure_failure
    if infrastructure_failure(folder):  # lost to the host, not the model: not counted, re-run
        return {"s": "unscored", "c": INFRA_LABEL, **base}
    hidden = result.get("hidden_tests") or {}
    patch = folder / "patch.diff"
    empty = (not patch.exists()) or not patch.read_text(encoding="utf-8", errors="replace").strip()
    return {"s": "passed" if result.get("solved_strict") else "failed",
            "k": f"{hidden.get('passed', 0)}/{hidden.get('total', '?')}",
            "c": category(result, empty), **base}


def host_name(base_url: str) -> str:
    host = urlparse(base_url or "").hostname or ""
    if host in ("127.0.0.1", "localhost", "::1"):
        return "this machine"
    if "deepinfra" in host:
        return "DeepInfra"
    if "huggingface" in host:
        return "Hugging Face"
    parts = host.split(".")
    return parts[-2].capitalize() if len(parts) >= 2 else (host or "unknown")


def model_meta(name: str, cfg: dict, proxy: bool) -> dict:
    m = (cfg.get("models") or {}).get(name) or {}
    local = host_name(m.get("base_url", "")) == "this machine"
    price = [float(m.get("price_in_per_m", 0)), float(m.get("price_out_per_m", 0))]
    free = price == [0.0, 0.0]
    group = "self" if (local or free or name == "scripted") else "api"
    where = "Free stand-in (no real model)" if name == "scripted" else host_name(m.get("base_url", ""))
    if proxy and name != "scripted":
        where += " via LiteLLM"
    return {"key": name, "short": name if len(name) <= 12 else name[:11] + "…",
            "id": m.get("model", name), "group": group, "where": where,
            "price": None if free else price,
            # cached-input price, when the host gives one (None: all input at the input price)
            "cached": None if free or m.get("price_cached_per_m") is None else float(m["price_cached_per_m"]),
            "sampling": f"T {m['temperature']}" if m.get("temperature") is not None else "host default"}


FALLBACK_TOKENS = {"in": 700_000, "out": 15_000}  # a typical gpt-oss-20b attempt in the first real run


def token_guess(cfg: dict) -> dict:
    """Average tokens per paid attempt over every run folder, to estimate the cost of models and
    tasks that have no result yet: over all paid models ("in", "out", "attempts"), and per model
    ("models"), with the share of input the host served from its cache and the step limit those
    attempts ran under, so the console can scale the guess to the steps picked. Falls back to a
    typical attempt when there is none."""
    paid = {n for n, m in (cfg.get("models") or {}).items()
            if float(m.get("price_in_per_m", 0) or 0) or float(m.get("price_out_per_m", 0) or 0)}
    tin = tout = n = 0
    per: dict[str, dict] = {}
    for path in (ROOT / "runs").glob("*/tasks/*/attempts/*/attempt.json"):
        model = path.parent.name
        if model not in paid:
            continue
        a = _json(path) or {}
        if not a.get("tokens_in"):
            continue
        tin += int(a["tokens_in"]); tout += int(a.get("tokens_out") or 0); n += 1
        d = _json(path.parent / "details.json") or {}
        steps = ((d.get("limits") or {}).get("max_steps")) or 50
        m = per.setdefault(model, {"in": 0, "out": 0, "cached": 0, "steps": 0, "attempts": 0})
        m["in"] += int(a["tokens_in"]); m["out"] += int(a.get("tokens_out") or 0)
        m["cached"] += int(d.get("tokens_cached") or 0); m["steps"] += int(steps); m["attempts"] += 1
    if not n:
        return {**FALLBACK_TOKENS, "attempts": 0, "models": {}}
    models = {k: {"in": v["in"] // v["attempts"], "out": v["out"] // v["attempts"],
                  "cachedShare": round(v["cached"] / v["in"], 3) if v["in"] else 0,
                  "steps": round(v["steps"] / v["attempts"]), "attempts": v["attempts"]}
              for k, v in per.items()}
    return {"in": tin // n, "out": tout // n, "attempts": n, "models": models}


def build_data(cfg: dict, run_dirs: list[Path], all_models: bool = False) -> dict:
    """The console's data. all_models: list every model in config.yaml (the live console, where
    models can be picked before they have results), not only those with results."""
    from mcp_servers.indicators import for_attempt

    repo_path = Path(cfg.get("repo_path", "../xarray"))
    repo = repo_path.name
    task_root = ROOT / "tasks" / repo
    candidates = {}
    cand_path = ROOT / "task_builder" / "candidates.jsonl"
    if cand_path.exists():
        for line in cand_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                candidates[row["commit"]] = row

    # attempts and answer keys, later run folders winning
    cells: dict[str, dict[str, dict]] = {}
    keys: dict[str, dict] = {}
    for run in run_dirs:
        for tdir in sorted((run / "tasks").glob(f"{repo}-*")):
            tid = tdir.name.split("-", 1)[1]
            key = _json(tdir / "answer_key.json")
            if key:
                keys[tid] = key
            for mdir in sorted((tdir / "attempts").glob("*")):
                c = cell(mdir)
                if c:
                    ind = for_attempt(mdir, task_root / tid / "task.json", repo_path) if c["s"] != "unscored" else None
                    if ind:  # quality and performance indicators (not scored)
                        c["q"] = {"lines": ind.get("lines_changed"), "size": ind.get("size_vs_fix"),
                                  "unrel": len(ind["unrelated_files"]) if ind.get("unrelated_files") is not None else None,
                                  "tests": bool(ind.get("edited_tests")), "cx": ind.get("complexity_added"),
                                  "cxfix": ind.get("complexity_vs_fix"), "lint": ind.get("new_lint_issues"),
                                  "time": ind.get("test_time_vs_fix")}
                    cells.setdefault(mdir.name, {})[tid] = c

    tasks, excluded = [], []
    for tj in sorted(task_root.glob("*/task.json")):
        t = _json(tj) or {}
        tid = tj.parent.name
        cand = candidates.get(t.get("commit", ""), {})
        title = cand.get("title") or ((tj.parent / "task.md").read_text(encoding="utf-8").strip().splitlines() or [tid])[0].lstrip("#- ").strip()
        key = keys.get(tid) or {}
        tests = set(t.get("test_files") or cand.get("test_files") or [])
        files = [f for f in (cand.get("files") or []) if f not in tests and not f.startswith("doc/")]
        tasks.append({"id": tid, "title": title[:110], "date": cand.get("date", ""),
                      "f2p": len(key.get("hidden_tests") or t.get("hidden_tests") or []),
                      "p2p": len(key.get("keep_passing") or []), "files": len(files),
                      "keyed": bool(key), "usable": key.get("usable", True) if key else None})
        if key and not key.get("usable", True):
            excluded.append([tid, "; ".join(key.get("problems") or ["answer key not usable"])])

    proxy = bool((cfg.get("proxy") or {}).get("base_url"))
    names = list(cfg.get("run_models") or [])
    if all_models:
        names += [n for n in (cfg.get("models") or {}) if n not in names]
    names += [n for n in cells if n not in names]
    if not all_models:
        names = [n for n in names if n in cells] or names  # only models with results, if any
    models = [model_meta(n, cfg, proxy) for n in names]
    for i, m in enumerate(models):
        m["color"] = f"--s{i % 8 + 1}"

    b = cfg.get("budgets") or {}
    sandbox = cfg.get("sandbox") or {}
    funnel = {"candidates": len(candidates), "tasks": len(tasks),
              "keyed": sum(1 for t in tasks if t["usable"]),
              "attempted": len({t for per in cells.values() for t in per})}
    return {
        "repo": {"name": cfg.get("github_repo", repo), "local": repo, "image": sandbox.get("image", "gauge-xarray"),
                 "network": sandbox.get("network", "none"), "memory": sandbox.get("memory", ""),
                 "cpus": sandbox.get("cpus", ""), "gateway": "LiteLLM proxy" if proxy else "direct to the host",
                 "runs": [str(r) for r in run_dirs]},
        "funnel": funnel, "excluded": excluded, "tasks": tasks, "models": models, "cells": cells,
        "runModels": [m for m in (cfg.get("run_models") or []) if m in (cfg.get("models") or {})],
        "tokenGuess": token_guess(cfg),
        "limits": {"steps": int(b.get("max_steps", 50)), "minutes": float(b.get("max_minutes", 60)),
                   "cap": float(b.get("max_cost_usd", 2.0)), "cmd": int(b.get("command_timeout_seconds", 180))},
        "run": run_dirs[-1].name if run_dirs else Path(cfg.get("run_dir", "runs/run-01")).name,
    }


def render(data: dict) -> str:
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", blob)


def build(cfg: dict, run_dirs: list[Path], out: Path) -> dict:
    data = build_data(cfg, run_dirs)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(data), encoding="utf-8")
    return {"console_html": str(out), "tasks": len(data["tasks"]), "models": len(data["models"]),
            "attempts": sum(len(v) for v in data["cells"].values())}


def main(argv: list[str] | None = None) -> int:
    import yaml

    p = argparse.ArgumentParser(prog="python -m ui.build_console", description=__doc__.splitlines()[0])
    p.add_argument("config", nargs="?", default="config.yaml")
    p.add_argument("--runs", nargs="+", help="run folders (default: the config's run_dir)")
    p.add_argument("--out", help="where to write it (default: ui/console.html)")
    a = p.parse_args(argv)
    cfg = yaml.safe_load(Path(a.config).read_text(encoding="utf-8")) or {}
    runs = [Path(r) for r in (a.runs or [cfg.get("run_dir", "runs/run-01")])]
    missing = [str(r) for r in runs if not r.exists()]
    if missing:
        p.error(f"no such run folder: {', '.join(missing)}")
    info = build(cfg, runs, Path(a.out) if a.out else Path(__file__).resolve().parent / "console.html")
    print(f"wrote {info['console_html']}: {info['tasks']} tasks, {info['models']} models, "
          f"{info['attempts']} attempts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
