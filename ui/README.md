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

## Earlier runs in the live console

The live console (`python -m ui.serve`) loads every run folder in `runs/` that has graded
attempts, so the Tasks step's **With results**, **Solved by ≥1** and **Solved by none** and the
model cards' recorded results cover all your runs (a later result for the same task and model wins).
Refresh the page to pick up runs finished since. The counts leave out the free `scripted` model,
which applies the real fix. Pass `--runs runs/<name> ...` to show only some runs.

## Downloading the report

The Report step has one **Download** menu: **Save as PDF** (prints only the report), **Report
(HTML)**, **Data (CSV)** (every field, one row per attempt) and **Copy as Markdown**. Live, the
files come from `python -m ui.serve` once the run has written them (until then they are greyed
out); in the offline `console.html` they are the files next to it. The run's other files (results
summary, Markdown, JSON lines, Varsha's standalone report) stay in its `report/` folder.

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

## Quality and performance indicators (not scored)

Pass/fail on the hidden tests is the only score. Alongside it, the report and the console show
automatic indicators from `mcp_servers/indicators.py`, compared with the real fix:

| Indicator | How |
|---|---|
| Size ×fix | median lines changed ÷ the real fix's (code files only) |
| Unrelated | attempts changing code files the real fix did not touch |
| Test edits | attempts that edited test files (grading ignores them) |
| Cx added / Cx vs fix | cyclomatic complexity added to the changed files (Python `ast`), and minus the real fix's |
| New lint | new `ruff` findings in the changed files (`pip install ruff`; shows "–" without it) |
| Speed ×fix | median test-run time ÷ the real fix's, solved attempts only |

They need the local repository (`repo_path`) and are cached as `indicators.json` in each attempt
folder. Calibrated quality, maintainability and performance scoring is outside the MVP.
