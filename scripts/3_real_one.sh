#!/bin/bash
# WINDOW 2, after the free test passes: one real model on one task (about $0.02), in runs/run-01.
#   bash scripts/3_real_one.sh 2>&1 | tee real_one.log
cd "$(dirname "$0")/.." || exit 1
[ -f .venv/bin/activate ] && source .venv/bin/activate
export LITELLM_MASTER_KEY="${LITELLM_MASTER_KEY:-sk-meridian-local-123}"
python -m gateway.check config.yaml gpt-oss-20b || { echo "The check failed; stopping before spending."; exit 1; }
python -m pipeline config.yaml --tasks b3f5db3728 --models gpt-oss-20b --agent-model gpt-oss-20b
echo "=== Containers left: $(docker ps --filter label=gauge=1 -q | wc -l | tr -d ' ') ==="
[ -f runs/run-01/report/report.html ] && (open runs/run-01/report/report.html 2>/dev/null || true)
echo "Finished $(date)"
