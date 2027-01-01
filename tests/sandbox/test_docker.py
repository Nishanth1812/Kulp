import os
import shutil
import signal
import subprocess
import sys
import tarfile
from contextlib import suppress
from pathlib import Path

import pytest

from kulp.sandbox import docker
from kulp.sandbox.docker import TEST_SCRIPT, checkout, install, parse_junit, run_test
from tests.fixtures.fakes import git, make_repo, write_files

SUITE = "<testsuites><testsuite>{}</testsuite></testsuites>"


def case(inside="", name="a"):
    return f'<testcase classname="t" name="{name}">{inside}</testcase>'


def failure(message, tag="failure", text="trace"):
    return SUITE.format(case(f'<{tag} message="{message}">{text}</{tag}>'))


@pytest.mark.parametrize(
    "message, expected",
    [
        ("ValueError: bad", "ValueError"),
        ("click.exceptions.BadParameter: nope", "BadParameter"),
        ("KeyError", "KeyError"),
        ("assert 1 == 2", "AssertionError"),
        ("something odd happened", None),
    ],
)
def test_parse_junit_failure_gives_exception_type(message, expected):
    result = parse_junit(failure(message))
    assert (result.outcome, result.exception_type, result.failed_ids) == ("failed", expected, ["t::a"])
    assert result.message == message


def test_parse_junit_passed():
    assert parse_junit(SUITE.format(case())).outcome == "passed"


def test_parse_junit_collection_error_is_error():
    text = "tests/x.py:1: in &lt;module&gt;\nE   ModuleNotFoundError: No module named 'nope'"
    result = parse_junit(failure("collection failure", tag="error", text=text))
    assert (result.outcome, result.exception_type) == ("error", "ModuleNotFoundError")


def test_parse_junit_failure_wins_over_error():
    xml = SUITE.format(case('<error message="failed on setup"/>', "a") + case('<failure message="ValueError: x"/>', "b"))
    result = parse_junit(xml)
    assert (result.outcome, result.exception_type, result.failed_ids) == ("failed", "ValueError", ["t::a", "t::b"])


@pytest.mark.parametrize("xml", ["", "<testsuite", SUITE.format(""), SUITE.format(case("<skipped/>"))])
def test_parse_junit_nothing_ran_is_error(xml):
    assert parse_junit(xml).outcome == "error"


class FakeDocker:
    """Records each command. `xml` is what a test run reports; `fail` names a docker step that fails."""

    def __init__(self, xml=SUITE.format(case()), fail=None, hang=None):
        self.calls, self.xml, self.fail, self.hang = [], xml, fail, hang
        self.copies = []  # (folder in the container, {name: (entry, contents)}) for each copy

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        step = argv[1]
        if step == self.hang:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if step == self.fail:
            return subprocess.CompletedProcess(argv, 1, b"", b"it broke")
        if step == "cp":
            with tarfile.open(fileobj=kwargs["stdin"], mode="r|") as tar:
                entries = {m.name: (m, tar.extractfile(m).read() if m.isreg() else b"") for m in tar}
            self.copies.append((argv[-1].partition(":")[2], entries))
        out = b""
        if step == "run":
            marker = argv[argv.index("write" if "write" in argv else "keep") + 1]
            out = f"the log\n{marker}\n{self.xml}".encode()
        return subprocess.CompletedProcess(argv, 0, out, b"")

    def argv(self, step):
        return next(argv for argv, _ in self.calls if argv[1] == step)

    def steps(self):
        return [argv[1] for argv, _ in self.calls]


def test_a_suite_of_only_skipped_tests_says_so_and_a_missing_class_name_stays_readable():
    assert parse_junit(SUITE.format('<testcase classname="t" name="a"><skipped/></testcase>')).message == "Every test was skipped"
    xml = SUITE.format('<testcase name="a"><failure message="ValueError: x"/></testcase>')
    assert parse_junit(xml).failed_ids == ["::a"]


def test_run_test_caps_the_time_it_is_asked_for(tmp_path):
    docker = FakeDocker()
    run_test("w1", "tests/test_kulp_1.py", "code", tmp_path, timeout_s=10**6, run=docker)
    assert str(docker.argv("run")).count(f"'{1800 + 30}'") == 1


def test_run_test_reports_the_result_and_log(tmp_path):
    docker = FakeDocker(xml=failure("ValueError: bad"))
    result = run_test("w1", "tests/test_kulp_1.py", "code", tmp_path, run=docker)
    assert (result.outcome, result.exception_type) == ("failed", "ValueError")
    assert result.log_tail.strip() == "the log"


def test_run_test_is_locked_down(tmp_path):
    docker = FakeDocker()
    run_test("w1", "tests/test_kulp_1.py", "secret code", tmp_path, run=docker)
    argv = docker.argv("run")
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--pull") + 1] == "never"
    for flag in ["--rm", "--memory", "--cpus", "--pids-limit", "--cap-drop", "--security-opt"]:
        assert flag in argv
    assert not {"-e", "-v", "--env", "--volume", "--env-file", "--mount", "--privileged"} & set(argv)
    assert not any("secret code" in part for part in argv)  # the code goes in on stdin
    assert docker.calls[0][1]["input"] == b"secret code"


def test_run_test_without_code_runs_the_suite(tmp_path):
    docker = FakeDocker()
    assert run_test("w1", ".", None, tmp_path, run=docker).outcome == "passed"
    assert docker.calls[0][1]["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize("path, limited", [(".", True), ("tests/test_kulp_1.py", False)])
def test_only_the_whole_suite_gets_a_time_limit_per_test(tmp_path, path, limited):
    # A new test that hangs may be showing a bug that hangs, so it is left to the run's own timeout.
    docker_ = FakeDocker()
    run_test("w1", path, None, tmp_path, run=docker_)
    assert ("def _too_slow" in docker_.argv("run")[-1]) == limited


@pytest.mark.parametrize(
    "path", ["../test_kulp_1.py", "/etc/test_kulp_1.py", "C:/x/test_kulp_1.py", "", "setup.py", "tests/conftest.py", "-x/test_kulp_1.py"]
)
def test_run_test_refuses_bad_path(tmp_path, path):
    with pytest.raises(ValueError, match="path"):
        run_test("w1", path, "code", tmp_path, run=FakeDocker())


@pytest.mark.parametrize("path", ["../tests", "/src", "--co", "tests/../.."])
def test_run_test_refuses_bad_path_without_code(tmp_path, path):
    with pytest.raises(ValueError, match="path"):
        run_test("w1", path, None, tmp_path, run=FakeDocker())


@pytest.mark.parametrize("workspace_id", ["", "-x", "../x", "a b", "a:b"])
def test_bad_workspace_id_is_refused(tmp_path, workspace_id):
    with pytest.raises(ValueError, match="workspace"):
        run_test(workspace_id, ".", None, tmp_path, run=FakeDocker())
    with pytest.raises(ValueError, match="workspace"):
        install(workspace_id, tmp_path, run=FakeDocker())


def test_a_container_stops_itself_if_kulp_dies(tmp_path):
    # Nothing on this machine would be left to kill it, and a hanging test runs for ever.
    workspace(tmp_path)
    fake = FakeDocker()
    install("w1", tmp_path, run=fake)
    run_test("w1", ".", None, tmp_path, timeout_s=300, run=fake)
    for step, seconds in [("create", "930"), ("run", "330")]:  # after our own timeout has had its turn
        argv = fake.argv(step)
        start = argv.index("sh")
        assert argv[start - 4 : start] == ["timeout", "-k", "10", seconds]


@pytest.mark.skipif(os.name == "nt", reason="the sandbox is always Linux")
def test_writing_up_a_recursion_error_does_not_hang_the_suite(tmp_path):
    # To shorten a recursive traceback, pytest compares local variables with ==, which a project's
    # own objects may answer very slowly: pyparsing parses again, for over 13 minutes.
    (tmp_path / "test_x.py").write_text(
        "import time\n\nclass Slow:\n    def __eq__(self, other):\n        time.sleep(60)\n        return False\n\n"
        "def dig(x):\n    dig(Slow())\n\ndef test_recursion():\n    dig(Slow())\n\ndef test_next():\n    pass\n",
        encoding="utf-8",
    )
    script = TEST_SCRIPT.replace("/env/bin/python", sys.executable).replace("/tmp/", f"{tmp_path}/")
    argv = ["sh", "-c", script, "sh", ".", "keep", "MARK", docker.LIMIT_PLUGIN]
    quiet = subprocess.DEVNULL
    shell = subprocess.Popen(argv, cwd=tmp_path, stdout=subprocess.PIPE, stderr=quiet, start_new_session=True)
    try:
        out, _ = shell.communicate(timeout=30)
    finally:
        with suppress(ProcessLookupError):  # the whole group, or a pytest that hangs outlives its shell
            os.killpg(shell.pid, signal.SIGKILL)
    result = parse_junit(out.decode().partition("\nMARK\n")[2])
    assert result.failed_ids == ["test_x::test_recursion"] and result.passed == 1


def test_timeout_kills_container(tmp_path):
    docker = FakeDocker(hang="run")
    assert run_test("w1", "tests/test_kulp_1.py", "code", tmp_path, run=docker).outcome == "timeout"
    name = docker.argv("run")[docker.argv("run").index("--name") + 1]
    assert docker.argv("kill") == ["docker", "kill", name]


def test_docker_failure_is_an_error_with_its_message(tmp_path):
    result = run_test("w1", ".", None, tmp_path, run=FakeDocker(fail="run"))
    assert result.outcome == "error" and "it broke" in result.log_tail


def workspace(tmp_path, pyproject=""):
    path = tmp_path / "ws" / "w1"
    path.mkdir(parents=True)
    (path / "pyproject.toml").write_text(pyproject, encoding="utf-8")


def test_install_saves_an_image_and_removes_the_container(tmp_path):
    workspace(tmp_path)
    docker = FakeDocker()
    result = install("w1", tmp_path, run=docker)
    assert (result.ok, result.cache_key) == (True, "kulp-ws:w1")
    assert docker.steps() == ["create", "cp", "start", "commit", "rm"]
    create = docker.argv("create")
    assert not {"-e", "-v", "--env", "--volume", "--mount", "--privileged"} & set(create)
    assert "--group" not in create[-1]


def test_the_project_is_copied_in_as_root(tmp_path):
    # Root in the container has no capabilities, so it cannot write what another user owns.
    workspace(tmp_path)
    (tmp_path / "ws" / "w1" / "tests").mkdir()
    (tmp_path / "ws" / "w1" / "tests" / "a.txt").write_text("x", encoding="utf-8")
    docker = FakeDocker()
    install("w1", tmp_path, run=docker)
    assert docker.argv("cp")[:3] == ["docker", "cp", "-"]
    [(into, entries)] = docker.copies
    assert into == "/"
    assert entries["src"][0].isdir() and entries["src/tests"][0].isdir()
    assert entries["src/tests/a.txt"][1] == b"x"
    assert {(m.uid, m.gid, m.uname, m.gname) for m, _ in entries.values()} == {(0, 0, "root", "root")}


def test_file_modes_reach_the_container(tmp_path):
    workspace(tmp_path)
    for name, mode in [("run.sh", 0o755), ("data.txt", 0o644)]:
        (tmp_path / "ws" / "w1" / name).write_text("x", encoding="utf-8")
        (tmp_path / "ws" / "w1" / name).chmod(mode)
    docker = FakeDocker()
    install("w1", tmp_path, run=docker)
    modes = [docker.copies[0][1][f"src/{name}"][0].mode for name in ("run.sh", "data.txt")]
    # Windows has no modes to keep: everything arrives as `docker cp` itself would send it.
    assert modes == ([0o755, 0o755] if os.name == "nt" else [0o755, 0o644])


def test_a_link_in_the_project_is_not_followed(tmp_path):
    workspace(tmp_path)
    (tmp_path / "secret").write_text("key", encoding="utf-8")
    try:
        os.symlink(tmp_path / "secret", tmp_path / "ws" / "w1" / "link")
    except OSError:
        pytest.skip("this machine cannot make links")
    docker = FakeDocker()
    install("w1", tmp_path, run=docker)
    entry, contents = docker.copies[0][1]["src/link"]
    assert entry.issym() and contents == b""


def test_install_includes_the_projects_test_groups(tmp_path):
    workspace(tmp_path, '[dependency-groups]\ntests = ["pytest"]\ndocs = ["sphinx"]\n')
    docker = FakeDocker()
    install("w1", tmp_path, run=docker)
    script = docker.argv("create")[-1]
    assert "--group /src/pyproject.toml:tests" in script and "docs" not in script


@pytest.mark.parametrize("step", ["create", "cp", "start", "commit"])
def test_install_failure_is_reported_and_cleaned_up(tmp_path, step):
    workspace(tmp_path, "not = valid = toml")
    docker = FakeDocker(fail=step)
    result = install("w1", tmp_path, run=docker)
    assert not result.ok and result.cache_key is None and "it broke" in result.log_tail
    assert docker.steps()[-1] == "rm"


def test_install_timeout_kills_the_container(tmp_path):
    workspace(tmp_path)
    docker = FakeDocker(hang="start")
    result = install("w1", tmp_path, run=docker)
    assert not result.ok and "timed out" in result.log_tail
    assert docker.steps()[-2:] == ["kill", "rm"]


def test_install_without_checkout_is_refused(tmp_path):
    with pytest.raises(ValueError, match="workspace"):
        install("w1", tmp_path, run=FakeDocker())


def git(path, *args):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false"]
    done = subprocess.run(["git", "-C", str(path), *identity, *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit_file(repo, text):
    (repo / "a.txt").write_bytes(text)
    git(repo, "add", "a.txt")
    git(repo, "commit", "-m", "c")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "origin"
    path.mkdir()
    git(path, "init")
    commit_file(path, b"one\n")
    return path


def test_checkout_gets_the_commit_as_it_is(tmp_path, repo):
    first = git(repo, "rev-parse", "HEAD")
    commit_file(repo, b"two\n")
    ws = checkout(str(repo), first, tmp_path / "work")
    assert ws.commit == first
    assert (tmp_path / "work" / "ws" / ws.id / "a.txt").read_bytes() == b"one\n"  # no Windows line endings


def test_checkout_sees_commits_made_after_the_first_clone(tmp_path, repo):
    checkout(str(repo), "HEAD", tmp_path / "work")
    second = commit_file(repo, b"two\n")
    assert checkout(str(repo), "HEAD", tmp_path / "work").commit == second


def cloning(before):
    """subprocess.run, with `before(argv)` called first whenever a mirror is about to be cloned."""

    def run(argv, **kwargs):
        if "--mirror" in argv:
            before(argv)
        return subprocess.run(argv, **kwargs)

    return run


def test_checkout_does_not_use_a_mirror_another_process_is_still_cloning(tmp_path, repo):
    other = []

    def meanwhile(argv):  # a second checkout starts while the first one is half way through cloning
        Path(argv[-1]).mkdir(parents=True)
        (Path(argv[-1]) / "half").write_text("")
        other.append(checkout(repo.as_uri(), "HEAD", tmp_path / "work"))
        shutil.rmtree(argv[-1])  # the first clone carries on

    ws = checkout(repo.as_uri(), "HEAD", tmp_path / "work", run=cloning(meanwhile))
    assert ws.commit == other[0].commit == git(repo, "rev-parse", "HEAD")


def test_checkout_uses_the_mirror_another_process_finished_first(tmp_path, repo):
    other = []

    def meanwhile(argv):
        other.append(checkout(repo.as_uri(), "HEAD", tmp_path / "work"))

    ws = checkout(repo.as_uri(), "HEAD", tmp_path / "work", run=cloning(meanwhile))
    assert ws.commit == other[0].commit
    assert len(list((tmp_path / "work" / "mirrors").iterdir())) == 1  # nothing left over


def test_checkout_recovers_from_a_clone_that_was_cut_off(tmp_path, repo):
    def cut_off(argv):
        Path(argv[-1]).mkdir(parents=True)
        (Path(argv[-1]) / "half").write_text("")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        checkout(repo.as_uri(), "HEAD", tmp_path / "work", run=cloning(cut_off))
    ws = checkout(repo.as_uri(), "HEAD", tmp_path / "work")
    assert ws.commit == git(repo, "rev-parse", "HEAD")


def test_checkout_leaves_no_trace_of_this_machine(tmp_path, repo):
    ws = checkout(str(repo), "HEAD", tmp_path / "work")
    git_dir = tmp_path / "work" / "ws" / ws.id / ".git"
    assert git_dir.is_dir() and "mirrors" not in (git_dir / "config").read_text()
    assert not (git_dir / "logs").exists()


def test_checkout_unknown_commit_fails(tmp_path, repo):
    with pytest.raises(RuntimeError, match="git"):
        checkout(str(repo), "0" * 40, tmp_path / "work")


@pytest.mark.parametrize("url, commit", [("--upload-pack=x", "HEAD"), ("u", "--force"), ("u", "")])
def test_checkout_refuses_option_like_values(tmp_path, url, commit):
    with pytest.raises(ValueError):
        checkout(url, commit, tmp_path)


@pytest.mark.parametrize("message", ["Failed: DID NOT RAISE ValueError", "Failed: it did not stop"])
def test_pytest_saying_the_behaviour_was_missing_counts_as_an_assertion(message):
    assert parse_junit(failure(message)).exception_type == "AssertionError"


@pytest.mark.parametrize("data, keywords", [(None, {"stdin": subprocess.DEVNULL}), (b"x", {"input": b"x"})])
def test_a_command_never_reads_the_servers_own_input(data, keywords):
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    docker._call(run, ["x"], input=data)
    assert {k: v for k, v in seen.items() if k in ("stdin", "input")} == keywords


@pytest.mark.parametrize("table", ["dependency-groups = 123\n", "dependency-groups = 'test'\n"])
def test_a_strange_pyproject_does_not_crash_the_install_script(tmp_path, table):
    (tmp_path / "pyproject.toml").write_text(table, encoding="utf-8")
    assert "--group" not in docker._install_script(tmp_path)


def test_a_pyproject_linking_outside_the_checkout_is_not_read(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "outside.toml").write_text("[dependency-groups]\ntest = []\n", encoding="utf-8")
    try:
        (repo / "pyproject.toml").symlink_to(tmp_path / "outside.toml")
    except OSError:
        pytest.skip("this machine does not allow links")
    assert "--group" not in docker._install_script(repo)


def test_checking_out_a_strangers_project_runs_none_of_its_hooks(tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    repo, _ = make_repo(tmp_path / "repo", [{"a.txt": "1\n"}])
    write_files(repo, {"hooks/post-checkout": f"#!/bin/sh\necho ran > '{marker.as_posix()}'\n"})
    git(repo, "add", "-A")
    git(repo, "update-index", "--chmod=+x", "hooks/post-checkout")
    git(repo, "commit", "-m", "hooks")
    config = tmp_path / "gitconfig"
    config.write_text("[core]\n\thooksPath = hooks\n", encoding="utf-8")  # as some machines are set up
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    checkout(str(repo), "HEAD", tmp_path / "work")
    assert not marker.exists()


@pytest.mark.parametrize(
    "requires, date, want",
    [
        (None, "2022-01-15T00:00:00Z", "3.9"),  # 3.10 was only three months old
        (None, "2022-04-02T00:00:00Z", "3.10"),  # and then 180 days old
        (">=3.11", "2022-01-15T00:00:00Z", "3.11"),  # what the project needs wins over the date
        (">=3.8.1", "2020-08-01T00:00:00Z", "3.8"),
        ("<3.12,>=3.8", "2026-01-01T00:00:00Z", "3.11"),
        ("<=3.12", "2026-01-01T00:00:00Z", "3.12"),
        (None, "2026-12-01T00:00:00Z", "3.13"),  # 3.14 cannot be fetched properly yet
        (None, "2015-01-01T00:00:00Z", "3.8"),  # older than the oldest we can fetch
        ("<3.0", "2022-01-15T00:00:00Z", None),  # nothing fits: install fails clearly
        ("not a version rule", "2022-01-15T00:00:00Z", "3.9"),
    ],
)
def test_pick_python(requires, date, want):
    if want is None:
        with pytest.raises(ValueError, match="No supported Python"):
            docker.pick_python(requires, date)
    else:
        assert docker.pick_python(requires, date) == want


def test_env_key_ignores_order_and_comments():
    assert docker.env_key("3.9", "a==1\nb==2\n") == docker.env_key("3.9", "# via x\nb==2\n    # via a\n\na==1\n")
    assert docker.env_key("3.9", "a==1") != docker.env_key("3.10", "a==1")
    assert docker.env_key("3.9", "a==1") != docker.env_key("3.9", "a==2")


class DatedDocker(FakeDocker):
    """Also answers the package list step with `pins`, and says whether the environment exists."""

    def __init__(self, pins="six==1.16.0\n", cached=False, refuses=None, **kwargs):
        super().__init__(**kwargs)
        self.pins, self.cached, self.pinned_files = pins, cached, []
        self.refuses = refuses  # a package list step asking for this fails

    def __call__(self, argv, **kwargs):
        done = super().__call__(argv, **kwargs)
        if argv[1] == "image" and not self.cached:
            return subprocess.CompletedProcess(argv, 1, b"", b"No such image")
        if argv[1] == "cp" and self.copies and "pins.txt" in self.copies[-1][1]:
            assert self.copies[-1][0] == "/tmp"
            self.pinned_files.append(self.copies[-1][1]["pins.txt"][1].decode("utf-8"))
        script = self.creates()[-1][self.creates()[-1].index("-c") + 1] if self.creates() else ""
        if argv[1] == "start" and "uv pip compile" in script:
            if self.refuses and self.refuses in script:
                return subprocess.CompletedProcess(argv, 1, b"", b"no solution found")
            marker = self.creates()[-1][-1]
            return subprocess.CompletedProcess(argv, 0, f"{marker}\n{self.pins}".encode(), b"")
        return done

    def creates(self):
        return [argv for argv, _ in self.calls if argv[1] == "create"]


DATE = "2022-01-15T00:00:00Z"


def test_dated_install_lists_packages_builds_the_environment_then_adds_the_project(tmp_path):
    workspace(tmp_path, '[dependency-groups]\ntests = ["pytest"]\n')
    docker = DatedDocker()
    result = install("w1", tmp_path, DATE, run=docker)
    assert (result.ok, result.cache_key) == (True, "kulp-ws:w1")
    listing, env, source = docker.creates()
    script = listing[listing.index("-c") + 1]
    assert "--python 3.9" in script and f"--exclude-newer {DATE}" in script
    assert "--group /src/pyproject.toml:tests" in script and "/src[test,tests,testing,dev]" in script
    assert docker.pinned_files == ["six==1.16.0\n"]
    assert f"--exclude-newer {DATE}" in env[-1] and "-r /tmp/pins.txt" in env[-1]
    assert "--no-deps" in source[-1] and f"--exclude-newer {DATE}" in source[-1]
    assert next(part for part in source if part.startswith("kulp-env:"))


def test_dated_install_falls_back_to_a_plain_install(tmp_path):
    # setuptools from before August 2022 cannot install a project in place.
    workspace(tmp_path)
    docker = DatedDocker()
    install("w1", tmp_path, DATE, run=docker)
    command = docker.creates()[-1][-1]
    editable, plain = command.split(" || ")
    assert editable.endswith("-e /src") and plain.strip().endswith(" /src") and " -e " not in plain
    assert f"--exclude-newer {DATE}" in plain and "--no-deps" in plain


def test_the_shared_environment_gets_the_projects_dependencies(tmp_path):
    workspace(tmp_path, '[project]\ndependencies = ["six"]\n')
    docker = DatedDocker(pins="pytest==7.0.0\nsix==1.16.0\n")
    assert install("w1", tmp_path, DATE, run=docker).ok
    assert docker.pinned_files == ["pytest==7.0.0\nsix==1.16.0\n"]


def test_the_project_is_left_out_of_its_own_environment(tmp_path):
    workspace(tmp_path, '[project]\nname = "My_Lib"\n')
    docker = DatedDocker(pins="my-lib==2.0\nsix==1.16.0\n")
    assert install("w1", tmp_path, DATE, run=docker).ok
    assert docker.pinned_files == ["six==1.16.0\n"]


def test_the_shared_environment_never_sees_the_project(tmp_path):
    workspace(tmp_path)
    docker = DatedDocker()
    install("w1", tmp_path, DATE, run=docker)
    assert ["src/pyproject.toml" in entries for _, entries in docker.copies] == [True, False, True]
    for argv in docker.creates():
        assert not {"-e", "-v", "--env", "--volume", "--mount", "--privileged"} & set(argv[: argv.index("-c")])


def test_an_environment_built_before_is_used_again(tmp_path):
    workspace(tmp_path)
    docker = DatedDocker(cached=True)
    assert install("w1", tmp_path, DATE, run=docker).ok
    assert len(docker.creates()) == 2 and docker.pinned_files == []


def test_dated_install_reads_what_python_the_project_needs(tmp_path):
    workspace(tmp_path, '[project]\nrequires-python = ">=3.11"\n')
    docker = DatedDocker()
    install("w1", tmp_path, DATE, run=docker)
    assert all("--python 3.11" in argv[argv.index("-c") + 1] for argv in docker.creates()[:2])


@pytest.mark.parametrize("pyproject", ["project = 1", "[project]\nrequires-python = 3", "not = valid = toml"])
def test_dated_install_survives_a_strange_pyproject(tmp_path, pyproject):
    workspace(tmp_path, pyproject)
    assert install("w1", tmp_path, DATE, run=DatedDocker()).ok


def test_the_project_itself_is_left_out_of_the_package_list(tmp_path):
    workspace(tmp_path)
    own = "-e file:///src\n/src[dev,test]\n./src\nmylib @ file:///src\n    # via -r reqs.in\n-e .\n-e .[socks]\n.\n"
    marked = 'colorama==0.4.6 ; sys_platform == "win32"\n'
    docker = DatedDocker(pins=own + "six==1.16.0\n" + marked)
    assert install("w1", tmp_path, DATE, run=docker).ok
    assert docker.pinned_files == ["six==1.16.0\n" + marked]


@pytest.mark.parametrize(
    "line",
    ["--index-url https://evil.example/simple", "pkg @ https://evil.example/pkg.whl", "six==1.16.0 \\", "-r /x", "six", "-e ./other", "-e ..", "./six", "six==1 ; --index-url https://evil.example"],
)
def test_a_package_list_with_anything_but_exact_versions_is_refused(tmp_path, line):
    workspace(tmp_path)
    docker = DatedDocker(pins=f"six==1.16.0\n{line}\n")
    result = install("w1", tmp_path, DATE, run=docker)
    assert not result.ok and "package list" in result.log_tail
    assert len(docker.creates()) == 2  # the full list and the smaller one, and nothing built from either


@pytest.mark.parametrize(
    "asked, used",
    [
        ("2012-11-13T09:00:00Z", "2020-04-11T00:00:00Z"),  # setuptools 40.8 did not exist yet
        ("2020-04-10T23:59:59Z", "2020-04-11T00:00:00Z"),
        ("2020-04-11T00:00:00Z", "2020-04-11T00:00:00Z"),
        ("2020-04-11T00:00:01Z", "2020-04-11T00:00:01Z"),
    ],
)
def test_dated_install_goes_no_further_back_than_the_oldest_python(tmp_path, asked, used):
    workspace(tmp_path)
    docker = DatedDocker()
    assert install("w1", tmp_path, asked, run=docker).ok
    assert all(f"--exclude-newer {used}" in argv[argv.index("-c") + 1] for argv in docker.creates())


@pytest.mark.parametrize("cap_date", ["", "yesterday", "2022-01-15T00:00:00Z; rm -rf /", "2022-01-15"])
def test_dated_install_refuses_a_date_it_did_not_write(tmp_path, cap_date):
    workspace(tmp_path)
    with pytest.raises(ValueError, match="date"):
        install("w1", tmp_path, cap_date, run=DatedDocker())


@pytest.mark.parametrize("step", ["create", "cp", "start", "commit"])
def test_dated_install_failure_is_reported_and_cleaned_up(tmp_path, step):
    workspace(tmp_path)
    docker = DatedDocker(fail=step)
    result = install("w1", tmp_path, DATE, run=docker)
    assert not result.ok and "it broke" in result.log_tail
    assert docker.steps()[-1] == "rm"


def test_dated_install_without_a_package_list_fails(tmp_path):
    workspace(tmp_path)
    result = install("w1", tmp_path, DATE, run=FakeDocker())  # prints nothing
    assert not result.ok and "package list" in result.log_tail


def test_the_package_list_is_made_from_the_project_folder_without_its_uv_settings():
    # A requirements file saying "-e ." means the project, and [tool.uv] must not change what is resolved.
    script = docker._list_script("3.12", DATE, "")
    assert "cd /src\n" in script and "--no-config" in script
    assert "-o /tmp/pins.txt /tmp/wanted.in" in script


def test_dated_install_asks_for_less_when_everything_cannot_be_resolved(tmp_path):
    workspace(tmp_path)
    fake = DatedDocker(refuses="dev]")
    assert install("w1", tmp_path, DATE, run=fake).ok
    scripts = [argv[argv.index("-c") + 1] for argv in fake.creates()[:2]]
    assert "/src[test,tests,testing,dev]" in scripts[0] and "each_requirements_file add" in scripts[0]
    assert "/src[test,tests,testing]" in scripts[1] and "each_requirements_file add" not in scripts[1]
    assert fake.pinned_files == ["six==1.16.0\n"]


def test_dated_install_fails_when_even_the_smaller_list_cannot_be_resolved(tmp_path):
    workspace(tmp_path)
    fake = DatedDocker(refuses="uv pip compile")
    result = install("w1", tmp_path, DATE, run=fake)
    assert not result.ok and "no solution found" in result.log_tail
    assert len(fake.creates()) == 2


def test_the_smaller_list_keeps_the_test_groups_and_drops_the_dev_group(tmp_path):
    workspace(tmp_path, '[dependency-groups]\ntests = ["pytest"]\ndev = ["furo"]\n')
    fake = DatedDocker(refuses="dev]")
    assert install("w1", tmp_path, DATE, run=fake).ok
    full, smaller = [argv[argv.index("-c") + 1] for argv in fake.creates()[:2]]
    assert "pyproject.toml:dev" in full
    assert "pyproject.toml:tests" in smaller and "pyproject.toml:dev" not in smaller


def test_an_install_without_a_date_keeps_the_test_groups_when_dev_is_dropped(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[dependency-groups]\ntests = []\ndev = []\n', encoding="utf-8")
    full, smaller = docker._install_script(tmp_path).split("||", 1)
    assert "pyproject.toml:dev" in full
    smaller = smaller.split("\n")[1]
    assert "pyproject.toml:tests" in smaller and "pyproject.toml:dev" not in smaller


def run_install_script(tmp_path, script, files, refuses=None):
    """Run an install script with a stand-in for uv. Gives (exit code, everything uv was asked for)."""
    source, scratch, tools = tmp_path / "src", tmp_path / "scratch", tmp_path / "tools"
    for folder in (source, scratch, tools):
        folder.mkdir()
    write_files(source, dict.fromkeys(files, "x\n"))
    log = tmp_path / "asked"
    stand_in = tools / "uv"
    stand_in.write_text(
        "#!/bin/sh\n"
        '[ "$1" = venv ] && exit 0\n'
        'out=; previous=; for a; do [ "$previous" = -o ] && out="$a"; previous="$a"; done\n'
        'if [ -n "$out" ]; then asked=$(cat "$previous"); cp "$previous" "$out"; else asked="$*"; fi\n'
        f'printf "%s\\n" "$asked" >> "{log}"\n'
        + (f'case "$asked" in *"{refuses}"*) exit 1;; esac\n' if refuses else "")
    )
    stand_in.chmod(0o755)
    script = script.replace("/tmp/", "@scratch/").replace("/src", str(source)).replace("@scratch", str(scratch))
    env = {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}
    done = subprocess.run(["sh", "-c", script, "sh", "MARK"], cwd=source, env=env, capture_output=True)
    return done.returncode, log.read_text().replace(f"{source}/", "")


TEST_FILES = {
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-tests.txt",
    "requirements/tests.in",
    "requirements/testing.txt",
    "requirements/requirements-tests.txt",
}
OTHER_FILES = {"requirements-docs.txt", "requirements/tests.txt", "requirements/docs.txt", "requirements/tests-min.txt"}


@pytest.mark.skipif(os.name == "nt", reason="the sandbox is always Linux")
@pytest.mark.parametrize("which", ["listed", "installed"])
def test_the_projects_test_requirement_files_are_used(tmp_path, which):
    script = docker._list_script("3.12", DATE, "") if which == "listed" else docker._install_script(tmp_path / "x")
    code, asked = run_install_script(tmp_path, script, TEST_FILES | OTHER_FILES)
    assert code == 0
    # "tests.in" says what is wanted, so the pinned "tests.txt" made from it is left alone.
    assert {words[-1] for line in asked.splitlines() if "-r " in line and (words := line.split())} == TEST_FILES


@pytest.mark.skipif(os.name == "nt", reason="the sandbox is always Linux")
def test_an_install_without_a_date_goes_on_when_the_dev_extra_cannot_be_installed(tmp_path):
    code, asked = run_install_script(tmp_path, docker._install_script(tmp_path / "x"), [], refuses="dev]")
    assert code == 0 and "[test,tests,testing] pytest" in asked


@pytest.mark.skipif(os.name == "nt", reason="the sandbox is always Linux")
def test_an_install_without_a_date_goes_on_when_a_requirements_file_is_broken(tmp_path):
    files = ["requirements.txt", "requirements-dev.txt"]
    code, asked = run_install_script(
        tmp_path, docker._install_script(tmp_path / "x"), files, refuses="requirements.txt"
    )
    assert code == 0 and "requirements-dev.txt" in asked


@pytest.mark.skipif(os.name == "nt", reason="the sandbox is always Linux")
def test_an_install_without_a_date_fails_when_the_project_cannot_be_installed(tmp_path):
    code, _ = run_install_script(tmp_path, docker._install_script(tmp_path / "x"), [], refuses="pytest")
    assert code != 0


def test_a_folder_is_cloned_directly_with_every_commit_in_it(tmp_path):
    repo, shas = make_repo(tmp_path / "repo", [{"a.txt": "1\n"}, {"a.txt": "2\n"}])
    git(repo, "branch", "kulp-revert", "HEAD")
    git(repo, "switch", "--detach", shas[0])
    write_files(repo, {"b.txt": "3\n"})
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "only on a branch")
    git(repo, "branch", "-f", "kulp-revert", "HEAD")
    only_on_branch = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "--detach", shas[1])
    workspace_ = checkout(str(repo), only_on_branch, tmp_path / "work")
    assert workspace_.commit == only_on_branch
    assert not (tmp_path / "work" / "mirrors").exists()


def test_remove_deletes_the_checkout_and_its_image(tmp_path):
    workspace(tmp_path)
    locked = tmp_path / "ws" / "w1" / "locked"
    locked.write_text("x", encoding="utf-8")
    locked.chmod(0o444)  # git marks its own files like this
    fake = FakeDocker()
    docker.remove("w1", tmp_path, run=fake)
    assert not (tmp_path / "ws" / "w1").exists()
    assert fake.argv("rmi") == ["docker", "rmi", "-f", "kulp-ws:w1"]


def test_remove_of_something_already_gone_is_fine(tmp_path):
    docker.remove("w1", tmp_path, run=FakeDocker(fail="rmi"))


@pytest.mark.parametrize("workspace_id", ["", "..", "../x", "a/b"])
def test_remove_refuses_a_bad_id(tmp_path, workspace_id):
    with pytest.raises(ValueError, match="workspace"):
        docker.remove(workspace_id, tmp_path, run=FakeDocker())


def test_a_checkout_that_fails_leaves_nothing_behind(tmp_path, repo):
    with pytest.raises(RuntimeError, match="git checkout failed"):
        checkout(str(repo), "0" * 40, tmp_path / "work")
    assert list((tmp_path / "work" / "ws").iterdir()) == []


@pytest.mark.parametrize(
    "cases, passed",
    [
        (case() + case(name="b"), 2),
        (case('<error message="failed on setup"/>', "a") + case(name="b"), 1),
        (case("<skipped/>", "a") + case('<failure message="x"/>', "b"), 0),
        ("", 0),
    ],
)
def test_parse_junit_counts_what_passed(cases, passed):
    assert parse_junit(SUITE.format(cases)).passed == passed


def test_one_broken_test_file_does_not_stop_the_rest():
    assert "--continue-on-collection-errors" in TEST_SCRIPT
