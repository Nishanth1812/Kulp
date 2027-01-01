import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kulp.analysis.bisect import bisect, classify, make_evaluator
from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import ReproTest, RunResult, RunState
from kulp.services.gitrepo import bisect_command
from tests.fixtures.fakes import FakeLLM, FakeSandbox, git, make_repo, write_files

FAIL = RunResult(outcome="failed", exception_type="ValueError")
OK = RunResult(outcome="passed")
OTHER = RunResult(outcome="failed", exception_type="AttributeError")
TEST = ReproTest(path="tests/test_kulp_1.py", code="def test_kulp_issue():\n    pass\n")


@pytest.mark.parametrize(
    "runs, want",
    [
        ([OK, OK, OK], "good"),
        ([FAIL, FAIL, FAIL], "bad"),
        ([RunResult(outcome="failed", exception_type=None)] * 3, "skip"),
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


def commit(root, state_text, message="c"):
    write_files(root, {"state.txt": state_text})
    git(root, "add", "-A")
    git(root, "commit", "--allow-empty", "-m", message)
    return git(root, "rev-parse", "HEAD")


class History(SimpleNamespace):
    """A repository where the bug is "state.txt says broken". `skip` holds commits that cannot be checked."""

    def evaluate(self, sha):
        self.asked.append(sha)
        if sha in self.skip:
            return "skip"
        return "bad" if "broken" in git(self.root, "show", f"{sha}:state.txt") else "good"


def history(root, shas, **extra):
    return History(root=root, path=str(root), shas=shas, asked=[], skip=set(), **extra)


@pytest.fixture
def broken_repo(tmp_path):
    """Ten commits; the sixth breaks it."""
    files = [{"state.txt": f"{'ok' if n < 5 else 'broken'} {n}\n"} for n in range(10)]
    return history(*make_repo(tmp_path / "repo", files))


def run(repo, **options):
    return bisect(repo.path, repo.shas[0], repo.shas[-1], repo.evaluate, **options)


def untouched(repo):
    assert git(repo.root, "rev-parse", "HEAD") == repo.shas[-1]
    assert git(repo.root, "status", "--porcelain") == ""
    assert git(repo.root, "for-each-ref", "refs/bisect") == ""
    return True


def test_finds_breaking_commit(broken_repo):
    result = run(broken_repo)
    assert (result.culprit, result.reason) == (broken_repo.shas[5], "")
    assert [sha for sha, _ in result.steps] == broken_repo.asked and len(broken_repo.asked) <= 4
    assert untouched(broken_repo)


def test_a_culprit_right_after_the_good_commit_needs_no_check(broken_repo):
    result = bisect(broken_repo.path, broken_repo.shas[4], broken_repo.shas[5], broken_repo.evaluate)
    assert result.culprit == broken_repo.shas[5] and broken_repo.asked == []


@pytest.mark.parametrize("said", ["first bad commit", "first 'bad' commit"])  # git 2.56 added the quotes
def test_both_of_gits_wordings_are_understood(broken_repo, monkeypatch, said):
    def speak(*args):
        return re.sub("first '?bad'? commit", said, bisect_command(*args))

    monkeypatch.setattr("kulp.analysis.bisect.bisect_command", speak)
    assert run(broken_repo).culprit == broken_repo.shas[5]


def test_skip_next_to_culprit_gives_none(broken_repo):
    broken_repo.skip.add(broken_repo.shas[4])
    result = run(broken_repo)
    assert result.culprit is None and "skipped" in result.reason
    assert untouched(broken_repo)


def test_skip_away_from_the_culprit_does_not_matter(broken_repo):
    broken_repo.skip.add(broken_repo.shas[2])
    assert run(broken_repo).culprit == broken_repo.shas[5]


def test_max_steps_gives_none(broken_repo):
    result = run(broken_repo, max_steps=1)
    assert result.culprit is None and "gave up" in result.reason and len(result.steps) == 1
    assert untouched(broken_repo)


def test_repo_is_reset_afterwards_even_when_a_check_fails(broken_repo):
    def fail(sha):
        raise OSError("docker is gone")

    with pytest.raises(OSError):
        bisect(broken_repo.path, broken_repo.shas[0], broken_repo.shas[-1], fail)
    assert untouched(broken_repo)


def branched(tmp_path, broken_from):
    """c0 c1 c2, a release branch off c2, then c3 c4 c5 on the main line; broken from `broken_from` on."""
    state = lambda n: f"{'broken' if n >= broken_from else 'ok'} {n}\n"
    root, shas = make_repo(tmp_path / "repo", [{"state.txt": state(n)} for n in range(3)])
    main = git(root, "branch", "--show-current")
    git(root, "switch", "-c", "1.x")
    release = commit(root, "ok on the release branch\n")
    git(root, "switch", main)
    shas += [commit(root, state(n)) for n in range(3, 6)]
    return history(root, shas, release=release)


def test_good_not_ancestor_uses_merge_base(tmp_path):
    repo = branched(tmp_path, broken_from=4)
    result = bisect(repo.path, repo.release, repo.shas[-1], repo.evaluate)
    assert result.culprit == repo.shas[4]
    assert result.steps[0] == (repo.shas[2], "good")


def test_merge_base_already_bad_gives_none(tmp_path):
    repo = branched(tmp_path, broken_from=1)  # the release branch fixed it for itself
    result = bisect(repo.path, repo.release, repo.shas[-1], repo.evaluate)
    assert result.culprit is None and "branched off" in result.reason
    assert repo.asked == [repo.shas[2]] and untouched(repo)


def test_the_culprit_can_be_inside_a_merged_branch(tmp_path):
    root, shas = make_repo(tmp_path / "repo", [{"state.txt": "ok\n"}])
    main = git(root, "branch", "--show-current")
    git(root, "switch", "-c", "feature")
    commit(root, "ok still\n")
    culprit = commit(root, "broken\n")
    git(root, "switch", main)
    write_files(root, {"other.txt": "meanwhile\n"})
    git(root, "add", "-A")
    git(root, "commit", "-m", "meanwhile")
    git(root, "merge", "--no-ff", "-m", "Merge the feature", "feature")
    repo = history(root, [*shas, git(root, "rev-parse", "HEAD")])
    assert run(repo).culprit == culprit


def test_unrelated_histories_give_none(broken_repo):
    git(broken_repo.root, "switch", "--orphan", "alone")
    other = commit(broken_repo.root, "ok\n")
    result = bisect(broken_repo.path, other, broken_repo.shas[-1], broken_repo.evaluate)
    assert result.culprit is None and "history" in result.reason and broken_repo.asked == []


@pytest.mark.parametrize(
    "runs, installs, why",
    [
        ([OK, FAIL], True, "flaky"),
        ([OTHER], True, "did not fail the same way (failed AttributeError)"),
        ([RunResult(outcome="timeout")], True, "did not fail the same way (timeout)"),
        ([OK], False, "could not be installed"),
    ],
)
def test_evaluate_says_why_it_skipped(state, runs, installs, why):
    skips = []
    assert make_evaluator(deps_with(runs, installs), state, skips)(state.head_sha) == "skip"
    assert len(skips) == 1 and why in skips[0]


def test_evaluate_notes_nothing_when_it_can_tell(state):
    skips = []
    make_evaluator(deps_with(), state, skips)(state.head_sha)
    assert skips == []


@pytest.mark.parametrize("installs", [True, False])
def test_evaluate_cleans_up_after_itself(state, installs):
    deps = deps_with(installs=installs)
    make_evaluator(deps, state)(state.head_sha)
    assert deps.sandbox.removed == ["w1"]


def test_evaluate_cleans_up_when_a_run_crashes_and_a_failed_cleanup_hides_nothing(state):
    deps = deps_with()

    def fail(*args, **kwargs):
        raise OSError("docker is gone")

    def cannot(workspace_id):
        deps.sandbox.removed.append(workspace_id)
        raise RuntimeError("cannot remove")

    deps.sandbox.run_test, deps.sandbox.remove = fail, cannot
    with pytest.raises(OSError, match="docker is gone"):
        make_evaluator(deps, state)(state.head_sha)
    assert deps.sandbox.removed == ["w1"]


def test_evaluate_reports_each_commit_it_checks(state, caplog):
    caplog.set_level("INFO", logger="kulp")
    make_evaluator(deps_with(), state)(state.head_sha)
    assert f"{state.head_sha[:12]}: good" in caplog.text


def test_a_commit_title_cannot_pass_for_the_answer(tmp_path):
    root, shas = make_repo(tmp_path / "repo", [{"state.txt": "ok\n"}])
    for number, state in enumerate(["ok", "ok", "broken", "broken", "broken"]):
        write_files(root, {"state.txt": f"{state}\n", "n.txt": f"{number}\n"})
        git(root, "add", "-A")
        # git prints the title of the commit it moves to
        git(root, "commit", "-m", "what is the first bad commit and only 'skip'ped commits left")
        shas.append(git(root, "rev-parse", "HEAD"))

    def evaluate(sha):
        return "bad" if "broken" in git(root, "show", f"{sha}:state.txt") else "good"

    assert bisect(str(root), shas[0], shas[-1], evaluate).culprit == shas[3]


def test_evaluate_skips_a_commit_that_cannot_be_checked_out(state):
    deps = deps_with()
    deps.sandbox.checkout = Mock(side_effect=RuntimeError("invalid path 'what?.txt'"))
    skips = []
    assert make_evaluator(deps, state, skips)("abc123") == "skip"
    assert "could not be checked out: invalid path" in skips[0] and deps.sandbox.removed == []
