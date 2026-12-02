"""Quality, maintainability and performance metrics: one list used by the report and the console.

Every metric is computed per attempt (mcp_servers/indicators.py, attempt.json, result.json) and
summarised per model here. None of them is scored: pass/fail on the hidden tests stays the only
score until the team agrees how to weigh these.

To add, remove or reword a metric, edit METRICS below. To show only some of them, list their keys
in the config:

    metrics:
      show: [size_vs_fix, new_lint, complexity_added, test_time_vs_fix]

Each attempt's indicators.json keeps every raw figure (including per-function detail and the same
figures for the real fix), so a metric added later can be computed from runs already done.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

GROUPS = ("Quality", "Maintainability", "Performance")


@dataclass(frozen=True)
class Metric:
    key: str
    group: str
    label: str          # short column header
    help: str           # one sentence: what it is and which way is better
    field: str          # per-attempt value (a row field in report.collect)
    agg: str            # median | mean | sum | count | per_solved
    over: str = "changed"   # changed (attempts that changed code) | all | solved
    unit: str = ""
    digits: int = 2


METRICS: list[Metric] = [
    # Quality: is the change the right size, in the right place, and clean?
    Metric("size_vs_fix", "Quality", "Size ×fix", "Median lines changed ÷ the real fix's lines; near 1 is best, far above 1 means a bloated change.",
           "size_vs_fix", "median", unit="×"),
    Metric("unrelated", "Quality", "Unrelated", "Attempts that changed code files the real fix did not touch; lower is better.",
           "unrelated_files", "count"),
    Metric("edited_tests", "Quality", "Test edits", "Attempts that edited test files (grading ignores these edits); lower is better.",
           "edited_tests", "count", over="all"),
    Metric("broke_existing", "Quality", "Broke tests", "Attempts that broke tests which passed before; lower is better.",
           "existing_broken", "count", over="all"),
    Metric("new_lint", "Quality", "New lint", "New ruff findings (pyflakes and syntax) the changes introduced, in total; lower is better. Needs ruff installed.",
           "new_lint_issues", "sum"),
    # Maintainability: will the next person find the code harder to work with?
    Metric("complexity_added", "Maintainability", "Cx added", "Mean cyclomatic complexity (Cx) added per change; lower is better.",
           "complexity_added", "mean", digits=1),
    Metric("complexity_vs_fix", "Maintainability", "Cx vs fix", "Mean complexity added minus the real fix's; 0 means as complex as the real fix, above 0 more complex.",
           "complexity_vs_fix", "mean", digits=1),
    Metric("nesting_added", "Maintainability", "Nesting +", "Mean increase in the deepest nesting (ifs, loops, try) of the functions changed; lower is better.",
           "nesting_added", "mean", digits=1),
    Metric("function_growth", "Maintainability", "Fn growth", "Median of the most lines added to a single function per change; lower is better.",
           "function_growth", "median", digits=0),
    Metric("undocumented_new", "Maintainability", "No docstring", "Public functions and classes added without a docstring, in total; lower is better.",
           "undocumented_new", "sum"),
    Metric("duplicate_lines", "Maintainability", "Dup lines", "Added lines that now appear more than once in the same file (copy-paste), in total; lower is better.",
           "duplicate_lines_added", "sum"),
    Metric("mi_change", "Maintainability", "MI change", "Mean change in the Maintainability Index (0–100) of the changed files; higher is better. Needs radon installed.",
           "mi_change", "mean", digits=1),
    # Performance: how fast is the code, and how efficiently did the model get there?
    Metric("test_time_vs_fix", "Performance", "Speed ×fix", "Median test time with the change ÷ with the real fix, solved attempts only; near 1 is best, above 1 is slower.",
           "test_time_vs_fix", "median", over="solved", unit="×"),
    Metric("minutes_per_solve", "Performance", "Minutes / solve", "All minutes spent ÷ tasks solved; lower is better.",
           "minutes", "per_solved", over="all", digits=1),
    Metric("steps", "Performance", "Steps", "Mean steps (model calls) per attempt; lower is better.",
           "steps", "mean", over="all", digits=1),
    Metric("tokens_per_solve", "Performance", "Tokens / solve", "All tokens (in + out) ÷ tasks solved; lower is better.",
           "tokens", "per_solved", over="all", digits=0),
]


def selected(cfg: dict | None = None) -> list[Metric]:
    show = ((cfg or {}).get("metrics") or {}).get("show")
    if not show:
        return list(METRICS)
    wanted = set(show)
    return [m for m in METRICS if m.key in wanted]


def as_dicts(cfg: dict | None = None) -> list[dict]:
    return [asdict(m) for m in selected(cfg)]


def _median(xs: list[float]) -> float | None:
    xs = sorted(xs)
    if not xs:
        return None
    k = len(xs) // 2
    return xs[k] if len(xs) % 2 else (xs[k - 1] + xs[k]) / 2


def value(metric: Metric, rows: list[dict]) -> float | int | None:
    """One model's value for a metric, from its attempt rows (see report.collect)."""
    if metric.over == "changed":
        pool = [r for r in rows if r.get("lines_changed")]
    elif metric.over == "solved":
        pool = [r for r in rows if r.get("solved_strict")]
    else:
        pool = rows
    vals = [r.get(metric.field) for r in pool]
    nums = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if metric.agg == "count":
        if all(v is None for v in vals) and vals:
            return None
        return sum(1 for v in vals if v)  # True, or a count above 0
    if metric.agg == "per_solved":
        solved = sum(1 for r in rows if r.get("solved_strict"))
        return round(sum(nums) / solved, 4) if solved and nums else None
    if not nums:
        return None
    if metric.agg == "sum":
        out = sum(nums)
    elif metric.agg == "median":
        out = _median(nums)
    else:
        out = sum(nums) / len(nums)
    return round(out, 4)  # displayed with the metric's digits by fmt()


def summarize(rows: list[dict], cfg: dict | None = None) -> dict | None:
    """{metric key: value} for one model, plus how many attempts each pool had."""
    if not rows or "size_vs_fix" not in rows[0]:
        return None  # no indicators were computed (report written without the config)
    out: dict = {m.key: value(m, rows) for m in selected(cfg)}
    out["attempts_with_changes"] = sum(1 for r in rows if r.get("lines_changed"))
    out["solved"] = sum(1 for r in rows if r.get("solved_strict"))
    return out


def fmt(metric: Metric | dict, v) -> str:
    """Counts and totals as whole numbers; everything else with the metric's digits."""
    if v is None:
        return "–"
    m = metric if isinstance(metric, dict) else asdict(metric)
    from decimal import ROUND_HALF_UP, Decimal  # round halves up, like the console (JavaScript)
    digits = 0 if m["agg"] in ("count", "sum") else m["digits"]
    q = Decimal(str(v)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    q = abs(q) if q == 0 else q  # no "-0.0"
    return f"{q:,.{digits}f}{m['unit']}"


NOTE = ("Not scored. Pass/fail on the hidden tests is the only score; these metrics describe how good, "
        "maintainable and fast the passing (and failing) changes are, and how efficiently each model "
        "worked. Comparisons are against the real fix from the repository's history.")
