"""The sandbox: a fresh, locked-down container per attempt, plus the answer key and the grade.

Each attempt gets its own copy of the code at the starting commit, made with `git archive`, with
a one-commit history of its own. The model can use git inside the container, but it cannot see
the original repository's history, which contains the real change (the answer). Docker runs the
code: the copy is mounted at /work/repo in a container with no network, limited memory and CPUs,
and a non-root user. The coding agent works in that container through `docker exec`
(coding_agent/sandbox.py). Grading runs the tests in the same container.

The model can write to the copy's .git folder, and git on this machine would run hooks or
config commands it finds there. So a clean copy of .git is saved when the attempt starts, outside
the container's reach, and put back before git runs on this machine again.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import report

LABEL = "gauge=1"          # every container we start carries it, so cleanup finds them all
REPO_IN_CONTAINER = "/work/repo"
# Bump when the container environment changes in a way that changes test results, so answer keys
# built in an older environment are not mixed with new attempts (orchestrator checks it).
# 2: PYTHONPATH=/work/repo, so a test that starts its own Python process (xarray's
#    test_lazy_import) can import the repository's xarray, as in xarray's own CI.
SANDBOX_ENV = 2


# ---------- settings and tasks ----------

@dataclass
class Settings:
    repo_path: Path = Path("../xarray")
    image: str = "gauge-xarray"
    memory: str = "4g"
    cpus: str = "2"
    user: str = "auto"              # "auto" = your own user id, so the agent can edit the copy
    network: str = "none"
    test_timeout_seconds: int = 1200
    work_dir: Path = Path("runs/sandbox-work")

    @classmethod
    def from_config(cls, cfg: dict | None) -> "Settings":
        cfg = cfg or {}
        sb = cfg.get("sandbox") or {}
        d = cls()
        return cls(
            repo_path=Path(cfg.get("repo_path", d.repo_path)),
            image=str(sb.get("image", d.image)),
            memory=str(sb.get("memory", d.memory)),
            cpus=str(sb.get("cpus", d.cpus)),
            user=str(sb.get("user", d.user)),
            network=str(sb.get("network", d.network)),
            test_timeout_seconds=int(sb.get("test_timeout_seconds", d.test_timeout_seconds)),
            work_dir=Path(cfg.get("run_dir", "runs")) / "sandbox-work",
        )

    def docker_user(self) -> str:
        if self.user == "auto":
            return f"{os.getuid()}:{os.getgid()}"
        return self.user


@dataclass
class Task:
    task_id: str            # e.g. "b3f5db3728"
    repo: str               # e.g. "xarray" (the folder the task sits in)
    folder: Path            # holds task.json, task.md, tests.patch
    commit: str             # the real change
    parent: str             # the starting commit
    test_files: list[str]   # files the hidden tests change, as listed in task.json

    @property
    def full_id(self) -> str:
        return f"{self.repo}-{self.task_id}"

    @property
    def tests_patch(self) -> Path:
        return self.folder / "tests.patch"

    @property
    def run_files(self) -> list[str]:
        """The test files pytest runs (helpers such as tests/__init__.py are not run)."""
        return [f for f in self.test_files if Path(f).name.startswith("test_")]

    @property
    def tests_dir(self) -> str:
        """The folder whose files are reset before grading (e.g. xarray/tests)."""
        dirs = {str(Path(f).parent) for f in self.test_files}
        return os.path.commonpath(sorted(dirs)) if dirs else "."

    @classmethod
    def load(cls, folder: str | Path) -> "Task":
        folder = Path(folder)
        meta = json.loads((folder / "task.json").read_text())
        return cls(task_id=meta["task_id"], repo=folder.parent.name, folder=folder,
                   commit=meta["commit"], parent=meta["parent"], test_files=meta["test_files"])


@dataclass
class Attempt:
    task: Task
    name: str               # container name; give it to coding_agent's DockerSandbox
    tree: Path              # the repository copy on this machine
    settings: Settings
    start_sha: str = ""     # the copy's only commit: the starting code
    git_backup: Path | None = None  # clean copy of .git, outside the container's reach
    timings: dict = field(default_factory=dict)


# ---------- small helpers ----------

class SandboxError(RuntimeError):
    pass


def _run(args: list[str], timeout: int = 600, input: str | None = None,
         check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(args, capture_output=True, text=True, errors="replace",
                          timeout=timeout, input=input)
    if check and proc.returncode != 0:
        raise SandboxError(f"{' '.join(args[:4])} ... failed: {(proc.stderr or proc.stdout).strip()[:500]}")
    return proc


def _git(tree: Path, *args: str, check: bool = True, timeout: int = 600) -> subprocess.CompletedProcess:
    return _run(["git", "-C", str(tree), *args], check=check, timeout=timeout)


# ---------- lifecycle ----------

def build_image(settings: Settings, context: Path = Path(__file__).parent) -> None:
    _run(["docker", "build", "-t", settings.image, str(context)], timeout=3600)


def docker_run_args(name: str, tree: Path, settings: Settings) -> list[str]:
    return ["docker", "run", "-d", "--name", name, "--label", LABEL,
            "--network", settings.network,
            "--memory", settings.memory, "--memory-swap", settings.memory,
            "--cpus", settings.cpus, "--pids-limit", "1024",
            "--user", settings.docker_user(), "-e", "HOME=/tmp", "-e", f"PYTHONPATH={REPO_IN_CONTAINER}",
            "-v", f"{tree.resolve()}:{REPO_IN_CONTAINER}", "-w", REPO_IN_CONTAINER,
            settings.image, "sleep", "infinity"]


def start(task: Task, settings: Settings, tag: str) -> Attempt:
    """A fresh copy of the repository at the starting commit, inside a new locked container."""
    t0 = time.monotonic()
    repo = settings.repo_path.resolve()
    if not (repo / ".git").exists():
        raise SandboxError(f"no git repository at {repo} (set repo_path in config.yaml)")
    name = container_name(task.task_id, tag)
    tree = (settings.work_dir / name).resolve()
    attempt = Attempt(task=task, name=name, tree=tree, settings=settings,
                      git_backup=(settings.work_dir / f"{name}.git-clean").resolve())
    stop(attempt)                                   # leftovers from a crashed earlier run
    tree.mkdir(parents=True)
    try:
        _copy_commit(repo, task.parent, tree)
        _git(tree, "init", "-q")
        _git(tree, "add", "-A")
        _git(tree, "-c", "user.name=gauge", "-c", "user.email=gauge@localhost",
             "commit", "-q", "--no-verify", "-m", "Starting code")
        attempt.start_sha = _git(tree, "rev-parse", "HEAD").stdout.strip()
        shutil.copytree(tree / ".git", attempt.git_backup, symlinks=True)
        _run(docker_run_args(name, tree, settings), timeout=120)
    except Exception:
        stop(attempt)
        raise
    attempt.timings["start_seconds"] = round(time.monotonic() - t0, 1)
    return attempt


def container_name(task_id: str, tag: str) -> str:
    """A valid, unique Docker name. Long or unusual tags (model names) are cleaned and shortened,
    with a short hash so two different tags never get the same name."""
    raw = f"gauge-{task_id}-{tag}"
    name = re.sub(r"[^a-zA-Z0-9_.-]", "-", raw)
    if len(name) > 60 or name != raw:
        name = f"{name[:51]}-{hashlib.sha1(raw.encode()).hexdigest()[:8]}"
    return name


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path, ignore_errors=True)


def _restore_clean_git(attempt: Attempt) -> None:
    """Throw away whatever the model did to .git (hooks, config) and put the clean copy back,
    before git runs on this machine."""
    if attempt.git_backup is None or not attempt.git_backup.exists():
        raise SandboxError("the clean copy of .git is missing; cannot safely run git on the copy")
    _remove(attempt.tree / ".git")
    shutil.copytree(attempt.git_backup, attempt.tree / ".git", symlinks=True)


def _copy_commit(repo: Path, commit: str, dest: Path) -> None:
    """Write the files of `commit` into `dest`, without any git history."""
    archive = subprocess.Popen(["git", "-C", str(repo), "archive", "--format=tar", commit],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    untar = subprocess.run(["tar", "-x", "-C", str(dest)], stdin=archive.stdout,
                           capture_output=True, text=True)
    archive.stdout.close()
    err = archive.stderr.read().decode(errors="replace")
    if archive.wait() != 0 or untar.returncode != 0:
        raise SandboxError(f"could not copy commit {commit[:10]}: {err or untar.stderr}"[:500])


def stop(attempt: Attempt) -> None:
    """Delete the container and the copy of the code. Safe to call more than once."""
    _run(["docker", "rm", "-f", attempt.name], check=False, timeout=120)
    _remove(attempt.tree)
    if attempt.git_backup is not None:
        _remove(attempt.git_backup)


def cleanup_all(settings: Settings) -> int:
    """Remove every container this tool started, and stray repository copies. Returns how many
    containers were removed."""
    ids = _run(["docker", "ps", "-aq", "--filter", f"label={LABEL}"], check=False).stdout.split()
    if ids:
        _run(["docker", "rm", "-f", *ids], check=False)
    if settings.work_dir.exists():
        for p in settings.work_dir.iterdir():
            _remove(p)
    return len(ids)


def running_containers() -> list[str]:
    return _run(["docker", "ps", "-aq", "--filter", f"label={LABEL}"], check=False).stdout.split()


# ---------- preparing the code ----------

def save_patch(attempt: Attempt) -> str:
    """Everything the model changed, as a diff against the starting commit."""
    _restore_clean_git(attempt)
    _git(attempt.tree, "add", "-A")
    diff = _git(attempt.tree, "diff", "--cached", "--binary", attempt.start_sha).stdout
    _git(attempt.tree, "reset", "-q", attempt.start_sha)
    return diff


def apply_real_change(attempt: Attempt) -> None:
    """Put the original commit's change in place (used to build and check the answer key)."""
    t = attempt.task
    _restore_clean_git(attempt)
    diff = _git(attempt.settings.repo_path.resolve(), "diff", "--binary", t.parent, t.commit).stdout
    _run(["git", "-C", str(attempt.tree), "apply", "--whitespace=nowarn", "-"], input=diff)


def install_hidden_tests(attempt: Attempt) -> None:
    """Reset the test folder to the starting commit, so edits by the model cannot count, then
    add the hidden tests."""
    t = attempt.task
    _restore_clean_git(attempt)
    _git(attempt.tree, "checkout", "-q", attempt.start_sha, "--", t.tests_dir)
    _git(attempt.tree, "clean", "-fdq", "--", t.tests_dir)
    _git(attempt.tree, "apply", str(t.tests_patch.resolve()))


def run_tests(attempt: Attempt, log_path: Path | None = None) -> report.Report:
    s = attempt.settings
    # CI=1 and a wide COLUMNS stop pytest from cutting failure messages short; the wording score
    # needs the whole message.
    cmd = (f"cd {REPO_IN_CONTAINER} && CI=1 COLUMNS=1000 timeout --kill-after=10 {s.test_timeout_seconds} "
           f"python -m pytest -p no:cacheprovider -q -rA --tb=short -o addopts= "
           + " ".join(attempt.task.run_files))
    t0 = time.monotonic()
    try:
        proc = _run(["docker", "exec", attempt.name, "bash", "-lc", cmd],
                    timeout=s.test_timeout_seconds + 60, check=False)
        log, code = (proc.stdout or "") + (proc.stderr or ""), proc.returncode
    except subprocess.TimeoutExpired:
        log, code = "", 124
    attempt.timings["test_seconds"] = round(time.monotonic() - t0, 1)
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(log)
    return report.parse(log, exit_code=code, timed_out=code in (124, 137))


# ---------- answer key and grade ----------

def write_answer_key(task: Task, key: report.AnswerKey, path: Path) -> dict:
    data = {
        "task_id": task.full_id,
        "test_patch": str(task.tests_patch),
        "hidden_tests": key.hidden_tests,
        "existing_tests_to_check": task.run_files,
        "keep_passing": key.keep_passing,
        "usable": key.usable,
        "problems": key.problems,
        "sandbox_env": SANDBOX_ENV,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n")
    return data


def build_answer_key(task: Task, settings: Settings, out_dir: Path) -> report.AnswerKey:
    """Run the hidden tests on the starting code and on the real change. Keep the tests that fail
    before and pass after; drop the task, with a reason, if there are none or they do not load."""
    a = start(task, settings, "answerkey-before")
    try:
        install_hidden_tests(a)
        before = run_tests(a, out_dir / "answer_key_before.log")
    finally:
        stop(a)
    a = start(task, settings, "answerkey-after")
    try:
        apply_real_change(a)
        install_hidden_tests(a)
        after = run_tests(a, out_dir / "answer_key_after.log")
    finally:
        stop(a)
    key = report.build_answer_key(before, after)
    write_answer_key(task, key, out_dir / "answer_key.json")
    return key


def load_answer_key(path: Path) -> dict:
    return json.loads(Path(path).read_text())


def grade(attempt: Attempt, answer_key: dict, model: str, out_dir: Path) -> dict:
    """Save the model's change, put the hidden tests in, run them, and write result.json."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "patch.diff").write_text(save_patch(attempt))
    install_hidden_tests(attempt)
    t0 = time.monotonic()
    rep = run_tests(attempt, out_dir / "grade.log")
    result = report.grade(rep, answer_key["hidden_tests"], answer_key.get("keep_passing", []),
                          task_id=attempt.task.full_id, model=model)
    result["grading_seconds"] = round(time.monotonic() - t0, 1)
    (out_dir / "result.json").write_text(json.dumps(result, indent=1) + "\n")
    return result


def apply_patch(attempt: Attempt, patch: str) -> None:
    """Put a saved change (patch.diff) onto a fresh copy. An empty patch changes nothing."""
    if not patch.strip():
        return
    _restore_clean_git(attempt)
    _run(["git", "-C", str(attempt.tree), "apply", "--whitespace=nowarn", "--binary", "-"], input=patch)


def grade_patch(task: Task, settings: Settings, answer_key: dict, patch: str, model: str,
                out_dir: Path) -> dict:
    """Grade a saved change in a fresh container: copy at the starting commit, apply the patch,
    then grade as usual (hidden tests in, test run, result.json). Used after the agent's own
    container is gone, so grading never shares a container with the model."""
    attempt = start(task, settings, f"{model}-grade")
    try:
        try:
            apply_patch(attempt, patch)
        except SandboxError as e:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "patch.diff").write_text(patch)
            result = report.grade(report.Report(), answer_key["hidden_tests"],
                                  answer_key.get("keep_passing", []),
                                  task_id=task.full_id, model=model)
            result["existing_tests_broken"] = []   # nothing ran, so nothing is known to be broken
            result["runtime_errors"] = [f"the patch did not apply: {e}"]
            (out_dir / "result.json").write_text(json.dumps(result, indent=1) + "\n")
            return result
        return grade(attempt, answer_key, model=model, out_dir=out_dir)
    finally:
        stop(attempt)
