"""The metric list: how each one is summarised per model, and choosing which to show."""
from mcp_servers import metrics


def row(**kw):
    base = {"lines_changed": 10, "solved_strict": True, "size_vs_fix": 1.0, "unrelated_files": 0,
            "edited_tests": False, "existing_broken": 0, "new_lint_issues": 0, "complexity_added": 1,
            "complexity_vs_fix": 0, "nesting_added": 0, "function_growth": 3, "undocumented_new": 0,
            "duplicate_lines_added": 0, "mi_change": -1.0, "test_time_vs_fix": 1.0,
            "minutes": 2.0, "steps": 10, "tokens": 1000}
    base.update(kw)
    return base


def test_groups_and_keys_are_complete():
    keys = [m.key for m in metrics.METRICS]
    assert len(keys) == len(set(keys))
    assert {m.group for m in metrics.METRICS} == set(metrics.GROUPS)
    for m in metrics.METRICS:
        assert m.agg in {"median", "mean", "sum", "count", "per_solved"} and m.over in {"changed", "all", "solved"}
        assert m.help.endswith(".")


def test_summary_per_model():
    rows = [row(size_vs_fix=1.0, unrelated_files=1, new_lint_issues=2, minutes=3.0, tokens=500),
            row(size_vs_fix=3.0, solved_strict=False, edited_tests=True, existing_broken=2,
                test_time_vs_fix=9.0, minutes=5.0, tokens=1500),
            row(lines_changed=0, size_vs_fix=None, solved_strict=False, minutes=4.0, tokens=1000)]
    s = metrics.summarize(rows)
    assert s["size_vs_fix"] == 2.0               # median over the two attempts that changed code
    assert s["unrelated"] == 1 and s["edited_tests"] == 1 and s["broke_existing"] == 1
    assert s["new_lint"] == 2
    assert s["test_time_vs_fix"] == 1.0          # solved attempts only
    assert s["minutes_per_solve"] == 12.0        # all minutes / 1 solved
    assert s["tokens_per_solve"] == 3000
    assert s["attempts_with_changes"] == 2 and s["solved"] == 1


def test_missing_figures_stay_unknown():
    rows = [row(new_lint_issues=None, mi_change=None, solved_strict=False)]
    s = metrics.summarize(rows)
    assert s["new_lint"] is None and s["mi_change"] is None
    assert s["minutes_per_solve"] is None and s["test_time_vs_fix"] is None
    assert metrics.summarize([]) is None
    assert metrics.summarize([{"solved_strict": True}]) is None  # report written without indicators


def test_config_chooses_what_to_show():
    cfg = {"metrics": {"show": ["new_lint", "mi_change"]}}
    assert [m.key for m in metrics.selected(cfg)] == ["new_lint", "mi_change"]
    assert set(metrics.summarize([row()], cfg)) == {"new_lint", "mi_change", "attempts_with_changes", "solved"}
    assert len(metrics.selected({})) == len(metrics.METRICS)


def test_formatting():
    m = metrics.METRICS[0]
    assert metrics.fmt(m, None) == "–" and metrics.fmt(m, 1.5) == "1.50×" and metrics.fmt(m, 2.0) == "2.00×"
    by_key = {x.key: x for x in metrics.METRICS}
    assert metrics.fmt(by_key["tokens_per_solve"], 3273418.4) == "3,273,418"
    assert metrics.fmt(by_key["new_lint"], 3.0) == "3"
    assert metrics.fmt(by_key["steps"], 49.25) == "49.3"
    assert metrics.fmt(by_key["mi_change"], -0.02) == "0.0"  # halves round up, as in the console
