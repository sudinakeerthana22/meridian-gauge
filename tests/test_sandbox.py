"""Tests for the sandbox (part 1).

Most tests need neither Docker nor xarray: report parsing and grading use sample pytest output,
and the lifecycle tests use a tiny git repository with Docker calls faked out. The real-Docker
checks are `python -m sandbox check` and `python -m sandbox smoke`; one test here uses real Docker
and is skipped when Docker is not running.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import sandbox
from sandbox import report
from sandbox import sandbox as sb

ROOT = Path(__file__).resolve().parent.parent
TASKS = ROOT / "tasks" / "xarray"


# ---------- reading pytest's report ----------

LOG = """\
=========================== short test summary info ============================
PASSED xarray/tests/test_a.py::test_one
PASSED xarray/tests/test_a.py::TestX::test_param[a-b]
FAILED xarray/tests/test_a.py::test_two - AssertionError: assert 1 == 2
FAILED xarray/tests/test_a.py::test_words - AssertionError: Regex pattern did not match.
ERROR xarray/tests/test_a.py::test_setup - RuntimeError: fixture broke
SKIPPED [1] xarray/tests/test_a.py:10: needs scipy
XFAIL xarray/tests/test_a.py::test_known - known bug
ERROR xarray/tests/test_b.py - ImportError: cannot import name 'foo'
PASSED xarray/tests/test_a.py::test_one
2 failed, 2 passed, 1 skipped, 1 xfailed, 2 errors in 0.5s
"""


def test_parse_reads_every_outcome():
    r = report.parse(LOG)
    assert r.tests["xarray/tests/test_a.py::test_one"].status == "PASSED"
    assert r.tests["xarray/tests/test_a.py::TestX::test_param[a-b]"].status == "PASSED"
    assert r.tests["xarray/tests/test_a.py::test_two"].message == "AssertionError: assert 1 == 2"
    assert r.tests["xarray/tests/test_a.py::test_setup"].status == "ERROR"
    assert r.tests["xarray/tests/test_a.py::test_known"].status == "XFAIL"
    assert r.file_errors == ["xarray/tests/test_b.py: ImportError: cannot import name 'foo'"]
    assert not any("SKIPPED [1]" in t for t in r.tests)




def test_wording_detection():
    r = report.parse(LOG)
    assert report.is_wording_only(r.tests["xarray/tests/test_a.py::test_words"])
    assert not report.is_wording_only(r.tests["xarray/tests/test_a.py::test_two"])
    assert not report.is_wording_only(None)
    warn = report.Outcome("FAILED", "Failed: DID NOT WARN. No warnings of type (<class 'UserWarning'>,) "
                                    "matching the regex were emitted.")
    assert report.is_wording_only(warn)


# ---------- answer key ----------

def rep(**tests):
    return report.Report(tests={k.replace("__", "::"): report.Outcome(v) for k, v in tests.items()})


def test_answer_key_keeps_tests_that_fail_before_and_pass_after():
    before = rep(t__a="PASSED", t__b="FAILED", t__c="PASSED")
    after = rep(t__a="PASSED", t__b="PASSED", t__c="FAILED", t__new="PASSED")
    key = report.build_answer_key(before, after)
    assert key.hidden_tests == ["t::b", "t::new"]      # new tests count: missing before
    assert key.keep_passing == ["t::a"]                # c fails after the real change: not kept
    assert key.usable


def test_answer_key_rejects_tasks_without_hidden_tests():
    key = report.build_answer_key(rep(t__a="PASSED"), rep(t__a="PASSED"))
    assert not key.usable and "no test fails before" in key.problems[0]


def test_answer_key_rejects_tests_that_do_not_load():
    after = rep(t__a="PASSED")
    after.file_errors = ["xarray/tests/test_x.py: ImportError"]
    key = report.build_answer_key(rep(), after)
    assert not key.usable and "do not load" in key.problems[0]


def test_answer_key_rejects_timeouts():
    after = rep(t__a="PASSED")
    after.timed_out = True
    assert not report.build_answer_key(rep(), after).usable


# ---------- grading ----------

def test_result_has_the_shared_format():
    example = json.loads((ROOT / "examples" / "result.json").read_text())
    res = report.grade(rep(t__h="PASSED"), ["t::h"], [], "xarray-x", "m")
    assert set(res) | {"grading_seconds"} == set(example)  # grading_seconds is added by sandbox.grade
    assert set(res["hidden_tests"]) == set(example["hidden_tests"])


def test_grade_solved():
    res = report.grade(rep(t__h="PASSED", t__k="PASSED"), ["t::h"], ["t::k"], "id", "m")
    assert res["solved_strict"] and res["solved_wording_ignored"]
    assert res["hidden_tests"] == {"passed": 1, "total": 1, "failed": []}


def test_grade_hidden_test_fails():
    res = report.grade(rep(t__h="FAILED", t__k="PASSED"), ["t::h"], ["t::k"], "id", "m")
    assert not res["solved_strict"] and not res["solved_wording_ignored"]
    assert res["hidden_tests"]["failed"] == ["t::h"]


def test_grade_missing_hidden_test_counts_as_failed():
    res = report.grade(rep(), ["t::h"], [], "id", "m")
    assert not res["solved_strict"] and res["hidden_tests"]["failed"] == ["t::h"]


def test_grade_broken_existing_test():
    res = report.grade(rep(t__h="PASSED", t__k="FAILED"), ["t::h"], ["t::k"], "id", "m")
    assert not res["solved_strict"] and res["existing_tests_broken"] == ["t::k"]


def test_grade_wording_only_failure():
    r = report.Report(tests={"t::h": report.Outcome("FAILED", "AssertionError: Regex pattern did not match."),
                             "t::k": report.Outcome("PASSED")})
    res = report.grade(r, ["t::h"], ["t::k"], "id", "m")
    assert not res["solved_strict"] and res["solved_wording_ignored"]


def test_grade_wording_plus_real_failure_is_not_solved():
    r = report.Report(tests={"t::h": report.Outcome("FAILED", "Regex pattern did not match."),
                             "t::g": report.Outcome("FAILED", "assert 1 == 2")})
    res = report.grade(r, ["t::h", "t::g"], [], "id", "m")
    assert not res["solved_strict"] and not res["solved_wording_ignored"]


def test_grade_records_runtime_errors_and_timeouts():
    r = rep(t__h="ERROR")
    r.file_errors = ["xarray/tests/test_b.py: ImportError"]
    r.timed_out = True
    res = report.grade(r, ["t::h"], [], "id", "m")
    assert not res["solved_strict"] and not res["solved_wording_ignored"]
    assert "the tests did not finish in time" in res["runtime_errors"]
    assert any("ImportError" in e for e in res["runtime_errors"])




# ---------- tasks and settings ----------

def test_all_thirteen_tasks_load():
    folders = sorted(p for p in TASKS.iterdir() if p.is_dir())
    assert len(folders) == 13
    for f in folders:
        t = sandbox.Task.load(f)
        assert t.full_id == f"xarray-{f.name}"
        assert t.run_files and all(Path(x).name.startswith("test_") for x in t.run_files)
        assert t.tests_dir == "xarray/tests"
        assert t.tests_patch.exists() and (f / "task.md").exists()


def test_helper_files_are_not_run():
    t = sandbox.Task.load(TASKS / "b3f5db3728")
    assert t.run_files == ["xarray/tests/test_variable.py"]


def test_settings_from_config():
    s = sandbox.Settings.from_config({"repo_path": "../xr", "run_dir": "runs/r1",
                                      "sandbox": {"image": "img", "memory": "2g", "cpus": 1,
                                                  "user": "1000:1000", "network": "none"}})
    assert (s.repo_path, s.image, s.memory, s.cpus, s.user) == (Path("../xr"), "img", "2g", "1", "1000:1000")
    assert s.work_dir == Path("runs/r1/sandbox-work")
    assert s.docker_user() == "1000:1000"
    assert sandbox.Settings(user="auto").docker_user().count(":") == 1


def test_container_is_locked_down(tmp_path):
    args = sb.docker_run_args("c1", tmp_path, sandbox.Settings(user="1000:1000"))
    joined = " ".join(args)
    for flag in ("--network none", "--memory 4g", "--memory-swap 4g", "--cpus 2",
                 "--user 1000:1000", "--label gauge=1", "--pids-limit"):
        assert flag in joined
    assert f"{tmp_path.resolve()}:/work/repo" in joined
    # tests that start their own Python process (xarray's test_lazy_import) find the repo's xarray
    assert "-e PYTHONPATH=/work/repo" in joined


# ---------- the whole lifecycle on a tiny repository, Docker faked ----------

def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def tiny(tmp_path, monkeypatch):
    """A repository with a starting commit and a fix commit that also adds a test, a task
    folder for it, and Docker replaced by a fake that records calls."""
    repo = tmp_path / "repo"
    (repo / "pkg" / "tests").mkdir(parents=True)
    (repo / "pkg" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "pkg" / "tests" / "test_calc.py").write_text("def test_zero():\n    assert True\n")
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "start")
    parent = git(repo, "rev-parse", "HEAD").strip()
    (repo / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (repo / "pkg" / "tests" / "test_calc.py").write_text(
        "def test_zero():\n    assert True\n\n\ndef test_add():\n    from pkg.calc import add\n    assert add(1, 2) == 3\n")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "fix")
    commit = git(repo, "rev-parse", "HEAD").strip()

    folder = tmp_path / "tasks" / "tiny" / "t1"
    folder.mkdir(parents=True)
    (folder / "task.json").write_text(json.dumps({
        "task_id": "t1", "commit": commit, "parent": parent,
        "test_files": ["pkg/tests/test_calc.py"], "hidden_tests": ["pkg/tests/test_calc.py::test_add"],
        "keep_passing": []}))
    (folder / "task.md").write_text("Fix add.")
    (folder / "tests.patch").write_text(git(repo, "diff", parent, commit, "--", "pkg/tests"))

    calls = []
    real_run = sb._run

    def fake_run(args, **kw):
        if args[0] == "docker":
            calls.append(args)
            if args[1] == "exec":       # "run the tests": pass if the fix is in, as pytest would report
                run = [c for c in calls if c[1] == "run" and c[c.index("--name") + 1] == args[2]][-1]
                tree = Path(next(a for a in run if a.endswith(":/work/repo")).rsplit(":", 1)[0])
                lines = ["PASSED pkg/tests/test_calc.py::test_zero"]
                tests = (tree / "pkg" / "tests" / "test_calc.py").read_text()
                if "test_add" in tests:
                    fixed = "a + b" in (tree / "pkg" / "calc.py").read_text()
                    lines.append(f"{'PASSED' if fixed else 'FAILED'} pkg/tests/test_calc.py::test_add"
                                 + ("" if fixed else " - assert -1 == 3"))
                return subprocess.CompletedProcess(args, 0, stdout="\n".join(lines), stderr="")
            if args[1] == "ps":
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")
        return real_run(args, **kw)

    monkeypatch.setattr(sb, "_run", fake_run)
    settings = sandbox.Settings(repo_path=repo, user="1000:1000", work_dir=tmp_path / "work")
    return sandbox.Task.load(folder), settings, calls, tmp_path


def test_start_makes_a_history_free_copy(tiny):
    task, s, calls, _ = tiny
    a = sandbox.start(task, s, "x")
    try:
        assert (a.tree / "pkg" / "calc.py").read_text().endswith("a - b\n")      # starting code
        log = git(a.tree, "log", "--oneline")
        assert len(log.strip().splitlines()) == 1                               # no real history
        assert task.commit not in git(a.tree, "rev-list", "--all")              # the answer is absent
        assert any(c[1] == "run" and "--network" in c for c in calls)
    finally:
        sandbox.stop(a)
    assert not a.tree.exists()
    assert any(c[:3] == ["docker", "rm", "-f"] for c in calls)


def test_save_patch_and_hidden_tests(tiny):
    task, s, _, _ = tiny
    a = sandbox.start(task, s, "x")
    try:
        (a.tree / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        (a.tree / "pkg" / "tests" / "test_calc.py").write_text("# the model rewrote the tests\n")
        (a.tree / "pkg" / "tests" / "test_extra.py").write_text("x = 1\n")
        patch = sandbox.save_patch(a)
        assert "+    return a + b" in patch and "test_extra.py" in patch
        sandbox.install_hidden_tests(a)
        tests = (a.tree / "pkg" / "tests" / "test_calc.py").read_text()
        assert "def test_add" in tests and "rewrote" not in tests      # model's test edits undone
        assert not (a.tree / "pkg" / "tests" / "test_extra.py").exists()
        assert (a.tree / "pkg" / "calc.py").read_text().endswith("a + b\n")  # the fix stays
    finally:
        sandbox.stop(a)


def test_answer_key_and_grades_end_to_end(tiny):
    task, s, _, tmp = tiny
    key = sandbox.build_answer_key(task, s, tmp / "out")
    assert key.usable and key.hidden_tests == ["pkg/tests/test_calc.py::test_add"]
    assert key.keep_passing == ["pkg/tests/test_calc.py::test_zero"]
    data = sandbox.load_answer_key(tmp / "out" / "answer_key.json")
    assert data["task_id"] == "tiny-t1"

    a = sandbox.start(task, s, "real")
    try:
        sandbox.apply_real_change(a)
        res = sandbox.grade(a, data, "m", tmp / "real")
    finally:
        sandbox.stop(a)
    assert res["solved_strict"]
    assert "+    return a + b" in (tmp / "real" / "patch.diff").read_text()

    a = sandbox.start(task, s, "empty")
    try:
        res = sandbox.grade(a, data, "m", tmp / "empty")
    finally:
        sandbox.stop(a)
    assert not res["solved_strict"] and not res["solved_wording_ignored"]
    assert json.loads((tmp / "empty" / "result.json").read_text())["hidden_tests"]["failed"]
    assert not list((s.work_dir).iterdir())                     # every copy deleted


def test_check_command_end_to_end(tiny, monkeypatch, capsys):
    task, s, _, tmp = tiny
    import sandbox.__main__ as cli
    monkeypatch.setattr(cli, "load_settings", lambda path: s)
    code = cli.main(["check", str(task.folder), "--out", str(tmp / "check")])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "ALL CHECKS PASSED" in out
    assert json.loads((tmp / "check" / "check.json").read_text())["passed"]


def test_start_fails_cleanly_without_a_repository(tiny):
    task, s, _, tmp = tiny
    from dataclasses import replace
    with pytest.raises(sandbox.SandboxError, match="no git repository"):
        sandbox.start(task, replace(s, repo_path=tmp / "nowhere"), "x")


# ---------- real Docker (skipped when Docker is not available) ----------

def docker_ok():
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


@pytest.mark.skipif(not docker_ok(), reason="Docker is not running")
def test_real_container_has_no_network(tmp_path):
    img = "python:3.13-slim"
    if subprocess.run(["docker", "image", "inspect", img], capture_output=True).returncode != 0:
        pytest.skip(f"image {img} not pulled")
    s = sandbox.Settings(image=img)
    name = "gauge-selftest-network"
    subprocess.run(sb.docker_run_args(name, tmp_path, s), check=True, capture_output=True)
    try:
        proc = subprocess.run(["docker", "exec", name, "python", "-c",
                               "import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)"],
                              capture_output=True, text=True)
        assert proc.returncode != 0
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def test_smoke_command_is_available():
    import sandbox.__main__ as cli
    with pytest.raises(SystemExit) as e:
        cli.main(["smoke", "--help"])
    assert e.value.code == 0


def test_model_cannot_make_git_run_commands_on_this_machine(tiny):
    """A model could plant a git hook or a config command in the copy's .git. Neither may run when
    the sandbox uses git on this machine to save the patch and add the hidden tests."""
    task, s, _, tmp = tiny
    marker_hook, marker_cfg = tmp / "HOOK_RAN", tmp / "CONFIG_RAN"
    a = sandbox.start(task, s, "x")
    try:
        hook = a.tree / ".git" / "hooks" / "post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\ntouch {marker_hook}\n")
        hook.chmod(0o755)
        git(a.tree, "config", "core.fsmonitor", f"touch {marker_cfg}; true")
        git(a.tree, "config", "core.hooksPath", str(hook.parent))
        (a.tree / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        patch = sandbox.save_patch(a)
        sandbox.install_hidden_tests(a)
        assert "+    return a + b" in patch
        assert ".git" not in patch
    finally:
        sandbox.stop(a)
    assert not marker_hook.exists() and not marker_cfg.exists()


def test_model_deleting_git_does_not_break_grading(tiny):
    task, s, _, _ = tiny
    a = sandbox.start(task, s, "x")
    try:
        shutil.rmtree(a.tree / ".git")
        (a.tree / ".git").symlink_to("/")
        (a.tree / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        assert "+    return a + b" in sandbox.save_patch(a)
    finally:
        sandbox.stop(a)
    assert not a.tree.exists() and not a.git_backup.exists()


def test_container_names_are_valid_and_unique():
    a = sb.container_name("b3f5db3728", "inclusionai/ling-3.2-flash:free")
    b = sb.container_name("b3f5db3728", "inclusionai/ling-3.2-flash:paid")
    assert a != b and len(a) <= 60 and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", a)
    long1 = sb.container_name("b3f5db3728", "x" * 80 + "1")
    long2 = sb.container_name("b3f5db3728", "x" * 80 + "2")
    assert long1 != long2 and len(long1) <= 60
    assert sb.container_name("b3f5db3728", "smoke") == "gauge-b3f5db3728-smoke"
