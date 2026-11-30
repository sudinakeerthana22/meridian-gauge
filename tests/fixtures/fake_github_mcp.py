"""A stand-in for GitHub's MCP server, for tests without a GitHub token or network.

Same four tool names and the same JSON shapes as github/github-mcp-server's read tools, answered
from a local clone (FAKE_GITHUB_REPO) and canned pull request / issue text.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from mcp_servers.common import MCPServer  # noqa: E402

mcp = MCPServer("github")
REPO = os.environ.get("FAKE_GITHUB_REPO", "../xarray")


def git(*args):
    return subprocess.run(["git", "-C", REPO, *args], capture_output=True, text=True, check=True).stdout


@mcp.tool()
def get_commit(owner: str, repo: str, sha: str, detail: str = "stats") -> dict:
    message = git("log", "-1", "--format=%B", sha).strip()
    files = git("show", "--name-only", "--format=", sha).split()
    return {"sha": sha, "html_url": f"https://github.com/{owner}/{repo}/commit/{sha}",
            "commit": {"message": message}, "files": [{"filename": f} for f in files]}


@mcp.tool()
def search_pull_requests(query: str, owner: str = "", repo: str = "", perPage: int = 30) -> dict:
    return {"total_count": 1, "items": [{"number": 1}]}


@mcp.tool()
def pull_request_read(method: str, owner: str, repo: str, pullNumber: int) -> dict:
    title = ""
    for line in git("log", "--format=%s", "-400").splitlines():
        if re.search(rf"\(#{pullNumber}\)$", line):
            title = line
            break
    return {"number": pullNumber, "title": title or f"PR {pullNumber}", "state": "closed",
            "merged": True, "body": f"Canned pull request text.\n\nCloses #{pullNumber - 1}."}


@mcp.tool()
def issue_read(method: str, owner: str, repo: str, issue_number: int) -> dict:
    return {"number": issue_number, "title": f"Issue {issue_number}", "state": "closed",
            "body": "Canned issue text describing the problem."}


if __name__ == "__main__":
    mcp.run()
