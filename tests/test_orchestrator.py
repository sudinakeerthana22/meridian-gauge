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
    cfg.pop("proxy")
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv("DEEPINFRA_API_KEY", "FAKE")

    def fake_key(task, settings, out):
        calls["key"].append(task.task_id)
        out.mkdir(parents=True, exist_ok=True)
        (out / "answer_key.json").write_text(json.dumps({"hidden_tests": ["t"], "keep_passing": [], "usable": True}))

    def fake_start(task, settings, tag):
        calls["start"].append((task.task_id, tag))
        return NS(name=f"c-{tag}", task=task)

    def fake_grade(att, key, model, out_dir):
        r = {"task_id": att.task.full_id, "model": model, "hidden_tests": {"passed": 1, "total": 1, "failed": []},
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
    monkeypatch.setattr(sandbox, "grade", fake_grade)
    monkeypatch.setattr(sandbox, "running_containers", lambda: [])
    monkeypatch.setattr(coding_agent.loop, "run_attempt", fake_agent)
    return cfg_path, tmp_path / "run", calls


def test_one_task_one_model_leaves_every_expected_file(setup):
    cfg, run, calls = setup
    assert orch.main([str(cfg), "--tasks", "b3f5db3728", "--models", "gpt-oss-20b"]) == 0
    out = run / "tasks/xarray-b3f5db3728/attempts/gpt-oss-20b"
    for f in ("transcript.jsonl", "attempt.json", "result.json"):
        assert (out / f).exists(), f
    att = json.loads((out / "attempt.json").read_text())
    assert att["task_id"] == "xarray-b3f5db3728" and att["host"] == "deepinfra"
    assert list(att) == list(json.load(open(orch.ROOT / "examples/attempt.json")))
    assert (run / "tasks/xarray-b3f5db3728/answer_key.json").exists()
    assert calls["start"] == [("b3f5db3728", "gpt-oss-20b")] and calls["stop"] == ["c-gpt-oss-20b"]


def test_a_rerun_skips_finished_pairs_and_reuses_the_answer_key(setup):
    cfg, run, calls = setup
    orch.main([str(cfg), "--tasks", "b3f5db3728", "--models", "gpt-oss-20b"])
    orch.main([str(cfg), "--tasks", "b3f5db3728", "--models", "gpt-oss-20b", "gemma-4-31b"])
    assert calls["agent"] == ["gpt-oss-20b", "gemma-4-31b"]
    assert calls["key"] == ["b3f5db3728"]
    summary = json.loads((run / "summary.json").read_text())
    assert set(summary) == {"xarray-b3f5db3728 / gpt-oss-20b", "xarray-b3f5db3728 / gemma-4-31b"}


def test_ctrl_c_removes_the_sandbox_and_a_rerun_finishes_the_rest(setup):
    cfg, run, calls = setup
    calls["interrupt_on"] = "gemma-4-31b"
    assert orch.main([str(cfg), "--tasks", "b3f5db3728"]) == 130
    assert calls["stop"][-1] == "c-gemma-4-31b"           # removed even though interrupted
    calls["interrupt_on"] = None
    assert orch.main([str(cfg), "--tasks", "b3f5db3728"]) == 0
    assert calls["agent"] == ["gpt-oss-20b", "gpt-oss-120b", "gemma-4-31b", "gemma-4-31b", "qwen3.8-27b"]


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
