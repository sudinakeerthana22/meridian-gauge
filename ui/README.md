# Console

An interactive page for the demo: pick tasks and models, see the commands, replay the recorded
attempts, and read the report (solve rate, cost against solve rate, time, tokens, every task, why
attempts failed). Everything comes from the pipeline's own files; the page never calls a model.

```bash
python -m ui.build_console config.yaml                        # the config's run_dir -> ui/console.html
python -m ui.build_console config.yaml --runs runs/run-01 runs/gpt20-4tasks
open ui/console.html
```

The reporter also writes it, next to the report: `<run_dir>/report/console.html`.

## Live mode: run the pipeline from the page

`python -m ui.serve` serves the same page with a Start button that runs the real pipeline
(orchestrator, grading through the xarray_sandbox MCP server, reporter). Cells fill in as attempts
are graded, and the pipeline's output shows under the matrix.

```bash
# window 1: the gateway (LiteLLM, MCP servers, scripted model)
scripts/1_gateway.sh
# window 2: the console
export LITELLM_MASTER_KEY='...'            # the same key you typed in window 1
python -m ui.serve config.yaml             # http://localhost:8765
```

- Try it first with only the `scripted` model: it costs nothing. A run with a paid model asks for
  confirmation first, and the budgets you set on the Configuration step apply to every attempt.
- Each run goes to `runs/<run name>/`, with its own `config.ui.yaml` and the pipeline's output in
  `ui_run.log`. Using an earlier run name continues it: graded attempts are not run again.
- Stop works like Ctrl+C: the current attempt ends, every sandbox is removed, and the report step is
  skipped (`python -m reporter runs/<name>/config.ui.yaml` reports on what finished).
- The server listens on 127.0.0.1 only and runs one pipeline at a time.

- `console.tpl.html`: the page (one file, no build step); the data replaces `__DATA__`.
- `build_console.py`: reads `tasks/<repo>/*/task.json`, `task_builder/candidates.jsonl` (titles,
  dates, files), each run folder's `answer_key.json` and `attempts/<model>/{attempt,result}.json`
  and `patch.diff`, and `config.yaml` (models, prices, budgets, sandbox).
- With several run folders, a later folder's attempt replaces an earlier one for the same task and model.

Failure reasons come from grading: an empty change is "made no code changes", test files that fail
to load are "broke the code", a test that passed before and now fails is "broke existing
behaviour", and a fix that is right except for an error message's text is
"only an error message's wording differed".

## Quality, maintainability and performance (not scored)

Pass/fail on the hidden tests is the only score. Alongside it, the report and the console show
16 metrics in three groups, compared with the real fix where that makes sense:

| Group | Metrics |
|---|---|
| Quality | Size ×fix, Unrelated files, Test edits, Broke tests, New lint (`ruff`) |
| Maintainability | Complexity added, Complexity vs fix, Nesting added, Function growth, No docstring, Duplicated lines, MI change (`radon`) |
| Performance | Speed ×fix (test time vs the real fix, solved attempts), Minutes per solve, Steps, Tokens per solve |

The list, what each one means and how it is summarised live in one place,
`mcp_servers/metrics.py`; the report and the console both read it, so they always agree. To show
only some, list their keys under `metrics: show:` in the config. `pip install -r requirements.txt`
installs `ruff` and `radon`; without them New lint and MI change show "–".

The inputs are computed per attempt by `mcp_servers/indicators.py` (needs the local repository,
`repo_path`) and cached as `indicators.json`, with every raw figure: lint counts before and after,
each function touched (lines, nesting and complexity before and after, docstring) and the same
figures for the real fix. A metric added later can be computed from runs already done.
