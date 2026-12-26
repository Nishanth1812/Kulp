import pytest

from kulp.analysis.bisect import classify, make_evaluator
from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import ReproTest, RunResult, RunState
from tests.fixtures.fakes import FakeLLM, FakeSandbox, make_repo

FAIL = RunResult(outcome="failed", exception_type="ValueError")
OK = RunResult(outcome="passed")
OTHER = RunResult(outcome="failed", exception_type="AttributeError")
TEST = ReproTest(path="tests/test_kulp_1.py", code="def test_kulp_issue():\n    pass\n")


@pytest.mark.parametrize(
    "runs, want",
    [
        ([OK, OK, OK], "good"),
        ([FAIL, FAIL, FAIL], "bad"),
        ([OK, FAIL, OK], "skip"),
        ([FAIL, FAIL, OK], "skip"),
        ([OTHER] * 3, "skip"),  # failing for another reason says nothing about this bug
        ([RunResult(outcome="error")] * 3, "skip"),
        ([RunResult(outcome="timeout")] * 3, "skip"),
        ([], "skip"),
    ],
)
def test_classify(runs, want):
    assert classify(runs, "ValueError") == want


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2022-01-15T00:00:00+00:00")
    repo, shas = make_repo(tmp_path / "repo", [{"a.txt": "1\n"}])
    return RunState(run_id="r", issue_url="u", repo_dir=str(repo), head_sha=shas[0], test=TEST, head_run=FAIL)


def deps_with(runs=(OK,), installs=True):
    sandbox = FakeSandbox(list(runs), installs=installs)
    settings = Settings.from_env({"KULP_PROVIDER": "groq", "KULP_MODEL": "m", "GROQ_API_KEY": "k"})
    return Deps(llm=FakeLLM([]), sandbox=sandbox, settings=settings, fetch_issue=None)


def test_evaluate_runs_the_test_on_the_commit_as_of_its_date(state):
    deps = deps_with()
    assert make_evaluator(deps, state)(state.head_sha) == "good"
    assert deps.sandbox.checkouts == [(state.repo_dir, state.head_sha)]
    assert deps.sandbox.cap_dates == ["2022-01-15T00:00:00Z"]
    assert deps.sandbox.codes == [TEST.code] * 3 and deps.llm.calls == 0


def test_evaluate_can_be_given_another_date(state):
    deps = deps_with()
    make_evaluator(deps, state)(state.head_sha, cap_date="2024-05-05T00:00:00Z")
    assert deps.sandbox.cap_dates == ["2024-05-05T00:00:00Z"]


@pytest.mark.parametrize("runs, want, count", [([FAIL], "bad", 3), ([OK, FAIL], "skip", 2), ([OTHER], "skip", 1)])
def test_evaluate_stops_as_soon_as_the_answer_cannot_change(state, runs, want, count):
    deps = deps_with(runs)
    assert make_evaluator(deps, state)(state.head_sha) == want
    assert deps.sandbox.run_count == count


def test_evaluate_skips_when_install_fails(state):
    deps = deps_with(installs=False)
    assert make_evaluator(deps, state)(state.head_sha) == "skip"
    assert deps.sandbox.run_count == 0
