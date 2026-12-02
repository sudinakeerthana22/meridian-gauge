"""Quality and performance indicators (not scored), on a tiny real git repository."""
import json
import subprocess
from pathlib import Path

from mcp_servers.indicators import complexity, compute, files_in_patch
from mcp_servers.indicators import test_seconds as read_test_seconds

FIX = "def f(x):\n    if x:\n        return 1\n    return 0\n"
BEFORE = "def f(x):\n    return 0\n"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def repo_with_fix(tmp_path):
    repo = tmp_path / "repo"
    (repo / "pkg" / "tests").mkdir(parents=True)
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "config", "user.email", "t@t"); git(repo, "config", "user.name", "t")
    (repo / "pkg" / "mod.py").write_text(BEFORE)
    (repo / "pkg" / "other.py").write_text("X = 1\n")
    (repo / "pkg" / "tests" / "test_mod.py").write_text("")
    git(repo, "add", "-A"); git(repo, "commit", "-qm", "start")
    parent = git(repo, "rev-parse", "HEAD")
    (repo / "pkg" / "mod.py").write_text(FIX)
    (repo / "pkg" / "tests" / "test_mod.py").write_text("def test_f(): pass\n")
    git(repo, "add", "-A"); git(repo, "commit", "-qm", "fix")
    return repo, {"parent": parent, "commit": git(repo, "rev-parse", "HEAD"), "test_files": ["pkg/tests/test_mod.py"]}


def attempt(tmp_path, patch, grade_time=None, fix_time=None):
    tdir = tmp_path / "run" / "tasks" / "repo-x"
    a = tdir / "attempts" / "m"
    a.mkdir(parents=True)
    (a / "patch.diff").write_text(patch)
    if grade_time:
        (a / "grade.log").write_text(f"....\n=== 3 passed, 1 skipped in {grade_time}s ===\nusing dumb terminal settings.\n")
    if fix_time:
        (tdir / "answer_key_after.log").write_text(f"=== 3 passed in {fix_time}s ===\n")
    return a


def test_patch_counting_and_complexity():
    patch = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n-x\n+y\n+z\n"
    assert files_in_patch(patch) == {"a.py": [2, 1]}
    assert complexity(BEFORE) == 1 and complexity(FIX) == 2
    assert complexity("def g(a, b):\n    return a and b or a\n") == 3
    assert complexity("not python (") is None


def test_a_change_like_the_real_fix_scores_level_with_it(tmp_path):
    repo, task = repo_with_fix(tmp_path)
    same = git(repo, "diff", task["parent"], task["commit"], "--", "pkg/mod.py")
    out = compute(attempt(tmp_path, same + "\n", 4.0, 4.0), task, repo)
    assert out["size_vs_fix"] == 1.0 and out["complexity_added"] == 1 and out["complexity_vs_fix"] == 0
    assert out["unrelated_files"] == [] and out["edited_tests"] is False and out["test_time_vs_fix"] == 1.0


def test_unrelated_files_test_edits_and_slow_tests_are_flagged(tmp_path):
    repo, task = repo_with_fix(tmp_path)
    patch = ("diff --git a/pkg/other.py b/pkg/other.py\n--- a/pkg/other.py\n+++ b/pkg/other.py\n@@ -1 +1 @@\n-X = 1\n+X = 2\n"
             "diff --git a/pkg/tests/test_mod.py b/pkg/tests/test_mod.py\n--- a/pkg/tests/test_mod.py\n+++ b/pkg/tests/test_mod.py\n@@ -0,0 +1 @@\n+x = 1\n")
    out = compute(attempt(tmp_path, patch, 9.0, 3.0), task, repo)
    assert out["unrelated_files"] == ["pkg/other.py"] and out["edited_tests"] is True
    assert out["lines_changed"] == 2 and out["test_time_vs_fix"] == 3.0


def test_an_empty_change_and_a_missing_repository(tmp_path):
    repo, task = repo_with_fix(tmp_path)
    out = compute(attempt(tmp_path, ""), task, repo)
    assert out["lines_changed"] == 0 and out["size_vs_fix"] is None and out["complexity_added"] == 0
    out = compute(attempt(tmp_path / "b", "diff --git a/pkg/mod.py b/pkg/mod.py\n+x\n"), task, tmp_path / "nowhere")
    assert out["fix_lines_changed"] is None and out["unrelated_files"] is None


def test_pytest_time_is_read_from_the_summary_line(tmp_path):
    log = tmp_path / "g.log"
    log.write_text("== 542 passed, 71 skipped, 8 xfailed in 4.41s ==\nusing dumb terminal settings.\n")
    assert read_test_seconds(log) == 4.41 and read_test_seconds(tmp_path / "none.log") is None


# ---- maintainability ----

def test_maintainability_of_a_change(tmp_path):
    from mcp_servers.indicators import maintainability
    before = "def f(x):\n    return 0\n"
    after = ("def f(x):\n    for i in x:\n        if i:\n            return 1\n    return 0\n\n\n"
             "def helper(y):\n    value = compute_something(y) + 1\n    value = compute_something(y) + 1\n    return value\n\n\n"
             "def _private():\n    pass\n")
    patch = ("diff --git a/m.py b/m.py\n+++ b/m.py\n+    for i in x:\n+        if i:\n+            return 1\n"
             "+def helper(y):\n+    value = compute_something(y) + 1\n+    value = compute_something(y) + 1\n+    return value\n")
    out = maintainability({"m.py": (before, after)}, patch)
    assert out["nesting_added"] == 2          # f went from depth 0 to a loop with an if inside
    assert out["function_growth"] == 4        # helper is new: 4 lines
    assert out["new_functions"] == 2 and out["undocumented_new"] == 1  # _private is not public
    assert out["duplicate_lines_added"] == 2
    names = {f["name"]: f for f in out["functions_touched"]}
    assert names["f"]["depth_before"] == 0 and names["f"]["depth_after"] == 2 and names["helper"]["new"]


def test_untouched_functions_are_ignored():
    from mcp_servers.indicators import maintainability
    src = "def a():\n    if 1:\n        return 2\n"
    out = maintainability({"m.py": (src, src + "\nX = 1\n")}, "diff --git a/m.py b/m.py\n+X = 1\n")
    assert out["functions_touched"] == [] and out["nesting_added"] == 0 and out["new_functions"] == 0


def test_compute_records_maintainability_and_the_real_fix(tmp_path):
    repo, task = repo_with_fix(tmp_path)
    same = git(repo, "diff", task["parent"], task["commit"], "--", "pkg/mod.py")
    out = compute(attempt(tmp_path, same + "\n", 4.0, 4.0), task, repo)
    assert out["version"] == 2
    assert out["nesting_added"] == 1 and out["new_functions"] == 0 and out["duplicate_lines_added"] == 0
    assert out["fix"]["nesting_added"] == 1 and out["fix"]["complexity_added"] == 1
    assert out["functions_touched"][0]["name"] == "f"
    try:
        import radon  # noqa: F401
        assert out["mi_change"] is not None
    except ImportError:
        assert out["mi_change"] is None
