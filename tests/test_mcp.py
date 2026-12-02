"""MCP: the gateway's per-agent rules, the generated LiteLLM config, our two servers, the task
builder, the reporter's numbers and the scripted model. No LiteLLM, Docker or network needed."""
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml

from gateway.litellm_config import make_litellm_config
from gateway.mcp import McpError, McpGateway, McpNotAllowed

ROOT = Path(__file__).resolve().parent.parent


def example():
    return yaml.safe_load((ROOT / "config.example.yaml").read_text())


def reply(obj, is_error=False):
    return 200, {"content": [{"type": "text", "text": json.dumps(obj) if not isinstance(obj, str) else obj}],
                 "isError": is_error}


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-secret-test-key")


def gw(agent, post, tmp_path=None, **extra):
    cfg = {**example(), **extra}
    cfg["run_dir"] = str(tmp_path) if tmp_path else None
    return McpGateway(cfg, agent, post=post)


# ---------- the gateway's rules ----------

def test_the_coding_agent_gets_no_mcp_and_a_refused_call_never_reaches_the_proxy(key, tmp_path):
    sent = []
    g = gw("coding_agent", lambda *a: sent.append(a), tmp_path)
    for server, tool in [("xarray_sandbox", "grade_patch"), ("github", "get_commit"), ("report", "run_summary")]:
        with pytest.raises(McpNotAllowed):
            g.call(server, tool, {})
    assert sent == []
    lines = [json.loads(l) for l in (tmp_path / "gateway_calls.jsonl").read_text().splitlines()]
    assert len(lines) == 3 and all(l["type"] == "mcp_tool" and l["allowed"] is False for l in lines)


def test_each_agent_reaches_only_its_own_servers(key):
    ok = lambda *a: reply({"fine": True})
    assert gw("task_builder", ok).call("github", "get_commit", {"sha": "x"}) == {"fine": True}
    with pytest.raises(McpNotAllowed):
        gw("task_builder", ok).call("xarray_sandbox", "list_tasks")
    with pytest.raises(McpNotAllowed):
        gw("orchestrator", ok).call("github", "get_commit")
    assert gw("reporter", ok).call("report", "run_summary") == {"fine": True}


def test_a_tool_off_the_servers_allow_list_is_refused_here_too(key):
    with pytest.raises(McpNotAllowed, match="allow-list"):
        gw("task_builder", lambda *a: reply({})).call("github", "create_issue", {})


def test_an_unknown_agent_or_a_missing_proxy_is_a_clear_error(key):
    with pytest.raises(McpNotAllowed, match="not listed"):
        gw("someone", lambda *a: None)
    cfg = example()
    cfg.pop("proxy")
    with pytest.raises(McpError, match="proxy"):
        McpGateway(cfg, "reporter")


def test_calls_go_to_litellms_rest_endpoint_with_the_key_and_are_logged_without_it(key, tmp_path):
    sent = []

    def post(url, body, headers, timeout):
        sent.append((url, body, headers))
        return reply({"ok": 1})

    gw("reporter", post, tmp_path).call("report", "write_report", {"summary_text": "hello"})
    url, body, headers = sent[0]
    assert url == "http://localhost:4000/mcp-rest/tools/call"
    assert body == {"server_id": "report", "name": "write_report", "arguments": {"summary_text": "hello"}}
    assert headers == {"Authorization": "Bearer sk-secret-test-key"}
    log = (tmp_path / "gateway_calls.jsonl").read_text()
    assert '"ok": true' in log and "hello" not in log and "sk-secret" not in log


def test_proxy_refusals_and_tool_errors_become_mcp_errors(key, tmp_path):
    refused = lambda *a: (403, {"detail": {"error": "Tool x is not allowed for server report."}})
    with pytest.raises(McpError, match="HTTP 403"):
        gw("reporter", refused, tmp_path).call("report", "run_summary")
    failed = lambda *a: reply("Error executing tool run_summary: no results yet", is_error=True)
    with pytest.raises(McpError, match="no results yet"):
        gw("reporter", failed, tmp_path).call("report", "run_summary")


# ---------- the generated LiteLLM config ----------

def test_litellm_config_registers_three_stdio_servers_with_allow_lists_and_long_timeouts(tmp_path):
    out = make_litellm_config(example(), tmp_path / "config.yaml", cwd=tmp_path)
    servers = out["mcp_servers"]
    assert set(servers) == {"github", "xarray_sandbox", "report"}
    assert all(s["transport"] == "stdio" and s["timeout"] >= 1800 for s in servers.values())
    gh = servers["github"]
    assert gh["command"] == "docker" and "GITHUB_READ_ONLY=1" in gh["args"]
    assert gh["env"]["GITHUB_PERSONAL_ACCESS_TOKEN"] == "os.environ/GITHUB_PERSONAL_ACCESS_TOKEN"
    assert gh["allowed_tools"] == ["get_commit", "search_pull_requests", "pull_request_read", "issue_read"]
    sb = servers["xarray_sandbox"]
    assert sb["args"] == ["-m", "mcp_servers.xarray_sandbox"]
    assert sb["env"]["MERIDIAN_CONFIG"] == str((tmp_path / "config.yaml").resolve())
    assert "grade_patch" in sb["allowed_tools"]
    assert "sk-" not in yaml.safe_dump(out)


def test_the_github_server_is_read_only_and_limited_to_four_tools_in_the_example():
    gh = example()["mcp"]["servers"]["github"]
    args = " ".join(gh["args"])
    assert "GITHUB_READ_ONLY=1" in args and "GITHUB_TOOLS=get_commit,search_pull_requests,pull_request_read,issue_read" in args
    assert ":latest" not in args  # pinned


# ---------- our servers' tools, called directly ----------

@pytest.fixture
def server_env(tmp_path, monkeypatch):
    cfg = example()
    cfg["run_dir"] = str(tmp_path / "run")
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv("MERIDIAN_CONFIG", str(path))
    monkeypatch.setenv("MERIDIAN_ROOT", str(ROOT))
    return tmp_path / "run"


def make_attempt(run, task, model, solved, cost=0.01, minutes=2.0):
    out = run / "tasks" / task / "attempts" / model
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps({
        "task_id": task, "model": model, "hidden_tests": {"passed": int(solved), "total": 1, "failed": []},
        "existing_tests_broken": [], "runtime_errors": [], "solved_strict": solved, "solved_wording_ignored": solved}))
    (out / "attempt.json").write_text(json.dumps({
        "task_id": task, "model_requested": model, "ended": "finished", "steps": 10, "minutes": minutes,
        "tokens_in": 1000, "tokens_out": 100, "cost_usd": cost, "host": "deepinfra"}))
    (out / "grade.log").write_text("....\n3 passed, 1 skipped in 2.0s\nusing dumb terminal settings.\n")
    (out / "patch.diff").write_text("diff --git a/x b/x\n")
    return out


def test_sandbox_server_lists_the_ten_tasks(server_env):
    from mcp_servers import xarray_sandbox as xs
    out = xs.list_tasks()
    assert len(out["tasks"]) == 10 and out["tasks"][0]["answer_key_built"] is False


def test_sandbox_server_shows_an_attempt_and_refuses_paths_outside_the_run(server_env):
    from mcp_servers import xarray_sandbox as xs
    from mcp_servers.common import ToolError
    make_attempt(server_env, "xarray-b3f5db3728", "gpt-oss-20b", True)
    shown = xs.show_attempt("b3f5db3728", "gpt-oss-20b")
    assert shown["result"]["solved_strict"] is True and shown["tests_summary"].startswith("3 passed")
    for bad in ("../../etc", "a/b", ".hidden"):
        with pytest.raises(ToolError):
            xs.show_attempt("b3f5db3728", bad)
    with pytest.raises(ToolError, match="not a valid task id"):
        xs.show_attempt("../nope", "x")


def test_grading_needs_the_answer_key_first(server_env):
    from mcp_servers import xarray_sandbox as xs
    from mcp_servers.common import ToolError
    with pytest.raises(ToolError, match="build_answer_key"):
        xs.grade_patch("b3f5db3728", "gpt-oss-20b")


def test_report_numbers_and_files(server_env):
    from mcp_servers import report
    make_attempt(server_env, "xarray-b3f5db3728", "gpt-oss-20b", True, cost=0.02)
    make_attempt(server_env, "xarray-219292f5c8", "gpt-oss-20b", False, cost=0.04)
    make_attempt(server_env, "xarray-b3f5db3728", "qwen3.8-27b", True, cost=0.10, minutes=6)
    s = report.run_summary()
    m = s["models"]["gpt-oss-20b"]
    assert (m["attempts"], m["solved_strict"], m["solve_rate"]) == (2, 1, 0.5)
    assert m["cost_usd"] == 0.06 and m["cost_per_solved"] == 0.06
    assert s["tasks"]["xarray-219292f5c8"] == {"gpt-oss-20b": "not solved"}
    files = report.write_report("Two models <script>tried</script>.")
    html = Path(files["report_html"]).read_text()
    assert "<svg" in html and "&lt;script&gt;" in html and "<script>" not in html
    assert "| gpt-oss-20b | 1/2 |" in Path(files["report_md"]).read_text()
    assert len(Path(files["results_csv"]).read_text().splitlines()) == 4


# ---------- task builder ----------

class FakeGithub:
    def __init__(self, pr_body="Fixes the copy.\n\nCloses #10968"):
        self.calls, self.pr_body = [], pr_body

    def call(self, server, tool, args=None):
        self.calls.append((server, tool))
        if tool == "get_commit":
            return {"sha": args["sha"], "commit": {"message": "Keep lazy data lazy (#10969)\n\nbody"},
                    "files": [{"filename": "xarray/core/variable.py"}, {"filename": "xarray/tests/test_variable.py"}]}
        if tool == "pull_request_read":
            return {"number": args["pullNumber"], "title": "Use `._data` in `Variable._replace`", "body": self.pr_body}
        if tool == "issue_read":
            return {"number": args["issue_number"], "title": "Copy loads data", "body": "It loads."}
        if tool == "search_pull_requests":
            return {"items": [{"number": 5}]}


class FakeClient:
    model_name = "fake"

    def __init__(self, *texts):
        self.texts, self.seen = list(texts), []

    def chat(self, messages, tools):
        self.seen.append(messages)
        return NS(message={"role": "assistant", "content": self.texts.pop(0)}, cost_usd=0.001)


def task_and_cfg(tmp_path):
    from sandbox import Task
    task = Task.load(ROOT / "tasks/xarray/b3f5db3728")
    cfg = {**example(), "repo_path": str(tmp_path / "no-repo")}
    return task, cfg


GOOD = "# Keep lazy data lazy\n\n## What to change\nCopying should not load data.\n\n## Where\nxarray/core/variable.py\n\n## Details\nNone stated."


def test_task_builder_reads_commit_pr_and_issue_through_mcp_and_writes_task_md(tmp_path):
    from task_builder.agent import build_one
    task, cfg = task_and_cfg(tmp_path)
    gh, client = FakeGithub(), FakeClient(GOOD)
    meta = build_one(task, cfg, gh, client, tmp_path / "out", log=lambda *_: None)
    assert [t for _, t in gh.calls] == ["get_commit", "pull_request_read", "issue_read"]
    assert meta["status"] == "usable" and meta["pull_request"] == 10969 and meta["issues"] == [10968]
    assert (tmp_path / "out/task.md").read_text().startswith("# Keep lazy data lazy")
    prompt = client.seen[0][1]["content"]
    assert "Files the change touched: xarray/core/variable.py" in prompt and "test_variable" not in prompt
    assert prompt.index("What the user reported (issue #10968)") < prompt.index("PR title:")


def test_task_builder_drops_a_task_that_names_a_hidden_test_twice(tmp_path):
    from task_builder.agent import build_one
    task, cfg = task_and_cfg(tmp_path)
    bad = GOOD + "\nSee test_explicitly_indexed_array_preserved."
    meta = build_one(task, cfg, FakeGithub(), FakeClient(bad, bad), tmp_path / "out", log=lambda *_: None)
    assert meta["status"] == "dropped" and "hidden test name" in meta["drop_reason"]
    assert not (tmp_path / "out/task.md").exists()


def test_task_builder_retries_once_and_keeps_a_clean_second_try(tmp_path):
    from task_builder.agent import build_one
    task, cfg = task_and_cfg(tmp_path)
    client = FakeClient("not a task", GOOD)
    meta = build_one(task, cfg, FakeGithub(), client, tmp_path / "out", log=lambda *_: None)
    assert meta["status"] == "usable" and len(client.seen) == 2


FIX_DIFF = """diff --git a/xarray/core/variable.py b/xarray/core/variable.py
--- a/xarray/core/variable.py
+++ b/xarray/core/variable.py
@@ -1 +1 @@
-            data = copy.copy(self.data)
+            data = copy.copy(self._data)
"""
CTX = {"files": ["xarray/core/variable.py", "xarray/tests/test_variable.py"],
       "pull_request": {"number": 10969, "title": "Use `._data` in `Variable._replace` (#10969)", "body": ""},
       "issues": [{"number": 10930, "title": "drop_encoding loads data", "body": "MemoryError on big data"}]}


def problems_with(text, diff=FIX_DIFF, ctx=CTX, hidden=()):
    from task_builder.agent import check
    return check(text, diff=diff, hidden_tests=list(hidden), ctx=ctx)


def test_the_check_passes_a_task_that_describes_only_the_problem():
    assert problems_with(GOOD) == []


def test_the_check_catches_a_task_that_says_what_the_fix_changed():
    bad = GOOD.replace("Copying should not load data.", "Copy `self._data` instead of `self.data`.")
    assert any("`self._data`" in p for p in problems_with(bad))


def test_a_name_the_issue_itself_used_is_allowed():
    ctx = {**CTX, "issues": [{"number": 1, "title": "x", "body": "please use self._data"}]}
    bad = GOOD.replace("Copying should not load data.", "Use `self._data`.")
    assert problems_with(bad, ctx=ctx) == []


def test_the_check_catches_the_pr_title_and_code_lines_and_test_names():
    titled = "# Use `._data` in `Variable._replace`\n\n## What to change\nx\n\n## Where\nNot stated.\n\n## Details\nNone stated."
    assert any("pull request's title" in p for p in problems_with(titled, diff=""))
    long_diff = "+++ b/x.py\n+        data = self._data if is_lazy else copy.copy(self.data)\n"
    coded = GOOD + "\nUse `data = self._data if is_lazy else copy.copy(self.data)`."
    assert any("code from the fix" in p for p in problems_with(coded, diff=long_diff))
    assert any("hidden test name" in p for p in problems_with(GOOD + "\ntest_copy_lazy", hidden=["t.py::test_copy_lazy[x]"]))


def test_the_check_catches_a_guessed_file_but_not_a_changed_one():
    guessed = GOOD.replace("xarray/core/variable.py", "xarray/core/variable.py, xarray/backends/zarr.py")
    assert problems_with(guessed) == ["names a file the change and the text never mention: xarray/backends/zarr.py"]


def test_new_names_keep_code_like_names_and_skip_plain_words():
    from task_builder.agent import new_names
    diff = "+++ b/x.py\n-    x = sortby(dims)\n+    reverse = self._sort_for_interp(dims)  # sorted copy\n"
    assert new_names(diff) == {"self._sort_for_interp", "_sort_for_interp"}


# ---------- scripted model ----------

def test_scripted_model_plays_the_coding_agent_script(tmp_path):
    from gateway.scripted_host import Script
    from coding_agent.tools import TOOL_SPECS
    s = Script({"repo_path": str(tmp_path / "xarray"), "run_dir": str(tmp_path / "run")})
    task_md = (ROOT / "tasks/xarray/b3f5db3728/task.md").read_text()
    assert s.task_for(task_md) == ROOT / "tasks/xarray/b3f5db3728"
    msgs = [{"role": "system", "content": "x"}, {"role": "user", "content": task_md}]
    first = s.reply({"model": "scripted", "messages": msgs, "tools": TOOL_SPECS})
    call = first["choices"][0]["message"]["tool_calls"][0]["function"]
    assert call["name"] == "run" and first["usage"]["prompt_tokens"] > 0
    done = msgs + [{"role": "assistant", "content": ""}] * 3
    last = s.reply({"model": "scripted", "messages": done, "tools": TOOL_SPECS})
    assert last["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "finish"


def test_scripted_model_writes_a_task_md_for_the_task_builder():
    from gateway.scripted_host import Script
    from task_builder.agent import SYSTEM
    s = Script({})
    out = s.reply({"messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content":
                   "What the user reported (issue #11): it breaks\n\nFiles the change touched: a.py\n\nPR title: Fix it (#12)"}]})
    text = out["choices"][0]["message"]["content"]
    assert text.startswith("# Problem reported in issue 11\n") and "a.py" in text


def test_a_named_run_folder_must_be_under_runs_or_the_configs_own(server_env, tmp_path):
    from mcp_servers import report
    from mcp_servers.common import ToolError
    make_attempt(server_env, "xarray-b3f5db3728", "m", True)
    assert report.run_summary(str(server_env))["attempts"] == 1        # the config's own folder
    for bad in ("/etc", str(tmp_path / "elsewhere"), str(ROOT / "runs/../..")):
        with pytest.raises(ToolError, match="not allowed"):
            report.run_summary(bad)


def test_the_check_reads_a_real_commit_so_a_bad_github_token_fails_early(key, capsys):
    from gateway.check import check_github
    cfg = example()
    bad = gw("task_builder", lambda *a: reply(
        "failed to get commit: GET https://api.github.com/...: 401 Bad credentials []", is_error=True))
    assert check_github(cfg, bad) is False
    out = capsys.readouterr().out
    assert "FAIL  MCP github" in out and "token is missing or wrong" in out
    good = gw("task_builder", lambda *a: reply({"sha": "x"}))
    assert check_github(cfg, good) is True
    assert "the token works" in capsys.readouterr().out


# ---------- console (ui/) ----------

def test_the_console_is_built_from_run_folders_and_written_with_the_report(server_env):
    from mcp_servers import report
    from ui.build_console import build_data
    a = make_attempt(server_env, "xarray-b3f5db3728", "gpt-oss-20b", True, cost=0.014)
    b = make_attempt(server_env, "xarray-219292f5c8", "gpt-oss-20b", False, cost=0.026)
    (b / "patch.diff").write_text("")                         # an empty change
    data = build_data(example(), [server_env])
    assert [m["key"] for m in data["models"]] == ["gpt-oss-20b"]
    assert data["models"][0]["where"] == "DeepInfra via LiteLLM" and data["models"][0]["group"] == "api"
    cells = data["cells"]["gpt-oss-20b"]
    assert cells["b3f5db3728"]["s"] == "passed" and cells["b3f5db3728"]["k"] == "1/1"
    assert cells["219292f5c8"]["c"] == "made no code changes"
    assert len(data["tasks"]) == 10 and data["funnel"]["attempted"] == 2
    assert next(t for t in data["tasks"] if t["id"] == "b3f5db3728")["title"].startswith("Use `._data`")
    files = report.write_report("")
    html = Path(files["console_html"]).read_text()
    assert "__DATA__" not in html and '"gpt-oss-20b"' in html
    assert html.count("</script>") == 1   # the embedded data cannot close the script early


def test_console_failure_reasons_come_from_grading():
    from ui.build_console import category
    assert category({"solved_strict": True}, False) == "solved"
    assert category({}, True) == "made no code changes"
    assert category({"runtime_errors": ["x"]}, False) == "broke the code (tests could not load)"
    assert category({"existing_tests_broken": ["x"]}, False) == "broke existing behaviour"
    assert category({"solved_wording_ignored": True}, False) == "only an error message's wording differed"
    assert category({}, False) == "incomplete or incorrect fix"
