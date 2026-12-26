"""Run a target repository's code inside throwaway Docker containers.

Everything here is untrusted: the repository, and the tests a model wrote. So a
container never gets environment variables or folders from this machine, and it
has no network while tests run.
"""

import hashlib
import re
import subprocess
import tomllib
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path, PurePosixPath

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from kulp.models import InstallResult, RunResult, Workspace

IMAGE = "ghcr.io/astral-sh/uv:0.8.2-python3.12-bookworm"  # the full image has git and a compiler
LIMITS = [
    "--memory", "4g", "--cpus", "2", "--pids-limit", "1024",
    "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
]  # fmt: skip
INSTALL_TIMEOUT_S = 900
MAX_PYPROJECT_BYTES = 1_000_000
TEST_GROUPS = ("test", "tests", "testing", "dev")
# When each CPython came out, newest first. No 3.14: this uv can only fetch a beta of it.
PYTHONS = {
    "3.13": date(2024, 10, 7),
    "3.12": date(2023, 10, 2),
    "3.11": date(2022, 10, 24),
    "3.10": date(2021, 10, 4),
    "3.9": date(2020, 10, 5),
    "3.8": date(2019, 10, 14),
}
SETTLED = timedelta(days=180)  # how long before projects can be expected to run on a new Python
# git runs on this machine, on a stranger's repository, so none of its hooks may run.
GIT_SETTINGS = [
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.autocrlf=false",
    "-c", "core.longpaths=true",
    "-c", "core.logAllRefUpdates=false",
]  # fmt: skip

# $1 is the test path, $2 says whether to write stdin there first, $3 separates the log from the report.
TEST_SCRIPT = """
if [ "$2" = write ]; then mkdir -p "$(dirname "$1")" && cat > "$1" || exit 70; fi
/env/bin/python -m pytest -q --tb=long -p no:cacheprovider --junitxml=/tmp/report.xml "$1" > /tmp/log 2>&1
tail -c 4000 /tmp/log
echo
echo "$3"
cat /tmp/report.xml 2>/dev/null
"""


def _call(run: Callable, argv: list[str], timeout: int | None = None, input: bytes | None = None):
    # Never our own input: inside the server that is the pipe the client talks through.
    feed = {"stdin": subprocess.DEVNULL} if input is None else {"input": input}
    done = run(argv, capture_output=True, timeout=timeout, **feed)
    return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")


def _git(run: Callable, *args: str) -> str:
    code, out, err = _call(run, ["git", *GIT_SETTINGS, *args], timeout=600)
    if code:
        raise RuntimeError(f"git {args[0]} failed: {err.strip()[-500:]}")
    return out.strip()


def _checked_id(workspace_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", workspace_id):
        raise ValueError(f"Not a workspace id: {workspace_id!r}")
    return workspace_id


def checkout(repo_url: str, commit: str, workdir: Path, run: Callable = subprocess.run) -> Workspace:
    """Put one commit of a repository in its own folder, through a local mirror."""
    if repo_url.startswith("-") or not re.fullmatch(r"\w[\w./~^-]*", commit):
        raise ValueError(f"Not a repository and commit: {repo_url!r} {commit!r}")
    mirror = workdir / "mirrors" / hashlib.sha256(repo_url.encode()).hexdigest()[:16]
    if not mirror.exists():
        _git(run, "clone", "--mirror", "--", repo_url, str(mirror))
    elif not re.fullmatch(r"[0-9a-f]{40}", commit) or _call(
        run, ["git", "-C", str(mirror), "cat-file", "-e", commit]
    )[0]:  # a name such as HEAD may have moved, and a missing commit may be new
        _git(run, "-C", str(mirror), "remote", "update", "--prune")
    workspace_id = uuid.uuid4().hex[:12]
    path = workdir / "ws" / workspace_id
    _git(run, "clone", "--local", "--", str(mirror), str(path))
    _git(run, "-C", str(path), "checkout", "--detach", commit)
    _git(run, "-C", str(path), "remote", "remove", "origin")  # its address is a folder on this machine
    return Workspace(id=workspace_id, path=str(path), commit=_git(run, "-C", str(path), "rev-parse", "HEAD"))


def pick_python(requires_python: str | None, commit_date: str) -> str:
    """The Python a commit would most likely have been run with."""
    try:
        allowed = SpecifierSet(requires_python or "")
    except InvalidSpecifier:
        allowed = SpecifierSet()
    # Both ends of a series, so that ">=3.8.1" and "<=3.12" each allow their own.
    fits = [v for v in PYTHONS if v in allowed or f"{v}.99" in allowed] or [list(PYTHONS)[-1]]
    day = date.fromisoformat(commit_date[:10])
    return next((v for v in fits if PYTHONS[v] + SETTLED <= day), fits[-1])


def env_key(python: str, pins: str) -> str:
    """Names one set of installed packages, so commits that need the same set share it."""
    lines = sorted(line for line in map(str.strip, pins.splitlines()) if line and not line.startswith("#"))
    return hashlib.sha256("\n".join([IMAGE, python, *lines]).encode()).hexdigest()


def _install_script(path: Path) -> str:
    file = path / "pyproject.toml"
    project = {}
    try:
        # The repository is a stranger's: do not follow a link out of it, or read something huge.
        if file.resolve().is_relative_to(path.resolve()) and file.stat().st_size <= MAX_PYPROJECT_BYTES:
            project = tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # no pyproject, or one we cannot read: uv will say what is wrong
        pass
    declared = project.get("dependency-groups")
    declared = declared if isinstance(declared, dict) else {}
    # Extras are covered by the brackets below; dependency groups have to be asked for by name.
    groups = "".join(
        f" --group /src/pyproject.toml:{name}" for name in TEST_GROUPS if name in declared
    )
    pip = "uv pip install --python /env/bin/python"
    return f"""set -e
uv venv /env --python 3.12
{pip} -e '/src[{",".join(TEST_GROUPS)}]' pytest{groups}
for f in /src/requirements*test*.txt /src/requirements-dev.txt; do
  if [ -f "$f" ]; then {pip} -r "$f"; fi
done
"""


def install(workspace_id: str, workdir: Path, run: Callable = subprocess.run) -> InstallResult:
    """Install the checkout in a container and keep the result as an image."""
    path = workdir / "ws" / _checked_id(workspace_id)
    if not path.is_dir():
        raise ValueError(f"No checkout for workspace {workspace_id!r}")
    name = f"kulp-install-{uuid.uuid4().hex}"
    image = f"kulp-ws:{workspace_id}"
    steps = [
        ["docker", "create", "--name", name, *LIMITS, "-w", "/src", IMAGE, "sh", "-c", _install_script(path)],
        ["docker", "cp", f"{path}/.", f"{name}:/src"],
        ["docker", "start", "-a", name],
        ["docker", "commit", name, image],
    ]
    try:
        for argv in steps:
            code, out, err = _call(run, argv, timeout=INSTALL_TIMEOUT_S)
            if code:
                return InstallResult(ok=False, log_tail=(out + err)[-4000:])
        return InstallResult(ok=True, cache_key=image)
    except subprocess.TimeoutExpired:
        _call(run, ["docker", "kill", name])  # stopping our command does not stop the container
        return InstallResult(ok=False, log_tail=f"Install timed out after {INSTALL_TIMEOUT_S} seconds")
    finally:
        _call(run, ["docker", "rm", "-f", name])


def run_test(
    workspace_id: str,
    path: str,
    code: str | None,
    workdir: Path,
    timeout_s: int = 300,
    run: Callable = subprocess.run,
) -> RunResult:
    """Run pytest on `path` with no network. With `code`, write that test file first."""
    parts = PurePosixPath(path).parts
    if not parts and path != ".":
        raise ValueError(f"Bad test path: {path!r}")
    if path.startswith(("/", "-")) or ".." in parts:
        raise ValueError(f"Bad test path: {path!r}")
    if code is not None and not re.fullmatch(r"test_kulp_\w+\.py", PurePosixPath(path).name):
        raise ValueError(f"Bad test path, the file must be test_kulp_*.py: {path!r}")
    name = f"kulp-run-{uuid.uuid4().hex}"
    marker = f"report-{uuid.uuid4().hex}"
    argv = [
        "docker", "run", "--rm", "-i", "--pull", "never", "--name", name, "--network", "none", *LIMITS,
        "-w", "/src", f"kulp-ws:{_checked_id(workspace_id)}",
        "sh", "-c", TEST_SCRIPT, "sh", path, "keep" if code is None else "write", marker,
    ]  # fmt: skip
    try:
        _, out, err = _call(run, argv, timeout=timeout_s, input=None if code is None else code.encode())
    except subprocess.TimeoutExpired:
        _call(run, ["docker", "kill", name])
        return RunResult(outcome="timeout", message=f"The test ran longer than {timeout_s} seconds")
    log, found, report = out.rpartition(f"\n{marker}\n")
    if not found:  # the container never got as far as the report
        return RunResult(outcome="error", log_tail=(out + err)[-4000:])
    return parse_junit(report).model_copy(update={"log_tail": log})


def _exception_type(message: str, trace: str) -> str | None:
    if message.startswith("Failed:"):  # pytest.raises that saw nothing, or pytest.fail
        return "AssertionError"
    named = re.match(r"(?:\w+\.)*([A-Z]\w*)(?::|\n|$)", message)
    if named:
        return named[1]
    if message.startswith("assert"):
        return "AssertionError"
    raised = re.findall(r"^E\s+(?:\w+\.)*(\w*(?:Error|Exception))\b", trace, re.MULTILINE)
    return raised[-1] if raised else None


def parse_junit(xml: str) -> RunResult:
    """Turn pytest's JUnit report into one result. "error" means no test really ran."""
    try:
        cases = list(ET.fromstring(xml.strip()).iter("testcase"))
    except ET.ParseError:
        return RunResult(outcome="error", message="No test report")
    failures, errors, failed_ids, passed = [], [], [], 0
    for case in cases:
        problem = case.find("failure")
        if problem is not None:
            failures.append(problem)
        else:
            problem = case.find("error")
            if problem is not None:
                errors.append(problem)
        if problem is not None:
            failed_ids.append(f"{case.get('classname')}::{case.get('name')}")
        elif case.find("skipped") is None:
            passed += 1
    if not failures and not errors:
        return RunResult(outcome="passed" if passed else "error", message="" if passed else "No test ran")
    first = (failures or errors)[0]
    message = first.get("message", "")
    return RunResult(
        outcome="failed" if failures else "error",
        exception_type=_exception_type(message, first.text or ""),
        message=message[:2000],
        failed_ids=failed_ids,
    )
