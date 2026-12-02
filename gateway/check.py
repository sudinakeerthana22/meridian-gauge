"""Check that every model in run_models answers through the gateway, before a paid run.

    python -m gateway.check config.yaml            # every model in run_models
    python -m gateway.check config.yaml gemma-4-31b

Each model gets one tiny request that offers one tool, so it also shows whether the model can
call tools. It costs a fraction of a cent per model. With MCP set up, it then asks LiteLLM for
each MCP server's tools (free). Exit code 0 means every model answered and every server is up.

    python -m gateway.check config.yaml --mcp-only    # only the MCP servers (free)
    python -m gateway.check config.yaml --agent       # also a two-step dry run as the coding agent

--agent gives each model the coding agent's real instructions and tools, sends back a tool result
and checks the model carries on. That is exactly what every step of an attempt does, so a model
that fails here would fail every task for a reason that has nothing to do with coding. About
2,000 tokens per model (under a cent, even for the largest).
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import GatewayError, load_gateway

TOOLS = [{"type": "function", "function": {
    "name": "read_file", "description": "Read a file in the repository.",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                   "required": ["path"]}}}]
MESSAGES = [{"role": "user", "content": "Use the read_file tool to open README.md."}]


def check_agent(gateway, names: list[str]) -> bool:
    """Two agent steps per model: the first must call one of the agent's tools; the second,
    after the tool's output, must answer without an error (another tool call or text)."""
    from coding_agent import SYSTEM_PROMPT, TOOL_NAMES, TOOL_SPECS
    task = ("Task: the function `double` in /work/repo/calc.py returns x + 2 instead of x * 2. "
            "Fix it. Start by reading the file.")
    all_ok = True
    for name in names:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": task}]
        try:
            client = gateway.get_client(name)
            r1 = client.chat(list(messages), TOOL_SPECS)
            if not r1.tool_calls:
                all_ok = False
                print(f"FAIL  {name} (agent): answered in text instead of calling a tool. Try once more; "
                      f"if it happens again, this model cannot drive the agent and would fail every task.")
                continue
            call = r1.tool_calls[0]
            if call.name not in TOOL_NAMES:
                all_ok = False
                print(f"FAIL  {name} (agent): called an unknown tool {call.name!r}")
                continue
            messages += [r1.message, {"role": "tool", "tool_call_id": call.id,
                                      "content": "def double(x):\n    return x + 2\n"}]
            r2 = client.chat(list(messages), TOOL_SPECS)
        except GatewayError as e:
            all_ok = False
            print(f"FAIL  {name} (agent): {e}")
            continue
        nxt = r2.tool_calls[0].name if r2.tool_calls else "text"
        extra = []
        if getattr(r2, "tokens_cached", 0):
            extra.append(f"cached={r2.tokens_cached}")
        if getattr(r2, "tokens_reasoning", 0):
            extra.append(f"reasoning={r2.tokens_reasoning}")
        cost = r1.cost_usd + r2.cost_usd
        print(f"ok    {name} (agent): step 1 {call.name}, step 2 {nxt}; served={r2.model_served or '?'} "
              f"tokens={r1.tokens_in + r2.tokens_in}+{r1.tokens_out + r2.tokens_out} "
              f"{' '.join(extra) + ' ' if extra else ''}cost=${cost:.5f} time={r1.seconds + r2.seconds:.1f}s")
    return all_ok


def check_tasks(config: dict, root: Path | None = None) -> bool:
    """Every task's commits are in the local repository (repo_path). A copy older than a task
    cannot build that task's answer key, which would only show up partway through a run."""
    import json
    import subprocess
    root = root or Path(__file__).resolve().parent.parent
    repo = Path(config.get("repo_path", "../xarray"))
    if not repo.is_absolute():
        repo = (root / repo).resolve()
    tasks = sorted((root / "tasks" / repo.name).glob("*/task.json"))
    if not (repo / ".git").exists():
        print(f"FAIL  tasks: no git repository at {repo} (repo_path in config.yaml)")
        return False
    missing = []
    for tj in tasks:
        meta = json.loads(tj.read_text())
        for commit in (meta.get("parent"), meta.get("commit")):
            r = subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{commit}^{{commit}}"],
                               capture_output=True)
            if r.returncode:
                missing.append(tj.parent.name)
                break
    if missing:
        print(f"FAIL  tasks: {len(missing)} of {len(tasks)} need commits your copy of {repo.name} does not "
              f"have ({', '.join(missing)}). Update it: cd {repo} && git fetch origin")
        return False
    print(f"ok    tasks: all {len(tasks)} tasks' commits are in {repo}")
    return True


def check(gateway, names: list[str]) -> bool:
    all_ok = True
    for name in names:
        try:
            client = gateway.get_client(name)
            r = client.chat(list(MESSAGES), TOOLS)
        except GatewayError as e:
            all_ok = False
            print(f"FAIL  {name}: {e}")
            continue
        tool = r.tool_calls[0].name if r.tool_calls else "none (answered in text)"
        print(f"ok    {name}: host={client.host} served={r.model_served or '?'} tool call={tool} "
              f"tokens={r.tokens_in}+{r.tokens_out} cost=${r.cost_usd:.6f} time={r.seconds:.1f}s")
    return all_ok


def check_mcp(config: dict) -> bool:
    """Ask the LiteLLM proxy which tools each MCP server offers."""
    import json
    import os
    import urllib.request

    servers = list(((config.get("mcp") or {}).get("servers") or {}))
    proxy = config.get("proxy") or {}
    if not servers or not proxy.get("base_url"):
        return True
    base = proxy["base_url"].rstrip("/").removesuffix("/v1")
    key = os.environ.get(proxy.get("api_key_env", "LITELLM_MASTER_KEY"), "")
    req = urllib.request.Request(f"{base}/mcp-rest/tools/list", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            data = json.loads(resp.read())
    except Exception as e:  # noqa: BLE001 - report any failure to reach the proxy
        print(f"FAIL  MCP: could not list tools through LiteLLM at {base} ({e})")
        return False
    tools: dict[str, list[str]] = {}
    for t in data.get("tools") or []:
        server = (t.get("mcp_info") or {}).get("server_name", "?")
        tools.setdefault(server, []).append(t.get("name", "?"))
    outcomes = data.get("server_outcomes") or {}
    ok = True
    for name in servers:
        if tools.get(name):
            print(f"ok    MCP {name}: {', '.join(sorted(tools[name]))}")
        else:
            ok = False
            print(f"FAIL  MCP {name}: no tools ({(outcomes.get(name) or {}).get('status', 'not listed')}); "
                  "see the LiteLLM window for the reason")
    if tools.get("github"):
        ok = check_github(config) and ok
    return ok


def check_github(config: dict, mcp=None) -> bool:
    """Listing GitHub's tools does not contact GitHub, so a missing or wrong token still lists
    fine. Read one real commit (free) so a token problem shows here, not in the middle of a run."""
    import json
    from pathlib import Path

    from .mcp import McpError, McpGateway

    root = Path(__file__).resolve().parent.parent
    repo_name = Path(config.get("repo_path", "../xarray")).name
    tasks = sorted((root / "tasks" / repo_name).glob("*/task.json"))
    if not tasks:
        return True
    sha = json.loads(tasks[0].read_text())["commit"]
    owner, repo = config.get("github_repo", "pydata/xarray").split("/", 1)
    try:
        mcp = mcp or McpGateway(config, agent="task_builder")
        mcp.call("github", "get_commit", {"owner": owner, "repo": repo, "sha": sha})
    except McpError as e:
        hint = (" (the GitHub token is missing or wrong: restart scripts/1_gateway.sh and paste it again)"
                if "401" in str(e) or "Bad credentials" in str(e) else "")
        print(f"FAIL  MCP github: reading a commit from {owner}/{repo} failed{hint}: {str(e)[:200]}")
        return False
    print(f"ok    MCP github: read commit {sha[:10]} from {owner}/{repo} (the token works)")
    return True


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    gw = load_gateway(argv[1])
    args = argv[2:]
    if args == ["--mcp-only"]:
        return 0 if check_mcp(gw.config) else 1
    tasks_ok = check_tasks(gw.config)
    agent = "--agent" in args
    names = [a for a in args if a != "--agent"] or list(gw.config.get("run_models") or gw.names())
    models_ok = check(gw, names)
    if agent and models_ok:
        print("Dry run as the coding agent (two steps each):")
        models_ok = check_agent(gw, names)
    return 0 if check_mcp(gw.config) and models_ok and tasks_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
