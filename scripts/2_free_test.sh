#!/bin/bash
# WINDOW 2: the whole flow for $0 (scripted model) on one task, in runs/free-test.
#   bash scripts/2_free_test.sh 2>&1 | tee free_test.log
cd "$(dirname "$0")/.." || exit 1
[ -f .venv/bin/activate ] && source .venv/bin/activate
export LITELLM_MASTER_KEY="${LITELLM_MASTER_KEY:-sk-meridian-local-123}"
sed 's#^run_dir: .*#run_dir: runs/free-test#' config.yaml > config_free.yaml
rm -rf runs/free-test
echo "=== Tests ==="; python -m pytest -q 2>&1 | tail -1
echo "=== Gateway: scripted model + MCP servers ==="
python -m gateway.check config_free.yaml scripted | tee runs_check.txt
SKIP=""
if grep -q "FAIL  MCP github" runs_check.txt; then
  echo "(GitHub MCP not available: using the repository's task.md files, no task builder)"; SKIP="--skip-task-builder"
fi
rm -f runs_check.txt
echo "=== Pipeline (free) ==="
python -m pipeline config_free.yaml --tasks b3f5db3728 --models scripted --agent-model scripted $SKIP
echo "=== Containers left: $(docker ps --filter label=gauge=1 -q | wc -l | tr -d ' ') ==="
[ -f runs/free-test/report/report.html ] && (open runs/free-test/report/report.html 2>/dev/null || true)
echo "Finished $(date)"
