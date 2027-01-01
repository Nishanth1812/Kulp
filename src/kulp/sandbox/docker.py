"""Run a target repository's code inside throwaway Docker containers.

Everything here is untrusted: the repository, and the tests a model wrote. So a
container never gets environment variables or folders from this machine, and it
has no network while tests run.
"""

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import tomllib
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path, PurePosixPath

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from kulp.models import InstallResult, RunResult, Workspace

# The full image has git and a compiler. Pinned by digest, as a tag can be moved. Bookworm, as the newer
# compiler in later Debian refuses C extensions that old commits have.
IMAGE = (
    "ghcr.io/astral-sh/uv:0.9.30-python3.12-bookworm"
    "@sha256:85d4cb1afa769a7338e095b927bee941cf5ec92266c7424b3f6c0f2748567248"
)
LIMITS = [
    "--memory", "4g", "--cpus", "2", "--pids-limit", "1024",
    "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
]  # fmt: skip
INSTALL_TIMEOUT_S = 900
MAX_TEST_S = 1800  # the longest any one run may take, whoever asks
GRACE_S = 30  # how much longer a container gives itself than we give it
MAX_PYPROJECT_BYTES = 1_000_000
TEST_GROUPS = ("test", "tests", "testing", "dev")
# What to ask for when everything a project lists cannot be installed together, usually over a "dev" tool.
TEST_EXTRAS = ("test", "tests", "testing")
# Runs the given command once for each file that lists packages the tests may need. A "name.in" says
# what is wanted and "name.txt" is pinned from it, so only the first of the two is used.
REQUIREMENT_FILES = """each_requirements_file() {
  for f in /src/requirements.txt /src/requirements*test*.txt /src/requirements-dev.txt; do
    if [ -f "$f" ]; then "$@" "$f"; fi
  done
  for name in tests test testing requirements-tests requirements-test; do
    for f in "/src/requirements/$name.in" "/src/requirements/$name.txt"; do
      if [ -f "$f" ]; then "$@" "$f"; break; fi
    done
  done
}"""
# A line of a package list that names the checkout itself (the list is made from inside it, so also
# "."), and one that pins an exact version.
OWN_PROJECT = re.compile(r"(-e )?(([\w.-]+(\[[^\]]*\])? @ )?(file://)?\.?/src|\.)(\[[^\]]*\])?")
PINNED = re.compile(r"[A-Za-z0-9][\w.-]*(\[[\w.,-]+\])?==[\w.+!-]+(\s*;(?:(?!--)[^\\])*)?")  # no options
PIP = "uv pip install --python /env/bin/python"
# When each CPython came out, newest first. No 3.15: this uv can only fetch a pre-release of it.
PYTHONS = {
    "3.14": date(2025, 10, 7),
    "3.13": date(2024, 10, 7),
    "3.12": date(2023, 10, 2),
    "3.11": date(2022, 10, 24),
    "3.10": date(2021, 10, 4),
    "3.9": date(2020, 10, 5),
    "3.8": date(2019, 10, 14),
}
SETTLED = timedelta(days=180)  # how long before projects can be expected to run on a new Python
# Packages older than this are never asked for. They predate the oldest Python here, and `uv` needs
# setuptools 40.8 (2019) to build a project that only has setup.py.
OLDEST = f"{min(PYTHONS.values()) + SETTLED}T00:00:00Z"
# git runs on this machine, on a stranger's repository, so none of its hooks may run.
GIT_SETTINGS = [
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.autocrlf=false",
    "-c", "core.longpaths=true",
    "-c", "core.logAllRefUpdates=false",
    "-c", "filter.lfs.process=",
    "-c", "filter.lfs.smudge=",
    "-c", "filter.lfs.required=false",
]  # fmt: skip

LIMIT_PLUGIN = Path(__file__).with_name("limit_plugin.py").read_text(encoding="utf-8")

# $1 is the test path, $2 says whether to write stdin there first, $3 separates the log from the report,
# and $4 is given only for the whole suite: a pytest plugin that limits each test. A suite run also asks
# for Python's own tracebacks. pytest's compare local variables with == to cut a recursion short, which
# a project's objects can answer so slowly that the report is never written.
TEST_SCRIPT = """
if [ "$2" = write ]; then mkdir -p "$(dirname "$1")" && cat > "$1" || exit 70; fi
suite=
if [ -n "$4" ]; then
  mkdir -p /tmp/kulp && printf '%s' "$4" > /tmp/kulp/limit_plugin.py
  export PYTHONPATH=/tmp/kulp
  suite="-p limit_plugin --tb=native"
fi
/env/bin/python -m pytest -q --tb=long -p no:cacheprovider --continue-on-collection-errors $suite \\
    --junitxml=/tmp/report.xml "$1" > /tmp/log 2>&1
tail -c 4000 /tmp/log
echo
echo "$3"
cat /tmp/report.xml 2>/dev/null
"""


def _call(run: Callable, argv: list[str], timeout: int | None = None, input: bytes | None = None, stdin=None):
    # Never our own input: inside the server that is the pipe the client talks through.
    feed = {"stdin": stdin or subprocess.DEVNULL} if input is None else {"input": input}
    done = run(argv, capture_output=True, timeout=timeout, **feed)
    return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")


def _git(run: Callable, *args: str) -> str:
    code, out, err = _call(run, ["git", *GIT_SETTINGS, *args], timeout=600)
    if code:
        words = list(args)
        while words[0] in ("-C", "-c"):  # name the command, not the settings before it
            del words[:2]
        raise RuntimeError(f"git {words[0]} failed: {err.strip()[-500:]}")
    return out.strip()


def _checked_id(workspace_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", workspace_id):
        raise ValueError(f"Not a workspace id: {workspace_id!r}")
    return workspace_id


def _mirror(run: Callable, repo_url: str, mirror: Path) -> None:
    """Clone beside where the mirror belongs and move it there whole, so nobody ever sees part of one."""
    part = mirror.with_name(f"{mirror.name}.{uuid.uuid4().hex[:8]}")
    try:
        _git(run, "clone", "--mirror", "--", repo_url, str(part))
        try:
            part.rename(mirror)
        except OSError:
            if not mirror.exists():  # anything but another process having got there first
                raise
    finally:
        if part.exists():
            shutil.rmtree(part, onexc=_force)


def checkout(repo_url: str, commit: str, workdir: Path, run: Callable = subprocess.run) -> Workspace:
    """Put one commit of a repository in its own folder.

    A repository on the internet is kept in a local mirror. A folder is cloned as it is,
    so commits that exist only there can be checked out.
    """
    if repo_url.startswith("-") or not re.fullmatch(r"\w[\w./~^-]*", commit):
        raise ValueError(f"Not a repository and commit: {repo_url!r} {commit!r}")
    source = Path(repo_url)
    if not source.is_dir():
        source = workdir / "mirrors" / hashlib.sha256(repo_url.encode()).hexdigest()[:16]
        if not source.exists():
            _mirror(run, repo_url, source)
        elif not re.fullmatch(r"[0-9a-f]{40}", commit) or _call(
            run, ["git", *GIT_SETTINGS, "-C", str(source), "cat-file", "-e", commit]
        )[0]:  # a name such as HEAD may have moved, and a missing commit may be new
            _git(run, "-C", str(source), "remote", "update", "--prune")
    workspace_id = uuid.uuid4().hex[:12]
    path = workdir / "ws" / workspace_id
    try:
        _git(run, "clone", "--local", "--", str(source), str(path))
        _git(run, "-C", str(path), "checkout", "--detach", commit)
        _git(run, "-C", str(path), "remote", "remove", "origin")  # its address is a folder on this machine
        return Workspace(id=workspace_id, path=str(path), commit=_git(run, "-C", str(path), "rev-parse", "HEAD"))
    except Exception:
        shutil.rmtree(path, onexc=_force)  # nobody else learns its name, so nobody else can remove it
        raise


def pick_python(requires_python: str | None, commit_date: str) -> str:
    """The Python a commit would most likely have been run with."""
    try:
        allowed = SpecifierSet(requires_python or "")
    except InvalidSpecifier:
        allowed = SpecifierSet()
    # Both ends of a series, so that ">=3.8.1" and "<=3.12" each allow their own.
    fits = [v for v in PYTHONS if v in allowed or f"{v}.99" in allowed]
    if not fits:
        raise ValueError(f"No supported Python matches requires-python {requires_python!r}")
    day = date.fromisoformat(commit_date[:10])
    return next((v for v in fits if PYTHONS[v] + SETTLED <= day), fits[-1])


def env_key(python: str, pins: str) -> str:
    """Names one set of installed packages, so commits that need the same set share it."""
    lines = sorted(line for line in map(str.strip, pins.splitlines()) if line and not line.startswith("#"))
    return hashlib.sha256("\n".join([IMAGE, python, *lines]).encode()).hexdigest()


def _pyproject(path: Path) -> dict:
    """The project's pyproject.toml, or nothing if there is none we can safely read."""
    file = path / "pyproject.toml"
    try:
        # The repository is a stranger's: do not follow a link out of it, or read something huge.
        if file.resolve().is_relative_to(path.resolve()) and file.stat().st_size <= MAX_PYPROJECT_BYTES:
            return tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # no pyproject, or one we cannot read: uv will say what is wrong
        pass
    return {}


def _group_flags(project: dict, names: tuple[str, ...] = TEST_GROUPS) -> str:
    # Extras are covered by the brackets after /src; dependency groups have to be asked for by name.
    declared = project.get("dependency-groups")
    declared = declared if isinstance(declared, dict) else {}
    return "".join(f" --group /src/pyproject.toml:{name}" for name in names if name in declared)


def _install_script(path: Path) -> str:
    project = _pyproject(path)
    table = project.get("project")
    requires = table.get("requires-python") if isinstance(table, dict) else None
    python = pick_python(requires if isinstance(requires, str) else None, date.today().isoformat())
    return f"""set -e
uv venv /env --python {python}
{PIP} -e '/src[{",".join(TEST_GROUPS)}]' pytest{_group_flags(project)} ||
  {PIP} -e '/src[{",".join(TEST_EXTRAS)}]' pytest{_group_flags(project, TEST_EXTRAS)}
{REQUIREMENT_FILES}
install_file() {{ {PIP} -r "$1" || echo "could not install $1"; }}
each_requirements_file install_file
"""


def _list_script(python: str, cap_date: str, groups: str, everything: bool = True) -> str:
    """Print the marker given as $1, then every package the project and its tests need.

    Without `everything`, only what the project itself and its test extras ask for. It runs from
    inside the project, where a "-e ." in its files points, and reads none of its `uv` settings.
    """
    extras = TEST_GROUPS if everything else TEST_EXTRAS
    files = f"""{REQUIREMENT_FILES}
add() {{ echo "-r $1" >> /tmp/wanted.in; }}
each_requirements_file add
""" if everything else ""
    return f"""set -e
uv venv /env --python {python}
cd /src
printf '%s\\n' '/src[{",".join(extras)}]' pytest > /tmp/wanted.in
{files}uv pip compile --no-config --python /env/bin/python --exclude-newer {cap_date}{groups} -o /tmp/pins.txt /tmp/wanted.in >&2
echo "$1"
cat /tmp/pins.txt
"""


def _name(text: str) -> str:
    """A package name as the index compares them."""
    return re.sub(r"[-_.]+", "-", text).lower()


def _checked_pins(listing: str, own_name: str = "") -> str | None:
    """The list without the project itself, or None if it asks for anything but exact versions.

    The project's own code ran while the list was made, so it could have written anything here. The
    environment is named after every line of the list, so what one commit adds no other commit gets.
    """
    kept = []
    for line in listing.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or OWN_PROJECT.fullmatch(line):
            continue
        if not PINNED.fullmatch(line):
            return None
        if own_name and _name(re.match(r"[\w.-]+", line)[0]) == _name(own_name):
            continue
        kept.append(line)
    return "".join(f"{line}\n" for line in kept) or None


def _owned_by_root(entry: tarfile.TarInfo) -> tarfile.TarInfo:
    entry.uid = entry.gid = 0
    entry.uname = entry.gname = "root"
    if os.name == "nt":  # no modes to keep here: do what `docker cp` does with a Windows file
        entry.mode = (entry.mode | 0o111) & 0o755
    return entry


def _ends_itself(seconds: int) -> list[str]:
    # We kill a container that is too slow, but not if this process dies first.
    return ["timeout", "-k", "10", str(seconds + GRACE_S)]


def _container(
    run: Callable, base: str, script: str, copy: tuple[Path, str], save: str | None, *args: str
) -> tuple[bool, str]:
    """Copy files into a new container and run `script` there, keeping the result as image `save`.

    Gives (True, what the script printed) or (False, the end of the log).
    """
    name = f"kulp-install-{uuid.uuid4().hex}"
    source, target = copy[0], PurePosixPath(copy[1])
    steps = [
        ["docker", "create", "--name", name, *LIMITS, "-w", "/src", base, *_ends_itself(INSTALL_TIMEOUT_S), "sh", "-c", script, *(["sh", *args] if args else [])],
        ["docker", "cp", "-", f"{name}:{target.parent}"],
        ["docker", "start", "-a", name],
        *([["docker", "commit", name, save]] if save else []),
    ]
    printed = ""
    archive = tempfile.TemporaryFile()
    try:
        # Sent as our own archive: on Linux `docker cp` keeps the owner from this machine, and root
        # in the container, with no capabilities, could not write into another user's folders.
        # Links are stored as links, never followed.
        with tarfile.open(fileobj=archive, mode="w") as tar:
            tar.add(source, arcname=target.name, filter=_owned_by_root)
        archive.seek(0)
        for argv in steps:
            code, out, err = _call(run, argv, timeout=INSTALL_TIMEOUT_S, stdin=archive if argv[1] == "cp" else None)
            if code:
                return False, (out + err)[-4000:]
            if argv[1] == "start":
                printed = out
        return True, printed
    except subprocess.TimeoutExpired:
        _call(run, ["docker", "kill", name])  # stopping our command does not stop the container
        return False, f"Install timed out after {INSTALL_TIMEOUT_S} seconds"
    finally:
        archive.close()
        _call(run, ["docker", "rm", "-f", name])


def _install_as_of(run: Callable, path: Path, image: str, cap_date: str) -> InstallResult:
    """Install with no package newer than `cap_date`, reusing an environment with the same packages."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", cap_date):
        raise ValueError(f"Not a date: {cap_date!r}")
    cap_date = max(cap_date, OLDEST)  # in this one format, dates sort as text
    project = _pyproject(path)
    table = project.get("project")
    requires = table.get("requires-python") if isinstance(table, dict) else None
    own_name = str(table.get("name", "")) if isinstance(table, dict) else ""
    try:
        python = pick_python(requires if isinstance(requires, str) else None, cap_date)
    except ValueError as error:
        return InstallResult(ok=False, log_tail=str(error))
    cap = f"--exclude-newer {cap_date}"
    source = (path, "/src")

    marker = f"pins-{uuid.uuid4().hex}"
    for everything in (True, False):  # the second only if the first gives no list we can use
        groups = _group_flags(project, TEST_GROUPS if everything else TEST_EXTRAS)
        script = _list_script(python, cap_date, groups, everything)
        ok, out = _container(run, IMAGE, script, source, None, marker)
        _, found, listing = out.rpartition(f"{marker}\n")
        pins = _checked_pins(listing, own_name) if ok and found else None
        if pins is not None:
            break
    else:
        return InstallResult(ok=False, log_tail=out if not ok else f"Could not use the package list: {listing[-2000:]}")

    # Built from the list alone, without the project, so no commit can leave anything in it.
    environment = f"kulp-env:{env_key(python, pins)[:16]}"
    if _call(run, ["docker", "image", "inspect", environment], timeout=60)[0]:
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / "pins.txt"
            file.write_text(pins, encoding="utf-8", newline="\n")
            script = f"set -e\nuv venv /env --python {python}\n{PIP} {cap} -r /tmp/pins.txt\n"
            ok, out = _container(run, IMAGE, script, (file, "/tmp/pins.txt"), environment)
        if not ok:
            return InstallResult(ok=False, log_tail=out)

    add = f"{PIP} --no-deps {cap}"
    # In place where the build tools of that day can; setuptools before August 2022 cannot.
    ok, out = _container(run, environment, f"{add} -e /src || {add} /src\n", source, image)
    return InstallResult(ok=ok, cache_key=image if ok else None, log_tail="" if ok else out)


def install(
    workspace_id: str, workdir: Path, cap_date: str | None = None, run: Callable = subprocess.run
) -> InstallResult:
    """Install the checkout in a container and keep the result as an image.

    With `cap_date`, install as it would have been done on that day, or on `OLDEST` if that is later.
    """
    path = workdir / "ws" / _checked_id(workspace_id)
    if not path.is_dir():
        raise ValueError(f"No checkout for workspace {workspace_id!r}")
    image = f"kulp-ws:{workspace_id}"
    if cap_date is not None:
        return _install_as_of(run, path, image, cap_date)
    try:
        script = _install_script(path)
    except ValueError as error:
        return InstallResult(ok=False, log_tail=str(error))
    ok, out = _container(run, IMAGE, script, (path, "/src"), image)
    return InstallResult(ok=ok, cache_key=image if ok else None, log_tail="" if ok else out)


def _force(function: Callable, path: str, error: BaseException) -> None:
    """git marks its files read-only, which Windows will not delete as they are."""
    if os.path.islink(path):  # never change what a stranger's link points at
        return
    try:
        os.chmod(path, stat.S_IRWXU)
        function(path)
    except OSError:
        pass  # already gone, or in use: a leftover folder is not worth failing a run for


def remove(workspace_id: str, workdir: Path, run: Callable = subprocess.run) -> None:
    """Delete one checkout and its image. What is already gone is not an error."""
    path = workdir / "ws" / _checked_id(workspace_id)
    _call(run, ["docker", "rmi", "-f", f"kulp-ws:{workspace_id}"], timeout=120)
    shutil.rmtree(path, onexc=_force)


def run_test(
    workspace_id: str,
    path: str,
    code: str | None,
    workdir: Path,
    timeout_s: int = 300,
    run: Callable = subprocess.run,
) -> RunResult:
    """Run pytest on `path` with no network. With `code`, write that test file first."""
    timeout_s = min(timeout_s, MAX_TEST_S)
    parts = PurePosixPath(path).parts
    if not parts and path != ".":
        raise ValueError(f"Bad test path: {path!r}")
    if path.startswith(("/", "-")) or ".." in parts or re.match(r"[A-Za-z]:", path):
        raise ValueError(f"Bad test path: {path!r}")
    if code is not None and not re.fullmatch(r"test_kulp_\w+\.py", PurePosixPath(path).name):
        raise ValueError(f"Bad test path, the file must be test_kulp_*.py: {path!r}")
    name = f"kulp-run-{uuid.uuid4().hex}"
    marker = f"report-{uuid.uuid4().hex}"
    argv = [
        "docker", "run", "--rm", "-i", "--pull", "never", "--name", name, "--network", "none", *LIMITS,
        "-w", "/src", f"kulp-ws:{_checked_id(workspace_id)}",
        *_ends_itself(timeout_s), "sh", "-c", TEST_SCRIPT, "sh", path, "keep" if code is None else "write", marker,
        # Only for the whole suite: a new test that hangs may be showing a bug that hangs.
        *([LIMIT_PLUGIN] if path == "." else []),
    ]  # fmt: skip
    try:
        _, out, err = _call(run, argv, timeout=timeout_s, input=None if code is None else code.encode())
    except subprocess.TimeoutExpired:
        _call(run, ["docker", "kill", name])
        return RunResult(outcome="timeout", message=f"The test ran longer than {timeout_s} seconds")
    log, found, report = out.rpartition(f"\n{marker}\n")
    if not found:  # the container never got as far as the report
        return RunResult(outcome="error", log_tail=(out + err)[-4000:])
    # `tail -c` may have cut the first character in half.
    return parse_junit(report).model_copy(update={"log_tail": log.lstrip("\ufffd")})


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
            failed_ids.append(f"{case.get('classname') or ''}::{case.get('name')}")
        elif case.find("skipped") is None:
            passed += 1
    if not failures and not errors:
        nothing = "Every test was skipped" if cases else "No test ran"
        return RunResult(outcome="passed" if passed else "error", message="" if passed else nothing, passed=passed)
    first = (failures or errors)[0]
    message = first.get("message", "")
    return RunResult(
        outcome="failed" if failures else "error",
        exception_type=_exception_type(message, first.text or ""),
        message=message[:2000],
        failed_ids=failed_ids,
        passed=passed,
    )
