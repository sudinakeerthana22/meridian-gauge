# MCP servers

Three MCP servers, all run by the LiteLLM proxy (the gateway) and served at
`http://localhost:4000/mcp` with the LiteLLM key. They are configured under `mcp:` in
`config.yaml`; `python -m gateway.litellm_config` turns that into LiteLLM's config.

```
                    LiteLLM proxy (port 4000)
           /v1/chat/completions        /mcp (MCP gateway)
                  │                     │
DeepInfra models ◄┘      ┌──────────────┼──────────────┐
                         ▼              ▼              ▼
                    github         xarray_sandbox     report
                 (GitHub's own,    (ours: hidden      (ours: numbers,
                  read-only)        tests in Docker)   report.md/.html)

task builder ── github ──────────► task.md
coding agent ── no MCP (its five tools run inside the sandbox)
orchestrator ── xarray_sandbox ──► answer key, grade
reporter ────── report (+ xarray_sandbox to look at attempts) ──► report/
```

| Server | Tools | Used by |
|---|---|---|
| `github` | `get_commit`, `search_pull_requests`, `pull_request_read`, `issue_read` | task builder |
| `xarray_sandbox` | `list_tasks`, `build_answer_key`, `grade_patch`, `show_attempt` | orchestrator, reporter, people |
| `report` | `run_summary`, `write_report` | reporter |

## Decisions

- **GitHub:** GitHub's official server (`ghcr.io/github/github-mcp-server:2.3.0`), run with
  Docker in stdio mode with `GITHUB_READ_ONLY=1` and only four tools (`GITHUB_TOOLS`). stdio,
  not HTTP: the HTTP mode has an open bug where read-only is not enforced. Use a fine-grained
  token with public read-only access, so even a bug cannot write.
- **LiteLLM is the MCP gateway**, not a separate MCP server: it runs the servers, enforces each
  server's `allowed_tools`, and is the one address for models and tools.
- **Which agent may use which server** is checked in `gateway/mcp.py` (`mcp.agents` in
  `config.yaml`) before a call reaches LiteLLM. LiteLLM's own per-key permissions need its
  database; this avoids running one.
- **The coding agent gets no MCP.** If it could call `grade_patch` it could read the hidden tests.
- **The report is computed here**, not by a third-party report server (some send data to a hosted
  chart service). The model only writes the short summary; every number comes from code.

## How LiteLLM runs them (checked with LiteLLM 1.111.1)

- stdio servers need `LITELLM_ENABLE_MCP_STDIO=true` in the proxy's environment.
- LiteLLM starts **a new server process for every tool call**, so the servers keep no state:
  everything comes from `config.yaml` and the run folder.
- Tool calls time out after 60 s by default; the generated config sets 1800 s per server
  (grading runs the tests).
- A tool not on a server's `allowed_tools` is refused by LiteLLM.

## Try a tool by hand

```bash
python -m gateway.mcp config.yaml reporter xarray_sandbox list_tasks
python -m gateway.mcp config.yaml reporter xarray_sandbox show_attempt '{"task_id": "b3f5db3728", "model": "gpt-oss-20b"}'
python -m gateway.mcp config.yaml orchestrator xarray_sandbox grade_patch '{"task_id": "b3f5db3728", "model": "my-fix", "patch": "<a unified diff>"}'
python -m gateway.mcp config.yaml task_builder github get_commit '{"owner": "pydata", "repo": "xarray", "sha": "b3f5db3728422b918d514b250d1d78a8cfabf8f6"}'
```

Every call (allowed or refused) is logged in `<run_dir>/gateway_calls.jsonl` with
`"type": "mcp_tool"`. Any MCP client (Claude Desktop, ...) can also use the servers at
`http://localhost:4000/mcp` with header `x-litellm-api-key: Bearer <LITELLM_MASTER_KEY>`.
