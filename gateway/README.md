# Model gateway

The one way every part talks to a model. Name a model from `config.yaml`; the gateway sends the
request, waits out rate limits, checks that the right model answered, and returns the reply with
tokens, cost and time. Plan: [SPEC.md](SPEC.md).

It is a thin client. It can call each host directly, or call the **LiteLLM proxy**, which reaches
many hosts through one OpenAI-compatible address, holds the host keys and keeps spending records.
The gateway adds what the coding agent needs on top: the wrong-model check, `waited_seconds`, an
immediate stop on a used-up daily allowance, and replies as `ModelReply`.

## How to call it (for Keerthana and Zayna)

```python
from gateway import load_gateway

gw = load_gateway("config.yaml")          # also reads .env for the API keys
client = gw.get_client("qwen3.8-27b")     # any name under models: in config.yaml
reply = client.chat(messages, tools)      # exactly the call the coding agent makes
```

or in one line: `from gateway import get_client; client = get_client("qwen3.8-27b")`.

`messages` and `tools` are in the OpenAI format. `reply` is a `ModelReply` with two extra fields:

| Field | Meaning |
| --- | --- |
| `message`, `tool_calls` | What the model said and the tools it asked for |
| `tokens_in`, `tokens_out`, `cost_usd` | Usage, and cost from the prices in the config |
| `model_served` | The model the host says answered |
| `seconds` | Time the host took, not counting rate-limit waits |
| `waited_seconds` | Time spent waiting out rate limits during this call |

`client.model_name` is the config name (`attempt.json`'s `model_requested`), `client.host` is a
short host name such as `groq`, and `client.waited_seconds` is the total waiting so far (the agent
subtracts it from its time limit).

`python -m coding_agent` already gets its client from the gateway. The agent's loop is unchanged.

## Going through LiteLLM to DeepInfra

All four models (gpt-oss-20b, gpt-oss-120b, Gemma 4 31B, Qwen3.8-27B) are served by DeepInfra,
and every call goes through the LiteLLM proxy. `config.example.yaml` is already set up for this.

1. **Key.** Make a DeepInfra account, set a spending limit (about $20), create an API key, and
   put it in `.env` as `DEEPINFRA_API_KEY=...`. Also set `LITELLM_MASTER_KEY=sk-` followed by
   any long random string you choose (it only protects your own proxy).
2. **Install LiteLLM** (only needed for the proxy, so it is not in `requirements.txt`):
   `pip install 'litellm[proxy]==1.111.1'`
3. **Config.** `cp config.example.yaml config.yaml`, then make the proxy's config from it, so the
   model list lives in one place:
   `python -m gateway.litellm_config config.yaml > litellm_config.yaml`
4. **Start the proxy** in its own terminal, with the keys loaded. `LITELLM_ENABLE_MCP_STDIO=true`
   lets it run the MCP servers ([mcp_servers/README.md](../mcp_servers/README.md)):
   `set -a; source .env; set +a; LITELLM_ENABLE_MCP_STDIO=true litellm --config litellm_config.yaml --port 4000`
5. **Check** (a fraction of a cent): `python -m gateway.check config.yaml`
   Every model should print `ok` and `tool call=read_file`, and every MCP server `ok` with its
   tools. Exit code 0 means all answered.

**Free test model.** `python -m gateway.scripted_host config.yaml` serves a stand-in model
called `scripted` (it applies the task's real change through the agent's tools). Use it with
`--models scripted` to test the whole flow for $0.

The gateway client sends every call to the proxy with the one `LITELLM_MASTER_KEY`; the proxy
holds the DeepInfra key. To skip the proxy and call DeepInfra directly, delete the `proxy:`
section from `config.yaml` (step 4 is then not needed).

Things to know:
- Through the proxy, the reply names the model by our config name (LiteLLM's alias), so the
  wrong-model check can only confirm the proxy's choice. The proxy's config is generated from
  `config.yaml`, which is what makes that safe. Calling DeepInfra directly checks DeepInfra's own id.
- DeepInfra serves Gemma 4 31B in fp8. Say so in the report.
- Prices in `config.example.yaml` were checked on 2026-11-30. Confirm them on each model's
  DeepInfra page before a paid run, and use the standard ids (not `-turbo`, `:flex` or `-Ultra`).
- `qwen3.8-max` (Qwen3.8-Max, 2.4T, hosted by DeepInfra as a Partner model) is the big Qwen for the size
  comparison with `qwen3.8-27b`. The open-weight `Qwen/Qwen3.8-2.4T-A95B` is not used: DeepInfra answers
  it with GLM-5.3 (checked 2026-12-03). `glm-5.3` is in the run as its own model.

## Errors

All inherit from `GatewayError` and say which model and host:

| Error | When |
| --- | --- |
| `UnknownModelError` | The name is not in the config (the message lists the valid ones) |
| `MissingKeyError` | The key's environment variable is not set (the message names it) |
| `WrongModelError` | A different model answered than the one asked for |
| `HostError` | The host kept failing, or the error was not worth retrying (quota, bad key, payment) |

## Config

Same file as `config.example.yaml`, plus one optional field per model: `model:` (the id the host
uses; defaults to the name) and one optional top-level section, `proxy:`. See the comments there.

## The model check

Spellings are compared after lowercasing, dropping a provider prefix (`qwen/`), a `:free` tag and
a trailing date stamp. A different size or version (`-7b`, `-instruct`) is rejected. Through the
proxy, the model's own id or the proxy's alias (the config name) is accepted. If a host does not
say which model answered, the reply is accepted and the log line is marked `"served_unverified": true`.

## The call log

Every call adds one line to `<run_dir>/gateway_calls.jsonl`: model, host, tokens, cost, seconds,
waited seconds, and the error if there was one. It never contains message text or API keys.

## Shared code

The retry code (`gateway/retry.py`) and reply types (`gateway/types.py`) live here, once.
`coding_agent/model_client.py` re-exports them, so older imports still work.

## Tests

`pytest tests/test_gateway.py`. No internet, keys or extra packages needed.
