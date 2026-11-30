# Model gateway — spec

Owner: Hanisha. Folder: `gateway/`. Status: built (PR #6); question 6 is still open.

## What it does

The gateway is the one way every part talks to a model. A caller names a model from
`config.yaml`; the gateway sends the request to that model's host, retries temporary errors,
and returns the reply together with tokens, cost, time and the model that actually answered.
Switching models means editing the config, not the code.

It replaced the temporary `OpenAICompatibleClient` in `coding_agent/model_client.py`, which is
removed, so no model call can skip the gateway's checks and log. The coding agent's loop did not change, because the gateway offers the same `chat(messages, tools)`
method and returns the same `ModelReply`.

## What it reads and writes

Reads:
- `config.yaml`: the `models:` list (and `budgets.max_retry_wait_seconds`). Same format as
  `config.example.yaml`.
- `.env`: the API keys, by the name given in each model's `api_key_env`.

Returns, for every call (the `ModelReply` the agent already uses):
`message`, `tool_calls`, `tokens_in`, `tokens_out`, `cost_usd`, `model_served`, plus
`seconds` (time the host took, not counting waits) and `waited_seconds` (time spent waiting out rate limits).

Writes: one line per call to `gateway_calls.jsonl` in the run folder (question 2 below).

Feeds the fields of `examples/attempt.json`: `model_requested`, `model_served`, `host`,
`tokens_in`, `tokens_out`, `cost_usd`.

## The steps, in order

1. Load `config.yaml` and look up the requested model name. Unknown name: stop with an error
   that lists the valid names.
2. Read the API key from the environment variable named by `api_key_env`. Missing: stop with an
   error naming the variable. Keys never appear in the config, the code or the logs.
3. Send the request to the model's `base_url` (OpenAI-compatible), with its temperature.
4. On a temporary error (408, 409, 429, 500, 502, 503, 504, dropped connection, empty
   reply) wait and retry, up to `max_retry_wait_seconds` in total. A daily quota error is not
   retried, and neither is a request that timed out (see "Retrying timeouts" below). Then stop with a clear error saying which model, which host and why.
5. Check the answer: compare the model that answered with the one asked for. A different model
   is rejected with an error (question 1 below).
6. Work out cost: `tokens_in * price_in_per_m + tokens_out * price_out_per_m`, per million tokens.
   Free and self-hosted models have price 0; their GPU cost is computed by the orchestrator
   from `gpu_price_per_hour` (question 3 below).
7. Append the call to `gateway_calls.jsonl` and return the reply.

The Claude API is not part of this version (question 5).

## Files

| File | Purpose |
| --- | --- |
| `gateway/__init__.py` | `load_gateway(config)` and `get_client(model_name)` |
| `gateway/client.py` | The OpenAI-compatible client with retries and the model check |
| `gateway/README.md` | A short note for Keerthana and Zayna: how to call the gateway |
| `tests/test_gateway.py` | Tests below |

## How I will test it ("Done when")

Done when two hosts work by changing only the model name, and a wrong model name is caught.

- Unit tests with a fake host (no internet, no keys): a normal reply is returned with tokens
  and cost; a 429 then success is retried; a daily quota error is not retried; a persistent
  error stops with a clear message; a missing key is named; an unknown model name lists the valid names.
- Wrong-model test: the fake host answers with a different model name; the gateway rejects it.
- Live check: the same script runs against two hosts (Groq and OpenRouter or Ollama) changing
  only the model name in the call.
- The coding agent's existing tests still pass with the gateway swapped in.
- No key appears in any log file or in the repository.

## MCP tools (second step, after the core gateway works)

Status: draft, waiting for approval. Nothing here is built yet.

The team has told the sponsor that MCP is in scope, so the gateway also hosts MCP servers, not
only models. The task builder agent is the first user: it reads commits, pull requests and
linked issues through MCP tools.

Scope:
- The gateway runs MCP servers behind the same LiteLLM proxy that serves the models. First
  server: the GitHub MCP server, **read-only**, so no agent can open issues or push code.
- The task builder agent can use the GitHub tools. The coding agent gets **no MCP tools**: its
  five tools stay inside the sandbox, so model-written code never runs outside it.
- Each agent has its own LiteLLM key. The key decides which MCP tools the agent may use. A
  request for an MCP tool from a key without that permission is refused, and the MCP server
  receives no call.
- Every MCP tool call is logged to `gateway_calls.jsonl`, next to the model calls, as one line
  with `type: "mcp_tool"`, the agent, the tool, the time and whether it was allowed. Tool
  arguments and results are not logged in full, and no key or token ever appears in the log.
- The GitHub token is read from `.env` (name in the config), like the model keys.

New or changed files: `config.yaml` gets an optional `mcp_servers:` list and an optional
`agent_keys:` list (agent name, key name in `.env`, allowed servers); the generated LiteLLM
config carries both. `gateway/mcp.py` holds the small client the task builder calls, and
`tests/test_gateway_mcp.py` holds the tests.

Done when:
- The task builder can list a commit's pull request through the gateway's MCP tool.
- A request from a coding-agent key that asks for an MCP tool is refused.
- Every MCP tool call appears in the gateway log.

How I will test it:
- A tiny fake MCP server with one tool, `get_pull_request`, that returns a canned pull request
  (no internet). Allowed tool: the task builder key gets the canned pull request. Blocked agent:
  a coding-agent key is refused and the fake server receives no call. Logging: every call leaves
  one line in `gateway_calls.jsonl` with the agent, the tool and the time.
- Live check on GitHub with a token: ask for the pull request of xarray commit b3f5db3728,
  "Use `._data` in `Variable._replace` (#10969)". The gateway should return pull request #10969
  from pydata/xarray.
- Read-only check: confirm the GitHub MCP server is set up with read-only permissions.

Questions for the team:
7. **Config format.** Is it OK to add `mcp_servers:` and `agent_keys:` to `config.yaml`? It
   changes a shared format, so the orchestrator owner should approve.
8. **Agent names.** What names do the orchestrator and the task builder use for their agents in
   the log (for example `task_builder`, `coding_agent`)?
9. **GitHub token.** Who creates the read-only token, and does it need access beyond public repositories?

## Open questions for the team

1. **Model-name check.** Hosts often return a slightly different name than the one sent
   (for example a provider prefix or a version suffix). Proposal: add an optional `model:` field
   to each model in `config.yaml` (the host's id; defaults to the config key), and accept the reply if
   the served name equals it after lowercasing and removing the provider prefix. Is a config format change OK?
2. **Call log.** Should the gateway write `gateway_calls.jsonl` itself, or only return the data
   and let the orchestrator write it? The README says parts exchange files in the run folder.
3. **GPU cost.** `attempt.json` has `gpu_hours`. Should the orchestrator compute it from the
   attempt's minutes, or should the gateway track it?
4. **Reuse.** Keerthana's retry code in `coding_agent/model_client.py` already works and is tested. Move
   it into `gateway/` and have the agent import it, or copy it?
5. **Claude API.** Who holds the key and the budget for the last adapter?
6. **Hosts.** Which hosts must work first? Hugging Face's free tier returned 402 for us.
