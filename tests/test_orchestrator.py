"""The orchestrator, with the sandbox and the agent replaced by stand-ins (no Docker, no model)."""
import json
from types import SimpleNamespace as NS

import pytest
import yaml

import coding_agent.loop
import orchestrator.__main__ as orch
import sandbox


@pytest.fixture
def setup(tmp_path, monkeypatch):
    calls = {"start": [], "stop": [], "agent": [], "key": []}
    cfg = yaml.safe_load(open(orch.ROOT / "config.example.yaml"))
    cfg["run_dir"] = str(tmp_path / "run")
    cfg.pop("proxy")          # no proxy: grading runs in this process
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv("DEEPINFRA_API_KEY", "FAKE")

    def fake_key(task, settings, out):
        calls["key"].append(task.task_id)
        out.mkdir(parents=True, exist_ok=True)
        (out / "answer_key.json").write_text(json.dumps({"hidden_tests": ["t"], "keep_passing": [], "usable": True,
                                                         "sandbox_env": sandbox.SANDBOX_ENV}))

    def fake_start(task, settings, tag):
        calls["start"].append((task.task_id, tag))
        return NS(name=f"c-{tag}", task=task)

    def fake_grade_patch(task, settings, key, patch, model, out_dir):
        calls.setdefault("graded", []).append((task.task_id, model, patch))
        r = {"task_id": task.full_id, "model": model, "hidden_tests": {"passed": 1, "total": 1, "failed": []},
             "existing_tests_broken": [], "runtime_errors": [], "solved_strict": True, "solved_wording_ignored": True}
        (out_dir / "result.json").write_text(json.dumps(r))
        return r

    def fake_agent(task_md, sb, client, limits, on_message=None):
        calls["agent"].append(client.model_name)
        if calls.get("interrupt_on") == client.model_name:
            raise KeyboardInterrupt
        on_message({"role": "user", "content": "x"})
        return coding_agent.loop.AttemptResult(ended="finished", steps=3, minutes=0.5, tokens_in=10,
                                               tokens_out=5, cost_usd=0.01, model_requested=client.model_name,
                                               model_served=client.model_name)

    monkeypatch.setattr(sandbox, "build_answer_key", fake_key)
    monkeypatch.setattr(sandbox, "start", fake_start)
    monkeypatch.setattr(sandbox, "stop", lambda att: calls["stop"].append(att.name))
    monkeypatch.setattr(sandbox, "grade_patch", fake_grade_patch)
    monkeypatch.setattr(sandbox, "save_patch", lambda att: f"patch from {att.name}")
    monkeypatch.setattr(sandbox, "running_containers", lambda: [])
    monkeypatch.setattr(coding_agent.loop, "run_attempt", fake_agent)
    return cfg_path, tmp_path / "run", calls


def test_one_task_one_model_leaves_every_expected_file(setup):
    cfg, run, calls = setup
    assert orch.main([str(cfg), "--tasks", "b3f5db3728", "--models", "gpt-oss-20b"]) == 0
    out = run / "tasks/xarray-b3f5db3728/attempts/gpt-oss-20b"
    for f in ("transcript.jsonl", "attempt.json", "patch.diff", "result.json"):
        assert (out / f).exists(), f
    att = json.loads((out / "attempt.json").read_text())
    assert att["task_id"] == "xarray-b3f5db3728" and att["host"] == "deepinfra"
    assert list(att) == list(json.load(open(orch.ROOT / "examples/attempt.json")))
    assert (run / "tasks/xarray-b3f5db3728/answer_key.json").exists()
    assert calls["start"] == [("b3f5db3728", "gpt-oss-20b")] and calls["stop"] == ["c-gpt-oss-20b"]
    # the agent's container is gone before grading, and grading gets the saved change
    assert calls["graded"] == [("b3f5db3728", "gpt-oss-20b", "patch from c-gpt-oss-20b")]


def test_a_rerun_skips_finished_pairs_and_reuses_the_answer_key(setup):
    cfg, run, calls = setup
    orch.main([str(cfg), "--tasks", "b3f5db3728", "--models", "gpt-oss-20b"])
    orch.main([str(cfg), "--tasks", "b3f5db3728", "--models", "gpt-oss-20b", "gemma-4-31b"])
    assert calls["agent"] == ["gpt-oss-20b", "gemma-4-31b"]
    assert calls["key"] == ["b3f5db3728"]
    summary = json.loads((run / "summary.json").read_text())
    assert set(summary) == {"xarray-b3f5db3728 / gpt-oss-20b", "xarray-b3f5db3728 / gemma-4-31b"}


def test_an_answer_key_from_an_older_sandbox_is_rebuilt_or_flagged(setup, capsys):
    cfg, run, calls = setup
    key = run / "tasks" / "xarray-b3f5db3728" / "answer_key.json"
    key.parent.mkdir(parents=True)
    key.write_text(json.dumps({"hidden_tests": ["t"], "keep_passing": [], "usable": True}))  # no sandbox_env
    orch.main([str(cfg), "--tasks", "b3f5db3728", "--models", "gpt-oss-20b"])
    assert calls["key"] == ["b3f5db3728"]                  # nothing graded against it: rebuilt
    data = json.loads(key.read_text()); data.pop("sandbox_env"); key.write_text(json.dumps(data))
    orch.main([str(cfg), "--tasks", "b3f5db3728", "--models", "gpt-oss-20b", "gemma-4-31b"])
    assert calls["key"] == ["b3f5db3728"]                  # attempts graded against it: kept, flagged
    assert "older sandbox; use a new run name" in capsys.readouterr().out


def test_ctrl_c_removes_the_sandbox_and_a_rerun_finishes_the_rest(setup):
    cfg, run, calls = setup
    calls["interrupt_on"] = "gemma-4-31b"
    assert orch.main([str(cfg), "--tasks", "b3f5db3728"]) == 130
    assert calls["stop"][-1] == "c-gemma-4-31b"           # removed even though interrupted
    calls["interrupt_on"] = None
    assert orch.main([str(cfg), "--tasks", "b3f5db3728"]) == 0
    assert calls["agent"] == ["gpt-oss-120b", "gemma-4-31b", "gemma-4-31b", "qwen3.8-27b", "qwen3.8-max",
                              "glm-5.3", "claude-opus-5-5"]


def test_all_ten_tasks_are_found_and_unknown_ones_are_named(setup):
    cfg, run, calls = setup
    folders = orch.task_folders({"repo_path": "../xarray"}, None)
    assert len(folders) == 10
    with pytest.raises(SystemExit, match="nope"):
        orch.task_folders({"repo_path": "../xarray"}, ["nope"])


def test_an_unknown_model_is_refused(setup):
    cfg, run, calls = setup
    with pytest.raises(SystemExit):
        orch.main([str(cfg), "--models", "gpt-5"])


def test_the_task_builders_task_md_is_used_when_it_exists(setup):
    cfg, run, calls = setup
    seen = []
    import coding_agent.loop as loop
    real = loop.run_attempt

    def spy(task_md, *a, **kw):
        seen.append(task_md)
        return real(task_md, *a, **kw)

    import pytest as _pytest
    mp = _pytest.MonkeyPatch()
    mp.setattr(loop, "run_attempt", spy)
    try:
        built = run / "tasks/xarray-b3f5db3728/task.md"
        built.parent.mkdir(parents=True, exist_ok=True)
        built.write_text("# Built by the task builder\n")
        orch.main([str(cfg), "--tasks", "b3f5db3728", "--models", "gpt-oss-20b"])
    finally:
        mp.undo()
    assert seen == ["# Built by the task builder\n"]


def test_with_mcp_set_up_grading_goes_through_the_sandbox_mcp_server(setup, monkeypatch):
    cfg_path, run, calls = setup
    cfg = yaml.safe_load(cfg_path.read_text())
    cfg["proxy"] = {"base_url": "http://localhost:4000/v1", "api_key_env": "LITELLM_MASTER_KEY"}
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-test")
    g = orch.Grader(cfg, settings=None, log=lambda *_: None)
    sent = []

    def post(url, body, headers, timeout):
        sent.append((url, body["server_id"], body["name"], body["arguments"]))
        result = {"solved_strict": True}
        return 200, {"content": [{"type": "text", "text": json.dumps(
            {"result": result, "tests_summary": "1 passed in 1s"})}], "isError": False}

    g.mcp._post = post
    task = NS(task_id="b3f5db3728", full_id="xarray-b3f5db3728")
    assert g(task, "gpt-oss-20b", {}, run) == {"solved_strict": True}
    assert sent == [("http://localhost:4000/mcp-rest/tools/call", "xarray_sandbox", "grade_patch",
                     {"task_id": "b3f5db3728", "model": "gpt-oss-20b", "output_lines": 1,
                      "run_folder": str(run.resolve())})]
