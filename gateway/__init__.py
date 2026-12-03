"""Model gateway: the one way every part of Meridian Gauge talks to a model.

    from gateway import load_gateway
    gw = load_gateway("config.yaml")          # also reads .env
    client = gw.get_client("qwen3.8-27b")     # a name from models: in the config
    reply = client.chat(messages, tools)      # same call the coding agent already makes

See gateway/README.md for the short guide, gateway/SPEC.md for the plan.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from .client import (GatewayClient, GatewayError, GatewayReply, HostError, MissingKeyError,
                     UnknownModelError, WrongModelError, normalize_model_name)
from .types import EmptyReply, ModelReply, ToolCall

__all__ = ["Gateway", "GatewayClient", "GatewayError", "GatewayReply", "HostError",
           "MissingKeyError", "ModelReply", "ToolCall", "EmptyReply", "UnknownModelError",
           "WrongModelError", "get_client", "load_dotenv", "load_gateway", "normalize_model_name"]


def load_dotenv(path: str | Path = ".env") -> None:
    """Put KEY=VALUE lines from .env into the environment. Real environment variables win, and
    empty values are ignored. A missing file is fine."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip("'\"")
        if key and value and key not in os.environ:
            os.environ[key] = value


REQUEST_TIMEOUT_SECONDS = 900  # 15 minutes per model call


class Gateway:
    """Built from config.yaml. If the config has a `proxy:` section, every call goes through the
    LiteLLM proxy at its base_url; otherwise each model's own base_url is called directly."""

    def __init__(self, config: dict):
        self.config = config
        self.models: dict = config.get("models") or {}
        self.proxy: dict = config.get("proxy") or {}
        budgets = config.get("budgets") or {}
        self.retry_wait_seconds = float(budgets.get("max_retry_wait_seconds", 300))
        # How long one model call may take before it is given up (a long thinking step on a busy
        # host). A timed-out call is not retried: the host may already have charged for it;
        # the orchestrator runs the whole attempt again instead (orchestrator/infra.py).
        self.request_timeout = float(budgets.get("request_timeout_seconds", REQUEST_TIMEOUT_SECONDS))
        run_dir = config.get("run_dir")
        self.log_path = Path(run_dir) / "gateway_calls.jsonl" if run_dir else None

    def names(self) -> list[str]:
        return list(self.models)

    def get_client(self, name: str, **overrides) -> GatewayClient:
        """Build the client for a model name. Extra keyword arguments (on_retry, sleep,
        make_openai, ...) go to the client."""
        if name not in self.models:
            raise UnknownModelError(
                f"no model called '{name}' in the config. Valid names: {', '.join(self.names())}")
        cfg = self.models[name]

        options = {"retry_wait_seconds": self.retry_wait_seconds, "log_path": self.log_path,
                   # through LiteLLM, wait a little longer than LiteLLM waits for the host, so its
                   # error (not our own timeout) is what we see
                   "request_timeout": self.request_timeout + (60 if self.proxy else 0)}
        if self.proxy:
            # Through LiteLLM: one address and one key for every model; the proxy holds the
            # host keys. LiteLLM's model_name is the config name (see gateway/litellm_config.py).
            key_env = self.proxy.get("api_key_env")
            api_key = self._key(name, key_env)
            options.update(endpoint_url=self.proxy["base_url"], request_model=name)
        else:
            key_env = cfg.get("api_key_env")
            api_key = self._key(name, key_env)
        options.update(overrides)
        return GatewayClient(name, cfg, api_key, **options)

    client = get_client  # the same method, under the shorter name

    @staticmethod
    def _key(model: str, key_env: str | None) -> str:
        if not key_env:
            return ""
        value = os.environ.get(key_env, "")
        if not value:
            raise MissingKeyError(
                f"model '{model}' needs the environment variable {key_env}, which is not set "
                f"(put it in .env)")
        return value


def load_gateway(config_path: str | Path = "config.yaml", env_path: str | Path | None = ".env") -> Gateway:
    import yaml  # only needed when reading a file

    if env_path:
        load_dotenv(env_path)
    return Gateway(yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {})


@lru_cache(maxsize=4)
def _cached_gateway(config_path: str) -> Gateway:
    return load_gateway(config_path)


def get_client(model_name: str, config_path: str | Path = "config.yaml", **overrides) -> GatewayClient:
    """Shortcut: load config.yaml (once) and return the client for one model."""
    return _cached_gateway(str(config_path)).get_client(model_name, **overrides)
