# What a run stores (for reporting)

Every run folder (`runs/<name>/`) keeps everything measured, so new reports can be added later
without running any attempt again. Nothing here holds a key or token.

The run folders are not in git (`runs/` is ignored). **Back up the folder of any run you will
report on**, for example `zip -r final-4models.zip runs/final-4models -x '*/sandbox-work/*'`.

## Run level

| File | What it holds |
|---|---|
| `manifest.json` | One entry per orchestrator session (a run continued after a stop adds one): start/end time, status (`finished`, `stopped`), tasks with commits and hidden-test counts, models with API id, host URL, prices and temperature, budgets, sandbox settings, grading path (MCP or in process), and the environment: Meridian Gauge commit and whether it had uncommitted changes, xarray checkout HEAD, sandbox image name and id, Docker, Python and package versions (LiteLLM, openai, mcp, ruff). At the end: attempts graded, solved, cost. |
| `config.yaml` | The config the orchestrator used (and `config.ui.yaml` for runs started from the console). |
| `summary.json` | One line per attempt: solved, ended, cost, minutes. Errors for attempts that failed to run. |
| `gateway_calls.jsonl` | Every model call (time, model asked and served, host, ok, tokens in/out, cached and reasoning tokens (`reasoning_estimated` when the host gave no split and we worked it out as billed output minus the visible text and tool calls), finish reason, cost, seconds, rate-limit wait, error, and `attempt`: which task / model it belongs to) and every MCP tool call (agent, server, tool, allowed, ok, seconds). |
| `ui_run.log` | The pipeline's output, for runs started from the console. |
| `tasks/<task>/answer_key.json` | Hidden tests and the existing tests that must keep passing. |

## Attempt level: `tasks/<task>/attempts/<model>/`

| File | What it holds |
|---|---|
| `attempt.json` | The shared format: model asked/served, host, ended (`finished`, `step_limit`, `time_limit`, `cost_cap`, `error`), steps, minutes, tokens in/out, cost. |
| `details.json` | Everything else about the attempt: task commit and parent, model config and the prices used, budgets, where the task text came from, start/end time, error, the model's finish summary, model time vs tool time, rate-limit waiting, cached and reasoning tokens, tool use by tool, failed tool runs, test runs by the model, nudges, finish reasons. |
| `calls.jsonl` | One line per model call: step, time, tokens (in, out, cached, reasoning), cost, seconds, wait, finish reason, model served, tools it asked for, length of its text. Failed calls too. |
| `reasoning.jsonl` | The model's thinking, one line per step (`step`, `text`), when the host sends it separately (for example DeepInfra's `reasoning_content`). Kept for reading only: it is never sent back to the model. Absent when the model sent none. |
| `tools.jsonl` | One line per tool run: step, tool, seconds, file path or command, exit code, timeout, whether it ran pytest, output length, error. |
| `transcript.jsonl` | The whole conversation, exactly as the model saw it. |
| `task.md` | The exact task text the model was given. |
| `patch.diff` | The model's change. |
| `result.json` | The grade: hidden tests passed/total/failed and which passed, existing tests checked and broken, runtime errors, failure messages, tests seen, timeout, pytest exit code, grading time, solved (strict, and with wording ignored). |
| `grade.log` | The full pytest output from grading. |
| `indicators.json` | The six indicators (not scored): size vs the real fix, unrelated files, test edits, complexity added, new lint, test time vs the real fix. |

### Hosting failures: `tasks/<task>/failed_attempts/<model>-<n>/`

An attempt that ends on an error from the model host (a timeout, a dropped connection, the host
refusing with a 5xx or 429) and whose change does not pass grading is a hosting failure
(`orchestrator/infra.py`). It is not counted as the model failing: reports show it as
"infrastructure: needs a re-run" and leave it out of the model's rates. A request the host turns
down because of the model's own input (`BadRequestError`, too long for the context) still counts
against the model, and an attempt that already passes grading counts as solved.

Starting the same run name again moves each such attempt, with all its files, to
`failed_attempts/<model>-<n>/` and runs it again. Nothing is deleted: the report's Data warnings
list every lost attempt and every earlier try with what it cost. `summary.json` marks them with
`infrastructure_failure`.

### Which model answered, and the host's own cost

Through LiteLLM, every request asks the proxy to pass on the model name the host put in its
reply (by default LiteLLM replaces it with its own name for the model, which hid DeepInfra
answering requests for Qwen3.8-2.4T with GLM-5.3 in Dec 2026). A reply from a different model
stops the attempt (`WrongModelError`); the attempt counts as a hosting failure, not the model's.
A reply that names only the proxy's alias is accepted and marked `served_unverified`.

When the host says what it charged (DeepInfra: `usage.estimated_cost`), each call records it as
`cost_host`, next to our `cost_usd`; `details.json` has `cost_host_usd`, `calls_without_host_cost`,
`models_served` and `calls_served_unverified`. The report's "Model and cost check" table and its
Data warnings compare the two per model (a gap over 10% is flagged). The cost cap still uses
`cost_usd`, worked out from the config prices.

### What the model is told about its budget

The system prompt states the attempt's step, time and cost limits, and the last tool result of
each step ends with what is left, e.g. `[Budget: step 31 of 80 used · 52 min left · $4.10 of $10.00 left]`
(in `transcript.jsonl`). Once, at half the steps, a model that has not changed any source file
(test files and scratch files in the top folder do not count) gets one reminder to make its
change; `details.json` records it as `halfway_reminder`. `gateway_calls.jsonl` has an
`{"type": "attempt_start", "attempt": ...}` line where each attempt starts.

### Cost

`cost_usd` is charged per call: input at `price_in_per_m`, output at `price_out_per_m`, and, when
the model has a `price_cached_per_m`, the cached part of the input (`tokens_cached`) at that price.
`details.json` records the prices used (`price_cached_per_m`, `cost_uses_cached_price`), so the
cost of runs made before cached pricing can be worked out again from `tokens_cached` in `calls.jsonl`.

## Report folder: `report/`

| File | What it holds |
|---|---|
| `report.md`, `report.html`, `console.html` | The reports. |
| `results.csv` | One row per attempt, the fields the current report uses. |
| `summary.json` | The numbers behind the report. |
| `attempts.jsonl` | One record per attempt with **everything** above merged (attempt, details, result, indicators, every call and tool run). Start new reports here. |
| `attempts_full.csv` | The same flattened for spreadsheets: one row per attempt, one column per field (`details.tokens_cached`, `result.existing_tests.broken`, ...). |
| `offline/` | Varsha's standalone report (`report.html`, `report.md`, `results.csv`, `summary.json`): outcomes, cost coverage, paired savings, limitations, data warnings. The same sections are in the main report. |

Rebuild the report folder at any time, without running anything again:
`python -m reporter runs/<name>/config.yaml` (or `runs/<name>/config.ui.yaml`).
