"""The reply types every model client returns. They live in the gateway because the gateway
is where model replies are produced; the coding agent re-exports them."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON text, exactly as the model sent it


@dataclass
class ModelReply:
    message: dict  # the assistant message, ready to append to the conversation
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    model_served: str = ""
    # Extra usage details, when the host reports them (0 / "" otherwise). Kept for reporting.
    tokens_cached: int = 0        # input tokens read from the host's prompt cache (part of tokens_in)
    tokens_reasoning: int = 0     # output tokens spent on hidden reasoning (part of tokens_out)
    finish_reason: str = ""       # "stop", "tool_calls", "length", ...
    reasoning_estimated: bool = False  # tokens_reasoning worked out by us: the host gave no split
    reasoning_text: str = ""      # the model's thinking, when the host sends it (never sent back)
    cost_host: float | None = None   # what the host says it charged (None: the host does not say)
    served_unverified: bool = False  # the reply did not say which model answered


class EmptyReply(Exception):
    """The host answered but sent no reply (some hosts do this when overloaded)."""
