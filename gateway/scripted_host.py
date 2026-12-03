"""A free stand-in "model", for testing the whole flow without spending anything.

    python -m gateway.scripted_host config.yaml          # serves http://127.0.0.1:8099/v1

It answers like an OpenAI-compatible host, so it goes through LiteLLM and the gateway exactly
like DeepInfra does (config.yaml has a `scripted` model pointing here). It is not a model: it
follows a fixed script, so a run with it proves the plumbing, not anything about models.

  - Coding agent: looks at the repository, applies the task's real change through the agent's
    own `run` tool (a `git apply` inside the sandbox), shows the diff, then calls finish. So a
    scripted attempt should grade as solved.
  - Task builder: writes task.md in the usual four sections from the pull request text it was
    given.
  - Reporter: writes a one-paragraph summary that says it was scripted.

Every reply reports token counts (about 4 characters per token) so the cost columns fill in;
with the config's prices at 0 the cost is $0.
"""
from __future__ import annotations

import json
import time
import os
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class Script:
    def __init__(self, config: dict):
        self.repo = Path(config.get("repo_path", "../xarray")).resolve()
        self.run_dir = Path(config.get("run_dir", "runs/run-01"))
        self.repo_name = self.repo.name

    # -- which task is this? --
    def task_for(self, task_md: str) -> Path | None:
        """Find the task whose task.md is the one the agent was given (the repository's copy, or
        the task builder's copy in the run folder)."""
        want = task_md.strip()
        candidates = list((ROOT / "tasks" / self.repo_name).glob("*/task.md"))
        candidates += list(self.run_dir.glob("tasks/*/task.md"))
        for path in candidates:
            if path.read_text(encoding="utf-8").strip() == want:
                tid = path.parent.name.split("-")[-1]
                folder = ROOT / "tasks" / self.repo_name / tid
                if (folder / "task.json").exists():
                    return folder
        return None

    def real_change(self, folder: Path) -> str:
        """The task's real change, without the test files (the hidden tests come later)."""
        meta = json.loads((folder / "task.json").read_text())
        tests = set(meta.get("test_files", []))
        files = subprocess.run(["git", "-C", str(self.repo), "diff", "--name-only", meta["parent"],
                                meta["commit"]], capture_output=True, text=True, check=True).stdout.split()
        keep = [f for f in files if f not in tests and not re.search(r"(^|/)tests?/", f)]
        if not keep:
            return ""
        return subprocess.run(["git", "-C", str(self.repo), "diff", "--binary", meta["parent"],
                               meta["commit"], "--", *keep], capture_output=True, text=True,
                              check=True).stdout

    # -- replies --
    def coding_agent(self, messages: list[dict]) -> dict:
        task_md = next((m.get("content", "") for m in messages if m.get("role") == "user"), "")
        done = sum(1 for m in messages if m.get("role") == "assistant")
        if done == 0:
            return tool_call("run", {"command": "git status --short && git log --oneline -1"})
        if done == 1:
            folder = self.task_for(task_md)
            if folder is None:
                return tool_call("finish", {"summary": "Scripted model: task not recognised, no change made."})
            patch = self.real_change(folder)
            command = f"git apply --whitespace=nowarn - <<'SCRIPTED_EOF' && echo applied\n{patch}\nSCRIPTED_EOF"
            return tool_call("run", {"command": command})
        if done == 2:
            return tool_call("run", {"command": "git diff --stat"})
        return tool_call("finish", {"summary": "Scripted model: applied the task's real change."})

    def task_builder(self, messages: list[dict]) -> dict:
        text = "\n".join(m.get("content") or "" for m in messages if m.get("role") == "user")
        issue = re.search(r"^What the user reported \(issue #(\d+)\)", text, re.M)
        where = re.search(r"^Files the change touched: (.+)$", text, re.M)
        title_s = f"Problem reported in issue {issue.group(1)}" if issue else "Problem fixed by this commit"
        body = (f"# {title_s}\n\n## What to change\n{title_s}.\n\n## Where\n"
                f"{where.group(1).strip() if where else 'Not stated.'}\n\n## Details\n"
                "Written by the scripted test model, not a real model.")
        return {"role": "assistant", "content": body}

    def reporter(self, messages: list[dict]) -> dict:
        return {"role": "assistant", "content": (
            "Scripted summary (test run, no real model): the pipeline ran end to end. The numbers "
            "below come from the run folder.")}

    def reply(self, body: dict) -> dict:
        if os.environ.get("SCRIPTED_DELAY"):  # seconds per step, to watch a run's progress in the console
            time.sleep(float(os.environ["SCRIPTED_DELAY"]))
        messages = body.get("messages") or []
        system = next((m.get("content") or "" for m in messages if m.get("role") == "system"), "")
        tools = {t["function"]["name"] for t in body.get("tools") or [] if t.get("type") == "function"}
        if "finish" in tools and "run" in tools:
            message = self.coding_agent(messages)
        elif "task.md" in system:
            message = self.task_builder(messages)
        else:
            message = self.reporter(messages)
        prompt_chars = sum(len(json.dumps(m)) for m in messages)
        out_chars = len(json.dumps(message))
        if os.environ.get("SCRIPTED_REASONING"):  # act like a thinking model: thinking sent separately,
            thought = "Thinking about the next step before acting. " * 30   # billed as output, no split
            message = {**message, "reasoning_content": thought}
            out_chars += len(thought)
        usage = {"prompt_tokens": prompt_chars // 4, "completion_tokens": out_chars // 4,
                 "total_tokens": (prompt_chars + out_chars) // 4}
        if os.environ.get("SCRIPTED_COST"):  # act like DeepInfra: the host's own charge for the call
            usage["estimated_cost"] = float(os.environ["SCRIPTED_COST"])
        return {"id": "scripted", "object": "chat.completion", "created": 0,
                # SCRIPTED_SERVED: answer as another model, like a host quietly substituting one
                "model": os.environ.get("SCRIPTED_SERVED") or body.get("model", "scripted"),
                "choices": [{"index": 0, "message": message,
                             "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}],
                "usage": usage}


_calls = {"n": 0}


def tool_call(name: str, args: dict) -> dict:
    _calls["n"] += 1
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": f"call_{_calls['n']}", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


def make_handler(script: Script):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, payload: dict) -> None:
            out = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self):
            if self.path.rstrip("/").endswith("/models"):
                self._send(200, {"object": "list", "data": [{"id": "scripted", "object": "model"}]})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self.path.rstrip("/").endswith("/chat/completions"):
                return self._send(404, {"error": "not found"})
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            try:
                self._send(200, script.reply(body))
            except Exception as e:  # report the problem to the caller instead of hanging
                self._send(500, {"error": {"message": f"scripted host: {type(e).__name__}: {e}"}})

    return Handler


def main(argv: list[str]) -> int:
    import yaml

    config = yaml.safe_load(Path(argv[1] if len(argv) > 1 else "config.yaml").read_text()) or {}
    port = int(argv[2]) if len(argv) > 2 else 8099
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(Script(config)))
    print(f"Scripted model on http://127.0.0.1:{port}/v1 (free, no real model). Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
