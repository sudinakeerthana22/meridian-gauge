"""Generate the LiteLLM proxy's config from config.yaml, so the model and MCP lists live in one place.

    python -m gateway.litellm_config config.yaml > litellm_config.yaml
    LITELLM_ENABLE_MCP_STDIO=true litellm --config litellm_config.yaml --port 4000

The proxy then serves every model in config.yaml at /v1 and every MCP server under `mcp.servers`
at /mcp, one address and one key for both. Add this to config.yaml so the gateway uses it:

    proxy:
      base_url: http://localhost:4000/v1
      api_key_env: LITELLM_MASTER_KEY

Keys stay in the environment (.env or `export`): the generated file holds only references such as
`os.environ/DEEPINFRA_API_KEY`, never a key. Generate it from the repository folder: our own MCP
servers are started with this folder and this config.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MCP_TIMEOUT_SECONDS = 1800   # grading runs the tests; LiteLLM's default (60 s) is too short


def model_entries(config: dict) -> list[dict]:
    from gateway import REQUEST_TIMEOUT_SECONDS
    timeout = float((config.get("budgets") or {}).get("request_timeout_seconds", REQUEST_TIMEOUT_SECONDS))
    model_list = []
    for name, cfg in (config.get("models") or {}).items():
        model_id = cfg.get("model", name)
        params: dict = {"model": f"openai/{model_id}"}              # any OpenAI-compatible host
        if cfg.get("base_url"):
            params["api_base"] = cfg["base_url"]
        if cfg.get("api_key_env"):
            params["api_key"] = f"os.environ/{cfg['api_key_env']}"   # a reference, not the key
        else:
            params["api_key"] = "none"                              # a local host needs no key
        if cfg.get("temperature") is not None:
            params["temperature"] = cfg["temperature"]
        params["timeout"] = timeout            # how long LiteLLM waits for the host on one call
        params["num_retries"] = 0              # retrying is the gateway's job (gateway/retry.py): a
                                               # timed-out call is never retried, so never billed twice
        # LiteLLM's own price fields, per token, so its spending records match config.yaml
        if "price_in_per_m" in cfg:
            params["input_cost_per_token"] = float(cfg["price_in_per_m"]) / 1_000_000
        if "price_out_per_m" in cfg:
            params["output_cost_per_token"] = float(cfg["price_out_per_m"]) / 1_000_000
        if "price_cached_per_m" in cfg:
            params["cache_read_input_token_cost"] = float(cfg["price_cached_per_m"]) / 1_000_000
        model_list.append({"model_name": name, "litellm_params": params})
    return model_list


def mcp_entries(config: dict, config_path: Path, cwd: Path) -> dict:
    """LiteLLM's mcp_servers section. Two kinds of server in config.yaml:

    module: mcp_servers.xarray_sandbox     one of ours, run with this Python (stdio)
    command: docker, args: [...]           anything else, e.g. GitHub's own server (stdio)

    `env_from` lists environment variables to hand to the server (by reference), and
    `allowed_tools` is the server-wide allow-list LiteLLM enforces.
    """
    servers = ((config.get("mcp") or {}).get("servers")) or {}
    out = {}
    for name, cfg in servers.items():
        env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
        if os.environ.get("DOCKER_HOST"):
            env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]
        if cfg.get("module"):
            command, args = sys.executable, ["-m", cfg["module"]]
            env.update({"PYTHONPATH": str(ROOT), "MERIDIAN_ROOT": str(cwd),
                        "MERIDIAN_CONFIG": str(config_path)})
        else:
            command, args = cfg["command"], list(cfg.get("args") or [])
        for var in cfg.get("env_from") or []:
            env[var] = f"os.environ/{var}"
        entry: dict = {"transport": "stdio", "command": command, "args": args, "env": env,
                       "timeout": float(cfg.get("timeout", MCP_TIMEOUT_SECONDS))}
        if cfg.get("allowed_tools"):
            entry["allowed_tools"] = list(cfg["allowed_tools"])
        if cfg.get("description"):
            entry["description"] = cfg["description"]
        out[name] = entry
    return out


def make_litellm_config(config: dict, config_path: str | Path = "config.yaml",
                        cwd: str | Path | None = None) -> dict:
    key_env = (config.get("proxy") or {}).get("api_key_env", "LITELLM_MASTER_KEY")
    out: dict = {"model_list": model_entries(config)}
    mcp = mcp_entries(config, Path(config_path).resolve(), Path(cwd or os.getcwd()).resolve())
    if mcp:
        out["mcp_servers"] = mcp
    out["general_settings"] = {"master_key": f"os.environ/{key_env}"}
    return out


def main(argv: list[str]) -> int:
    import yaml

    if len(argv) != 2:
        print("usage: python -m gateway.litellm_config config.yaml > litellm_config.yaml",
              file=sys.stderr)
        return 2
    config = yaml.safe_load(Path(argv[1]).read_text(encoding="utf-8")) or {}
    yaml.safe_dump(make_litellm_config(config, argv[1]), sys.stdout, sort_keys=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
