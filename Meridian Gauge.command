#!/bin/bash
# Double-click this file (in Finder) to start Meridian Gauge: it starts the gateway (LiteLLM, the
# MCP servers and the free scripted model), checks every model, and opens the console in your
# browser, where you pick tasks and models and press "Start real run".
# Keep this window open while you use the console. Close it (or press Ctrl+C) to stop everything.
# The first time, macOS may ask you to confirm: right-click the file, choose Open, then Open.
cd "$(dirname "$0")" || exit 1
echo "Meridian Gauge"
echo "=============="

# A pasted key can carry invisible characters (a line ending, or the terminal's paste markers
# ESC[200~ ... ESC[201~); the model host then refuses it ("Forbidden control character ... in
# headers"). Keys never contain spaces or control characters, so remove them.
clean_key() { printf '%s' "$1" | sed $'s/\x1b\\[20[01]~//g' | tr -d '[:space:][:cntrl:]'; }

# Stop everything this window started when it closes.
cleanup() { trap - EXIT INT TERM HUP; echo; echo "Stopping..."; kill 0 2>/dev/null; }
trap cleanup EXIT INT TERM HUP

if ! docker info >/dev/null 2>&1; then
  echo "Docker is not running. Start Docker Desktop, wait until it says it is running, then double-click this file again."
  read -r -p "Press Enter to close." _; exit 1
fi

export LITELLM_MASTER_KEY="${LITELLM_MASTER_KEY:-sk-meridian-local-123}"
if curl -s -o /dev/null -w "%{http_code}" http://localhost:4000/health/liveliness 2>/dev/null | grep -q 200; then
  echo "The gateway is already running (another window): using it."
  FREE=""
  [ -f config.yaml ] || { echo "No config.yaml yet: close the other gateway window and try again."; exit 1; }
else
  echo "Keys are typed here, hidden, and kept only in this window (never saved to a file)."
  read -r -s -p "DeepInfra API key (Enter = free scripted model only): " DEEPINFRA_API_KEY; echo
  read -r -s -p "GitHub token (Enter = skip; only the task builder needs it): " GITHUB_PERSONAL_ACCESS_TOKEN; echo
  DEEPINFRA_API_KEY=$(clean_key "$DEEPINFRA_API_KEY")
  GITHUB_PERSONAL_ACCESS_TOKEN=$(clean_key "$GITHUB_PERSONAL_ACCESS_TOKEN")
  export DEEPINFRA_API_KEY GITHUB_PERSONAL_ACCESS_TOKEN MERIDIAN_NO_PROMPT=1
  FREE=""; [ -z "$DEEPINFRA_API_KEY" ] && FREE="--free"
  mkdir -p runs
  echo "Starting the gateway (first time: installs packages, about a minute). Log: runs/gateway.log"
  bash scripts/1_gateway.sh > runs/gateway.log 2>&1 &
  for i in $(seq 90); do
    sleep 2
    curl -s -o /dev/null -w "%{http_code}" http://localhost:4000/health/liveliness 2>/dev/null | grep -q 200 && break
    if ! jobs %1 >/dev/null 2>&1; then break; fi
  done
  if ! curl -s -o /dev/null -w "%{http_code}" http://localhost:4000/health/liveliness 2>/dev/null | grep -q 200; then
    echo "The gateway did not start. The end of runs/gateway.log:"; tail -20 runs/gateway.log
    read -r -p "Press Enter to close." _; exit 1
  fi
  echo "Gateway running on http://localhost:4000."
fi

echo
bash scripts/4_console.sh $FREE
status=$?
if [ $status -ne 0 ]; then
  echo; read -r -p "Something above needs fixing (see the FAIL lines). Press Enter to close." _
fi
