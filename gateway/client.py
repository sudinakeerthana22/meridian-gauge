"""The gateway's client: one for every model, whether it calls a host directly or goes through
the LiteLLM proxy (see gateway/README.md).

Every client offers the method the coding agent already uses:

    reply = client.chat(messages, tools)

and returns a GatewayReply (a ModelReply plus the time taken). What it adds on top of the
proxy or host:
  - waits out rate limits and brief host errors (gateway/retry.py), and stops at once when a
    daily allowance is used up,
  - rejects a reply from a different model than the one asked for,
  - works out cost from the config's prices,
  - writes one line per call to gateway_calls.jsonl (never message text, never keys).
"""
from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from .retry import call_with_retries, is_daily_quota
from .types import EmptyReply, ModelReply, ToolCall


# ---------- errors ----------

class GatewayError(Exception):
    """Base class: every gateway error says which model and what went wrong."""


class UnknownModelError(GatewayError):
    pass


class MissingKeyError(GatewayError):
    pass


class WrongModelError(GatewayError):
    """The host answered with a different model than the one we asked for."""


class HostError(GatewayError):
    """The host failed, and retrying did not help (or was not worth trying)."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


# ---------- the reply ----------

@dataclass
class GatewayReply(ModelReply):
    """A ModelReply plus timing. It still works anywhere a ModelReply does."""
    seconds: float = 0.0          # time the host took, not counting waits
    waited_seconds: float = 0.0   # time spent waiting out rate limits during this call


# ---------- helpers ----------

def _float(value) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def normalize_model_name(name: str) -> str:
    """Make two spellings of the same model comparable.

    Lowercase; drop a provider prefix ("qwen/qwen3.8-27b" -> "qwen3.8-27b"); drop a tag after a
    colon ("...:free"); drop a trailing date stamp ("claude-x-20260101"). Nothing else is
    forgiven, so a different size or version still counts as a different model.
    """
    n = (name or "").strip().lower()
    n = n.split("/")[-1]
    n = n.split(":")[0]
    return re.sub(r"-\d{8}$", "", n)


def host_label(base_url: str, override: str | None = None) -> str:
    """A short host name for attempt.json: "groq", "openrouter", "runpod", "localhost"."""
    if override:
        return override
    hostname = urlparse(base_url or "").hostname or ""
    if hostname in ("127.0.0.1", "::1") or hostname == "localhost":
        return "localhost"
    if hostname.replace(".", "").isdigit():  # a bare IP address: keep it whole
        return hostname
    parts = hostname.split(".")
    return parts[-2] if len(parts) >= 2 else (hostname or "unknown")


def reasoning_text(msg) -> str:
    """The model's thinking, if the host sent it: a separate field (reasoning_content, as DeepInfra
    and vLLM send it, or reasoning) or <think>...</think> inside the text. Kept for reading only."""
    extra = getattr(msg, "model_extra", None) or {}
    for key in ("reasoning_content", "reasoning"):
        v = getattr(msg, key, None) or extra.get(key)
        if isinstance(v, str) and v.strip():
            return v
    content = msg.content or ""
    if "<think>" in content and "</think>" in content:
        return content.split("<think>", 1)[1].split("</think>", 1)[0]
    return ""


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def price(tokens_in: int, tokens_out: int, price_in_per_m: float, price_out_per_m: float,
          tokens_cached: int = 0, price_cached_per_m: float | None = None) -> float:
    """Cost of one call. tokens_cached is the part of tokens_in the host read from its prompt
    cache; with a cached price in the config it is charged at that rate, as the host bills it.
    Without one, all input is charged at the input price (as before)."""
    if price_cached_per_m is None or not tokens_cached:
        return (tokens_in * price_in_per_m + tokens_out * price_out_per_m) / 1_000_000
    cached = min(tokens_cached, tokens_in)
    return ((tokens_in - cached) * price_in_per_m + cached * price_cached_per_m
            + tokens_out * price_out_per_m) / 1_000_000


# ---------- the client ----------

# Asks the LiteLLM proxy to pass on the model name the host put in its reply. By default the
# proxy replaces it with its own name for the model, which hid a host serving a different model
# (DeepInfra answered requests for Qwen3.8-2.4T with GLM-5.3, Dec 2026).
RAW_MODEL_NAME = {"metadata": {"_complexity_router_return_raw_model_name": True}}


class GatewayClient:
    """Talks to one model through any OpenAI-compatible address: a host directly, or the
    LiteLLM proxy. `cfg` is the model's entry under models: in config.yaml."""

    def __init__(self, name: str, cfg: dict, api_key: str, *, endpoint_url: str | None = None,
                 request_model: str | None = None, request_timeout: float = 900,
                 retry_wait_seconds: float = 300, log_path: str | Path | None = None,
                 on_retry: Callable[[Exception, float], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 make_openai: Callable[..., object] | None = None):
        self.model_name = name                          # the config name, e.g. "qwen3.8-27b"
        self.api_model = cfg.get("model", name)         # the id the host knows it by
        self.request_model = request_model or self.api_model   # what we put in the request
        self.base_url = cfg.get("base_url", "")         # the model's own host (for the host label)
        self.endpoint_url = endpoint_url or self.base_url      # where requests actually go
        self.host = host_label(self.base_url, cfg.get("host")) if self.base_url or cfg.get("host") else "litellm"
        self.price_in_per_m = float(cfg.get("price_in_per_m", 0) or 0)
        self.price_out_per_m = float(cfg.get("price_out_per_m", 0) or 0)
        cached = cfg.get("price_cached_per_m")
        self.price_cached_per_m = None if cached is None else float(cached)
        self.temperature = cfg.get("temperature")
        self.retry_wait_seconds = retry_wait_seconds
        self.log_path = Path(log_path) if log_path else None
        self.on_retry = on_retry
        self._sleep = sleep
        self._clock = clock
        self._api_key = api_key or ""
        self.waited_seconds = 0.0  # total over the client's life; the agent subtracts it from its time limit
        self.attempt = ""          # "<task> / <model>"; the orchestrator sets it so each log line names its attempt

        # The name a reply must carry: the model's own id. Through the proxy we ask for the host's
        # name (RAW_MODEL_NAME); a reply that still carries the proxy's alias did not tell us
        # which model answered, so it is accepted but marked unverified.
        self._via_proxy = bool(endpoint_url)
        self._accepted = {normalize_model_name(self.api_model)}
        self._alias = normalize_model_name(self.request_model) if endpoint_url else None

        if make_openai is None:
            from openai import OpenAI  # imported here so tests do not need the package
            make_openai = OpenAI
        # Retries are done by call_with_retries, which waits longer than the library would.
        self._client = make_openai(base_url=self.endpoint_url, api_key=api_key or "none",
                                   timeout=request_timeout, max_retries=0)
        self.request_timeout = request_timeout

    # -- the one method callers use --
    def chat(self, messages: list[dict], tools: list[dict]) -> GatewayReply:
        waited_this_call = 0.0

        def note_wait(error: Exception, wait: float) -> None:
            nonlocal waited_this_call
            waited_this_call += wait
            self.waited_seconds += wait
            if self.on_retry:
                self.on_retry(error, wait)

        started = self._clock()
        extra: dict = {}
        try:
            message, calls, tin, tout, served, extra = call_with_retries(
                lambda: self._request(messages, tools), self.retry_wait_seconds,
                sleep=self._sleep, on_retry=note_wait)
        except Exception as e:
            elapsed = self._clock() - started
            err = self._wrap(e)
            self._log(ok=False, seconds=max(elapsed - waited_this_call, 0.0),
                      waited=waited_this_call, error=str(err))
            raise err from e

        seconds = max(self._clock() - started - waited_this_call, 0.0)
        unverified = not served or (normalize_model_name(served) == self._alias
                                    and self._alias not in self._accepted)
        cost = price(tin, tout, self.price_in_per_m, self.price_out_per_m,
                     extra.get("tokens_cached", 0), self.price_cached_per_m)
        if served and not unverified and normalize_model_name(served) not in self._accepted:
            err = WrongModelError(
                f"asked {self.host} for '{self.api_model}' (config name '{self.model_name}') "
                f"but '{served}' answered; the reply was rejected")
            # the host still charged for it: keep the tokens and both costs on record
            self._log(ok=False, seconds=seconds, waited=waited_this_call, served=served,
                      tokens_in=tin, tokens_out=tout, cost=cost, error=str(err), extra=extra)
            raise err
        self._log(ok=True, seconds=seconds, waited=waited_this_call, served=served,
                  tokens_in=tin, tokens_out=tout, cost=cost, unverified=unverified, extra=extra)
        return GatewayReply(message=message, tool_calls=calls, tokens_in=tin, tokens_out=tout,
                            cost_usd=cost, model_served=served, seconds=seconds,
                            waited_seconds=waited_this_call, served_unverified=unverified, **extra)

    # -- internals --
    def _request(self, messages: list[dict], tools: list[dict]):
        kwargs = {"model": self.request_model, "messages": messages}
        if tools:
            kwargs["tools"] = tools
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        if self._via_proxy:
            kwargs["extra_body"] = RAW_MODEL_NAME
        r = self._client.chat.completions.create(**kwargs)
        if not r.choices:
            raise EmptyReply("the host sent no reply")
        msg = r.choices[0].message

        calls = [ToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments or "")
                 for tc in (getattr(msg, "tool_calls", None) or [])]
        message: dict = {"role": "assistant", "content": msg.content or ""}
        if calls:
            message["tool_calls"] = [
                {"id": c.id, "type": "function",
                 "function": {"name": c.name, "arguments": c.arguments}} for c in calls]
        usage = getattr(r, "usage", None)
        tin = getattr(usage, "prompt_tokens", 0) or 0
        tout = getattr(usage, "completion_tokens", 0) or 0
        reported = _int(getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", 0))
        thinking = reasoning_text(msg)
        estimated = 0
        if not reported and tout:
            # The host billed the thinking as output but gave no split: output minus what we can see
            # (the visible text and the tool calls), at about 4 characters a token.
            visible = len(msg.content or "") + sum(len(c.name) + len(c.arguments) for c in calls)
            gap = tout - round(visible / 4)
            # only a clear gap counts: a few tokens either way is the rough 4-characters rule
            estimated = gap if gap >= 50 and gap >= tout * 0.25 else 0
        extra = {
            "tokens_cached": _int(getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0)),
            # what the host says it charged for this call (DeepInfra: usage.estimated_cost)
            "cost_host": _float(getattr(usage, "estimated_cost", None)),
            "tokens_reasoning": reported or estimated,
            "reasoning_estimated": bool(estimated and not reported),
            "finish_reason": str(getattr(r.choices[0], "finish_reason", "") or ""),
            "reasoning_text": thinking,
        }
        return message, calls, tin, tout, getattr(r, "model", "") or "", extra

    def _redact(self, text: str) -> str:
        return text.replace(self._api_key, "***") if self._api_key else text

    def _wrap(self, e: Exception) -> Exception:
        if isinstance(e, GatewayError):
            return e
        why = "daily quota used up" if is_daily_quota(e) else f"{type(e).__name__}: {e}"
        return HostError(
            self._redact(f"{self.host} failed for model '{self.model_name}' ({why})"),
            status_code=getattr(e, "status_code", None))

    def _log(self, ok: bool, seconds: float, waited: float, served: str = "",
             tokens_in: int = 0, tokens_out: int = 0, cost: float = 0.0,
             unverified: bool = False, error: str = "", extra: dict | None = None) -> None:
        if not self.log_path:
            return
        line = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "model_requested": self.model_name, "model_served": served, "host": self.host,
            "ok": ok, "tokens_in": tokens_in, "tokens_out": tokens_out,
            "cost_usd": round(cost, 6), "seconds": round(seconds, 3),
            "waited_seconds": round(waited, 3),
        }
        for k, v in (extra or {}).items():
            if (v or (k == "cost_host" and v is not None)) and k != "reasoning_text":  # the thinking itself goes to the attempt's files, not this log
                line[k] = v
        if self.attempt:
            line["attempt"] = self.attempt  # "<task> / <model>", set by the orchestrator
        if unverified:
            line["served_unverified"] = True  # the host did not say which model answered
        if error:
            line["error"] = self._redact(error)
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError as e:  # a log problem must never lose a model reply
            print(f"gateway: could not write {self.log_path}: {e}", file=sys.stderr)
