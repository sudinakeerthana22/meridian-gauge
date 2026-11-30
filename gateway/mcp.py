"""MCP through the gateway: agents call MCP tools through the LiteLLM proxy, which runs the servers.

    from gateway.mcp import load_mcp
    mcp = load_mcp("config.yaml", agent="task_builder")
    commit = mcp.call("github", "get_commit", {"owner": "pydata", "repo": "xarray", "sha": "..."})

Two checks guard every call:
  1. this file: the agent may only use the servers listed for it under `mcp.agents` in
     config.yaml (the coding agent gets none). A refused call never reaches the proxy.
  2. LiteLLM: each server's `allowed_tools`; anything else is refused by the proxy.
Every call (allowed or refused) adds one line to gateway_calls.jsonl with "type": "mcp_tool":
agent, server, tool, ok, seconds. Arguments and results are never logged, and neither are keys.

Calls use LiteLLM's MCP REST endpoint (/mcp-rest/tools/call), so no MCP client library is
needed here. People and other MCP clients (Claude Desktop, ...) can use the same servers at
http://localhost:4000/mcp with the LiteLLM key.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .client import GatewayError


class McpError(GatewayError):
    """An MCP tool call failed (refused, the server failed, or the tool reported an error)."""


class McpNotAllowed(McpError):
    """The agent is not allowed to use that server, or the tool is not on the allow-list."""


def _post_json(url: str, body: dict, headers: dict, timeout: float) -> tuple[int, Any]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"detail": raw.decode(errors="replace")[:500]}
    except urllib.error.URLError as e:
        raise McpError(f"could not reach the LiteLLM proxy at {url} ({e.reason}). Is it running?") from None


def _decode(result: dict) -> Any:
    """MCP returns a list of content parts; our servers and GitHub's return JSON text."""
    if result.get("structuredContent") not in (None, {}):
        sc = result["structuredContent"]
        return sc.get("result", sc) if isinstance(sc, dict) and list(sc) == ["result"] else sc
    texts = [c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text"]
    text = "\n".join(texts)
    try:
        return json.loads(text)
    except ValueError:
        return text


class McpGateway:
    def __init__(self, config: dict, agent: str, *,
                 post: Callable[[str, dict, dict, float], tuple[int, Any]] = _post_json):
        self.agent = agent
        mcp_cfg = config.get("mcp") or {}
        self.servers: dict = mcp_cfg.get("servers") or {}
        agents: dict = mcp_cfg.get("agents") or {}
        if agent not in agents:
            raise McpNotAllowed(f"agent '{agent}' is not listed under mcp.agents in the config "
                                f"(listed: {', '.join(agents) or 'none'})")
        self.allowed: list[str] = list(agents.get(agent) or [])
        proxy = config.get("proxy") or {}
        if not proxy.get("base_url"):
            raise McpError("MCP needs the LiteLLM proxy: add the proxy: section to config.yaml "
                           "(gateway/README.md)")
        base = proxy["base_url"].rstrip("/")
        self.base = base[:-3] if base.endswith("/v1") else base
        key_env = proxy.get("api_key_env", "LITELLM_MASTER_KEY")
        self._key = os.environ.get(key_env, "")
        if not self._key:
            raise McpError(f"MCP calls need the environment variable {key_env} (the LiteLLM key)")
        run_dir = config.get("run_dir")
        self.log_path = Path(run_dir) / "gateway_calls.jsonl" if run_dir else None
        self._post = post

    def _check(self, server: str, tool: str) -> None:
        if server not in self.allowed:
            raise McpNotAllowed(f"agent '{self.agent}' may not use MCP server '{server}' "
                                f"(allowed: {', '.join(self.allowed) or 'none'})")
        tools = (self.servers.get(server) or {}).get("allowed_tools")
        if tools and tool not in tools:
            raise McpNotAllowed(f"tool '{tool}' is not on the allow-list of server '{server}'")

    def call(self, server: str, tool: str, arguments: dict | None = None,
             timeout: float = 1900) -> Any:
        started = time.monotonic()
        try:
            self._check(server, tool)
        except McpNotAllowed as e:
            self._log(server, tool, ok=False, allowed=False, seconds=0.0, error=str(e))
            raise
        status, body = self._post(f"{self.base}/mcp-rest/tools/call",
                                  {"server_id": server, "name": tool, "arguments": arguments or {}},
                                  {"Authorization": f"Bearer {self._key}"}, timeout)
        seconds = time.monotonic() - started
        if status != 200 or not isinstance(body, dict) or "detail" in body:
            detail = body.get("detail") if isinstance(body, dict) else body
            msg = detail.get("message") or detail.get("error") if isinstance(detail, dict) else detail
            err = McpError(f"{server}.{tool} failed through LiteLLM (HTTP {status}): {msg}")
            self._log(server, tool, ok=False, allowed=status != 403, seconds=seconds, error=str(err))
            raise err
        if body.get("isError"):
            text = _decode(body)
            err = McpError(f"{server}.{tool} reported an error: {str(text)[:800]}")
            self._log(server, tool, ok=False, allowed=True, seconds=seconds, error=str(err)[:300])
            raise err
        self._log(server, tool, ok=True, allowed=True, seconds=seconds)
        return _decode(body)

    def _log(self, server: str, tool: str, ok: bool, allowed: bool, seconds: float,
             error: str = "") -> None:
        if not self.log_path:
            return
        line = {"type": "mcp_tool", "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "agent": self.agent, "server": server, "tool": tool, "allowed": allowed, "ok": ok,
                "seconds": round(seconds, 3)}
        if error:
            line["error"] = error.replace(self._key, "***")[:500] if self._key else error[:500]
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line) + "\n")
        except OSError as e:
            print(f"gateway: could not write {self.log_path}: {e}", file=sys.stderr)


def load_mcp(config_path: str | Path = "config.yaml", agent: str = "",
             env_path: str | Path | None = ".env") -> McpGateway:
    import yaml

    from . import load_dotenv

    if env_path:
        load_dotenv(env_path)
    config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
    return McpGateway(config, agent)


def main(argv: list[str]) -> int:
    """python -m gateway.mcp config.yaml AGENT SERVER TOOL '{"json": "args"}'  (try a tool by hand)"""
    if len(argv) < 5:
        print(main.__doc__, file=sys.stderr)
        return 2
    mcp = load_mcp(argv[1], argv[2])
    args = json.loads(argv[5]) if len(argv) > 5 else {}
    try:
        out = mcp.call(argv[3], argv[4], args)
    except McpError as e:
        print(f"FAILED: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=1) if not isinstance(out, str) else out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
