"""Per-call timeout from the config, hosting failures re-run and not counted, cached input priced."""
import json

import yaml

import coding_agent.loop
import orchestrator.__main__ as orch
from gateway import Gateway
from gateway.client import price
from gateway.litellm_config import model_entries
from mcp_servers import report
from orchestrator import infra
from tests.test_orchestrator import setup  # noqa: F401  (the fixture)
from ui.build_console import cell

TIMEOUT = "HostError: deepinfra failed for model 'qwen3.8-27b' (APITimeoutError: Request timed out.)"


# ---------- 4: one call may take longer, set in the config ----------

def _cfg(**budgets):
    cfg = yaml.safe_load(open(orch.ROOT / "config.example.yaml"))
    cfg["budgets"] = {**(cfg.get("budgets") or {}), **budgets}
    return cfg


def test_the_call_timeout_comes_from_the_config_and_defaults_to_15_minutes(monkeypatch):
    monkeypatch.setenv("DEEPINFRA_API_KEY", "FAKE")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "FAKE")
    cfg = _cfg(); cfg["budgets"].pop("request_timeout_seconds", None)
    assert Gateway(cfg).request_timeout == 900
    assert Gateway(_cfg(request_timeout_seconds=1200)).request_timeout == 1200
    # LiteLLM waits that long for the host; our client waits a minute more, so the host's error shows
    for entry in model_entries(_cfg(request_timeout_seconds=1200)):
        assert entry["litellm_params"]["timeout"] == 1200
    client = Gateway(_cfg(request_timeout_seconds=1200)).get_client("gpt-oss-120b")
    assert client.request_timeout == 1260


# ---------- 6: cached input at the cached price ----------

def test_cached_input_is_charged_at_the_cached_price():
    # DeepSeek V4 Pro: $1.30 in, $2.60 out, $0.10 cached; 100k in (90k from the cache), 1k out
    assert round(price(100_000, 1_000, 1.30, 2.60, 90_000, 0.10), 6) == round(
        (10_000 * 1.30 + 90_000 * 0.10 + 1_000 * 2.60) / 1e6, 6)
    # no cached price in the config: everything at the input price, as before
    assert price(100_000, 1_000, 1.30, 2.60, 90_000, None) == price(100_000, 1_000, 1.30, 2.60)
    # a host reporting more cached than sent cannot make the cost negative
    assert price(10, 0, 1.0, 1.0, 50, 0.1) == 10 * 0.1 / 1e6


def test_the_cached_price_goes_to_the_client_and_litellm(monkeypatch):
    monkeypatch.setenv("DEEPINFRA_API_KEY", "FAKE")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "FAKE")
    cfg = _cfg()
    cfg["models"]["gpt-oss-120b"]["price_cached_per_m"] = 0.02
    assert Gateway(cfg).get_client("gpt-oss-120b").price_cached_per_m == 0.02
    assert Gateway(cfg).get_client("gemma-4-31b").price_cached_per_m is None
    entry = next(e for e in model_entries(cfg) if e["model_name"] == "gpt-oss-120b")
    assert entry["litellm_params"]["cache_read_input_token_cost"] == 0.02 / 1e6


# ---------- 5: hosting failures ----------

def _attempt(folder, ended="error", error=TIMEOUT, solved=False, cost=0.05):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "attempt.json").write_text(json.dumps({"ended": ended, "cost_usd": cost, "steps": 7, "minutes": 10}))
    (folder / "details.json").write_text(json.dumps({"error": error}))
    (folder / "result.json").write_text(json.dumps({
        "solved_strict": solved, "solved_wording_ignored": solved,
        "hidden_tests": {"passed": int(solved), "total": 1}, "existing_tests_broken": []}))
    (folder / "patch.diff").write_text("")
    return folder


def test_which_attempts_are_hosting_failures(tmp_path):
    a = tmp_path / "tasks/xarray-1/attempts"
    assert infra.infrastructure_failure(_attempt(a / "timeout"))
    assert infra.infrastructure_failure(_attempt(a / "refused", error="HostError: x (InternalServerError: 503)"))
    # solved before the host failed (like b3f5db3728): counts as solved
    assert not infra.infrastructure_failure(_attempt(a / "solved", solved=True))
    # the model's own doing: out of steps, a request too long for its context
    assert not infra.infrastructure_failure(_attempt(a / "steps", ended="max_steps", error=""))
    assert not infra.infrastructure_failure(_attempt(a / "context", error="HostError: x (BadRequestError: too long)"))


def test_a_hosting_failure_is_kept_and_run_again_on_the_same_run_name(setup, monkeypatch):
    cfg, run, calls = setup
    real_agent = coding_agent.loop.run_attempt
    def failing(task_md, sb, client, limits, on_message=None):
        calls["agent"].append(client.model_name)
        return coding_agent.loop.AttemptResult(ended="error", steps=4, minutes=10, tokens_in=10, tokens_out=5,
                                               cost_usd=0.03, model_requested=client.model_name,
                                               model_served=client.model_name, error=TIMEOUT)
    monkeypatch.setattr(coding_agent.loop, "run_attempt", failing)
    def not_solved(task, settings, key, patch, model, out_dir):
        r = {"task_id": task.full_id, "model": model, "hidden_tests": {"passed": 0, "total": 1, "failed": ["t"]},
             "existing_tests_broken": [], "runtime_errors": [], "solved_strict": False,
             "solved_wording_ignored": False}
        (out_dir / "result.json").write_text(json.dumps(r))
        return r
    import sandbox
    monkeypatch.setattr(sandbox, "grade_patch", not_solved)
    args = [str(cfg), "--tasks", "b3f5db3728", "--models", "gpt-oss-120b"]
    orch.main(args)
    summary = json.loads((run / "summary.json").read_text())
    assert summary["xarray-b3f5db3728 / gpt-oss-120b"]["infrastructure_failure"] is True

    monkeypatch.setattr(coding_agent.loop, "run_attempt", real_agent)
    monkeypatch.setattr(sandbox, "grade_patch", lambda *a: calls.setdefault("graded", []) or _solved(*a))
    orch.main(args)                                       # same run name: the lost attempt runs again
    assert calls["agent"] == ["gpt-oss-120b", "gpt-oss-120b"]
    kept = run / "tasks/xarray-b3f5db3728/failed_attempts/gpt-oss-120b-1"
    assert json.loads((kept / "attempt.json").read_text())["ended"] == "error"
    assert not (run / "tasks/xarray-b3f5db3728/attempts/gpt-oss-120b" / "details.json").read_text().count("Timeout")
    orch.main(args)                                       # finished normally now: skipped as before
    assert calls["agent"] == ["gpt-oss-120b", "gpt-oss-120b"]


def _solved(task, settings, key, patch, model, out_dir):
    r = {"task_id": task.full_id, "model": model, "hidden_tests": {"passed": 1, "total": 1, "failed": []},
         "existing_tests_broken": [], "runtime_errors": [], "solved_strict": True, "solved_wording_ignored": True}
    (out_dir / "result.json").write_text(json.dumps(r))
    return r


def test_reports_and_console_do_not_count_hosting_failures_but_show_their_cost(tmp_path):
    run = tmp_path / "run"
    _attempt(run / "tasks/xarray-1/attempts/m", ended="finished", error="", solved=True, cost=0.10)
    _attempt(run / "tasks/xarray-2/attempts/m", cost=0.05)                        # lost to the host
    _attempt(run / "tasks/xarray-3/failed_attempts/m-1", cost=0.02)              # an earlier lost try
    _attempt(run / "tasks/xarray-3/attempts/m", ended="finished", error="", solved=False, cost=0.04)

    s = report.summarize(report.collect(run))
    m = s["models"]["m"]
    assert (m["attempts"], m["solved_strict"], m["solve_rate"]) == (2, 1, 0.5)
    assert m["infrastructure_failures"] == 1 and m["infrastructure_cost_usd"] == 0.05
    assert s["tasks"]["xarray-2"]["m"] == "infrastructure: needs a re-run"
    assert s["total_cost_usd"] == 0.19                    # every attempt in the run, lost or not

    warnings = " ".join(report.infra_warnings(run))
    assert "xarray-2 / m: lost to a hosting error" in warnings and "$0.0500" in warnings
    assert "xarray-3 / m: re-run after a hosting error; the earlier try cost $0.0200" in warnings
    assert "failed_attempts/m-1" in warnings

    c = cell(run / "tasks/xarray-2/attempts/m")
    assert c["s"] == "unscored" and c["c"] == "infrastructure: needs a re-run"
    assert cell(run / "tasks/xarray-1/attempts/m")["s"] == "passed"


def test_a_host_timeout_through_litellm_is_not_retried():
    from gateway.retry import is_retryable

    class E(Exception):
        def __init__(self, msg, code):
            super().__init__(msg); self.status_code = code
    assert not is_retryable(E("Error code: 408 - litellm.Timeout: APITimeoutError - Request timed out.", 408))
    assert is_retryable(E("Error code: 429 - rate limited", 429))
    assert all(e["litellm_params"]["num_retries"] == 0 for e in model_entries(_cfg()))
