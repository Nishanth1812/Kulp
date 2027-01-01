import subprocess

import pytest

from kulp.models import InstallResult, RunResult, Workspace
from kulp.sandbox import docker
from kulp.sandbox.client import Sandbox, SandboxError, server_process
from kulp.sandbox.server import server


def boom(*args, **kwargs):
    raise RuntimeError("boom")


def test_the_four_tools_are_exposed():
    with Sandbox(server) as sb:
        assert sorted(sb.tool_names()) == ["checkout_commit", "install_project", "remove_workspace", "run_test"]


def test_checkout_returns_model(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setenv("KULP_WORKDIR", str(tmp_path))
    monkeypatch.setattr(docker, "checkout", lambda *a: seen.append(a) or Workspace(id="w", path="p", commit="abc"))
    monkeypatch.setattr(docker, "remove", lambda *a: None)
    with Sandbox(server) as sb:
        assert sb.checkout("u", "abc") == Workspace(id="w", path="p", commit="abc")
    assert seen == [("u", "abc", tmp_path)]


@pytest.mark.parametrize("cap_date", [None, "2022-01-15T00:00:00Z"])
def test_install_passes_the_date_on(monkeypatch, cap_date):
    seen = []
    monkeypatch.setattr(docker, "install", lambda *a: seen.append(a) or InstallResult(ok=True))
    with Sandbox(server) as sb:
        sb.install("w", cap_date) if cap_date else sb.install("w")
    assert [(workspace_id, date) for workspace_id, _, date in seen] == [("w", cap_date)]


def test_install_returns_model(monkeypatch):
    monkeypatch.setattr(docker, "install", lambda *a: InstallResult(ok=False, log_tail="no such package"))
    with Sandbox(server) as sb:
        assert sb.install("w") == InstallResult(ok=False, log_tail="no such package")


@pytest.mark.parametrize("code, timeout_s", [(None, 300), ("def test_a():\n    pass\n", 7)])
def test_run_test_passes_its_arguments_on(monkeypatch, code, timeout_s):
    seen = []
    result = RunResult(outcome="failed", exception_type="ValueError", failed_ids=["t::a"])
    monkeypatch.setattr(docker, "run_test", lambda *a: seen.append(a) or result)
    arguments = {} if code is None else {"code": code, "timeout_s": timeout_s}
    with Sandbox(server) as sb:
        assert sb.run_test("w", "tests/test_kulp_1.py", **arguments) == result
    workspace_id, path, got_code, _, got_timeout = seen[0]
    assert (workspace_id, path, got_code, got_timeout) == ("w", "tests/test_kulp_1.py", code, timeout_s)


def test_tool_error_raises(monkeypatch):
    monkeypatch.setattr(docker, "install", boom)
    with Sandbox(server) as sb, pytest.raises(SandboxError, match="boom"):
        sb.install("w")


def test_refused_input_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("KULP_WORKDIR", str(tmp_path))
    with Sandbox(server) as sb, pytest.raises(SandboxError, match="Bad test path"):
        sb.run_test("w", "../outside.py")


def test_the_callers_own_error_passes_through():
    with pytest.raises(KeyError, match="mine"):
        with Sandbox(server):
            raise KeyError("mine")


def test_server_process_is_given_no_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "secret")
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    monkeypatch.setenv("DOCKER_HOST", "tcp://docker:2375")
    params = server_process(tmp_path)
    assert params.args == ["-m", "kulp.sandbox.server"]
    assert params.env["KULP_WORKDIR"] == str(tmp_path)
    assert params.env["DOCKER_HOST"] == "tcp://docker:2375"
    assert "secret" not in params.env.values()


def test_works_as_a_separate_process(tmp_path):
    """The real route: start the server, and have it run git on a local repository."""
    repo = tmp_path / "origin"
    repo.mkdir()
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in [["init"], ["commit", "--allow-empty", "-m", "c"]]:
        subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True)
    with Sandbox(server_process(tmp_path / "work")) as sb:
        workspace = sb.checkout(str(repo), "HEAD")
        assert (tmp_path / "work" / "ws" / workspace.id / ".git").is_dir()
        with pytest.raises(SandboxError, match="workspace"):
            sb.install("never-checked-out")


def test_git_in_the_server_never_waits_for_a_password(tmp_path):
    assert server_process(tmp_path).env["GIT_TERMINAL_PROMPT"] == "0"


def test_remove_passes_the_workspace_on(monkeypatch):
    seen = []
    monkeypatch.setattr(docker, "remove", lambda *a: seen.append(a[0]))
    with Sandbox(server) as sb:
        sb.remove("w")
    assert seen == ["w"]


def fake_checkouts(monkeypatch, remove):
    ids = iter(["a", "b"])
    monkeypatch.setattr(docker, "checkout", lambda *a: Workspace(id=next(ids), path="p", commit="abc"))
    monkeypatch.setattr(docker, "remove", remove)


def test_what_was_not_removed_is_removed_on_leaving(monkeypatch):
    removed = []
    fake_checkouts(monkeypatch, lambda *a: removed.append(a[0]))
    with Sandbox(server) as sb:
        sb.checkout("u", "abc"), sb.checkout("u", "abc")
        sb.remove("a")
    assert removed == ["a", "b"]


def test_leftovers_are_removed_when_the_run_crashes(monkeypatch):
    removed = []
    fake_checkouts(monkeypatch, lambda *a: removed.append(a[0]))
    with pytest.raises(KeyError, match="mine"), Sandbox(server) as sb:
        sb.checkout("u", "abc")
        raise KeyError("mine")
    assert removed == ["a"]


def test_failing_to_remove_a_leftover_does_not_fail_the_run(monkeypatch):
    tried = []
    fake_checkouts(monkeypatch, lambda *a: tried.append(a[0]) or boom())
    with Sandbox(server) as sb:
        sb.checkout("u", "abc"), sb.checkout("u", "abc")
    assert sorted(tried) == ["a", "b"]  # one failure does not stop the others
