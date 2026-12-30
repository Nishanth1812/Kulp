from unittest.mock import Mock

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from kulp import graph
from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import Culprit, Fix, InstallResult, ReproTest, RunResult, RunState, Workspace
from kulp.sandbox.client import SandboxError
from tests.fixtures.fakes import FakeLLM, FakeSandbox, bug_report, git, make_repo, write_files

URL = "https://github.com/o/r/issues/7"
MATCH = RunResult(outcome="failed", exception_type="ValueError", message="ValueError: invalid date string")
ISSUE = {
    "title": "parse fails",
    "body": "```python\nfrom pkg import parse\nparse('31-02')\n```\nValueError: invalid date string",
    "comments": [],
}
SUMMARY = "SUMMARY: parse fails\nEXPECTED: a date\nACTUAL: an error\nWORKED_IN: NONE"


@pytest.fixture
def flushed(monkeypatch):
    client = Mock()
    monkeypatch.setattr(graph, "get_client", lambda: client)
    return client.flush


@pytest.fixture(autouse=True)
def fix_step(monkeypatch):
    """The fix step has its own tests; here it only records that it was reached."""
    reached = []

    def explain_fix(state, deps):
        reached.append(state.culprit.sha)
        return {"explanation": "why"}

    monkeypatch.setattr(graph, "explain_fix", explain_fix)
    return reached


def fake_deps(tmp_path, runs=(MATCH,), installs=True, fetch_issue=lambda *args: ISSUE):
    repo = write_files(tmp_path / "ws" / "w1", {"pkg/__init__.py": "def parse(text):\n    return 1\n"})
    reply = "```python\nfrom pkg import parse\ndef test_a():\n    assert parse('x') == 2\n```"
    return Deps(
        llm=FakeLLM([SUMMARY] + [reply] * 8),
        sandbox=FakeSandbox(list(runs), str(repo), installs),
        settings=Settings(provider="groq", model="m", llm_api_key="k"),
        fetch_issue=fetch_issue,
    )


def test_graph_reproduces_and_goes_on_to_search(tmp_path, flushed):
    # FakeSandbox has no history behind it, so the search cannot run; the test is kept all the same.
    state = graph.run(URL, fake_deps(tmp_path))
    assert state.status == "not_sure" and "the search failed" in state.reason
    assert "def test_kulp_issue" in state.test.code
    assert state.report.exception_type == "ValueError" and state.head_sha == "abc123"
    assert flushed.called


def test_graph_says_when_it_cannot_reproduce(tmp_path, flushed):
    state = graph.run(URL, fake_deps(tmp_path, runs=[RunResult(outcome="passed")]))
    assert state.status == "not_reproduced" and "test passed" in state.reason and state.test is None


def test_graph_reports_a_project_that_does_not_install(tmp_path, flushed):
    state = graph.run(URL, fake_deps(tmp_path, installs=False))
    assert state.status == "failed" and "no matching distribution" in state.reason


def test_the_given_commit_is_checked_out(tmp_path, flushed):
    deps = fake_deps(tmp_path)
    graph.run(URL, deps, ref="0ddba11")
    assert deps.sandbox.checkouts[0] == ("https://github.com/o/r", "0ddba11")


def test_every_run_has_its_own_id(tmp_path, flushed):
    first, second = graph.run(URL, fake_deps(tmp_path / "a")), graph.run(URL, fake_deps(tmp_path / "b"))
    assert first.run_id and first.run_id != second.run_id


def test_an_error_in_a_step_reaches_the_caller_and_the_trace_is_still_sent(tmp_path, flushed):
    def fetch_issue(*args):
        raise RuntimeError("GitHub said no")

    with pytest.raises(RuntimeError, match="GitHub said no"):
        graph.run(URL, fake_deps(tmp_path, fetch_issue=fetch_issue))
    assert flushed.called


def test_trace_is_flushed_even_if_the_graph_cannot_be_built(tmp_path, monkeypatch, flushed):
    monkeypatch.setattr(graph, "build_graph", Mock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        graph.run(URL, fake_deps(tmp_path))
    assert flushed.called


class HistorySandbox:
    """A sandbox over a real repository: a test fails where state.txt says "broken".

    A test that mentions 'always' fails everywhere. `flaky` makes every second run pass.
    """

    def __init__(self, repo, flaky=False, uninstallable=(), dies=False):
        self.repo, self.flaky, self.uninstallable, self.dies = repo, flaky, set(uninstallable), dies
        self.runs, self.checkouts = 0, []

    def remove(self, workspace_id):
        pass

    def checkout(self, repo_url, commit):
        if self.dies and self.checkouts:
            raise SandboxError("Docker is not running")
        self.checkouts.append(commit)
        sha = git(self.repo, "rev-parse", commit)
        return Workspace(id=sha if len(self.checkouts) > 1 else "w1", path=str(self.repo), commit=sha)

    def install(self, workspace_id, cap_date=None):
        ok = workspace_id not in self.uninstallable
        return InstallResult(ok=ok, log_tail="" if ok else "no matching distribution")

    def run_test(self, workspace_id, path, code=None, timeout_s=300):
        self.runs += 1
        sha = "HEAD" if workspace_id == self.repo.name else workspace_id
        broken = "always" in code or "broken" in git(self.repo, "show", f"{sha}:state.txt")
        if not broken or (self.flaky and self.runs % 2 == 0):
            return RunResult(outcome="passed")
        return MATCH


ALWAYS = "```python\nfrom pkg import parse\nparse('always')\n```"


@pytest.fixture
def history(tmp_path, monkeypatch):
    """Four commits a year apart, the third breaks it; a release on each of the first two."""
    repo, shas = tmp_path / "repo", []
    for number, state in enumerate(["ok", "ok", "broken", "broken"]):
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"{2020 + number}-01-01T00:00:00+00:00")
        files = {"pkg/__init__.py": "def parse(text):\n    return 1\n", "state.txt": f"{state}\n", f"n{number}": "x"}
        if not shas:
            _, shas = make_repo(repo, [files])
        else:
            write_files(repo, files)
            git(repo, "add", "-A")
            git(repo, "commit", "-m", f"change {number}")
            shas.append(git(repo, "rev-parse", "HEAD"))
    git(repo, "tag", "v1.0", shas[0])
    git(repo, "tag", "v1.1", shas[1])
    return repo, shas


def history_deps(history, body=ISSUE["body"], **sandbox):
    repo, _ = history
    issue = {**ISSUE, "body": body}
    return Deps(
        llm=FakeLLM([SUMMARY]),  # one answer only: nothing after intake may ask the model
        sandbox=HistorySandbox(repo, **sandbox),
        settings=Settings(provider="groq", model="m", llm_api_key="k"),
        fetch_issue=lambda *args: issue,
    )


def test_full_path_finds_culprit(history, flushed, fix_step):
    repo, shas = history
    deps = history_deps(history)
    state = graph.run(URL, deps)
    assert (state.status, state.good_sha) == ("culprit_found", shas[1])
    assert (state.culprit.sha, state.culprit.subject) == (shas[2], "change 2")
    assert "+broken" in state.culprit.diff
    assert state.model == "m (groq)"
    # Oldest first, each with how far back it is, whatever order they were tested in.
    assert [(tried.sha, tried.verdict, tried.back, tried.order) for tried in state.tested] == [
        (shas[1], "good", 2, 1),
        (shas[2], "bad", 1, 2),
        (shas[3], "bad", 0, 0),
    ]
    assert state.tested[1].subject == "change 2"
    assert deps.llm.calls == 1 and fix_step == [shas[2]] and state.explanation == "why"


def test_a_trail_that_cannot_be_drawn_does_not_lose_the_culprit(history, flushed, monkeypatch):
    def broken(*args):
        raise RuntimeError("git failed")

    monkeypatch.setattr("kulp.nodes.culprit.commits_after", broken)
    state = graph.run(URL, history_deps(history))
    assert state.culprit.sha == history[1][2] and state.tested == []


def test_not_reproduced_never_bisects(history, flushed):
    repo, shas = history
    git(repo, "switch", "--detach", shas[1])  # HEAD without the bug
    deps = history_deps(history)
    deps.llm.replies += ["no code"] * 16
    state = graph.run(URL, deps)
    assert state.status == "not_reproduced" and state.culprit is None
    assert len(deps.sandbox.checkouts) == 1


def test_flaky_on_head_is_not_sure(history, flushed):
    state = graph.run(URL, history_deps(history, flaky=True))
    assert state.status == "not_sure" and "flaky" in state.reason and state.good_sha == ""
    assert state.culprit is None and state.test is not None


def test_not_sure_still_says_where_the_test_passed(history, flushed):
    _, shas = history
    state = graph.run(URL, history_deps(history, uninstallable=[shas[2]]))
    assert state.status == "not_sure" and state.culprit is None
    assert state.good_sha == shas[1]


def test_next_candidate_is_tried_when_first_has_no_good_point(history, flushed):
    state = graph.run(URL, history_deps(history, body=f"{ALWAYS}\n{ISSUE['body']}"))
    assert state.status == "culprit_found" and len(state.candidates) == 2
    assert state.test == state.candidates[1] and state.head_run == state.candidate_runs[1]


def test_the_reason_is_the_first_candidates(history, flushed):
    state = graph.run(URL, history_deps(history, body=f"{ALWAYS}\nValueError: invalid date string"))
    assert state.status == "not_sure" and "no release where the test passes" in state.reason


def test_not_sure_says_when_old_commits_would_not_install(history, flushed):
    repo, shas = history
    state = graph.run(URL, history_deps(history, uninstallable=shas[:2]))
    assert state.status == "not_sure" and "2 of the commits tried could not be installed" in state.reason


def test_a_search_that_crashes_keeps_the_reproduction(history, flushed):
    state = graph.run(URL, history_deps(history, dies=True))
    assert state.status == "not_sure" and "Docker is not running" in state.reason
    assert state.test is not None


def test_progress_is_reported_stage_by_stage(history, flushed, caplog):
    caplog.set_level("INFO", logger="kulp")
    graph.run(URL, history_deps(history))
    told = caplog.text
    stages = ["Reading the issue", "Reproducing", "Checking the test on HEAD", "Looking for a release",
              "Binary search", "Confirming"]
    assert [told.index(stage) for stage in stages] == sorted(told.index(stage) for stage in stages)


def test_a_test_failing_on_the_reported_working_version_is_set_aside(history, flushed):
    repo, shas = history
    body = f"It worked in version 1.0.\n{ALWAYS}\n{ISSUE['body']}"
    state = graph.run(URL, history_deps(history, body=body))
    assert state.report.worked_in == "1.0" and len(state.candidates) == 1
    assert (state.status, state.culprit.sha) == ("culprit_found", shas[2])


@pytest.mark.parametrize("stands", [True, False])
def test_an_unconfirmed_suspect_is_named_only_if_it_stands(history, flushed, monkeypatch, stands):
    monkeypatch.setattr("kulp.nodes.culprit.confirm", lambda *args: (False, "cannot be undone", stands))
    repo, shas = history
    state = graph.run(URL, history_deps(history))
    assert (state.status, state.culprit) == ("not_sure", None) and state.reason == "cannot be undone"
    assert (state.suspect.sha if state.suspect else None) == (shas[2] if stands else None)


def test_the_test_that_found_a_suspect_gives_the_reason(history, flushed, monkeypatch):
    monkeypatch.setattr("kulp.nodes.culprit.confirm", lambda *args: (False, "cannot be undone", True))
    state = graph.run(URL, history_deps(history, body=f"{ALWAYS}\n{ISSUE['body']}"))
    assert state.reason == "cannot be undone" and state.test == state.candidates[1]
    assert state.head_run == state.candidate_runs[1]


@pytest.mark.parametrize("flag", [True, False])
def test_an_answer_from_a_doubted_test_is_only_a_suspect(history, flushed, monkeypatch, flag):
    # Every test fails on the version the reporter says worked, so the doubted one is all there is.
    repo, shas = history
    git(repo, "tag", "-f", "v1.1", shas[2])  # a "working" release that already holds the bug
    if not flag:
        git(repo, "tag", "-f", "v1.1", shas[1])
    deps = history_deps(history, body=f"It worked in version 1.1.\n{ISSUE['body']}")
    deps.llm.replies += ["no code"] * 16  # a doubted test sends the run back to the model
    state = graph.run(URL, deps)
    assert state.doubted is flag
    assert state.status == ("not_sure" if flag else "culprit_found")
    found = state.suspect if flag else state.culprit
    assert found.sha == shas[2]
    if flag:
        assert "also fails on version 1.1" in state.reason and state.culprit is None


def test_not_sure_says_when_old_commits_could_not_be_checked_out(history, flushed):
    deps = history_deps(history)
    repo, shas = history
    checkout = deps.sandbox.checkout

    def fail_on_old(repo_url, commit):
        if commit in shas[:2]:
            raise SandboxError("the server has gone")
        return checkout(repo_url, commit)

    deps.sandbox.checkout = fail_on_old
    state = graph.run(URL, deps)
    assert state.status == "not_sure"
    assert "2 of the commits tried could not be checked out: the server has gone" in state.reason


def test_a_run_is_saved_under_its_own_id(tmp_path, flushed):
    saver = InMemorySaver(serde=graph.SERDE)
    deps = fake_deps(tmp_path, runs=[RunResult(outcome="passed")])
    state = graph.run(URL, deps, checkpointer=saver)
    saved = saver.get_tuple({"configurable": {"thread_id": state.run_id}})
    assert saved.checkpoint["channel_values"]["status"] == "not_reproduced"


def test_state_survives_checkpoint_round_trip():
    test, failed = ReproTest(path="t.py", code="def test_a(): ..."), RunResult(outcome="failed", failed_ids=["a"])
    filled = {
        "report": bug_report(snippets=["x"]),
        "test": test,
        "candidates": [test],
        "head_run": failed,
        "candidate_runs": [failed],
        "culprit": Culprit(sha="a", subject="s", diff="+x"),
        "suspect": Culprit(sha="b", subject="s", diff="-x"),
        "fix": Fix(files={"a.py": "x"}, diff="+x", source="model"),
        "test_after": RunResult(outcome="passed", passed=3),
    }
    builder = StateGraph(RunState)
    builder.add_node("fill", lambda state: filled)
    builder.add_edge(START, "fill")
    builder.add_edge("fill", END)
    app = builder.compile(checkpointer=InMemorySaver(serde=graph.SERDE))
    config = {"configurable": {"thread_id": "r"}}
    app.invoke(RunState(run_id="r", issue_url=URL), config)
    saved = RunState(**app.get_state(config).values)
    assert {name: getattr(saved, name) for name in filled} == filled


def test_only_kulps_own_types_are_read_back_as_objects():
    data = graph.SERDE.dumps_typed(Settings(provider="groq", model="m", llm_api_key="k"))
    assert not isinstance(graph.SERDE.loads_typed(data), Settings)


def test_checkpointer_pool_checks_connections(monkeypatch):
    made = {}

    class Pool:
        check_connection = object()

        def __init__(self, url, **options):
            made.update(options, url=url)

        def __enter__(self):
            return self

        def __exit__(self, *error):
            made["closed"] = True

    monkeypatch.setattr(graph, "ConnectionPool", Pool)
    monkeypatch.setattr(graph, "PostgresSaver", lambda pool, serde: (pool, serde))
    with graph.open_checkpointer("postgres://x") as (pool, serde):
        assert isinstance(pool, Pool) and serde is graph.SERDE and "closed" not in made
    assert made["url"] == "postgres://x" and made["closed"] and made["check"] is Pool.check_connection
    assert made["kwargs"]["autocommit"] is True and made["kwargs"]["prepare_threshold"] is None
    connection = Mock()
    set_dumps = Mock()
    monkeypatch.setattr(graph, "set_json_dumps", set_dumps)
    made["configure"](connection)
    set_dumps.assert_called_once_with(graph.dumps, connection)
