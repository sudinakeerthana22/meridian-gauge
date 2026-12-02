"""Read pytest's report and turn it into an answer key or a grade. No Docker here, so it is
easy to test.

Tests are run with `pytest -rA`, which ends with one summary line per test, for example:

    PASSED xarray/tests/test_variable.py::TestVariable::test_attrs
    FAILED xarray/tests/test_x.py::test_y - AssertionError: Regex pattern did not match.
    ERROR xarray/tests/test_x.py - ImportError: cannot import name 'foo'
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

STATUSES = ("PASSED", "FAILED", "ERROR", "SKIPPED", "XFAIL", "XPASS")
_LINE = re.compile(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) (\S.*?)(?: - (.*))?$")

# A failure is "only about wording" when pytest found the right error or warning but its message
# did not match the expected text (pytest.raises(..., match=...) or pytest.warns(..., match=...)).
_WORDING = ("Regex pattern did not match", "matching the regex were emitted")


@dataclass
class Outcome:
    status: str          # one of STATUSES
    message: str = ""    # the text after " - ", if any


@dataclass
class Report:
    tests: dict[str, Outcome] = field(default_factory=dict)   # test id -> first outcome seen
    file_errors: list[str] = field(default_factory=list)      # "ERROR <file> - ..." lines (collection)
    timed_out: bool = False
    exit_code: int | None = None


def parse(log: str, exit_code: int | None = None, timed_out: bool = False) -> Report:
    """Collect every test's outcome from `pytest -rA` output."""
    rep = Report(exit_code=exit_code, timed_out=timed_out)
    for line in log.splitlines():
        m = _LINE.match(line.rstrip())
        if not m:
            continue
        status, name, message = m.group(1), m.group(2).strip(), (m.group(3) or "").strip()
        if "::" not in name:
            if status == "ERROR":       # a whole file failed to load
                rep.file_errors.append(f"{name}: {message}" if message else name)
            continue                    # e.g. "SKIPPED [1] file.py:12: reason"
        rep.tests.setdefault(name, Outcome(status, message))
    return rep


def is_wording_only(outcome: Outcome | None) -> bool:
    return bool(outcome and outcome.status == "FAILED"
                and any(w in outcome.message for w in _WORDING))


@dataclass
class AnswerKey:
    hidden_tests: list[str]     # fail (or are missing) before the change, pass after it
    keep_passing: list[str]     # pass both before and after: the model must not break them
    problems: list[str]         # why the task is unusable; empty when it is usable

    @property
    def usable(self) -> bool:
        return not self.problems


def build_answer_key(before: Report, after: Report) -> AnswerKey:
    """`before`: starting commit plus the hidden tests. `after`: the real change plus the hidden
    tests. A hidden test is one that does not pass before and passes after."""
    problems = []
    if before.timed_out or after.timed_out:
        problems.append("the tests did not finish in time")
    if after.file_errors:
        problems.append("tests do not load even with the real change: " + "; ".join(after.file_errors[:3]))
    passed_after = {t for t, o in after.tests.items() if o.status == "PASSED"}
    hidden = sorted(t for t in passed_after if before.tests.get(t, Outcome("MISSING")).status != "PASSED")
    keep = sorted(t for t in passed_after if before.tests.get(t, Outcome("")).status == "PASSED")
    if not hidden and not problems:
        problems.append("no test fails before the change and passes after it")
    return AnswerKey(hidden_tests=hidden, keep_passing=keep, problems=problems)


def grade(report: Report, hidden_tests: list[str], keep_passing: list[str],
          task_id: str, model: str) -> dict:
    """The result.json for one attempt (format: examples/result.json)."""
    def status(t: str) -> str:
        o = report.tests.get(t)
        return o.status if o else "MISSING"

    passed = [t for t in hidden_tests if status(t) == "PASSED"]
    failed = [t for t in hidden_tests if status(t) != "PASSED"]
    broken = [t for t in keep_passing if status(t) != "PASSED"]

    errors = list(report.file_errors)
    errors += [f"{t}: {o.message}" if o.message else t
               for t, o in report.tests.items() if o.status == "ERROR"]
    if report.timed_out:
        errors.append("the tests did not finish in time")

    strict = bool(hidden_tests) and not failed and not broken and not report.timed_out
    # Wording ignored: every failing hidden or existing test failed only on message text.
    wording = (bool(hidden_tests) and not report.timed_out and not report.file_errors
               and all(is_wording_only(report.tests.get(t)) for t in failed + broken))
    return {
        "task_id": task_id,
        "model": model,
        "hidden_tests": {"passed": len(passed), "total": len(hidden_tests), "failed": failed},
        "existing_tests_broken": broken,
        "runtime_errors": errors[:50],
        "solved_strict": strict,
        "solved_wording_ignored": strict or wording,
        # More detail for reports (not used for the score):
        "hidden_passed": passed,
        "existing_tests": {"checked": len(keep_passing), "broken": len(broken)},
        "failure_messages": {t: (report.tests[t].message or "")[:300]
                             for t in (failed + broken)[:30] if t in report.tests},
        "tests_seen": len(report.tests),
        "timed_out": report.timed_out,
        "exit_code": report.exit_code,
    }
