"""Through LiteLLM: the host's own model name and its own cost, checked against ours."""
import json
from types import SimpleNamespace as NS

import pytest

from gateway import Gateway, WrongModelError
from gateway.client import RAW_MODEL_NAME
from mcp_servers import report
from orchestrator import infra
from tests.test_gateway import MESSAGES, factory

CFG = {
    "run_dir": None,
    "proxy": {"base_url": "http://localhost:4000/v1", "api_key_env": "LITELLM_MASTER_KEY"},
    "models": {"qwen3.8-2.4t": {"base_url": "https://api.deepinfra.com/v1/openai",
                                "model": "Qwen/Qwen3.8-2.4T-A95B", "price_in_per_m": 1.80,
                                "price_out_per_m": 5.40}},
}


def reply(model, cost=None):
    usage = NS(prompt_tokens=1000, completion_tokens=100,
               prompt_tokens_details=NS(cached_tokens=0), completion_tokens_details=None)
    if cost is not None:
        usage.estimated_cost = cost
    return NS(choices=[NS(message=NS(content="hi", tool_calls=None), finish_reason="stop")],
              usage=usage, model=model)


@pytest.fixture
def gw(tmp_path, monkeypatch):
    monkeypatch.setenv("LITELLM_MASTER_KEY", "FAKE")
    return Gateway({**CFG, "run_dir": str(tmp_path / "run")}), tmp_path / "run" / "gateway_calls.jsonl"


def test_through_litellm_the_hosts_own_model_name_is_asked_for_and_checked(gw):
    g, log = gw
    made = []
    r = g.get_client("qwen3.8-2.4t", make_openai=factory([reply("Qwen/Qwen3.8-2.4T-A95B")], made)).chat(MESSAGES, [])
    assert made[0].requests[0]["extra_body"] == RAW_MODEL_NAME
    assert r.model_served == "Qwen/Qwen3.8-2.4T-A95B" and not r.served_unverified

    # what happened on Dec 3: DeepInfra answered requests for Qwen 2.4T with GLM-5.3
    with pytest.raises(WrongModelError, match="zai-org/GLM-5.3"):
        g.get_client("qwen3.8-2.4t", make_openai=factory([reply("zai-org/GLM-5.3")])).chat(MESSAGES, [])

    # the proxy's own name for the model says nothing about who answered: accepted, marked unverified
    r = g.get_client("qwen3.8-2.4t", make_openai=factory([reply("qwen3.8-2.4t")])).chat(MESSAGES, [])
    assert r.served_unverified
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert [x["ok"] for x in lines] == [True, False, True] and lines[2]["served_unverified"]


def test_the_hosts_own_cost_is_recorded_next_to_ours(gw):
    g, log = gw
    r = g.get_client("qwen3.8-2.4t", make_openai=factory([reply("Qwen/Qwen3.8-2.4T-A95B", cost=0.0021)])).chat(MESSAGES, [])
    assert r.cost_host == 0.0021 and round(r.cost_usd, 6) == round((1000 * 1.80 + 100 * 5.40) / 1e6, 6)
    r = g.get_client("qwen3.8-2.4t", make_openai=factory([reply("Qwen/Qwen3.8-2.4T-A95B")])).chat(MESSAGES, [])
    assert r.cost_host is None
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert lines[0]["cost_host"] == 0.0021 and "cost_host" not in lines[1]


def test_a_wrong_model_is_a_hosting_failure_not_the_models(tmp_path):
    a = tmp_path / "tasks/xarray-1/attempts/m"
    a.mkdir(parents=True)
    (a / "attempt.json").write_text(json.dumps({"ended": "error"}))
    (a / "result.json").write_text(json.dumps({"solved_strict": False}))
    (a / "details.json").write_text(json.dumps({"error": "WrongModelError: asked deepinfra for "
                                                "'Qwen/Qwen3.8-2.4T-A95B' but 'zai-org/GLM-5.3' answered"}))
    assert infra.infrastructure_failure(a)


def test_the_report_checks_our_numbers_against_the_hosts(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    calls = (
        [{"model_requested": "glm-ok", "model_served": "zai-org/GLM-5.3", "ok": True, "cost_usd": 0.010,
          "cost_host": 0.0102}] * 3
        + [{"model_requested": "qwen-big", "model_served": "Qwen/Qwen3.8-2.4T-A95B", "ok": True,
            "cost_usd": 0.04, "cost_host": 0.01}]
        + [{"model_requested": "qwen-big", "model_served": "zai-org/GLM-5.3", "ok": False,
            "error": "asked deepinfra for 'Qwen/Qwen3.8-2.4T-A95B' (config name 'qwen-big') but "
                     "'zai-org/GLM-5.3' answered; the reply was rejected"}]
        + [{"model_requested": "old", "model_served": "old", "ok": True, "cost_usd": 0.5,
            "served_unverified": True}])
    (run / "gateway_calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    check = report.host_check(run)
    w = " ".join(check["warnings"])
    assert "glm-ok" not in w                                          # within 10%: nothing to say
    assert "qwen-big: the host answered with a different model (zai-org/GLM-5.3)" in w
    assert "qwen-big: our cost $0.0400 differs from the host's $0.0100 (+300%)" in w
    assert "qwen-big: the host reported its cost on 1 of 2 calls only" in w
    assert "old: 1 of 1 calls did not say which model answered" in w
    assert "old: the host did not report its cost" in w
    rows = report._host_rows({"host_check": check})
    assert rows[0] == ("glm-ok", "zai-org/GLM-5.3 (3)", 3, "$0.0300", "$0.0306")
