"""Attempts lost to the model host (DeepInfra timing out, a dropped connection, the host refusing),
not to the model. They are kept, but not counted as the model failing, and the orchestrator runs
them again when the same run is started again.

One rule, used by the orchestrator, the reports and the console:
an attempt is an infrastructure failure when it ended on an error, the error came from the host,
and the change it left does not already pass grading. (If it does pass, the model solved the task
before the host failed, and it counts as solved.)
"""
from __future__ import annotations

import json
from pathlib import Path

# The agent records the error as "<ExceptionName>: <message>". These come from the host, after the
# gateway's own retries; anything else (a wrong model answering, a bug) is not the host's fault.
HOST_ERRORS = ("HostError", "APITimeoutError", "APIConnectionError", "InternalServerError",
               "ServiceUnavailableError", "RateLimitError", "Timeout",
               "WrongModelError")   # the host answered with a different model than asked for
FAILED_DIR = "failed_attempts"   # tasks/<task>/failed_attempts/<model>-<n>/: earlier tries, kept


def _json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


# The host turning down the request itself (too long for the model's context, a malformed call)
# follows from what the model did, so it still counts against the model.
MODEL_CAUSED = ("BadRequestError", "UnprocessableEntityError", "ContextWindowExceededError")


def is_host_error(error: str | None) -> bool:
    text = str(error or "")
    if text.split(":", 1)[0].strip() not in HOST_ERRORS:
        return False
    return not any(name in text for name in MODEL_CAUSED)


def infrastructure_failure(attempt_dir: Path) -> bool:
    attempt = _json(attempt_dir / "attempt.json")
    if attempt.get("ended") != "error":
        return False
    if _json(attempt_dir / "result.json").get("solved_strict"):
        return False
    return is_host_error(_json(attempt_dir / "details.json").get("error"))


def set_aside(attempt_dir: Path) -> Path:
    """Move a lost attempt to tasks/<task>/failed_attempts/<model>-<n>/ before running it again,
    so nothing is deleted and its cost stays on record."""
    keep = attempt_dir.parent.parent / FAILED_DIR
    keep.mkdir(exist_ok=True)
    n = 1
    while (keep / f"{attempt_dir.name}-{n}").exists():
        n += 1
    target = keep / f"{attempt_dir.name}-{n}"
    attempt_dir.rename(target)
    return target


def earlier_failures(run: Path) -> list[dict]:
    """Every attempt set aside after a hosting error, with what it cost."""
    out = []
    for folder in sorted(run.glob(f"tasks/*/{FAILED_DIR}/*")):
        attempt = _json(folder / "attempt.json")
        details = _json(folder / "details.json")
        out.append({"task_id": folder.parent.parent.name, "model": folder.name.rsplit("-", 1)[0],
                    "folder": str(folder), "cost_usd": attempt.get("cost_usd") or 0,
                    "steps": attempt.get("steps"), "error": (details.get("error") or "")[:200]})
    return out
