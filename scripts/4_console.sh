#!/bin/bash
# WINDOW 2: the console. Checks every model and MCP server, then opens the console in your browser,
# where you pick tasks and models and press "Start real run".
#   bash scripts/4_console.sh            # check run_models (a fraction of a cent each), then open
#   bash scripts/4_console.sh --free     # skip the paid check: scripted model only
# Leave window 1 (scripts/1_gateway.sh) running. Ctrl+C here stops the console (and a run in it).
cd "$(dirname "$0")/.." || exit 1
[ -f .venv/bin/activate ] && source .venv/bin/activate
export LITELLM_MASTER_KEY="${LITELLM_MASTER_KEY:-sk-meridian-local-123}"
[ -f config.yaml ] || { echo "No config.yaml: start window 1 first (bash scripts/1_gateway.sh)."; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not running: start Docker Desktop, then run this again."; exit 1; }
docker image inspect gauge-xarray >/dev/null 2>&1 || { echo "No gauge-xarray image: see sandbox/README.md (python -m sandbox build)."; exit 1; }
command -v ruff >/dev/null || echo "(ruff is not installed: the New lint indicator will show '–'. pip install ruff)"

# The console never runs the task builder (it uses each task's own task.md), so the GitHub MCP
# server is optional here: its failure is a note, any other FAIL stops before spending.
mkdir -p runs
if [ "$1" = "--free" ]; then
  echo "=== Checking the free scripted model and the MCP servers ==="
  python -m gateway.check config.yaml scripted --agent 2>&1 | tee runs/check.log
else
  echo "=== Checking every model in run_models: one request each, then a two-step agent dry run ==="
  python -m gateway.check config.yaml --agent 2>&1 | tee runs/check.log
fi
grep -q "FAIL  MCP github" runs/check.log && \
  echo "(The GitHub MCP server is off: fine here, the console uses each task's own task.md.)"
if grep "^FAIL" runs/check.log | grep -qv "MCP github" || ! grep -q "^ok " runs/check.log; then
  echo; echo "Stopped before spending: fix the FAIL lines above (or run with --free to use only the scripted model)."
  exit 1
fi
echo; echo "=== Console: http://localhost:8765 (opening your browser) ==="
(sleep 2; open http://localhost:8765 2>/dev/null || xdg-open http://localhost:8765 2>/dev/null) &
python -m ui.serve config.yaml
