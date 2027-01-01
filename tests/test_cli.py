import io
import logging
import sys
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from flask import Flask

from kulp import cli
from kulp.models import Culprit, Decision, Fix, ReproTest, RunState
from kulp.sandbox.client import SandboxError
from tests.fixtures.fakes import MemoryStore

URL = "https://github.com/o/r/issues/7"
RUN = "95ebc7e0a7d6424a96bf6c3680d689fe"


@pytest.fixture(autouse=True)
def ready(monkeypatch):
    """Settings in place, and no sandbox server or run behind the command."""
    names = ("KULP_WORKDIR", "KULP_CONTEXT_CHARS", "KULP_ATTEMPTS", "GITHUB_TOKEN", "DATABASE_URL", "KULP_WEB_URL")
    names += ("DATABASE_URL_UNPOOLED",)
    names += ("GITHUB_STEP_SUMMARY",)  # set in CI, where these tests also run
    for name in names:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KULP_PROVIDER", "groq")
    monkeypatch.setenv("KULP_MODEL", "m")
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setattr(cli, "Sandbox", lambda target: nullcontext("sandbox"))


def answers(monkeypatch, **fields):
    calls = []

    def run(url, deps, ref=None, checkpointer=None):
        calls.append((url, deps, ref, checkpointer))
        return RunState(run_id="r", issue_url=url, **fields)

    monkeypatch.setattr(cli, "run", run)
    return calls


TEST = ReproTest(path="tests/test_kulp_7.py", code="def test_kulp_issue():\n    boom()\n")


def test_a_culprit_is_printed_with_the_test_and_exits_0(monkeypatch, capsys):
    culprit = Culprit(sha="0123456789abcdef", subject="Rename separate() to bucket()", diff="+x")
    calls = answers(monkeypatch, status="culprit_found", culprit=culprit, head_sha="abc123", test=TEST)
    assert cli.main(["run", URL, "--ref", "0ddba11"]) == 0
    out = capsys.readouterr().out
    assert "Culprit: 0123456789ab Rename separate() to bucket()\n" in out and "Commit: abc123" in out
    assert "tests/test_kulp_7.py" in out and "    boom()" in out
    url, deps, ref, checkpointer = calls[0]
    assert (url, deps.sandbox, ref) == (URL, "sandbox", "0ddba11")
    assert deps.store is None and checkpointer is None  # no DATABASE_URL


def test_not_sure_says_why_still_prints_the_test_and_exits_2(monkeypatch, capsys):
    answers(monkeypatch, status="not_sure", reason="the test is flaky", head_sha="abc123", test=TEST)
    assert cli.main(["run", URL]) == 2
    out = capsys.readouterr().out
    assert "Not sure: the test is flaky" in out and "    boom()" in out and "Culprit" not in out


def test_a_not_sure_state_without_a_test_still_says_why(monkeypatch, capsys):
    answers(monkeypatch, status="not_sure", reason="the test is flaky", head_sha="abc123")
    assert cli.main(["run", URL]) == 2
    out = capsys.readouterr().out
    assert "Not sure: the test is flaky\nCommit: abc123" in out and "Test (" not in out


@pytest.mark.parametrize("name", ["GROQ_API_KEY", "GEMINI_API_KEY", "GITHUB_TOKEN", "LANGFUSE_SECRET_KEY"])
def test_an_error_that_quotes_a_key_does_not_print_it(monkeypatch, capsys, name):
    database(monkeypatch, fails="401: bad key sk-very-secret-value")
    monkeypatch.setenv("DATABASE_URL", "postgres://x")
    monkeypatch.setenv(name, "sk-very-secret-value")
    assert cli.main(["db-setup"]) == 1
    err = capsys.readouterr().err
    assert "very-secret" not in err and f"bad key {name}" in err


def test_an_unconfirmed_suspect_is_printed_but_the_exit_code_stays_2(monkeypatch, capsys):
    suspect = Culprit(sha="0123456789abcdef", subject="Rename separate()", diff="+x")
    answers(monkeypatch, status="not_sure", reason="cannot be undone", suspect=suspect, head_sha="abc123", test=TEST)
    assert cli.main(["run", "https://github.com/o/r/issues/7"]) == 2
    out = capsys.readouterr().out
    assert out.startswith("Not sure: cannot be undone\nSuspect, not confirmed: 0123456789ab Rename separate()\n")
    assert "Culprit:" not in out


def test_cli_exit_code_and_message_when_not_reproduced(monkeypatch, capsys):
    answers(monkeypatch, status="not_reproduced", reason="test passed")
    assert cli.main(["run", URL]) == 2
    assert "Could not reproduce: test passed" in capsys.readouterr().out


def test_a_failed_run_exits_1(monkeypatch, capsys):
    answers(monkeypatch, status="failed", reason="could not install the project")
    assert cli.main(["run", URL]) == 1
    assert "could not install the project" in capsys.readouterr().err


def test_cli_bad_url(monkeypatch, capsys):
    monkeypatch.delenv("KULP_PROVIDER")  # the address is checked before anything else is needed
    assert cli.main(["run", "nope"]) == 1
    assert "issue URL" in capsys.readouterr().err


def test_a_missing_setting_is_named(monkeypatch, capsys):
    monkeypatch.delenv("KULP_MODEL")
    assert cli.main(["run", URL]) == 1
    assert "KULP_MODEL is not set" in capsys.readouterr().err


def test_an_error_during_the_run_is_one_line_not_a_traceback(monkeypatch, capsys):
    def run(*args, **kwargs):
        raise SandboxError("Docker is not running")

    monkeypatch.setattr(cli, "run", run)
    assert cli.main(["run", URL]) == 1
    assert capsys.readouterr().err == "Error: SandboxError: Docker is not running\n"


@pytest.mark.parametrize("argv", [[], ["run"], ["run", URL, "--nope"], ["fix", URL]])
def test_wrong_usage_exits_1_because_2_means_not_reproduced(argv, capsys):
    assert cli.main(argv) == 1
    assert "usage:" in capsys.readouterr().err


def test_help_exits_0(capsys):
    assert cli.main(["run", "--help"]) == 0
    assert "--ref" in capsys.readouterr().out


def test_prints_any_character_on_a_windows_pipe(monkeypatch):
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    answers(monkeypatch, status="not_reproduced", reason="got → 🙂")
    assert cli.main(["run", URL]) == 2
    sys.stdout.flush()
    assert "got → 🙂" in raw.getvalue().decode("utf-8")


def test_control_characters_from_an_issue_never_reach_the_terminal(monkeypatch, capsys):
    answers(monkeypatch, status="not_reproduced", reason="a\x1b]0;owned\x07\x9bb\r\n\tc")
    cli.main(["run", URL])
    assert capsys.readouterr().out == "Could not reproduce: a]0;ownedb\n\tc\n"


def test_progress_goes_to_stderr_and_leaves_stdout_for_the_answer(monkeypatch, capsys):
    def run(url, deps, ref=None, checkpointer=None):
        logging.getLogger("kulp.anything").info("working on it")
        return RunState(run_id="r", issue_url=url, status="not_reproduced", reason="test passed")

    monkeypatch.setattr(cli, "run", run)
    cli.main(["run", URL])
    cli.main(["run", URL])
    out, err = capsys.readouterr()
    assert err.count("working on it") == 2 and "working" not in out  # one line a run, not one a handler


def database(monkeypatch, fails=None):
    done = []

    class Saver:
        def setup(self):
            done.append("checkpoints")

    class Table:
        def __init__(self, url):
            self.url = url

        def create_schema(self):
            if fails:
                raise RuntimeError(fails)
            done.append(f"runs at {self.url}")

    monkeypatch.setattr(cli, "Store", Table)
    monkeypatch.setattr(cli, "open_checkpointer", lambda url: nullcontext(Saver()))
    return done


def test_db_setup_creates_both_sets_of_tables(monkeypatch, capsys):
    done = database(monkeypatch)
    monkeypatch.delenv("KULP_PROVIDER")  # no model settings are needed for this
    monkeypatch.setenv("DATABASE_URL", "postgres://x")
    assert cli.main(["db-setup"]) == 0
    assert done == ["runs at postgres://x", "checkpoints"] and "ready" in capsys.readouterr().out


def test_db_setup_without_an_address_says_so(monkeypatch, capsys):
    done = database(monkeypatch)
    assert cli.main(["db-setup"]) == 1
    assert "DATABASE_URL is not set" in capsys.readouterr().err and done == []


@pytest.mark.parametrize("name", ["DATABASE_URL", "DATABASE_URL_UNPOOLED"])
def test_db_setup_never_prints_the_address(monkeypatch, capsys, name):
    url = "postgres://user:secret@host/db"
    database(monkeypatch, fails=f'missing "=" after "{url}"')
    monkeypatch.setenv(name, url)
    assert cli.main(["db-setup"]) == 1
    err = capsys.readouterr().err
    assert "secret" not in err and name in err


def test_a_run_with_a_database_is_saved_and_says_how_to_go_on(monkeypatch, capsys):
    database(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", "postgres://x")
    culprit = Culprit(sha="0123456789abcdef", subject="Rename", diff="+x")
    fix = Fix(files={"a.py": "x"}, diff="+x = 1", source="revert")
    calls = answers(
        monkeypatch, status="awaiting_approval", culprit=culprit, head_sha="abc123", test=TEST,
        explanation="It renamed it.", fix=fix, suite_note="the project's tests pass with the fix",
    )  # fmt: skip
    assert cli.main(["run", URL]) == 0
    out = capsys.readouterr().out
    assert "Culprit: 0123456789ab Rename\n" in out and "Why: It renamed it." in out
    assert "Fix (the commit undone; the project's tests pass with the fix):" in out and "+x = 1" in out
    assert "Waiting for your approval: run r\n" in out
    assert out.rstrip().endswith("Start the page with `kulp serve`, then open http://127.0.0.1:5000/runs/r")
    _, deps, _, checkpointer = calls[0]
    assert deps.store.url == "postgres://x" and checkpointer is not None


def test_a_run_with_no_fix_says_why(monkeypatch, capsys):
    note = "no fix passed; the last one tried: it breaks a"
    answers(monkeypatch, status="not_sure", reason="flaky", head_sha="abc123", test=TEST, suite_note=note)
    assert cli.main(["run", URL]) == 2
    out = capsys.readouterr().out
    assert note in out and "Fix (" not in out and "approval" not in out


def resumed(monkeypatch, state=None, fails=None, memory=None):
    database(monkeypatch)
    memory = memory or MemoryStore()
    monkeypatch.setattr(cli, "Store", lambda url: memory)
    monkeypatch.setenv("DATABASE_URL", "postgres://user:secret@host/db")
    calls = []

    def resume(run_id, deps, checkpointer):
        calls.append((run_id, deps, checkpointer))
        if fails:
            raise ValueError(fails)
        return state

    monkeypatch.setattr(cli, "resume", resume)
    return calls


@pytest.mark.parametrize(
    "status,url,said",
    [("approved", "", f"Run {RUN}: approved"), ("posted", "https://x/1", f"Run {RUN}: posted https://x/1")],
)
def test_resume_needs_only_the_database(monkeypatch, capsys, status, url, said):
    calls = resumed(monkeypatch, RunState(run_id="r", issue_url=URL, status=status, posted_url=url))
    monkeypatch.delenv("KULP_PROVIDER")
    assert cli.main(["resume", RUN]) == 0
    assert said in capsys.readouterr().out
    run_id, deps, checkpointer = calls[0]
    assert run_id == RUN and deps.store is not None and deps.sandbox is None and checkpointer is not None
    assert deps.github and deps.default_branch and deps.changed_files and deps.attach and deps.pull_request_url


@pytest.mark.parametrize("run_id", ["r", "", "x" * 32, "a" * 31, "a" * 33, "A" * 32, RUN + "\n"])
def test_resume_takes_only_a_run_id(monkeypatch, capsys, run_id):
    calls = resumed(monkeypatch)  # the id arrives from outside when a workflow runs this
    assert cli.main(["resume", run_id]) == 1
    assert "not a run id" in capsys.readouterr().err and calls == []


@pytest.mark.parametrize("action,after", [("approve", "awaiting_approval"), ("reject", "rejected")])
def test_a_resume_that_fails_can_be_approved_again(monkeypatch, capsys, action, after):
    memory = MemoryStore()
    resumed(monkeypatch, fails="GitHub is down at postgres://user:secret@host/db", memory=memory)
    memory.publish(RUN, {})
    memory.decide(RUN, Decision(action=action, comment="c"))
    assert cli.main(["resume", RUN]) == 1
    err, problem = capsys.readouterr().err, memory.get(RUN)["payload"].get("problem", "")
    assert "GitHub is down" in err and "secret" not in err + problem
    assert memory.get(RUN)["status"] == after and ("GitHub is down" in problem) is (action == "approve")


def waiting(monkeypatch, tmp_path, **fields):
    summary = tmp_path / "summary.md"
    summary.write_text("earlier step\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    answers(monkeypatch, head_sha="abc123", test=TEST, **fields)
    return summary


SECRETIVE = {"status": "awaiting_approval", "explanation": "because of X", "suite_note": "the tests pass"}


def test_in_a_job_only_the_link_to_the_review_is_shown(monkeypatch, capsys, tmp_path):
    fix = Fix(files={}, diff="+the fix", source="model")
    summary = waiting(monkeypatch, tmp_path, fix=fix, **SECRETIVE)
    monkeypatch.setenv("KULP_WEB_URL", "https://kulp.example/")
    cli.main(["run", URL])
    link = "[Review this run](https://kulp.example/runs/r)"
    assert summary.read_text(encoding="utf-8") == f"earlier step\n{link}\n"
    out = capsys.readouterr().out  # a public repository's job log is public, and nothing is published yet
    assert "https://kulp.example/runs/r" in out
    assert not any(text in out for text in ("boom()", "because of X", "the fix"))


def test_in_a_job_without_a_web_address_the_run_is_still_named(monkeypatch, tmp_path):
    summary = waiting(monkeypatch, tmp_path, status="awaiting_approval")
    cli.main(["run", URL])
    said = summary.read_text(encoding="utf-8")
    assert "Run `r`" in said and "KULP_WEB_URL" in said and "127.0.0.1" not in said


def test_in_a_job_with_nothing_to_review_the_summary_says_so(monkeypatch, capsys, tmp_path):
    summary = waiting(monkeypatch, tmp_path, status="not_reproduced", reason="<b>from the issue</b>")
    assert cli.main(["run", URL]) == 2
    said = summary.read_text(encoding="utf-8")
    assert "nothing to review" in said and "from the issue" not in said
    assert "from the issue" in capsys.readouterr().out


def test_values_pasted_with_a_new_line_still_work(monkeypatch):
    # A host's settings box keeps it, and Postgres then tries the address until it gives up.
    calls = resumed(monkeypatch, RunState(run_id=RUN, issue_url=URL, status="posted"))
    addresses = []
    monkeypatch.setattr(cli, "open_checkpointer", lambda url: addresses.append(url) or nullcontext("saver"))
    monkeypatch.setenv("DATABASE_URL", "postgres://h/db?sslmode=require\n")
    monkeypatch.setenv("GITHUB_TOKEN", " tok\r\n")
    monkeypatch.setattr(cli.github_mcp, "server_process", lambda token: f"server with {token}|")
    monkeypatch.setattr(cli.github_mcp, "GitHub", lambda target: target)
    assert cli.main(["resume", RUN]) == 0
    assert addresses == ["postgres://h/db?sslmode=require"] and calls[0][1].github() == "server with tok|"


@pytest.mark.parametrize("direct,used", [("postgres://direct", "postgres://direct"), ("", "postgres://pooled")])
def test_the_tables_are_made_over_a_direct_connection_when_there_is_one(monkeypatch, direct, used):
    # Neon and others hand out two addresses, and say to change the schema past the pooler.
    done = database(monkeypatch)
    opened = []
    saver = Mock()
    monkeypatch.setattr(cli, "open_checkpointer", lambda url: opened.append(url) or nullcontext(saver))
    monkeypatch.setenv("DATABASE_URL", "postgres://pooled")
    monkeypatch.setenv("DATABASE_URL_UNPOOLED", direct)
    assert cli.main(["db-setup"]) == 0
    assert done == [f"runs at {used}"] and opened == [used] and saver.setup.called


def test_resume_of_an_unapproved_run_exits_1(monkeypatch, capsys):
    resumed(monkeypatch, fails="run r is not approved yet")
    assert cli.main(["resume", RUN]) == 1
    assert "not approved" in capsys.readouterr().err


def test_resume_without_an_address_says_so(monkeypatch, capsys):
    calls = resumed(monkeypatch)
    monkeypatch.delenv("DATABASE_URL")
    assert cli.main(["resume", RUN]) == 1
    assert "DATABASE_URL is not set" in capsys.readouterr().err and calls == []


@pytest.mark.parametrize("command", [["resume", RUN], ["run", URL]])
def test_no_command_prints_the_database_address(monkeypatch, capsys, command):
    url = "postgres://user:secret@host/db"
    resumed(monkeypatch, fails=f"bad {url}")
    monkeypatch.setattr(cli, "run", Mock(side_effect=RuntimeError(f"bad {url}")))
    assert cli.main(command) == 1
    assert "secret" not in capsys.readouterr().err


class Now:
    """A thread that runs as soon as it is started."""

    def __init__(self, target, args):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


def served(monkeypatch, fails=None):
    memory, seen = MemoryStore(), {}
    monkeypatch.setattr(cli, "Store", lambda url: memory)
    monkeypatch.setattr(cli, "open_checkpointer", lambda url: nullcontext("saver"))
    monkeypatch.setattr(cli, "Thread", Now)

    def resume(run_id, deps, checkpointer):
        seen["carried"] = (run_id, deps.store, deps.sandbox, checkpointer)
        if fails:
            raise RuntimeError(fails)

    real = cli.create_app

    def create_app(store, resume_later, *rest):
        seen["resume"] = resume_later
        seen["app"] = real(store, resume_later, *rest)
        return seen["app"]

    monkeypatch.setattr(cli, "resume", resume)
    monkeypatch.setattr(cli, "create_app", create_app)
    monkeypatch.setattr(Flask, "run", lambda app, **options: seen.update(options=options))
    monkeypatch.setenv("DATABASE_URL", "postgres://user:secret@host/db")
    monkeypatch.setenv("KULP_WEB_PASSWORD", "p" * 20)
    monkeypatch.setenv("KULP_SECRET_KEY", "k" * 64)
    monkeypatch.setenv("GITHUB_TOKEN", "github_pat_x")
    return memory, seen


def test_serve_listens_on_this_machine_only(monkeypatch):
    memory, seen = served(monkeypatch)
    monkeypatch.delenv("KULP_PROVIDER")  # no model settings are needed
    assert cli.main(["serve"]) == 0
    assert seen["options"] == {"host": "127.0.0.1", "port": 5000, "debug": False}
    assert seen["app"].config["SESSION_COOKIE_SECURE"] is False  # plain http on localhost
    seen["resume"]("r")
    assert seen["carried"] == ("r", memory, None, "saver")


@pytest.mark.parametrize("missing", ["DATABASE_URL", "KULP_WEB_PASSWORD", "KULP_SECRET_KEY", "GITHUB_TOKEN"])
def test_serve_will_not_start_half_set_up(monkeypatch, capsys, missing):
    _, seen = served(monkeypatch)
    monkeypatch.delenv(missing)
    assert cli.main(["serve"]) == 1
    assert missing in capsys.readouterr().err and "options" not in seen


@pytest.mark.parametrize("action,after", [("approve", "awaiting_approval"), ("reject", "rejected")])
def test_a_resume_that_fails_behind_the_page_can_be_approved_again(monkeypatch, capsys, action, after):
    memory, seen = served(monkeypatch, fails="GitHub is down at postgres://user:secret@host/db")
    cli.main(["serve"])
    memory.publish("r", {})
    memory.decide("r", Decision(action=action, comment="c"))
    seen["resume"]("r")
    err = capsys.readouterr().err
    assert "GitHub is down" in err and "secret" not in err
    assert memory.get("r")["status"] == after  # a rejection is never undone
    problem = memory.get("r")["payload"].get("problem", "")  # the page is where the maintainer will look
    assert ("GitHub is down" in problem) is (action == "approve") and "secret" not in problem


def test_the_review_link_uses_the_public_address(monkeypatch, capsys):
    monkeypatch.setenv("KULP_WEB_URL", "https://kulp.example/")
    answers(monkeypatch, status="awaiting_approval", head_sha="abc123", test=TEST)
    cli.main(["run", URL])
    assert capsys.readouterr().out.rstrip().endswith("Review it at https://kulp.example/runs/r")


def test_posting_starts_githubs_server_with_the_token(monkeypatch):
    calls = resumed(monkeypatch, RunState(run_id="r", issue_url=URL, status="posted"))
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    cli.main(["resume", RUN])
    monkeypatch.setattr(cli.github_mcp, "server_process", lambda token: f"server with {token}")
    monkeypatch.setattr(cli.github_mcp, "GitHub", lambda target: target)
    assert calls[0][1].github() == "server with tok"


def test_resume_without_a_token_fails_only_when_it_comes_to_posting(monkeypatch):
    calls = resumed(monkeypatch, RunState(run_id="r", issue_url=URL, status="rejected"))
    assert cli.main(["resume", RUN]) == 0  # a rejected run posts nothing
    with pytest.raises(ValueError, match="GITHUB_TOKEN"):
        calls[0][1].github()
