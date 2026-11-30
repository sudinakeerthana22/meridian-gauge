# Coding agent (part 3)

The thing Meridian Gauge measures: one model, one task, five tools,
inside the sandbox. [`SPEC.md`](SPEC.md) holds the instructions, tools, rules and limits
every model gets.

It does not start or delete sandboxes, save the code changes, or grade anything. The
orchestrator and the sandbox (part 1) do those.

## What it reads and writes

| | What | Format |
| --- | --- | --- |
| Reads | The task | `task.md` (see `examples/task.md`) |
| Reads | A running sandbox | A container started by the sandbox part, with the repo copy at `/work/repo` |
| Reads | A model to talk to | The model gateway (`gateway/`): anything with `chat(messages, tools)` |
| Reads | Limits | `budgets` in `config.yaml` |
| Writes | The conversation | `transcript.jsonl`, saved after every message |
| Writes | How the attempt ended | The agent's fields of `attempt.json`: `model_requested`, `model_served`, `ended`, `steps`, `minutes`, `tokens_in`, `tokens_out`, `cost_usd` |

| File | What it holds |
| --- | --- |
| `loop.py` | The loop, the fixed instructions, and the limits |
| `tools.py` | The five tools (`run`, `read`, `write`, `replace`, `finish`) |
| `sandbox.py` | How the agent reaches a running container, and the inside-the-repo path check |
| `model_client.py` | The interface the loop needs (the model gateway provides it) |
| `__main__.py` | Run the agent on one task from the command line |

## Try it on one task

Needs a running sandbox container (part 1) and a model listed in `config.yaml`.

```bash
python -m coding_agent --config config.yaml --model qwen3.8-27b \
    --task examples/task.md --container gauge-try-1 --out runs/try-1
```

It writes `runs/try-1/transcript.jsonl` (saved as it goes) and `runs/try-1/attempt.json`.
Saving the code changes as `patch.diff` and grading them are the orchestrator's and the
sandbox's jobs.

If the host is rate-limited or briefly down (429, 5xx, dropped connections), each
model call waits and tries again: 5, 10, 20, 40, then 60 seconds, or what the host's
`Retry-After` asks, until `max_retry_wait_seconds` in `budgets` (default 300) is used up.
Waiting does not count towards `max_minutes`, and the command prints how long it waited.
Other errors stop at once, such as an unknown model, a request that timed out (on a paid host it may
already have been charged, so it is not retried) or a used-up daily allowance
(OpenRouter's `free-models-per-day`), which only resets the next day.

## Tests

`pytest tests/test_coding_agent.py` runs without Docker or a model: a scripted stand-in model and an
in-memory stand-in sandbox check every limit and error path.
