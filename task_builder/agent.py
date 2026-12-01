"""Task builder agent (part 5): turn a commit into the task.md the coding agent gets.

    python -m task_builder config.yaml                         # every task folder
    python -m task_builder config.yaml --tasks b3f5db3728 --model scripted

For each task (tasks/<repo>/<id>/task.json gives the commit):
  1. GitHub MCP, through the gateway (read-only): the commit, its pull request, and any issue the
     pull request closes.
  2. One model call: write task.md in the usual four sections from that text, without the fix.
  3. Leak check (see `check`): task.md may not contain a line of the fix's code, a name the fix
     introduced (such as `self._data` where the old code had `self.data`) unless the issue
     itself used it, the pull request's title, a hidden test name, or a file the text never
     mentions. One retry with the problems pointed out; if it still fails, no task.md is
     written and task.meta.json says why.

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
    "to a Python repository. You are given what a user reported (the issue, when there is one) "
    "and the pull request that fixed it. Describe the PROBLEM and the behaviour wanted, the way "
    "the issue reporter would, never the fix: the pull request's title and description usually "
    "say how it was fixed, so use them only to understand the problem and do not repeat them.\n\n"
    "Use exactly this format:\n\n"
    "# <one-line title naming the problem in your own words, not the pull request title>\n\n"
    "## What to change\n<2-5 sentences: what goes wrong (the symptom) and what should happen "
    "instead>\n\n## Where\n<only files listed under 'Files the change touched' and functions "
    "the issue names; otherwise 'Not stated.' Never guess.>\n\n## Details\n<anything else the "
    "reporter needs, such as an error message or an example call, or 'None stated.'>\n\n"
    "Rules: do not say which attribute, variable, argument or line to change, or how; no code "
    "from the fix; never name or quote tests; no links; under 200 words. Reply with the task.md "
    "text only."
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

def fix_diff(repo: Path, parent: str, commit: str, test_files: list[str]) -> str:
    """The real change without tests and docs ("" if the repository is not available)."""
    if not (repo / ".git").exists():
        return ""
    return subprocess.run(["git", "-C", str(repo), "diff", parent, commit, "--", ".",
                           *[f":(exclude){t}" for t in test_files], ":(exclude)doc"],
                          capture_output=True, text=True).stdout


def _changed(diff: str, sign: str) -> list[str]:
    return [l[1:] for l in diff.splitlines() if l.startswith(sign) and not l.startswith(sign * 3)]


def fix_lines(diff: str) -> list[str]:
    """Added lines of the real change long enough to be telling."""
    return [c.strip() for c in _changed(diff, "+")
            if len(c.strip()) >= 25 and not c.strip().startswith("#")]


NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")


def _code_names(lines: list[str]) -> set[str]:
    """Names in code (comments and docstrings dropped): dotted chains and their parts."""
    names: set[str] = set()
    for line in lines:
        code = line.split("#", 1)[0]
        if code.strip().startswith(('"', "'")):
            continue
        for chain in NAME.findall(code):
            names.add(chain)
            names.update(chain.split("."))
    return names


def new_names(diff: str) -> set[str]:
    """Names the fix brought in that the old code did not have, and that look like code (a dot,
    an underscore or camelCase), e.g. `self._data` and `_data` when `self.data` became
    `self._data`. Plain words such as `reverse` are left out: they read as prose."""
    added, removed = _code_names(_changed(diff, "+")), _code_names(_changed(diff, "-"))
    return {n for n in added - removed
            if len(n) >= 3 and ("." in n or "_" in n.strip("_") or n.startswith("_")
                                or re.search(r"[a-z][A-Z]", n))}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", text.lower())


def repeats_title(text: str, pr_title: str) -> bool:
    """The task's title, or the task anywhere, repeats the pull request's title."""
    pr = re.sub(r"\s*\(#\d+\)\s*$", "", pr_title or "").strip()
    pr_words = _words(pr)
    if len(pr_words) < 3:
        return False
    if " ".join(pr_words) in " ".join(_words(text)):
        return True
    first = text.strip().splitlines()[0] if text.strip() else ""
    title_words = set(_words(first.lstrip("# ")))
    overlap = len(title_words & set(pr_words)) / len(title_words | set(pr_words) or {1})
    return overlap >= 0.6


def check(text: str, *, diff: str, hidden_tests: list[str], ctx: dict) -> list[str]:
    """Everything wrong with a task.md: leaks of the fix and guesses."""
    problems: list[str] = []
    if not text.startswith("# "):
        problems.append("the reply is not a task.md (no '# ' title)")
    flat = " ".join(text.split())
    problems += [f"code from the fix: {c[:80]}" for c in fix_lines(diff) if " ".join(c.split()) in flat]

    reported = " ".join(f"{i['title']} {i['body']}" for i in ctx.get("issues") or [])
    said = set(NAME.findall(text))
    for name in sorted(new_names(diff)):
        if name in said and name not in reported:
            problems.append(f"names what the fix changed: `{name}` (say what goes wrong, not what to change)")
    if repeats_title(text, (ctx.get("pull_request") or {}).get("title", "")):
        problems.append("repeats the pull request's title, which states the fix; name the problem instead")
    for t in hidden_tests:
        name = t.split("::")[-1].split("[")[0]
        if name and name in text:
            problems.append(f"hidden test name: {name}")
    known = set(ctx.get("files") or []) | set(re.findall(r"[\w./-]+\.py", reported))
    known |= set(re.findall(r"[\w./-]+\.py", (ctx.get("pull_request") or {}).get("body", "")))
    for path in sorted(set(re.findall(r"[\w./-]+\.py", text)) - known):
        if not any(k.endswith(path) for k in known):
            problems.append(f"names a file the change and the text never mention: {path}")
    return problems


# ---------- building one task ----------

def prompt(ctx: dict) -> str:
    source = [f for f in ctx["files"] if f and not re.search(r"(^|/)tests?/|^doc/", f)]
    parts = []
    for issue in ctx["issues"]:
        parts.append(f"What the user reported (issue #{issue['number']}): {issue['title']}\n{issue['body'][:4000]}")
    if not ctx["issues"]:
        parts.append("There is no linked issue: work out the problem from the pull request below.")
    parts += [f"Files the change touched: {', '.join(source) or 'unknown'}",
              "The pull request that fixed it (it says how it was fixed: use it only to understand "
              "the problem, do not repeat it):",
              f"PR title: {ctx['pull_request']['title']}",
              f"PR description:\n{ctx['pull_request']['body'][:6000]}"]
    return "\n\n".join(parts)


def build_one(task, cfg: dict, mcp, client, out_dir: Path, log=print) -> dict:
    owner, repo = cfg.get("github_repo", "pydata/xarray").split("/", 1)
    meta = json.loads((task.folder / "task.json").read_text())
    out_dir.mkdir(parents=True, exist_ok=True)

    ctx = github_context(mcp, owner, repo, task.commit)
    (out_dir / "github_context.json").write_text(json.dumps(ctx, indent=1) + "\n")
    text_source = "issue" if ctx["issues"] else ("pr_description" if ctx["pull_request"]["body"] else "commit_title")

    diff = fix_diff(Path(cfg.get("repo_path", "../xarray")).resolve(), task.parent, task.commit, task.test_files)
    if not diff:
        log("    note: the repository is not available, so the leak check cannot compare with the fix")
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt(ctx)}]
    cost = 0.0
    problems: list[str] = []
    text = ""
    for attempt in range(2):
        reply = client.chat(messages, [])
        cost += reply.cost_usd
        text = (reply.message.get("content") or "").strip()
        text = re.sub(r"^```(?:markdown)?\s*|\s*```$", "", text).strip()
        problems = check(text, diff=diff, hidden_tests=meta.get("hidden_tests", []), ctx=ctx)
        if not problems:
            break
        log(f"    retrying: {'; '.join(problems)[:200]}")
        messages += [reply.message, {"role": "user", "content":
                     "Rewrite it. Problems: " + "; ".join(problems) + ". Describe what goes wrong "
                     "and what should happen, not how to fix it. Keep the same format."}]

    status = "usable" if not problems else "dropped"
    if status == "usable":
        (out_dir / "task.md").write_text(text + "\n", encoding="utf-8")
    elif (out_dir / "task.md").exists():
        (out_dir / "task.md").unlink()
    task_meta = {
        "task_id": task.full_id, "repo": f"{owner}/{repo}", "commit": task.commit, "parent": task.parent,
        "ai_tool": candidate_ai_tool(task.commit), "text_source": text_source,
        "clarity": "unrated", "status": status, "tries": attempt + 1,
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
