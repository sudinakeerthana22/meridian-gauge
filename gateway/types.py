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


class EmptyReply(Exception):
    """The host answered but sent no reply (some hosts do this when overloaded)."""
