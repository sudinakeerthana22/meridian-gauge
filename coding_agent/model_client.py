"""How the agent talks to a model.

The loop depends only on the ModelClient interface: one `chat(messages, tools)` method. The
model gateway (part 2, gateway/) provides it; see gateway/README.md. Every model call goes through
the gateway, so the wrong-model check and the call log cannot be skipped.

The reply types and the retry code now live in gateway/ (one copy). They are re-exported here
so existing imports keep working.
"""
from __future__ import annotations

import json
from typing import Protocol

from gateway.retry import (RETRY_ERROR_NAMES, RETRY_STATUS, call_with_retries, is_daily_quota,
                           is_retryable, wait_before_retry)
from gateway.types import EmptyReply, ModelReply, ToolCall

__all__ = ["EmptyReply", "ModelClient", "ModelReply", "RETRY_ERROR_NAMES", "RETRY_STATUS",
           "ToolCall", "call_with_retries", "is_daily_quota", "is_retryable",
           "message_to_json", "wait_before_retry"]


class ModelClient(Protocol):
    model_name: str

    def chat(self, messages: list[dict], tools: list[dict]) -> ModelReply: ...


def message_to_json(message: dict) -> str:
    return json.dumps(message, ensure_ascii=False)
