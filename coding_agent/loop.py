"""The agent loop: give a model a task and tools, and stop at finish or a limit.

The instructions, tools and limits are the same for every model. That is what makes the
comparison fair, so change them only by team agreement.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Callable

from .model_client import ModelClient
from .sandbox import Sandbox
from .sandbox import Sandbox as _Sandbox  # noqa: F401  (type of the halfway check)
from .tools import TOOL_SPECS, finish_summary, run_tool, truncate

SYSTEM_PROMPT = (
    "You are working in a Python repository at /work/repo. Make the change the user describes. "
    "You can run commands, read and edit files, and run the tests. There is no internet. "
    "When you are done, call finish."
)
NUDGE = "Use a tool, or call finish."
# Every model is told its budget, and sees what is left after each step: without it, models
# spent their whole budget exploring and never started the change (Dec 2026 runs).
BUDGET_PROMPT = (
    "Your budget for this task: at most {steps} steps (one step is one reply from you), "
    "{minutes:g} minutes and ${cost:.2f}. After each step you will see what is left. "
    "Explore only as much as you need, then make the change and test it: a change that is not "
    "made by the end scores nothing."
)
HALFWAY_REMINDER = (
    "You have used half of your steps and have not changed any source file yet. "
    "Make your change now, then test it."
)


def system_prompt(limits: "Limits") -> str:
    return SYSTEM_PROMPT + " " + BUDGET_PROMPT.format(
        steps=limits.max_steps, minutes=limits.max_minutes, cost=limits.max_cost_usd)


def budget_line(steps: int, limits: "Limits", minutes_used: float, cost: float) -> str:
    left = max(limits.max_minutes - minutes_used, 0)
    return (f"[Budget: step {steps} of {limits.max_steps} used · {left:.0f} min left · "
            f"${max(limits.max_cost_usd - cost, 0):.2f} of ${limits.max_cost_usd:.2f} left]")


def changed_source_files(sandbox: Sandbox) -> list[str]:
    """Files the model has added or changed outside the tests and outside the repository's top
    folder (where scratch scripts go). Used only for the halfway reminder."""
    res = sandbox.run("cd /work/repo && git status --porcelain --untracked-files=all", 60)
    out = []
    for line in (res.output or "").splitlines():
        path = line[3:].strip().split(" -> ")[-1].strip('"')
        parts = path.split("/")
        if len(parts) > 1 and not any("test" in p for p in parts):
            out.append(path)
    return out


@dataclass
class Limits:
    max_steps: int = 50
    max_minutes: float = 60.0
    max_cost_usd: float = 2.0
    command_timeout_seconds: int = 180
    max_tool_output_chars: int = 10_000

    @classmethod
    def from_config(cls, budgets: dict | None) -> "Limits":
        b = budgets or {}
        d = cls()
        return cls(
            max_steps=int(b.get("max_steps", d.max_steps)),
            max_minutes=float(b.get("max_minutes", d.max_minutes)),
            max_cost_usd=float(b.get("max_cost_usd", d.max_cost_usd)),
            command_timeout_seconds=int(b.get("command_timeout_seconds", d.command_timeout_seconds)),
            max_tool_output_chars=int(b.get("max_tool_output_chars", d.max_tool_output_chars)),
        )


@dataclass
class AttemptResult:
    ended: str  # finished | step_limit | time_limit | cost_cap | error
    steps: int
    minutes: float
    tokens_in: int
    tokens_out: int
    cost_usd: float
    model_requested: str
    model_served: str
    messages: list[dict] = field(default_factory=list)
    summary: str = ""
    error: str = ""
    waited_minutes: float = 0.0  # time spent waiting out rate limits (included in `minutes`)
    # For reporting (details.json / calls.jsonl); attempt.json keeps the shared format above.
    started_at: str = ""
    finished_at: str = ""
    tokens_cached: int = 0
    tokens_reasoning: int = 0
    calls: list[dict] = field(default_factory=list)       # one entry per model call
    reasoning: list[dict] = field(default_factory=list)   # the model's thinking per step, when sent
    tool_uses: list[dict] = field(default_factory=list)   # one entry per tool run

    def details(self) -> dict:
        """Everything about the attempt beyond attempt.json, for reports added later."""
        by_tool: dict[str, int] = {}
        for u in self.tool_uses:
            by_tool[u["tool"]] = by_tool.get(u["tool"], 0) + 1
        return {
            "started_at": self.started_at, "finished_at": self.finished_at,
            "ended": self.ended, "error": self.error, "finish_summary": self.summary,
            "steps": self.steps, "minutes": round(self.minutes, 3),
            "waited_minutes": round(self.waited_minutes, 3),
            "model_seconds": round(sum(c.get("seconds", 0) for c in self.calls), 3),
            "tool_seconds": round(sum(u.get("seconds", 0) for u in self.tool_uses), 3),
            "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
            "tokens_cached": self.tokens_cached, "tokens_reasoning": self.tokens_reasoning,
            "reasoning_estimated": any(c.get("reasoning_estimated") for c in self.calls),
            "reasoning_steps_with_text": len(self.reasoning),
            "cost_usd": round(self.cost_usd, 6),
            # the host's own figures, to check ours against (None: the host did not report cost)
            "cost_host_usd": (round(sum(c["cost_host"] for c in self.calls if c.get("cost_host") is not None), 6)
                              if any(c.get("cost_host") is not None for c in self.calls) else None),
            "calls_without_host_cost": sum(1 for c in self.calls if c.get("ok") and c.get("cost_host") is None),
            "models_served": sorted({c["model_served"] for c in self.calls if c.get("model_served")}),
            "calls_served_unverified": sum(1 for c in self.calls if c.get("served_unverified")),
            "tool_counts": by_tool,
            "tool_errors": sum(1 for u in self.tool_uses if u.get("error")),
            "test_runs": sum(1 for u in self.tool_uses if u.get("runs_tests")),
            "nudges": sum(1 for m in self.messages if m.get("role") == "user") - 1,
            "halfway_reminder": any(m.get("content") == HALFWAY_REMINDER for m in self.messages),
            "finish_reasons": sorted({c["finish_reason"] for c in self.calls if c.get("finish_reason")}),
        }

    def attempt_fields(self) -> dict:
        """The agent's share of attempt.json (the orchestrator adds task_id, host, gpu_hours)."""
        return {
            "model_requested": self.model_requested,
            "model_served": self.model_served,
            "ended": self.ended,
            "steps": self.steps,
            "minutes": round(self.minutes, 2),
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cost_usd": round(self.cost_usd, 6),
        }


def run_attempt(task_md: str, sandbox: Sandbox, client: ModelClient, limits: Limits | None = None,
                on_message: Callable[[dict], None] | None = None,
                clock: Callable[[], float] = time.monotonic) -> AttemptResult:
    """Run one attempt. `on_message` is called with every new message, so the caller can save
    the transcript as it goes and keep it even if the process crashes."""
    limits = limits or Limits()
    messages: list[dict] = []
    start = clock()
    steps = tokens_in = tokens_out = cached = reasoning = 0
    cost = 0.0
    served = ""
    started_at = _now()
    calls: list[dict] = []
    tool_uses: list[dict] = []
    thinking: list[dict] = []

    def add(message: dict) -> None:
        messages.append(message)
        if on_message:
            on_message(message)

    def waited() -> float:
        """Seconds the client spent waiting out rate limits. They do not count towards the
        time limit, so a busy host does not cost the model its working time."""
        return float(getattr(client, "waited_seconds", 0) or 0)

    def out_of_time() -> bool:
        return clock() - start - waited() >= limits.max_minutes * 60

    def done(ended: str, summary: str = "", error: str = "") -> AttemptResult:
        return AttemptResult(ended=ended, steps=steps, minutes=(clock() - start) / 60,
                             tokens_in=tokens_in, tokens_out=tokens_out, cost_usd=cost,
                             model_requested=client.model_name, model_served=served,
                             messages=messages, summary=summary, error=error,
                             waited_minutes=waited() / 60, started_at=started_at,
                             finished_at=_now(), tokens_cached=cached, tokens_reasoning=reasoning,
                             calls=calls, tool_uses=tool_uses, reasoning=thinking)

    add({"role": "system", "content": system_prompt(limits)})
    reminded = False
    add({"role": "user", "content": task_md})

    while True:
        # Check every limit before spending another model call.
        if steps >= limits.max_steps:
            return done("step_limit")
        if out_of_time():
            return done("time_limit")
        if cost >= limits.max_cost_usd:
            return done("cost_cap")

        try:
            reply = client.chat(messages, TOOL_SPECS)
        except Exception as e:  # the model or host failed; record it and stop
            calls.append({"step": steps + 1, "time": _now(), "ok": False,
                          "error": f"{type(e).__name__}: {e}"[:500]})
            return done("error", error=f"{type(e).__name__}: {e}")

        steps += 1
        tokens_in += reply.tokens_in
        tokens_out += reply.tokens_out
        cost += reply.cost_usd
        cached += int(getattr(reply, "tokens_cached", 0) or 0)
        reasoning += int(getattr(reply, "tokens_reasoning", 0) or 0)
        served = reply.model_served or served
        calls.append({
            "step": steps, "time": _now(), "ok": True,
            "tokens_in": reply.tokens_in, "tokens_out": reply.tokens_out,
            "tokens_cached": int(getattr(reply, "tokens_cached", 0) or 0),
            "tokens_reasoning": int(getattr(reply, "tokens_reasoning", 0) or 0),
            "reasoning_estimated": bool(getattr(reply, "reasoning_estimated", False)),
            "cost_usd": round(reply.cost_usd, 6),
            "seconds": round(float(getattr(reply, "seconds", 0) or 0), 3),
            "waited_seconds": round(float(getattr(reply, "waited_seconds", 0) or 0), 3),
            "finish_reason": getattr(reply, "finish_reason", "") or "",
            "model_served": reply.model_served,
            "served_unverified": bool(getattr(reply, "served_unverified", False)),
            "cost_host": getattr(reply, "cost_host", None),
            "tools": [c.name for c in reply.tool_calls],
            "text_chars": len(reply.message.get("content") or ""),
        })
        if getattr(reply, "reasoning_text", ""):
            thinking.append({"step": steps, "text": reply.reasoning_text})
        add(reply.message)  # the thinking is not part of it: it is never sent back to the model

        if not reply.tool_calls:
            add({"role": "user", "content": NUDGE})
            continue

        for i, call in enumerate(reply.tool_calls):
            if call.name == "finish":
                add({"role": "tool", "tool_call_id": call.id, "content": "Finished."})
                return done("finished", summary=finish_summary(call.arguments))
            if out_of_time():
                return done("time_limit")
            t_tool = time.monotonic()  # not `clock`: tests drive that one step by step
            output = run_tool(sandbox, call.name, call.arguments, limits.command_timeout_seconds)
            tool_uses.append(_tool_use(steps, call.name, call.arguments, output, time.monotonic() - t_tool))
            content = truncate(output, limits.max_tool_output_chars)
            if i == len(reply.tool_calls) - 1:  # what is left, once per step, after its last tool
                used = (clock() - start - waited()) / 60
                content += "\n\n" + budget_line(steps, limits, used, cost)
            add({"role": "tool", "tool_call_id": call.id, "content": content})

        if not reminded and limits.max_steps >= 4 and steps >= limits.max_steps // 2:
            reminded = True
            try:
                changed = changed_source_files(sandbox)
            except Exception:  # noqa: BLE001  (a reminder is never worth ending the attempt)
                changed = ["?"]
            if not changed:
                add({"role": "user", "content": HALFWAY_REMINDER})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tool_use(step: int, name: str, arguments: str, output: str, seconds: float) -> dict:
    """A short record of one tool run (the full text is in the transcript)."""
    import json
    try:
        args = json.loads(arguments or "{}")
    except ValueError:
        args = {}
    command = str(args.get("command", "")) if isinstance(args, dict) else ""
    path = str(args.get("path", "")) if isinstance(args, dict) else ""
    import re
    text = output or ""
    m = re.match(r"exit code (-?\d+)", text)
    exit_code = int(m.group(1)) if m else None
    timed_out = text.startswith("Command stopped after")
    return {
        "step": step, "tool": name, "seconds": round(seconds, 3),
        "path": path[:300], "command": command[:300],
        "exit_code": exit_code, "timed_out": timed_out,
        "runs_tests": "pytest" in command,
        "output_chars": len(text),
        # a tool error (bad arguments, file not found, ...), a failed command or a timeout
        "error": text.startswith("Error") or timed_out or bool(exit_code),
    }
