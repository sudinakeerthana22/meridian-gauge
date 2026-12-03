"""The live console: run the pipeline from the browser and watch it.

    python -m ui.serve config.yaml              # http://localhost:8765
    python -m ui.serve config.yaml --port 9000

Needs what a pipeline run needs: Docker, and the gateway running in another window
(scripts/1_gateway.sh), with LITELLM_MASTER_KEY set in this window too.

The console works as before, but "Start run" starts a real run: python -m pipeline with the tasks,
models and limits picked in the page, writing to runs/<run name>. The page polls this server and
draws each attempt as it finishes; the Report step uses that run's results. Stop sends Ctrl+C, so
the sandbox is cleaned up as usual. One run at a time. Listens on 127.0.0.1 only.

API (JSON): GET /api/status?run=NAME   POST /api/run   POST /api/stop
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .build_console import build_data, render

ROOT = Path(__file__).resolve().parent.parent
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Report files the console offers for download: key -> (path under <run>/report/, type, label)
REPORT_FILES = {
    "html": ("report.html", "text/html", "Report (HTML)"),
    "full": ("attempts_full.csv", "text/csv", "Data (CSV)"),
}
RUNNING = re.compile(r"^(\S+) / (\S+): running\s*$")


def _ctrl_c_on() -> None:
    """A server started in the background ignores Ctrl+C, and its children would too; turn it
    back on in the pipeline so Stop works."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def _finish_stop(proc: subprocess.Popen, cfg_path: Path) -> None:
    """Give the pipeline 30 s to stop by itself, then end it. Either way, remove any sandbox
    still running: the answer-key and grading containers belong to the MCP server, not to the
    pipeline, so stopping the pipeline does not end them."""
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
    subprocess.run([sys.executable, "-m", "sandbox", "--config", str(cfg_path), "cleanup"],
                   cwd=ROOT, capture_output=True, timeout=300)


class Runner:
    """At most one pipeline process, with its log in runs/<name>/ui_run.log."""

    def __init__(self, cfg: dict, cfg_path: Path):
        self.cfg, self.cfg_path = cfg, cfg_path
        self.proc: subprocess.Popen | None = None
        self.run: str | None = None
        self.started = 0.0
        self.lock = threading.Lock()

    def run_dir(self, name: str) -> Path:
        return ROOT / "runs" / name

    def start(self, req: dict) -> dict:
        import yaml

        with self.lock:
            if self.proc and self.proc.poll() is None:
                raise ValueError(f"a run is already going: {self.run}")
            name = str(req.get("run") or "")
            if not NAME.match(name):
                raise ValueError("run name: letters, digits, . _ - only (max 64)")
            data = build_data(self.cfg, [], all_models=True)
            known_tasks = {t["id"] for t in data["tasks"]}
            known_models = {m["key"] for m in data["models"]}
            tasks = [t for t in req.get("tasks") or [] if t in known_tasks]
            models = [m for m in req.get("models") or [] if m in known_models]
            if not tasks or not models:
                raise ValueError("pick at least one task and one model")
            if len(tasks) != len(req.get("tasks") or []) or len(models) != len(req.get("models") or []):
                raise ValueError("unknown task or model in the request")

            cfg = json.loads(json.dumps(self.cfg))
            out = self.run_dir(name)
            out.mkdir(parents=True, exist_ok=True)
            cfg["run_dir"] = str(out.relative_to(ROOT))
            budgets = cfg.setdefault("budgets", {})
            for key, field, cast in (("steps", "max_steps", int), ("minutes", "max_minutes", float),
                                     ("cap", "max_cost_usd", float)):
                if req.get(key) is not None:
                    budgets[field] = cast(req[key])
            run_cfg = out / "config.ui.yaml"
            run_cfg.write_text(yaml.safe_dump(cfg, sort_keys=False))

            free = all(m == "scripted" for m in models)
            cmd = [sys.executable, "-m", "pipeline", str(run_cfg), "--tasks", *tasks, "--models", *models]
            if not req.get("task_builder"):
                cmd.append("--skip-task-builder")
            if free:
                cmd += ["--agent-model", "scripted"]  # keep a free run free end to end
            log = open(out / "ui_run.log", "w", encoding="utf-8")
            log.write("$ " + " ".join(cmd[1:]) + "\n")
            log.flush()
            self.proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                         env={**os.environ, "PYTHONUNBUFFERED": "1"},
                                         start_new_session=True, preexec_fn=_ctrl_c_on)
            self.run, self.started = name, time.time()
            self.selection = {"tasks": tasks, "models": models}  # so a reloaded page can rejoin the run
            return {"run": name, "pid": self.proc.pid, "free": free}

    def stop(self, wait: bool = False) -> dict:
        """Stop the run like Ctrl+C, then remove every sandbox. wait: block until that is done
        (when the console itself is shutting down, so nothing is left running behind it)."""
        with self.lock:
            if not self.proc or self.proc.poll() is not None:
                return {"stopped": False}
            proc, cfg_path = self.proc, self.run_dir(self.run) / "config.ui.yaml"
            os.killpg(proc.pid, signal.SIGINT)  # like Ctrl+C: the orchestrator stops after cleaning up
        finisher = threading.Thread(target=_finish_stop, args=(proc, cfg_path), daemon=True)
        finisher.start()
        if wait:
            finisher.join()
        return {"stopped": True}

    def status(self, name: str) -> dict:
        if not NAME.match(name or ""):
            raise ValueError("bad run name")
        out = self.run_dir(name)
        mine = name == self.run and self.proc is not None
        running = bool(mine and self.proc.poll() is None)
        log_path = out / "ui_run.log"
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines() if log_path.exists() else []
        current = None
        if running:
            for line in reversed(lines):
                m = RUNNING.match(line.strip())
                if m:
                    current = {"task": m.group(1).split("-", 1)[-1], "model": m.group(2),
                               **live_progress(out / "gateway_calls.jsonl", f"{m.group(1)} / {m.group(2)}")}
                    break
        report = out / "report"
        files = [k for k, (rel, _, _) in REPORT_FILES.items() if (report / rel).is_file()]
        return {"run": name, "running": running, "current": current, "report_files": files,
                "selection": getattr(self, "selection", None) if mine else None,
                "exit": (self.proc.returncode if mine and not running else None),
                "seconds": round(time.time() - self.started) if mine else None,
                "log": lines[-60:],
                "data": build_data(self.cfg, [out] if out.exists() else [], all_models=True)}


def live_progress(log: Path, attempt: str) -> dict:
    """Steps and cost so far of the attempt that is running, from the gateway's call log (the
    attempt's own files are only written when it ends)."""
    steps, cost, last = 0, 0.0, None
    try:
        with open(log, encoding="utf-8") as fh:
            for line in fh:
                if attempt not in line:
                    continue
                try:
                    x = json.loads(line)
                except ValueError:
                    continue
                if x.get("type") == "attempt_start" and x.get("attempt") == attempt:
                    steps, cost, last = 0, 0.0, None   # a new try: count from here
                    continue
                if x.get("attempt") == attempt and "model_requested" in x:
                    steps += 1
                    cost += x.get("cost_usd") or 0
                    last = x.get("time")
    except OSError:
        pass
    return {"steps": steps, "cost": round(cost, 6), "last_call": last}


def result_folders(root: Path) -> list[Path]:
    """Run folders that hold at least one graded attempt, oldest first."""
    found = []
    for run in root.glob("*/") if root.exists() else []:
        results = list(run.glob("tasks/*/attempts/*/result.json"))
        if results:
            found.append((max(r.stat().st_mtime for r in results), run))
    return [run for _, run in sorted(found)]


def make_handler(runner: Runner, page: callable):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body, kind: str = "application/json") -> None:
            raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            url = urlparse(self.path)
            try:
                if url.path in ("/", "/index.html"):
                    return self._send(200, page(), "text/html")
                if url.path == "/api/report":  # download one of the run's report files
                    q = parse_qs(url.query)
                    name, key = (q.get("run") or [""])[0], (q.get("file") or [""])[0]
                    if not NAME.match(name) or key not in REPORT_FILES:
                        raise ValueError("bad run name or file")
                    rel, kind, _ = REPORT_FILES[key]
                    path = runner.run_dir(name) / "report" / rel
                    if not path.is_file():
                        return self._send(404, {"error": f"{rel} is not written yet"})
                    raw = path.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", kind + "; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    filename = f"{name}-{rel.replace('/', '-')}"
                    self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if url.path == "/api/status":
                    name = (parse_qs(url.query).get("run") or [runner.run or ""])[0]
                    return self._send(200, runner.status(name))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            # same-origin only: a page on another site cannot start runs here
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
                return self._send(403, {"error": "forbidden"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self.path == "/api/run":
                    return self._send(200, runner.start(body))
                if self.path == "/api/stop":
                    return self._send(200, runner.stop())
            except (ValueError, OSError) as e:
                return self._send(400, {"error": str(e)})
            self._send(404, {"error": "not found"})

    return Handler


def main(argv: list[str] | None = None) -> int:
    import yaml

    p = argparse.ArgumentParser(prog="python -m ui.serve", description=__doc__.splitlines()[0])
    p.add_argument("config", nargs="?", default="config.yaml")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--runs", nargs="+", help="run folders to show (default: every run folder with results)")
    a = p.parse_args(argv)
    cfg_path = Path(a.config).resolve()
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    runner = Runner(cfg, cfg_path)
    fixed = [Path(r) for r in a.runs] if a.runs else None

    def page() -> str:
        # Every run folder with graded attempts, oldest first so a later result for the same task and
        # model wins; looked up on each page load, so runs finished since show after a refresh.
        runs = fixed or result_folders(ROOT / "runs")
        data = build_data(cfg, [r for r in runs if r.exists()], all_models=True)
        data["live"] = True
        return render(data)

    server = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(runner, page))
    print(f"Meridian Gauge console: http://localhost:{a.port}  (Ctrl+C to stop)", flush=True)
    def shut_down(signum, frame):  # closing the window (SIGHUP) or a plain kill (SIGTERM): like Ctrl+C
        raise KeyboardInterrupt

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, shut_down)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # let the cleanup below finish
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        if runner.stop(wait=True)["stopped"]:
            print("Stopped the run and removed its sandboxes.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
