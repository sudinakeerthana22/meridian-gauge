"""What is stored about each attempt for reporting: per-call and per-tool records, details.json,
the full export, and the run manifest."""
import json
from pathlib import Path

from coding_agent import Limits, run_attempt
from gateway.types import ModelReply
from tests.test_coding_agent import FakeSandbox, ScriptedModel, call, reply


def test_attempt_records_every_call_and_tool_run():
    r2 = reply(call("finish", 2, summary="fixed it"), tin=300, tout=20, cost=0.002)
    r2.tokens_cached, r2.tokens_reasoning, r2.finish_reason = 200, 15, "tool_calls"
    model = ScriptedModel(reply(call("run", 1, command="python -m pytest -q x"), cost=0.001), r2)
    res = run_attempt("t", FakeSandbox(exit_code=1, run_output="1 failed"), model, Limits())
    assert [c["step"] for c in res.calls] == [1, 2]
    assert res.calls[1]["tokens_cached"] == 200 and res.calls[1]["finish_reason"] == "tool_calls"
    assert res.calls[0]["tools"] == ["run"]
    (use,) = res.tool_uses
    assert use["tool"] == "run" and use["runs_tests"] and use["exit_code"] == 1 and use["error"]
    d = res.details()
    assert d["tokens_cached"] == 200 and d["tokens_reasoning"] == 15
    assert d["tool_counts"] == {"run": 1} and d["test_runs"] == 1 and d["tool_errors"] == 1
    assert d["finish_summary"] == "fixed it" and d["started_at"] and d["finished_at"]
    json.dumps(d)  # stored as JSON


def test_failed_model_call_is_recorded():
    res = run_attempt("t", FakeSandbox(), ScriptedModel(RuntimeError("host down")), Limits())
    assert res.ended == "error"
    assert res.calls == [{"step": 1, "time": res.calls[0]["time"], "ok": False,
                          "error": "RuntimeError: host down"}]


def test_model_reply_defaults_keep_old_callers_working():
    r = ModelReply(message={"role": "assistant", "content": ""})
    assert (r.tokens_cached, r.tokens_reasoning, r.finish_reason) == (0, 0, "")


def test_full_export_merges_every_file(tmp_path):
    from mcp_servers.report import flat_row, full_records
    a = tmp_path / "tasks" / "xarray-abc" / "attempts" / "m1"
    a.mkdir(parents=True)
    (a / "result.json").write_text(json.dumps({"solved_strict": True, "hidden_tests": {"passed": 1, "total": 1}}))
    (a / "attempt.json").write_text(json.dumps({"steps": 3, "cost_usd": 0.01}))
    (a / "details.json").write_text(json.dumps({"tokens_cached": 5, "tool_counts": {"run": 2}}))
    (a / "calls.jsonl").write_text('{"step": 1}\n{"step": 2}\n')
    (a / "patch.diff").write_text("--- a/x.py\n+++ b/x.py\n-a\n+b\n")
    (rec,) = full_records(tmp_path)
    assert rec["details"]["tokens_cached"] == 5 and len(rec["calls"]) == 2 and rec["patch_lines"] == 2
    row = flat_row(rec)
    assert row["result.hidden_tests.passed"] == 1 and row["details.tool_counts.run"] == 2
    assert row["calls.count"] == 2 and row["attempt.steps"] == 3


def test_manifest_sessions(tmp_path):
    from orchestrator.manifest import end_session, start_session

    class S:
        image = ""
    t = tmp_path / "tasks" / "xarray" / "abc"
    t.mkdir(parents=True)
    (t / "task.json").write_text(json.dumps({"commit": "c", "parent": "p", "hidden_tests": ["a", "b"]}))
    cfg = {"models": {"m1": {"model": "x/y", "api_key_env": "KEY", "price_in_per_m": 1}},
           "budgets": {"max_steps": 5}, "repo_path": str(tmp_path / "none")}
    run = tmp_path / "run"
    run.mkdir()
    s = start_session(run, cfg, "c.yaml", [t], ["m1"], S(), "in process")
    end_session(run, s, "finished", {"x / m1": {"solved_strict": True, "cost_usd": 0.5}})
    m = json.loads((run / "manifest.json").read_text())
    (sess,) = m["sessions"]
    assert sess["status"] == "finished" and sess["solved"] == 1 and sess["cost_usd"] == 0.5
    assert sess["tasks"][0] == {"task_id": "abc", "repo": "xarray", "commit": "c", "parent": "p",
                                "hidden_tests": 2}
    assert "api_key_env" not in sess["models"]["m1"]  # never anything about keys
    assert sess["environment"]["python"]


def test_thinking_is_saved_per_step_and_kept_out_of_the_conversation():
    r1 = reply(call("run", 1, command="ls"), tout=600)
    r1.reasoning_text, r1.tokens_reasoning, r1.reasoning_estimated = "list the files first", 550, True
    r2 = reply(call("finish", 2, summary="done"))
    model = ScriptedModel(r1, r2)
    res = run_attempt("t", FakeSandbox(), model, Limits())
    assert res.reasoning == [{"step": 1, "text": "list the files first"}]
    assert all("list the files" not in json.dumps(m) for m in res.messages)   # never sent back
    d = res.details()
    assert d["tokens_reasoning"] == 550 and d["reasoning_estimated"] and d["reasoning_steps_with_text"] == 1
    assert res.calls[0]["reasoning_estimated"] is True
