# Orchestrator (guide step 4)

One command that runs every task for every model, in order, and can resume. No AI in it.

```bash
python -m orchestrator config.yaml                                   # all tasks x run_models
python -m orchestrator config.yaml --tasks b3f5db3728 --models gpt-oss-20b   # one pair
```

For each task it builds the answer key once. For each model it starts a fresh sandbox, runs the
coding agent, grades the change and removes the sandbox (also on Ctrl+C). A pair whose
`result.json` exists is skipped, so running the same command again continues where it stopped.
Files go under `run_dir` as shown in the main README; `summary.json` has one line per pair.

Done when:
- [ ] one command runs `b3f5db3728` for one model and leaves every expected file
- [ ] stopping halfway and rerunning finishes the rest without redoing work
- [ ] no containers are left running afterwards (`docker ps` is empty)

Tested offline in `tests/test_orchestrator.py` (stand-in sandbox and agent); the boxes are for
the real run.
