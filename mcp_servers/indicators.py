"""Quality and performance indicators for an attempt: automatic signals, NOT scores.

The MVP scores pass/fail only (hidden tests). The brief leaves calibrated quality, maintainability
and performance scoring to the full evaluation, so these are labelled "indicators, not scored" in
every report. They compare the model's change with the real fix, from files already in the run
folder plus the local repository (no model call, no Docker):

  Quality / maintainability (from patch.diff and the real fix)
    lines_changed, files_changed      size of the model's change (code files, not tests or docs)
    size_vs_fix                       lines_changed / the real fix's lines (1.0 = same size)
    unrelated_files                   code files changed that the real fix did not touch
    edited_tests                      the change edits test files (ignored by grading)
    complexity_added                  cyclomatic complexity added to the changed files (Python ast)
    complexity_vs_fix                 complexity_added minus the real fix's
    new_lint_issues                   new ruff findings in the changed files (None if ruff is absent)

  Maintainability (from the changed functions, before and after the change; Python ast)
    nesting_added                     deepest nesting in the functions it touched, after minus before
    function_growth                   most lines added to one function (a new function counts whole)
    new_functions                     functions and classes it added
    undocumented_new                  public functions and classes it added without a docstring
    duplicate_lines_added             added lines (25+ characters) that now appear more than once in the file
    mi_change                         change in the Maintainability Index of the changed files (radon;
                                      None if radon is absent). Higher is easier to maintain.

  Performance (from the pytest logs)
    test_seconds, fix_test_seconds    the task's test run with this change, and with the real fix
    test_time_vs_fix                  ratio; only meaningful when the attempt is solved, because
                                      broken code changes what the tests do (it can be far slower)

Results are cached as indicators.json next to result.json.
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

VERSION = 2
DECISIONS = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp, ast.ExceptHandler, ast.Assert,
             ast.comprehension)
TIME = re.compile(r"\d+ (?:passed|failed|errors?)\b.* in ([\d.]+)s")


# ---------- the change ----------

def files_in_patch(patch: str) -> dict[str, list[int]]:
    """{path: [added, removed]} from a unified diff."""
    out: dict[str, list[int]] = {}
    current = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            current = line.split(" b/", 1)[-1]
            out.setdefault(current, [0, 0])
        elif current and line.startswith("+") and not line.startswith("+++"):
            out[current][0] += 1
        elif current and line.startswith("-") and not line.startswith("---"):
            out[current][1] += 1
    return out


def is_test(path: str, test_files: set[str]) -> bool:
    return path in test_files or bool(re.search(r"(^|/)tests?/|(^|/)test_[^/]+\.py$|conftest\.py$", path))


def code_files(files: dict[str, list[int]], test_files: set[str]) -> dict[str, list[int]]:
    return {f: n for f, n in files.items() if not is_test(f, test_files) and not f.startswith("doc/")}


# ---------- complexity ----------

def complexity(source: str) -> int | None:
    """Total cyclomatic complexity of a module's functions (1 + decision points each)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    total = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            n = 1
            for sub in ast.walk(node):
                if isinstance(sub, DECISIONS):
                    n += 1
                elif isinstance(sub, ast.BoolOp):
                    n += len(sub.values) - 1
                elif isinstance(sub, ast.match_case):
                    n += 1
            total += n
    return total


# ---------- maintainability: functions before and after ----------

def _depth(node: ast.AST, level: int = 0) -> int:
    blocks = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, ast.Match)
    best = level
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue  # nested definitions are measured on their own
        best = max(best, _depth(child, level + 1 if isinstance(child, blocks) else level))
    return best


def _cx(node: ast.AST) -> int:
    n = 1
    for sub in ast.walk(node):
        if isinstance(sub, DECISIONS) or isinstance(sub, ast.match_case):
            n += 1
        elif isinstance(sub, ast.BoolOp):
            n += len(sub.values) - 1
    return n


def definitions(source: str) -> dict[str, dict] | None:
    """{qualified name: facts} for every function and class in a module."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    out: dict[str, dict] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                is_class = isinstance(child, ast.ClassDef)
                out[name] = {
                    "kind": "class" if is_class else "function",
                    "lines": (child.end_lineno or child.lineno) - child.lineno + 1,
                    "depth": 0 if is_class else _depth(child),
                    "complexity": None if is_class else _cx(child),
                    "docstring": ast.get_docstring(child) is not None,
                    "public": not child.name.startswith("_"),
                    "source": ast.get_source_segment(source, child) or "",
                }
                visit(child, name + ".")

    visit(tree, "")
    return out


def maintainability(pairs: dict[str, tuple[str, str]], patch: str) -> dict:
    """Maintainability measures over the changed Python files, plus the per-function detail."""
    added_lines: dict[str, list[str]] = {}
    current = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            current = line.split(" b/", 1)[-1]
        elif current and line.startswith("+") and not line.startswith("+++"):
            added_lines.setdefault(current, []).append(line[1:].strip())
    nesting = growth = new = undocumented = dup = 0
    touched: list[dict] = []
    ok = True
    for path, (before, after) in pairs.items():
        if not path.endswith(".py"):
            continue
        b, a = definitions(before), definitions(after)
        if b is None or a is None:
            ok = False
            continue
        for name, fa in a.items():
            fb = b.get(name)
            if fb and fb["source"] == fa["source"]:
                continue  # untouched
            entry = {"file": path, "name": name, "kind": fa["kind"], "new": fb is None,
                     "lines_before": fb["lines"] if fb else 0, "lines_after": fa["lines"],
                     "depth_before": fb["depth"] if fb else 0, "depth_after": fa["depth"],
                     "complexity_before": fb["complexity"] if fb else None,
                     "complexity_after": fa["complexity"], "docstring": fa["docstring"]}
            touched.append(entry)
            if fa["kind"] == "function":
                nesting = max(nesting, fa["depth"] - (fb["depth"] if fb else 0))
                if fb is None or fb["kind"] == "function":
                    growth = max(growth, fa["lines"] - (fb["lines"] if fb else 0))
            if fb is None:
                new += 1
                undocumented += fa["public"] and not fa["docstring"]
        counts: dict[str, int] = {}
        for line in after.splitlines():
            s = line.strip()
            if len(s) >= 25 and not s.startswith("#"):
                counts[s] = counts.get(s, 0) + 1
        dup += sum(1 for s in added_lines.get(path, []) if len(s) >= 25 and counts.get(s, 0) > 1)
    if not ok and not touched:
        return {"nesting_added": None, "function_growth": None, "new_functions": None,
                "undocumented_new": None, "duplicate_lines_added": None, "functions_touched": []}
    return {"nesting_added": nesting, "function_growth": growth, "new_functions": new,
            "undocumented_new": undocumented, "duplicate_lines_added": dup,
            "functions_touched": touched[:100]}


def mi_change(pairs: dict[str, tuple[str, str]]) -> float | None:
    """Mean change in radon's Maintainability Index (0-100) over the changed Python files."""
    try:
        from radon.metrics import mi_visit
    except ImportError:
        return None
    deltas = []
    for path, (before, after) in pairs.items():
        if path.endswith(".py"):
            try:
                deltas.append(mi_visit(after, True) - mi_visit(before, True))
            except Exception:  # noqa: BLE001 - unparsable code: no measure
                return None
    return round(sum(deltas) / len(deltas), 2) if deltas else None


# ---------- before / after copies ----------

def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True).stdout


def before_after(repo: Path, parent: str, patch: str, paths: list[str]) -> dict[str, tuple[str, str]] | None:
    """{path: (before, after)} for the given files: the parent's version, and with the patch applied."""
    if not paths:
        return {}
    work = Path(tempfile.mkdtemp(prefix="gauge-ind-"))
    try:
        for p in paths:
            dest = work / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(_git(repo, "show", f"{parent}:{p}"), encoding="utf-8")
        before = {p: (work / p).read_text(encoding="utf-8") for p in paths}
        subprocess.run(["git", "init", "-q"], cwd=work, check=True)
        for p in paths:  # only these files exist here, so apply each one's hunks on its own
            subprocess.run(["git", "apply", "--whitespace=nowarn", f"--include={p}", "-"],
                           cwd=work, input=patch, text=True, capture_output=True)
        return {p: (before[p], (work / p).read_text(encoding="utf-8") if (work / p).exists() else "")
                for p in paths}
    except (OSError, subprocess.CalledProcessError):
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def lint_counts(texts: dict[str, str]) -> int | None:
    """ruff findings (pyflakes and pycodestyle errors) across the given file texts."""
    ruff = shutil.which("ruff")
    if not ruff or not texts:
        return None if not ruff else 0
    work = Path(tempfile.mkdtemp(prefix="gauge-lint-"))
    try:
        for p, text in texts.items():
            dest = work / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        r = subprocess.run([ruff, "check", "--isolated", "--select", "E9,F,W6", "--output-format", "json",
                            "--exit-zero", "."], cwd=work, capture_output=True, text=True)
        return len(json.loads(r.stdout or "[]"))
    except (OSError, ValueError):
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_seconds(log: Path) -> float | None:
    if not log.exists():
        return None
    for line in reversed(log.read_text(encoding="utf-8", errors="replace").splitlines()):
        m = TIME.search(line)
        if m:
            return float(m.group(1))
    return None


# ---------- one attempt ----------

def _complexity_delta(pairs: dict[str, tuple[str, str]]) -> int | None:
    total = 0
    for p, (before, after) in pairs.items():
        if not p.endswith(".py"):
            continue
        a, b = complexity(before), complexity(after)
        if a is None or b is None:
            return None
        total += b - a
    return total


def compute(attempt_dir: Path, task: dict, repo: Path) -> dict:
    """Indicators for one attempt folder. `task` is tasks/<repo>/<id>/task.json."""
    tests = set(task.get("test_files") or [])
    patch_path = attempt_dir / "patch.diff"
    patch = patch_path.read_text(encoding="utf-8", errors="replace") if patch_path.exists() else ""
    files = files_in_patch(patch)
    code = code_files(files, tests)
    have_repo = (repo / ".git").exists()
    fix_patch = _git(repo, "diff", task["parent"], task["commit"]) if have_repo else ""
    fix_code = code_files(files_in_patch(fix_patch), tests)
    lines = sum(a + r for a, r in code.values())
    fix_lines = sum(a + r for a, r in fix_code.values())

    out: dict = {"version": VERSION, "lines_changed": lines, "files_changed": len(code),
                 "fix_lines_changed": fix_lines if have_repo else None,
                 "size_vs_fix": round(lines / fix_lines, 2) if have_repo and fix_lines and lines else None,
                 "unrelated_files": sorted(set(code) - set(fix_code)) if have_repo else None,
                 "edited_tests": any(is_test(f, tests) for f in files),
                 "complexity_added": None, "complexity_vs_fix": None, "new_lint_issues": None,
                 "lint_before": None, "lint_after": None,
                 "nesting_added": None, "function_growth": None, "new_functions": None,
                 "undocumented_new": None, "duplicate_lines_added": None, "mi_change": None,
                 "functions_touched": [], "fix": {}}
    if have_repo and code:
        pairs = before_after(repo, task["parent"], patch, sorted(code))
        if pairs is not None:
            out["complexity_added"] = _complexity_delta(pairs)
            before_lint = lint_counts({p: b for p, (b, _) in pairs.items() if p.endswith(".py")})
            after_lint = lint_counts({p: a for p, (_, a) in pairs.items() if p.endswith(".py")})
            if before_lint is not None and after_lint is not None:
                out["new_lint_issues"] = max(0, after_lint - before_lint)
                out["lint_before"], out["lint_after"] = before_lint, after_lint
            out.update(maintainability(pairs, patch))
            out["mi_change"] = mi_change(pairs)
        fix_pairs = before_after(repo, task["parent"], fix_patch, sorted(fix_code))
        fix_cx = _complexity_delta(fix_pairs) if fix_pairs is not None else None
        if out["complexity_added"] is not None and fix_cx is not None:
            out["complexity_vs_fix"] = out["complexity_added"] - fix_cx
        if fix_pairs is not None:  # the same measures for the real fix, for comparison
            fm = maintainability(fix_pairs, fix_patch)
            out["fix"] = {"complexity_added": fix_cx, "mi_change": mi_change(fix_pairs),
                          **{k: v for k, v in fm.items() if k != "functions_touched"}}
    elif not code:
        out.update(complexity_added=0, nesting_added=0, function_growth=0, new_functions=0,
                   undocumented_new=0, duplicate_lines_added=0)

    secs = test_seconds(attempt_dir / "grade.log")
    fix_secs = test_seconds(attempt_dir.parent.parent / "answer_key_after.log")
    out.update({"test_seconds": secs, "fix_test_seconds": fix_secs,
                "test_time_vs_fix": round(secs / fix_secs, 2) if secs and fix_secs else None})
    return out


def for_attempt(attempt_dir: Path, task_json: Path, repo: Path) -> dict | None:
    """Cached indicators.json, computed on first use. None if the task is unknown."""
    cache = attempt_dir / "indicators.json"
    patch = attempt_dir / "patch.diff"
    if cache.exists():
        try:
            data = json.loads(cache.read_text())
            fresh = not patch.exists() or cache.stat().st_mtime >= patch.stat().st_mtime
            if data.get("version") == VERSION and fresh:
                return data
        except ValueError:
            pass
    if not task_json.exists():
        return None
    data = compute(attempt_dir, json.loads(task_json.read_text()), repo)
    try:
        cache.write_text(json.dumps(data, indent=1) + "\n")
    except OSError:
        pass
    return data
