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
