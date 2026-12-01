"""Shared setup for our MCP servers.

LiteLLM starts a new server process for every tool call, so the servers keep nothing in memory:
everything they know comes from config.yaml and the run folder. LiteLLM passes two environment
variables (see gateway/litellm_config.py): MERIDIAN_ROOT, the folder the commands are run from
(relative paths in config.yaml are relative to it), and MERIDIAN_CONFIG, the config file.
"""
from __future__ import annotations

import os
from pathlib import Path

try:  # MCP Python SDK 2.x renamed FastMCP to MCPServer
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover - SDK 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore
    from mcp.server.fastmcp.exceptions import ToolError  # type: ignore

# Raise ToolError for failures the caller should read (bad task id, no answer key, ...): its
# message reaches the caller. Any other exception shows only "Error executing tool <name>".

ROOT = Path(__file__).resolve().parent.parent


def load_config() -> dict:
    import yaml

    root = os.environ.get("MERIDIAN_ROOT")
    if root:
        os.chdir(root)
    path = Path(os.environ.get("MERIDIAN_CONFIG", "config.yaml"))
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def run_dir(cfg: dict, requested: str = "") -> Path:
    """The run folder: the config's, or one the caller names (for example a separate folder for a
    free test run). A named folder must be the config's own or sit under <repo>/runs/."""
    configured = Path(cfg.get("run_dir", "runs/run-01"))
    if not requested:
        return configured
    want = Path(requested).resolve()
    runs = (Path.cwd() / "runs").resolve()
    if want == configured.resolve() or want.is_relative_to(runs):
        return want
    raise ToolError(f"run folder {requested!r} is not allowed (use one under {runs})")


def safe_name(value: str, what: str) -> str:
    """Task ids and model names become folder names: refuse anything that could leave the run
    folder."""
    if not value or "/" in value or "\\" in value or value.startswith(".") or len(value) > 80:
        raise ToolError(f"not a valid {what}: {value!r}")
    return value


def tail(path: Path, lines: int) -> str:
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(text[-max(1, min(lines, 400)):])


def pytest_summary(path: Path) -> str:
    """pytest's last summary line ("542 passed, 71 skipped ... in 11.19s"), if any."""
    import re

    if not path.exists():
        return ""
    for line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        if re.search(r"\d+ (passed|failed|errors?)\b", line):
            return line.strip(" =")
    return ""
