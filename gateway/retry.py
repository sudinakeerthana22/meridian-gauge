"""Waiting out rate limits and brief host errors. Used by the gateway's clients and re-exported
by the coding agent's temporary client."""
from __future__ import annotations

import time
from typing import Callable, TypeVar

T = TypeVar("T")

# Errors worth waiting out: rate limits, busy or failing hosts, dropped connections, empty replies.
# A request that timed out on our side is NOT retried (APITimeoutError): on a paid host it may
# already have been charged, so a retry could bill twice (decision recorded in SPEC.md).
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504}
RETRY_ERROR_NAMES = {"APIConnectionError", "EmptyReply"}


def is_daily_quota(error: Exception) -> bool:
    """A daily allowance is used up (OpenRouter: "free-models-per-day"). Waiting minutes will
    not help; it only resets the next day."""
    text = str(error).lower()
    return "per-day" in text or "per day" in text or "daily limit" in text


def is_retryable(error: Exception) -> bool:
    if is_daily_quota(error) or is_host_timeout(error):
        return False
    return (getattr(error, "status_code", None) in RETRY_STATUS
            or type(error).__name__ in RETRY_ERROR_NAMES)


def is_host_timeout(error: Exception) -> bool:
    """Through LiteLLM, the host timing out comes back as a 408 saying "litellm.Timeout". It is the
    same as our own timeout: the host may have charged for it, so it is not retried either."""
    return getattr(error, "status_code", None) == 408 and "timeout" in str(error).lower()


def wait_before_retry(error: Exception, retry: int) -> float:
    """Seconds to wait before retry number `retry` (1, 2, ...): what the host asks for in its
    Retry-After header if it says, otherwise 5, 10, 20, 40, then 60 seconds; never over 60."""
    response = getattr(error, "response", None)
    try:
        asked = float(response.headers.get("retry-after"))
    except (AttributeError, TypeError, ValueError):
        asked = None
    wait = asked if asked is not None and asked >= 0 else 5 * 2 ** (retry - 1)
    return min(wait, 60.0)


def call_with_retries(fn: Callable[[], T], max_wait_seconds: float = 300,
                      sleep: Callable[[float], None] = time.sleep,
                      on_retry: Callable[[Exception, float], None] | None = None) -> T:
    """Call fn(); on a rate limit or other temporary host error, wait and try again, until the
    total waiting would pass max_wait_seconds. Then, or on any other error, raise it."""
    waited = 0.0
    retry = 0
    while True:
        try:
            return fn()
        except Exception as e:
            retry += 1
            wait = wait_before_retry(e, retry)
            if not is_retryable(e) or waited + wait > max_wait_seconds:
                raise
            if on_retry:
                on_retry(e, wait)
            sleep(wait)
            waited += wait
