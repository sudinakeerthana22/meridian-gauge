#!/bin/bash
# WINDOW 1: the gateway. Starts the free scripted model and LiteLLM (models + MCP servers).
# Leave this window open while testing. Ctrl+C stops everything.
#   bash scripts/1_gateway.sh
cd "$(dirname "$0")/.." || exit 1
[ -f .venv/bin/activate ] && source .venv/bin/activate
pip install -q -r requirements.txt 'litellm[proxy]==1.111.1' || exit 1

# A fresh config.yaml from the example (the old one is kept as config.yaml.bak).
[ -f config.yaml ] && cp config.yaml config.yaml.bak
cp config.example.yaml config.yaml

# Keys: typed here, hidden, kept only in this window. Nothing is saved to a file.
# (Meridian Gauge.command asks for them itself and sets MERIDIAN_NO_PROMPT=1.)
if [ -z "$MERIDIAN_NO_PROMPT" ]; then
  if [ -z "$DEEPINFRA_API_KEY" ]; then read -r -s -p "DeepInfra API key (hidden; Enter to skip real models): " DEEPINFRA_API_KEY; echo; fi
  if [ -z "$GITHUB_PERSONAL_ACCESS_TOKEN" ]; then read -r -s -p "GitHub token (hidden; Enter to skip the GitHub MCP server): " GITHUB_PERSONAL_ACCESS_TOKEN; echo; fi
fi
# A pasted key can carry invisible characters (a line ending, or the terminal's paste markers
# ESC[200~ ... ESC[201~); the model host then refuses it ("Forbidden control character ... in
# headers"). Keys never contain spaces or control characters, so remove them.
clean_key() { printf '%s' "$1" | sed $'s/\x1b\\[20[01]~//g' | tr -d '[:space:][:cntrl:]'; }
DEEPINFRA_API_KEY=$(clean_key "$DEEPINFRA_API_KEY")
GITHUB_PERSONAL_ACCESS_TOKEN=$(clean_key "$GITHUB_PERSONAL_ACCESS_TOKEN")
export DEEPINFRA_API_KEY="${DEEPINFRA_API_KEY:-none}" GITHUB_PERSONAL_ACCESS_TOKEN
export LITELLM_MASTER_KEY="${LITELLM_MASTER_KEY:-sk-meridian-local-123}"

if [ -n "$GITHUB_PERSONAL_ACCESS_TOKEN" ]; then
  echo "Getting GitHub's MCP server image..."; docker pull -q ghcr.io/github/github-mcp-server:2.3.0 || exit 1
fi
python -m gateway.litellm_config config.yaml > litellm_config.yaml || exit 1

python -m gateway.scripted_host config.yaml &
SCRIPTED=$!
trap 'kill $SCRIPTED 2>/dev/null' EXIT
echo "Starting LiteLLM on http://localhost:4000 (models at /v1, MCP at /mcp). Wait for 'Uvicorn running'."
LITELLM_ENABLE_MCP_STDIO=true litellm --config litellm_config.yaml --port 4000
