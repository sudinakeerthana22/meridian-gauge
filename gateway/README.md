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

## Going through LiteLLM

**Proxy mode needs the `litellm` package** (`pip install 'litellm[proxy]'`). It is not in
`requirements.txt`, because direct mode and the tests do not need it.

1. Generate the proxy's config from `config.yaml` (the model list stays in one place):
   `python -m gateway.litellm_config config.yaml > litellm_config.yaml`
2. Start the proxy: `litellm --config litellm_config.yaml --port 4000` 
   Host keys come from `.env`; the proxy reads them from the environment.
3. Add to `config.yaml`:
   ```yaml
   proxy:
     base_url: http://localhost:4000/v1
     api_key_env: LITELLM_MASTER_KEY
   ```
   Every call now goes to the proxy with that one key. Remove the section to call hosts directly.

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
