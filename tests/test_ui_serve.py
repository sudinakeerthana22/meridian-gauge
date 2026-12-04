"""The console server: what a request may start, and what it writes. No pipeline is run."""
import pytest
import yaml

import subprocess

from ui import serve

REAL_POPEN = subprocess.Popen  # the runner fixture fakes subprocess.Popen


class FakeProc:
    pid = 4242
    returncode = None

    def poll(self):
        return self.returncode


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "ROOT", tmp_path)
    monkeypatch.setattr(serve, "build_data", lambda cfg, runs, all_models=False: {
        "tasks": [{"id": "aaa111"}, {"id": "bbb222"}],
        "models": [{"key": "scripted"}, {"key": "gpt-oss-20b"}],
        "cells": {}})
    started = []

    def popen(cmd, **kw):
        started.append((cmd, kw))
        return FakeProc()

    monkeypatch.setattr(serve.subprocess, "Popen", popen)
    r = serve.Runner({"run_dir": "runs/old", "budgets": {"max_steps": 50}}, tmp_path / "config.yaml")
    r.started_calls = started
    return r


@pytest.mark.parametrize("req, msg", [
    ({"run": "../etc", "tasks": ["aaa111"], "models": ["scripted"]}, "run name"),
    ({"run": "", "tasks": ["aaa111"], "models": ["scripted"]}, "run name"),
    ({"run": "ok", "tasks": [], "models": ["scripted"]}, "at least one"),
    ({"run": "ok", "tasks": ["aaa111", "zzz999"], "models": ["scripted"]}, "unknown"),
    ({"run": "ok", "tasks": ["aaa111"], "models": ["scripted", "rm -rf"]}, "unknown"),
])
def test_bad_requests_start_nothing(runner, req, msg):
    with pytest.raises(ValueError, match=msg):
        runner.start(req)
    assert runner.started_calls == []


def test_free_run_writes_its_own_config_and_stays_free(runner, tmp_path):
    out = runner.start({"run": "ui-1", "tasks": ["aaa111"], "models": ["scripted"],
                        "steps": 20, "minutes": 5, "cap": 0.5})
    assert out["free"] is True
    cmd, kw = runner.started_calls[0]
    cfg_path = tmp_path / "runs" / "ui-1" / "config.ui.yaml"
    assert cmd[1:4] == ["-m", "pipeline", str(cfg_path)]
    assert cmd[cmd.index("--tasks") + 1] == "aaa111"
    assert "--skip-task-builder" in cmd
    assert cmd[-2:] == ["--agent-model", "scripted"]
    assert kw["start_new_session"] is True
    cfg = yaml.safe_load(cfg_path.read_text())
    assert cfg["run_dir"] == "runs/ui-1"
    assert cfg["budgets"] == {"max_steps": 20, "max_minutes": 5.0, "max_cost_usd": 0.5}
    assert runner.cfg["budgets"] == {"max_steps": 50}  # the server's own config is untouched


def test_paid_model_uses_the_configured_agent_models(runner):
    assert runner.start({"run": "ui-2", "tasks": ["aaa111", "bbb222"],
                         "models": ["scripted", "gpt-oss-20b"]})["free"] is False
    assert "--agent-model" not in runner.started_calls[0][0]


def test_one_run_at_a_time(runner):
    runner.start({"run": "ui-3", "tasks": ["aaa111"], "models": ["scripted"]})
    with pytest.raises(ValueError, match="already going"):
        runner.start({"run": "ui-4", "tasks": ["aaa111"], "models": ["scripted"]})


def test_status_reads_the_attempt_in_progress(runner, tmp_path):
    runner.start({"run": "ui-5", "tasks": ["aaa111"], "models": ["scripted"]})
    (tmp_path / "runs" / "ui-5" / "ui_run.log").write_text(
        "xarray-aaa111: building the answer key\nxarray-aaa111 / scripted: running\n")
    st = runner.status("ui-5")
    assert st["running"] is True
    assert st["current"] == {"task": "aaa111", "model": "scripted", "steps": 0, "cost": 0.0, "last_call": None}
    with pytest.raises(ValueError):
        runner.status("../x")


def test_stop_without_a_run(runner):
    assert runner.stop() == {"stopped": False}


def test_cost_estimate_uses_earlier_paid_attempts(tmp_path, monkeypatch):
    import json
    from ui import build_console
    monkeypatch.setattr(build_console, "ROOT", tmp_path)
    cfg = {"models": {"paid": {"price_in_per_m": 1, "price_out_per_m": 2}, "scripted": {}}}
    assert build_console.token_guess(cfg) == {**build_console.FALLBACK_TOKENS, "attempts": 0, "models": {}}
    for i, (model, tin) in enumerate([("paid", 100), ("paid", 300), ("scripted", 9999)]):
        a = tmp_path / "runs" / f"r{i}" / "tasks" / "x" / "attempts" / model
        a.mkdir(parents=True)
        (a / "attempt.json").write_text(json.dumps({"tokens_in": tin, "tokens_out": 10}))
        (a / "details.json").write_text(json.dumps({"tokens_cached": tin // 2, "limits": {"max_steps": 40 + 40 * i}}))
    assert build_console.token_guess(cfg) == {
        "in": 200, "out": 10, "attempts": 2,
        "models": {"paid": {"in": 200, "out": 10, "cachedShare": 0.5, "steps": 60, "attempts": 2}}}


def test_shutting_the_console_down_stops_the_run_and_waits_for_cleanup(runner, monkeypatch):
    done = []
    monkeypatch.setattr(serve, "_finish_stop", lambda proc, cfg: (proc.wait(), done.append(proc.returncode)))
    proc = REAL_POPEN(["sleep", "60"], start_new_session=True)   # stands in for the pipeline
    runner.proc, runner.run = proc, "ui-x"
    assert runner.stop(wait=True) == {"stopped": True}
    assert done and proc.poll() is not None                    # interrupted, and cleanup ran before returning


def test_closing_the_window_stops_a_run(tmp_path):
    """SIGHUP (the Terminal window closing) and SIGTERM shut the console down like Ctrl+C."""
    import subprocess as sp, sys, time, yaml
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    cfg = tmp_path / "c.yaml"
    cfg.write_text(yaml.safe_dump({"run_dir": str(tmp_path / "run"), "repo_path": str(tmp_path / "none")}))
    for sig in ("HUP", "TERM"):
        p = sp.Popen([sys.executable, "-m", "ui.serve", str(cfg), "--port", "0"], cwd=root,
                     stdout=sp.PIPE, stderr=sp.STDOUT, text=True)
        time.sleep(1.5)
        p.send_signal(getattr(__import__("signal"), "SIG" + sig))
        assert p.wait(timeout=10) == 0, p.stdout.read()


def test_live_progress_counts_the_running_attempts_calls(tmp_path):
    import json
    log = tmp_path / "gateway_calls.jsonl"
    rows = [{"model_requested": "m", "attempt": "xarray-a / m", "cost_usd": 0.001, "time": "t1"},
            {"model_requested": "m", "attempt": "xarray-a / m", "cost_usd": 0.002, "time": "t2"},
            {"model_requested": "m", "attempt": "xarray-b / m", "cost_usd": 0.5, "time": "t3"},
            {"type": "mcp_tool", "attempt": "xarray-a / m"}]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json xarray-a / m\n")
    assert serve.live_progress(log, "xarray-a / m") == {"steps": 2, "cost": 0.003, "last_call": "t2"}
    assert serve.live_progress(tmp_path / "none.jsonl", "x") == {"steps": 0, "cost": 0.0, "last_call": None}


def test_report_files_can_be_downloaded_and_nothing_else(tmp_path):
    import socket, threading, urllib.request, urllib.error
    from http.server import ThreadingHTTPServer
    rep = tmp_path / "runs" / "r1" / "report"
    (rep / "offline").mkdir(parents=True)
    (rep / "report.md").write_text("# hello\n")
    (rep / "attempts_full.csv").write_text("a,b\n1,2\n")
    (tmp_path / "secret.txt").write_text("no")
    old = serve.ROOT
    serve.ROOT = tmp_path
    try:
        runner = serve.Runner({"run_dir": "runs/r1"}, tmp_path / "c.yaml")
        server = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(runner, lambda: "page"))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        r = urllib.request.urlopen(base + "/api/report?run=r1&file=full")
        assert r.read() == b"a,b\n1,2\n" and 'filename="r1-attempts_full.csv"' in r.headers["Content-Disposition"]
        for bad in ("run=r1&file=../../secret.txt", "run=../x&file=full", "run=r1&file=md", "run=r1&file=nope"):
            try:
                urllib.request.urlopen(base + "/api/report?" + bad)
                raise AssertionError(bad)
            except urllib.error.HTTPError as e:
                assert e.code == 400
        try:
            urllib.request.urlopen(base + "/api/report?run=r1&file=html")
        except urllib.error.HTTPError as e:
            assert e.code == 404                      # not written yet
        st = runner.status("r1")
        assert st["report_files"] == ["full"]
        server.shutdown()
    finally:
        serve.ROOT = old


def test_the_live_console_shows_every_run_with_results(tmp_path):
    import os, time
    for name, has in (("old", True), ("empty", False), ("new", True)):
        d = tmp_path / name / "tasks" / "x" / "attempts" / "m"
        d.mkdir(parents=True)
        if has:
            (d / "result.json").write_text("{}")
            time.sleep(0.01)
    os.utime(tmp_path / "old" / "tasks/x/attempts/m/result.json", (1, 1))
    assert [p.name for p in serve.result_folders(tmp_path)] == ["old", "new"]   # oldest first, empty skipped
    assert serve.result_folders(tmp_path / "missing") == []


def test_live_progress_counts_only_the_current_try(tmp_path):
    import json
    log = tmp_path / "gateway_calls.jsonl"
    lines = [{"type": "attempt_start", "attempt": "xarray-a / m", "time": "t0"},
             {"model_requested": "m", "attempt": "xarray-a / m", "cost_usd": 5.0, "time": "t1"},
             {"type": "attempt_start", "attempt": "xarray-a / m", "time": "t2"},    # tried again
             {"model_requested": "m", "attempt": "xarray-a / m", "cost_usd": 0.25, "time": "t3"},
             {"type": "attempt_start", "attempt": "xarray-b / m", "time": "t4"}]
    log.write_text("".join(json.dumps(x) + "\n" for x in lines))
    assert serve.live_progress(log, "xarray-a / m") == {"steps": 1, "cost": 0.25, "last_call": "t3"}
