"""Task builder agent (part 5): turn a commit into the task.md the coding agent gets.

    python -m task_builder config.yaml                         # every task folder
    python -m task_builder config.yaml --tasks b3f5db3728 --model scripted

For each task (tasks/<repo>/<id>/task.json gives the commit):
  1. GitHub MCP, through the gateway (read-only): the commit, its pull request, and any issue the
     pull request closes.
  2. One model call: write task.md in the usual four sections from that text, without the fix.
  3. Leak check: no line of the real change's code and no hidden test name may appear in task.md.
     One retry with the problem pointed out; if it still leaks, no task.md is written and
     task.meta.json says why.

Writes, under run_dir/tasks/<repo>-<id>/: task.md, task.meta.json (examples/task.meta.json) and
github_context.json (the text the model was given, for checking by hand). The orchestrator uses
this task.md when it exists, and the repository's tasks/<repo>/<id>/task.md otherwise.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SYSTEM = (
    "You write task.md files: short task descriptions for a coding agent that will make a change "
    "to a Python repository. You are given a commit's pull request and issue text. Describe the "
    "problem and the behaviour wanted, as a maintainer would in an issue. Use exactly this format:\n\n"
    "# <one-line title>\n\n## What to change\n<2-5 sentences>\n\n## Where\n<files or functions, if "
    "the text names them; otherwise 'Not stated.'>\n\n## Details\n<anything else needed, or "
    "'None stated.'>\n\n"
    "Rules: never include code from the fix or describe how it was implemented line by line; "
    "never name or quote tests; no links; under 250 words. Reply with the task.md text only."
)

ISSUE_REF = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)", re.I)
PR_REF = re.compile(r"\(#(\d+)\)\s*$")


# ---------- GitHub through MCP ----------

def _first(obj, *keys, default=None):
    for k in keys:
        if isinstance(obj, dict) and obj.get(k) not in (None, ""):
            return obj[k]
    return default


def github_context(mcp, owner: str, repo: str, sha: str) -> dict:
    """Commit, pull request and linked issues, read through the GitHub MCP server."""
    commit = mcp.call("github", "get_commit", {"owner": owner, "repo": repo, "sha": sha, "detail": "stats"})
    message = _first(_first(commit, "commit", default={}), "message", default="") or _first(commit, "message", default="")
    files = [f.get("filename") for f in (_first(commit, "files", default=[]) or []) if isinstance(f, dict)]
    first_line = message.splitlines()[0] if message else ""

    number = None
    m = PR_REF.search(first_line)
    if m:
        number = int(m.group(1))
    else:
        found = mcp.call("github", "search_pull_requests",
                         {"query": f"{sha} is:pr", "owner": owner, "repo": repo, "perPage": 1})
        items = found.get("items") if isinstance(found, dict) else found
        if items:
            number = int(items[0].get("number"))

    pr = {}
    if number:
        pr = mcp.call("github", "pull_request_read",
                      {"method": "get", "owner": owner, "repo": repo, "pullNumber": number}) or {}
    issues = []
    for n in dict.fromkeys(ISSUE_REF.findall(pr.get("body") or "")):
        if len(issues) == 2:
            break
        issue = mcp.call("github", "issue_read",
                         {"method": "get", "owner": owner, "repo": repo, "issue_number": int(n)}) or {}
        issues.append({"number": int(n), "title": issue.get("title", ""), "body": issue.get("body") or ""})
    return {"sha": sha, "commit_title": first_line, "files": files,
            "pull_request": {"number": number, "title": pr.get("title", ""), "body": pr.get("body") or ""},
            "issues": issues}


# ---------- the leak check ----------

def fix_lines(repo: Path, parent: str, commit: str, test_files: list[str]) -> list[str]:
    """Added lines of the real change (not tests, not docs) long enough to be telling."""
    diff = subprocess.run(["git", "-C", str(repo), "diff", parent, commit, "--", ".",
                           *[f":(exclude){t}" for t in test_files], ":(exclude)doc"],
                          capture_output=True, text=True).stdout
    lines = []
    for line in diff.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            code = line[1:].strip()
            if len(code) >= 25 and not code.startswith("#"):
                lines.append(code)
    return lines


def leaks(text: str, code_lines: list[str], hidden_tests: list[str]) -> list[str]:
    flat = " ".join(text.split())
    found = [f"code from the fix: {c[:80]}" for c in code_lines if " ".join(c.split()) in flat]
    for t in hidden_tests:
        name = t.split("::")[-1]
        if name and name in text:
            found.append(f"hidden test name: {name}")
    return found


# ---------- building one task ----------

def prompt(ctx: dict) -> str:
    source = [f for f in ctx["files"] if f and not re.search(r"(^|/)tests?/|^doc/", f)]
    parts = [f"Commit title: {ctx['commit_title']}",
             f"Changed source files: {', '.join(source) or 'unknown'}",
             f"PR title: {ctx['pull_request']['title']}",
             f"PR description:\n{ctx['pull_request']['body'][:6000]}"]
    for issue in ctx["issues"]:
        parts.append(f"Issue #{issue['number']}: {issue['title']}\n{issue['body'][:4000]}")
    return "\n\n".join(parts)


def build_one(task, cfg: dict, mcp, client, out_dir: Path, log=print) -> dict:
    owner, repo = cfg.get("github_repo", "pydata/xarray").split("/", 1)
    meta = json.loads((task.folder / "task.json").read_text())
    out_dir.mkdir(parents=True, exist_ok=True)

    ctx = github_context(mcp, owner, repo, task.commit)
    (out_dir / "github_context.json").write_text(json.dumps(ctx, indent=1) + "\n")
    text_source = "issue" if ctx["issues"] else ("pr_description" if ctx["pull_request"]["body"] else "commit_title")

    code = fix_lines(Path(cfg.get("repo_path", "../xarray")).resolve(), task.parent, task.commit, task.test_files)
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt(ctx)}]
    cost = 0.0
    problems: list[str] = []
    text = ""
    for attempt in range(2):
        reply = client.chat(messages, [])
        cost += reply.cost_usd
        text = (reply.message.get("content") or "").strip()
        text = re.sub(r"^```(?:markdown)?\s*|\s*```$", "", text).strip()
        problems = leaks(text, code, meta.get("hidden_tests", []))
        if not text.startswith("# "):
            problems.append("the reply is not a task.md (no '# ' title)")
        if not problems:
            break
        log(f"    retrying: {'; '.join(problems)[:200]}")
        messages += [reply.message, {"role": "user", "content":
                     "Rewrite it. Problems: " + "; ".join(problems) + ". Keep the same format."}]

    status = "usable" if not problems else "dropped"
    if status == "usable":
        (out_dir / "task.md").write_text(text + "\n", encoding="utf-8")
    elif (out_dir / "task.md").exists():
        (out_dir / "task.md").unlink()
    task_meta = {
        "task_id": task.full_id, "repo": f"{owner}/{repo}", "commit": task.commit, "parent": task.parent,
        "ai_tool": candidate_ai_tool(task.commit), "text_source": text_source,
        "clarity": "unrated", "status": status,
        "drop_reason": "; ".join(problems) if problems else None,
        "written_by": client.model_name, "cost_usd": round(cost, 6),
        "pull_request": ctx["pull_request"]["number"], "issues": [i["number"] for i in ctx["issues"]],
    }
    (out_dir / "task.meta.json").write_text(json.dumps(task_meta, indent=1) + "\n")
    return task_meta


def candidate_ai_tool(commit: str) -> str | None:
    path = ROOT / "task_builder" / "candidates.jsonl"
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get("commit") == commit:
                    return row.get("ai_tool")
    return None
