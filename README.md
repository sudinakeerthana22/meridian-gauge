# Meridian Gauge

Given a repo, identifies which open weight models can solve bugs instead of using commercial agents on everything. 

It replays coding tasks that were already done with AI help in a repository, gives
each model the same task in a sealed sandbox, and grades the result with the tests written
alongside the original change. This helps in creating and extending rules that can used for efficient token routing.

The build guide (what each part does, step by step) is in the team's
[Meridian Gauge — Team Build Guide](https://claude.ai/artifact/1xNchZGSHAxETLbTxS13mB). Read it before writing code.

## Parts

Each part has its own folder. The first file in a new part's folder is `SPEC.md`, approved in
a pull request before any code is written (see the build guide).

| Folder | Part |
| --- | --- |
| `sandbox/` | Sandbox and test runner |
| `gateway/` | Model gateway (LiteLLM: models on DeepInfra, and the MCP gateway) |
| `coding_agent/` | Coding agent |
| `orchestrator/` | Orchestrator |
| `task_builder/` | Task builder agent (turns commits into fair tasks, reads GitHub through MCP) |
| `reporter/` | Reporter agent (report through the report MCP server); `reporter/offline.py` is the standalone reporter (Varsha), also used for the main report's outcome, savings, limitations and warnings sections |
| `mcp_servers/` | Our MCP servers: `xarray_sandbox` and `report` ([README](mcp_servers/README.md)) |
| `pipeline/` | The whole flow in one command |

## Run it from the console (the usual way)

**On a Mac: double-click `Meridian Gauge.command`** in Finder. It asks for your DeepInfra key
(hidden; press Enter for the free scripted model only), starts the gateway, checks every model and
opens the console in your browser. Keep its window open while you work; closing it stops
everything. The first time, macOS may ask to confirm: right-click the file, Open, then Open.
Docker Desktop must be running.

The same, from two terminal windows:

```bash
bash scripts/1_gateway.sh       # window 1: gateway (types your keys, hidden); leave it open
bash scripts/4_console.sh       # window 2: checks every model and MCP server, then opens the console
```

`4_console.sh` first runs a cheap check (under a cent a model): each model in `run_models` must
answer, call one of the agent's tools and carry on after the tool's output, the same as every step
of an attempt. It stops before any spending if one fails. Then the console opens at
http://localhost:8765: pick tasks and models (the four in `run_models` are selected), check the
run plan's cost estimate, and press **Start real run**. Use `bash scripts/4_console.sh --free` to
try everything with the free scripted model only.

## Run it from the command line

With the LiteLLM proxy running ([gateway/README.md](gateway/README.md)) and Docker:

```bash
python -m gateway.check config.yaml --agent                          # models, tool use, MCP servers
python -m pipeline config.yaml --tasks b3f5db3728 --models scripted --agent-model scripted   # free
python -m pipeline config.yaml --tasks bdefbed7b6                    # one small task x run_models (~$2)
python -m pipeline config.yaml                                       # all tasks x run_models
```

The report is written to `<run_dir>/report/report.html`.

Shared by everyone: `examples/` (the file formats parts pass to each other), `tasks/` (the
tasks, one folder each) and `tests/`.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pip install 'litellm[proxy]==1.111.1'   # the gateway's proxy and MCP gateway
cp .env.example .env               # then add your own API keys
cp config.example.yaml config.yaml
docker run --rm hello-world        # Docker must work
pytest                             # checks the example files load
```

Clone the repository under test next to this one: `git clone https://github.com/pydata/xarray.git`.

## How the parts connect

Parts never call each other. Each one reads files from the run folder and writes files back,
in the formats shown in `examples/`. Change those formats only by team agreement.

```text
runs/<run-id>/
  config.yaml, manifest.json       orchestrator (manifest: code version, tasks, models, prices, environment)
  gateway_calls.jsonl              gateway (every model call and MCP tool call)
  candidates.jsonl                 task builder
  tasks/<task-id>/
    task.md, task.meta.json        task builder
    answer_key.json                sandbox (answer-key mode)
    attempts/<model>/
      patch.diff, transcript.jsonl coding agent
      attempt.json, details.json   orchestrator (details: timing, cached/reasoning tokens, tool use)
      calls.jsonl, tools.jsonl     orchestrator (one line per model call / tool run)
      task.md                      the exact task text the model saw
      result.json, grade.log       sandbox (grade mode)
      indicators.json              reporter (not scored)
  report/                          reporter (attempts.jsonl and attempts_full.csv hold everything)
```

Everything a report could need is stored; see [docs/RUN_DATA.md](docs/RUN_DATA.md) for every
file and field. `runs/` is not in git, so back up the folders of runs you report on.

## Team rules

- One pull request per change, reviewed by someone from another area.
- Never commit API keys. They go in `.env`, which git ignores.
- Model-written code runs only inside the sandbox, never directly on a laptop.
- Practise on xarray commit `b3f5db3728` first: every model solved it.
