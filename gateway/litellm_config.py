"""Generate the LiteLLM proxy's config from config.yaml, so the model list lives in one place.

    python -m gateway.litellm_config config.yaml > litellm_config.yaml
    litellm --config litellm_config.yaml --port 4000

The proxy then serves every model in config.yaml at one OpenAI-compatible address. Add this to
config.yaml so the gateway client uses it:

    proxy:
      base_url: http://localhost:4000/v1
      api_key_env: LITELLM_MASTER_KEY

Host keys stay in .env (the proxy reads them from the environment); nothing secret is written
to the generated file.
"""
from __future__ import annotations

import sys
from pathlib import Path


def make_litellm_config(config: dict) -> dict:
    model_list = []
    for name, cfg in (config.get("models") or {}).items():
        model_id = cfg.get("model", name)
        params: dict = {}
        params["model"] = f"openai/{model_id}"              # any OpenAI-compatible host
        if cfg.get("base_url"):
            params["api_base"] = cfg["base_url"]
        if cfg.get("api_key_env"):
            params["api_key"] = f"os.environ/{cfg['api_key_env']}"   # a reference, not the key
        if cfg.get("temperature") is not None:
            params["temperature"] = cfg["temperature"]
        # LiteLLM's own price fields, per token, so its spending records match config.yaml
        if "price_in_per_m" in cfg:
            params["input_cost_per_token"] = float(cfg["price_in_per_m"]) / 1_000_000
        if "price_out_per_m" in cfg:
            params["output_cost_per_token"] = float(cfg["price_out_per_m"]) / 1_000_000
        model_list.append({"model_name": name, "litellm_params": params})

    key_env = (config.get("proxy") or {}).get("api_key_env", "LITELLM_MASTER_KEY")
    return {
        "model_list": model_list,
        "general_settings": {"master_key": f"os.environ/{key_env}"},
    }


def main(argv: list[str]) -> int:
    import yaml

    if len(argv) != 2:
        print("usage: python -m gateway.litellm_config config.yaml > litellm_config.yaml",
              file=sys.stderr)
        return 2
    config = yaml.safe_load(Path(argv[1]).read_text(encoding="utf-8")) or {}
    yaml.safe_dump(make_litellm_config(config), sys.stdout, sort_keys=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
