"""Tests for the model gateway. No internet, no API keys, no openai or anthropic package needed:
a stand-in host answers instead."""
import json
from types import SimpleNamespace as NS

import pytest

from coding_agent import ModelReply as AgentModelReply
from gateway.litellm_config import make_litellm_config
from gateway.types import ModelReply
from gateway import (Gateway, GatewayError, HostError, MissingKeyError, UnknownModelError,
                     WrongModelError, load_dotenv, normalize_model_name)


# ---------- stand-in hosts ----------

class HostFailure(Exception):
    def __init__(self, status_code, text="failed"):
        super().__init__(text)
        self.status_code = status_code


def reply(content="hello", model="qwen3.8-27b", tin=100, tout=20, tool_calls=None):
    msg = NS(content=content, tool_calls=tool_calls)
    return NS(choices=[NS(message=msg)], usage=NS(prompt_tokens=tin, completion_tokens=tout),
              model=model)


class FakeOpenAI:
    """Replays the given items in order (an Exception item is raised). Remembers what it was asked."""
    def __init__(self, items, **init_kwargs):
        self.items, self.init_kwargs, self.requests = list(items), init_kwargs, []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        item = self.items.pop(0) if len(self.items) > 1 else self.items[0]
        if isinstance(item, Exception):
            raise item
        return item


def factory(items, store=None):
    def make(**kwargs):
        fake = FakeOpenAI(items, **kwargs)
        if store is not None:
            store.append(fake)
        return fake
    return make


CONFIG = {
    "run_dir": None,
    "budgets": {"max_retry_wait_seconds": 30},
    "models": {
        "qwen3.8-27b": {"base_url": "https://api.groq.com/openai/v1", "api_key_env": "GROQ_KEY",
                        "model": "qwen/qwen3.8-27b", "price_in_per_m": 1.0, "price_out_per_m": 2.0,
                        "temperature": 0.6},
        "gemma": {"base_url": "https://openrouter.ai/api/v1", "api_key_env": "OR_KEY",
                  "model": "google/gemma-4-31b-it:free"},
        "local": {"base_url": "http://localhost:11434/v1", "model": "llama3.2"},
    },
}
MESSAGES = [{"role": "user", "content": "hi"}]


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("GROQ_KEY", "FAKE-groq-key")
    monkeypatch.setenv("OR_KEY", "FAKE-or-key")


def no_sleep(_):
    pass


# ---------- normal use ----------

def test_reply_has_tokens_cost_served_model_and_matches_the_agent_interface():
    gw = Gateway(CONFIG)
    c = gw.get_client("qwen3.8-27b", make_openai=factory([reply(model="qwen/qwen3.8-27b")]))
    r = c.chat(MESSAGES, [])
    assert isinstance(r, ModelReply) and isinstance(r, AgentModelReply)   # the agent can use it as is
    assert (r.tokens_in, r.tokens_out) == (100, 20)
    assert r.cost_usd == pytest.approx((100 * 1.0 + 20 * 2.0) / 1e6)
    assert r.model_served == "qwen/qwen3.8-27b"
    assert r.message == {"role": "assistant", "content": "hello"}
    assert c.model_name == "qwen3.8-27b"                  # the loop records this as model_requested


def test_tool_calls_are_passed_through_as_the_model_sent_them():
    tc = NS(id="c1", function=NS(name="run", arguments='{"command": "ls"}'))
    c = Gateway(CONFIG).get_client("qwen3.8-27b", make_openai=factory(
        [reply(content=None, model="qwen3.8-27b", tool_calls=[tc])]))
    r = c.chat(MESSAGES, [{"type": "function", "function": {"name": "run"}}])
    assert [(t.id, t.name, t.arguments) for t in r.tool_calls] == [("c1", "run", '{"command": "ls"}')]
    assert r.message["tool_calls"][0]["function"]["arguments"] == '{"command": "ls"}'


def test_two_hosts_work_by_changing_only_the_model_name():
    made = []
    gw = Gateway(CONFIG)
    for name, served in (("qwen3.8-27b", "qwen/qwen3.8-27b"), ("gemma", "google/gemma-4-31b-it:free")):
        r = gw.get_client(name, make_openai=factory([reply(model=served)], made)).chat(MESSAGES, [])
        assert r.model_served == served                    # identical call, different model name
    assert made[0].init_kwargs["base_url"] == "https://api.groq.com/openai/v1"
    assert made[1].init_kwargs["base_url"] == "https://openrouter.ai/api/v1"
    assert made[0].init_kwargs["api_key"] == "FAKE-groq-key"
    assert made[1].init_kwargs["api_key"] == "FAKE-or-key"
    assert made[0].requests[0]["model"] == "qwen/qwen3.8-27b"       # the host's id, from the config
    assert made[0].requests[0]["temperature"] == 0.6
    assert "temperature" not in made[1].requests[0]


def test_a_local_model_needs_no_key():
    c = Gateway(CONFIG).get_client("local", make_openai=factory([reply(model="llama3.2")]))
    assert c.chat(MESSAGES, []).model_served == "llama3.2"
    assert c.host == "localhost"


# ---------- the wrong-model check ----------

def test_a_reply_from_a_different_model_is_rejected():
    c = Gateway(CONFIG).get_client("qwen3.8-27b", make_openai=factory([reply(model="llama-3.1-8b")]))
    with pytest.raises(WrongModelError) as e:
        c.chat(MESSAGES, [])
    assert "llama-3.1-8b" in str(e.value) and "qwen/qwen3.8-27b" in str(e.value)


@pytest.mark.parametrize("served", ["qwen/qwen3.8-27b", "Qwen3.8-27B", "qwen/qwen3.8-27b:free"])
def test_harmless_spelling_differences_are_accepted(served):
    c = Gateway(CONFIG).get_client("qwen3.8-27b", make_openai=factory([reply(model=served)]))
    assert c.chat(MESSAGES, []).tokens_in == 100


@pytest.mark.parametrize("served", ["qwen3.8-7b", "qwen3.8-27b-instruct", "qwen3.7-27b"])
def test_a_different_size_or_version_is_not_accepted(served):
    c = Gateway(CONFIG).get_client("qwen3.8-27b", make_openai=factory([reply(model=served)]))
    with pytest.raises(WrongModelError):
        c.chat(MESSAGES, [])


def test_a_host_that_does_not_say_which_model_answered_is_accepted_but_flagged(tmp_path):
    cfg = {**CONFIG, "run_dir": str(tmp_path)}
    c = Gateway(cfg).get_client("local", make_openai=factory([reply(model="")]))
    assert c.chat(MESSAGES, []).model_served == ""
    line = json.loads((tmp_path / "gateway_calls.jsonl").read_text().splitlines()[0])
    assert line["served_unverified"] is True


def test_normalize_model_name():
    assert normalize_model_name("Google/Gemma-4-31B-IT:free") == "gemma-4-31b-it"
    assert normalize_model_name("claude-opus-5-5-20260101") == "claude-opus-5-5"


# ---------- retries ----------

def test_a_rate_limit_is_waited_out_and_the_wait_is_not_counted_as_model_time():
    waits = []
    # A fake clock that moves forward only when the gateway "sleeps": 5s of waiting, 0s of model time.
    c = Gateway(CONFIG).get_client(
        "qwen3.8-27b", sleep=waits.append, clock=lambda: 2.0 + sum(waits),
        make_openai=factory([HostFailure(429), reply(model="qwen3.8-27b")]))
    r = c.chat(MESSAGES, [])
    assert waits == [5]                                  # first retry waits 5 seconds
    assert r.waited_seconds == 5 and c.waited_seconds == 5
    assert r.seconds == pytest.approx(0.0)               # the 5s of waiting is taken off


def test_an_empty_reply_is_retried():
    empty = NS(choices=[], usage=None, model="")
    c = Gateway(CONFIG).get_client("qwen3.8-27b", sleep=no_sleep,
                               make_openai=factory([empty, reply(model="qwen3.8-27b")]))
    assert c.chat(MESSAGES, []).tokens_in == 100


class APITimeoutError(Exception):
    """Stands in for openai.APITimeoutError (the retry code goes by the class name)."""


class APIConnectionError(Exception):
    """Stands in for openai.APIConnectionError."""


def test_a_timeout_is_not_retried_because_a_paid_host_may_have_charged_for_it():
    waits = []
    c = Gateway(CONFIG).get_client("qwen3.8-27b", sleep=waits.append, make_openai=factory(
        [APITimeoutError("Request timed out."), reply(model="qwen3.8-27b")]))
    with pytest.raises(HostError, match="APITimeoutError"):
        c.chat(MESSAGES, [])
    assert waits == []                                   # no retry, so no second charge


def test_a_dropped_connection_is_still_retried():
    waits = []
    c = Gateway(CONFIG).get_client("qwen3.8-27b", sleep=waits.append, make_openai=factory(
        [APIConnectionError("Connection error."), reply(model="qwen3.8-27b")]))
    assert c.chat(MESSAGES, []).tokens_in == 100 and waits == [5]


def test_the_old_direct_client_is_gone_from_the_coding_agent():
    import coding_agent
    import coding_agent.model_client as model_client
    assert not hasattr(coding_agent, "OpenAICompatibleClient")
    assert not hasattr(model_client, "OpenAICompatibleClient")
    assert "OpenAICompatibleClient" not in coding_agent.__all__
    assert "OpenAICompatibleClient" not in model_client.__all__


def test_a_daily_quota_is_not_retried():
    waits = []
    c = Gateway(CONFIG).get_client("gemma", sleep=waits.append, make_openai=factory(
        [HostFailure(429, "Rate limit exceeded: free-models-per-day")]))
    with pytest.raises(HostError) as e:
        c.chat(MESSAGES, [])
    assert waits == [] and "daily quota" in str(e.value) and "gemma" in str(e.value)


def test_a_host_that_keeps_failing_stops_with_a_clear_error():
    waits = []
    c = Gateway(CONFIG).get_client("qwen3.8-27b", sleep=waits.append,
                               make_openai=factory([HostFailure(503, "busy")]))
    with pytest.raises(HostError) as e:
        c.chat(MESSAGES, [])
    msg = str(e.value)
    assert "groq" in msg and "qwen3.8-27b" in msg and "busy" in msg
    assert e.value.status_code == 503
    assert sum(waits) <= 30                              # never waits past max_retry_wait_seconds


def test_an_error_that_waiting_cannot_fix_is_not_retried():
    waits = []
    c = Gateway(CONFIG).get_client("qwen3.8-27b", sleep=waits.append,
                               make_openai=factory([HostFailure(402, "payment required")]))
    with pytest.raises(HostError) as e:
        c.chat(MESSAGES, [])
    assert waits == [] and e.value.status_code == 402


# ---------- config and keys ----------

def test_an_unknown_model_name_lists_the_valid_names():
    with pytest.raises(UnknownModelError) as e:
        Gateway(CONFIG).get_client("qwen3.8-27B")
    assert "qwen3.8-27b" in str(e.value) and "gemma" in str(e.value) and "local" in str(e.value)


def test_a_missing_key_names_the_variable(monkeypatch):
    monkeypatch.delenv("GROQ_KEY")
    with pytest.raises(MissingKeyError) as e:
        Gateway(CONFIG).get_client("qwen3.8-27b", make_openai=factory([reply()]))
    assert "GROQ_KEY" in str(e.value)


def test_gateway_errors_share_one_base_class():
    for err in (HostError, MissingKeyError, UnknownModelError, WrongModelError):
        assert issubclass(err, GatewayError)


def test_dotenv_fills_gaps_but_never_overrides(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("# keys\nNEW_KEY='abc'\nGROQ_KEY=from-file\nEMPTY=\n")
    monkeypatch.delenv("NEW_KEY", raising=False)
    monkeypatch.delenv("EMPTY", raising=False)
    load_dotenv(env)
    import os
    assert os.environ["NEW_KEY"] == "abc"
    assert os.environ["GROQ_KEY"] == "FAKE-groq-key"    # the real environment wins
    assert "EMPTY" not in os.environ
    load_dotenv(tmp_path / "missing.env")                # no file is fine


# ---------- the call log, and keys staying out of it ----------

def test_every_call_is_logged_without_messages_or_keys(tmp_path):
    cfg = {**CONFIG, "run_dir": str(tmp_path / "run")}
    gw = Gateway(cfg)
    gw.get_client("qwen3.8-27b", make_openai=factory([reply(model="qwen3.8-27b")])).chat(
        [{"role": "user", "content": "my private prompt"}], [])
    with pytest.raises(WrongModelError):
        gw.get_client("qwen3.8-27b", make_openai=factory([reply(model="other")])).chat(MESSAGES, [])
    with pytest.raises(HostError):
        gw.get_client("qwen3.8-27b", sleep=no_sleep, make_openai=factory(
            [HostFailure(401, "bad key FAKE-groq-key")])).chat(MESSAGES, [])

    text = (tmp_path / "run" / "gateway_calls.jsonl").read_text()
    lines = [json.loads(l) for l in text.splitlines()]
    assert [l["ok"] for l in lines] == [True, False, False]
    assert lines[0]["model_requested"] == "qwen3.8-27b" and lines[0]["host"] == "groq"
    assert lines[0]["tokens_in"] == 100 and "cost_usd" in lines[0] and "seconds" in lines[0]
    assert "my private prompt" not in text
    assert "FAKE-groq-key" not in text


def test_a_key_in_a_host_error_is_hidden_in_the_raised_error_too():
    c = Gateway(CONFIG).get_client("qwen3.8-27b", sleep=no_sleep, make_openai=factory(
        [HostFailure(401, "invalid key FAKE-groq-key")]))
    with pytest.raises(HostError) as e:
        c.chat(MESSAGES, [])
    assert "FAKE-groq-key" not in str(e.value) and "***" in str(e.value)


# ---------- one copy of the shared code ----------

def test_the_agent_and_the_gateway_share_one_copy_of_the_retry_code_and_reply_types():
    import coding_agent.model_client as agent_side
    import gateway.retry as gateway_side
    from gateway import types
    assert agent_side.call_with_retries is gateway_side.call_with_retries
    assert agent_side.wait_before_retry is gateway_side.wait_before_retry
    assert agent_side.ModelReply is types.ModelReply
    assert agent_side.ToolCall is types.ToolCall
    assert agent_side.EmptyReply is types.EmptyReply


def test_client_is_a_shorter_name_for_get_client():
    gw = Gateway(CONFIG)
    assert gw.client("local", make_openai=factory([reply(model="llama3.2")])).model_name == "local"


# ---------- through the LiteLLM proxy ----------

PROXY_CONFIG = {**CONFIG, "proxy": {"base_url": "http://localhost:4000/v1", "api_key_env": "LITELLM_KEY"}}


@pytest.fixture
def proxy_key(monkeypatch):
    monkeypatch.setenv("LITELLM_KEY", "FAKE-litellm-key")


def test_with_a_proxy_every_model_goes_to_one_address_with_one_key_and_the_config_name(proxy_key, monkeypatch):
    monkeypatch.delenv("GROQ_KEY")                      # host keys are not needed by the client
    monkeypatch.delenv("OR_KEY")
    made = []
    gw = Gateway(PROXY_CONFIG)
    for name, served in (("qwen3.8-27b", "qwen/qwen3.8-27b"), ("gemma", "google/gemma-4-31b-it:free")):
        r = gw.get_client(name, make_openai=factory([reply(model=served)], made)).chat(MESSAGES, [])
        assert r.model_served == served
    assert {m.init_kwargs["base_url"] for m in made} == {"http://localhost:4000/v1"}
    assert {m.init_kwargs["api_key"] for m in made} == {"FAKE-litellm-key"}
    assert [m.requests[0]["model"] for m in made] == ["qwen3.8-27b", "gemma"]   # LiteLLM's model_name


def test_through_the_proxy_the_host_label_still_comes_from_the_models_own_host(proxy_key):
    c = Gateway(PROXY_CONFIG).get_client("qwen3.8-27b", make_openai=factory([reply(model="qwen3.8-27b")]))
    assert c.host == "groq"


def test_through_the_proxy_the_alias_or_the_real_id_is_accepted_but_nothing_else(proxy_key):
    gw = Gateway(PROXY_CONFIG)
    for served in ("qwen3.8-27b", "qwen/qwen3.8-27b"):
        assert gw.get_client("qwen3.8-27b", make_openai=factory([reply(model=served)])).chat(MESSAGES, []).tokens_in == 100
    with pytest.raises(WrongModelError):
        gw.get_client("qwen3.8-27b", make_openai=factory([reply(model="llama-3.1-8b")])).chat(MESSAGES, [])


def test_a_missing_proxy_key_names_the_variable(monkeypatch):
    monkeypatch.delenv("LITELLM_KEY", raising=False)
    with pytest.raises(MissingKeyError) as e:
        Gateway(PROXY_CONFIG).get_client("qwen3.8-27b", make_openai=factory([reply()]))
    assert "LITELLM_KEY" in str(e.value)


def test_proxy_errors_get_the_same_waiting_and_quota_handling(proxy_key):
    waits = []
    c = Gateway(PROXY_CONFIG).get_client("gemma", sleep=waits.append, make_openai=factory(
        [HostFailure(429), HostFailure(429), reply(model="google/gemma-4-31b-it:free")]))
    r = c.chat(MESSAGES, [])
    assert waits == [5, 10] and r.waited_seconds == 15
    c2 = Gateway(PROXY_CONFIG).get_client("gemma", sleep=waits.append, make_openai=factory(
        [HostFailure(429, "free-models-per-day exceeded")]))
    before = list(waits)
    with pytest.raises(HostError):
        c2.chat(MESSAGES, [])
    assert waits == before                               # stopped at once


def test_the_litellm_config_is_generated_from_config_yaml_without_any_keys(monkeypatch):
    out = make_litellm_config(PROXY_CONFIG)
    entries = {m["model_name"]: m["litellm_params"] for m in out["model_list"]}
    assert set(entries) == {"qwen3.8-27b", "gemma", "local"}
    q = entries["qwen3.8-27b"]
    assert q["model"] == "openai/qwen/qwen3.8-27b"
    assert q["api_base"] == "https://api.groq.com/openai/v1"
    assert q["api_key"] == "os.environ/GROQ_KEY"          # a reference to the variable, never the key
    assert q["input_cost_per_token"] == pytest.approx(1.0 / 1e6)
    assert entries["local"]["api_key"] == "none"   # a local host needs no key; LiteLLM needs a value
    assert out["general_settings"]["master_key"] == "os.environ/LITELLM_KEY"
    assert "FAKE-groq-key" not in json.dumps(out)


# ---------- DeepInfra, the host for all four models ----------

def example_config():
    import yaml
    from pathlib import Path
    return yaml.safe_load((Path(__file__).parent.parent / "config.example.yaml").read_text())


def test_the_example_config_runs_the_chosen_models_on_deepinfra_through_litellm():
    cfg = example_config()
    assert cfg["run_models"] == ["gpt-oss-120b", "gemma-4-31b", "qwen3.8-27b", "qwen3.8-max", "glm-5.3",
                                 "claude-opus-5-5"]
    assert "qwen3.8-2.4t" not in cfg["models"]   # DeepInfra answers it with GLM-5.3 (checked 2026-12-03)
    assert cfg["task_builder"]["model"] in cfg["models"] and cfg["reporter"]["model"] in cfg["models"]
    for name in cfg["run_models"]:
        m = cfg["models"][name]
        assert m["base_url"] == "https://api.deepinfra.com/v1/openai"
        assert m["api_key_env"] == "DEEPINFRA_API_KEY"
        assert m["price_in_per_m"] > 0 and m["price_out_per_m"] > 0
    assert cfg["proxy"]["base_url"] == "http://localhost:4000/v1"


def test_the_litellm_config_sends_each_model_to_deepinfra_under_its_deepinfra_id():
    cfg = example_config()
    out = make_litellm_config(cfg)
    by_name = {m["model_name"]: m["litellm_params"] for m in out["model_list"]
               if m["model_name"] in cfg["run_models"] + ["gpt-oss-20b"]}
    assert by_name["gemma-4-31b"]["model"] == "openai/google/gemma-4-31B-it"
    assert by_name["qwen3.8-27b"]["model"] == "openai/Qwen/Qwen3.8-27B"
    assert by_name["gpt-oss-20b"]["model"] == "openai/openai/gpt-oss-20b"   # task builder, reporter
    assert by_name["qwen3.8-max"]["model"] == "openai/Qwen/Qwen3.8-Max"
    assert by_name["glm-5.3"]["model"] == "openai/zai-org/GLM-5.3"
    assert by_name["claude-opus-5-5"]["model"] == "openai/anthropic/claude-opus-5-5"
    # cached input priced where DeepInfra lists a cached price (not for Gemma)
    assert by_name["qwen3.8-max"]["cache_read_input_token_cost"] == 0.206 / 1e6
    assert "cache_read_input_token_cost" not in by_name["gemma-4-31b"]
    assert all(p["api_base"] == "https://api.deepinfra.com/v1/openai" for p in by_name.values())
    assert all(p["api_key"] == "os.environ/DEEPINFRA_API_KEY" for p in by_name.values())


def test_the_host_label_is_deepinfra_and_a_bare_ip_is_kept_whole():
    from gateway.client import host_label
    assert host_label("https://api.deepinfra.com/v1/openai") == "deepinfra"
    assert host_label("http://127.0.0.1:8811/v1") == "localhost"
    assert host_label("http://10.0.0.5:8000/v1") == "10.0.0.5"


def test_the_check_command_reports_each_model_and_fails_when_one_does_not_answer(capsys):
    from gateway.check import check
    cfg = {**CONFIG, "budgets": {"max_retry_wait_seconds": 0}}
    call = NS(id="c1", function=NS(name="read_file", arguments='{"path": "README.md"}'))
    good = factory([reply(content="", model="qwen/qwen3.8-27b", tool_calls=[call])])
    bad = factory([HostFailure(401, "invalid api key")])

    class Gw(Gateway):
        def get_client(self, name, **kw):
            return super().get_client(name, make_openai=good if name == "qwen3.8-27b" else bad,
                                      sleep=no_sleep, **kw)

    assert check(Gw(cfg), ["qwen3.8-27b"]) is True
    assert check(Gw(cfg), ["qwen3.8-27b", "gemma"]) is False
    out = capsys.readouterr().out
    assert "ok    qwen3.8-27b" in out and "tool call=read_file" in out
    assert "FAIL  gemma" in out and "FAKE-or-key" not in out


def test_the_agent_dry_run_needs_a_tool_call_and_a_second_step(capsys):
    from gateway.check import check_agent
    cfg = {**CONFIG, "budgets": {"max_retry_wait_seconds": 0}}
    read = NS(id="c1", function=NS(name="read", arguments='{"path": "calc.py"}'))
    edit = NS(id="c2", function=NS(name="replace", arguments='{}'))
    good = factory([reply(content="", tool_calls=[read]), reply(content="", tool_calls=[edit])])
    texty = factory([reply(content="I would read the file.", model="google/gemma-4-31b-it:free")])

    class Gw(Gateway):
        def get_client(self, name, **kw):
            return super().get_client(name, make_openai=good if name == "qwen3.8-27b" else texty,
                                      sleep=no_sleep, **kw)

    assert check_agent(Gw(cfg), ["qwen3.8-27b"]) is True
    assert check_agent(Gw(cfg), ["gemma"]) is False
    out = capsys.readouterr().out
    assert "ok    qwen3.8-27b (agent): step 1 read, step 2 replace" in out
    assert "FAIL  gemma (agent): answered in text" in out


def test_the_check_names_tasks_whose_commits_the_local_copy_lacks(tmp_path, capsys):
    import json, subprocess
    from gateway.check import check_tasks
    repo = tmp_path / "xarray"
    repo.mkdir()
    g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (repo / "a").write_text("1"); g("add", "-A"); g("commit", "-qm", "one")
    first = g("rev-parse", "HEAD")
    (repo / "a").write_text("2"); g("add", "-A"); g("commit", "-qm", "two")
    second = g("rev-parse", "HEAD")
    for name, commit in (("have", second), ("newer", "b369e48c535eae5f0a0fc21b8e64669f7ab97b00")):
        d = tmp_path / "tasks" / "xarray" / name
        d.mkdir(parents=True)
        (d / "task.json").write_text(json.dumps({"parent": first, "commit": commit}))
    assert check_tasks({"repo_path": str(repo)}, root=tmp_path) is False
    out = capsys.readouterr().out
    assert "1 of 2 need commits" in out and "newer" in out and "git fetch origin" in out
    (tmp_path / "tasks" / "xarray" / "newer" / "task.json").unlink()
    assert check_tasks({"repo_path": str(repo)}, root=tmp_path) is True


def _one(item):
    cfg = {**CONFIG, "budgets": {"max_retry_wait_seconds": 0}}
    return Gateway(cfg).get_client("qwen3.8-27b", make_openai=factory([item]), sleep=no_sleep).chat(
        [{"role": "user", "content": "x"}], [])


def test_thinking_sent_separately_is_kept_but_not_sent_back():
    r = reply(content="Fixing it.", model="qwen/qwen3.8-27b", tout=900)
    r.choices[0].message.reasoning_content = "First I should read common.py..." * 40
    got = _one(r)
    assert got.reasoning_text.startswith("First I should read common.py")
    assert "reasoning_content" not in got.message and got.message["content"] == "Fixing it."
    assert got.reasoning_estimated and got.tokens_reasoning > 800   # host gave no split: estimated


def test_a_reported_split_is_used_as_is():
    r = reply(content="ok", model="qwen/qwen3.8-27b", tout=500)
    r.usage.completion_tokens_details = NS(reasoning_tokens=420)
    got = _one(r)
    assert got.tokens_reasoning == 420 and not got.reasoning_estimated and got.reasoning_text == ""


def test_no_reasoning_is_invented_for_a_plain_answer():
    got = _one(reply(content="x" * 400, model="qwen/qwen3.8-27b", tout=105))   # ~100 tokens of visible text
    assert got.tokens_reasoning == 0 and not got.reasoning_estimated


def test_think_tags_inside_the_text_are_read():
    from gateway.client import reasoning_text
    assert reasoning_text(NS(content="<think>plan it</think>Done.", model_extra={})) == "plan it"
    assert reasoning_text(NS(content="Done.", model_extra={"reasoning": "via extra"})) == "via extra"
