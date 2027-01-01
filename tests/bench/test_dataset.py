"""Which regressions become benchmark cases: only confirmed ones whose issue does not give the answer."""

import json

import pytest
from pydantic import ValidationError

from bench.dataset import Entry, build_entry, leaks_answer, load
from kulp.models import ReproTest
from tests.fixtures.fakes import git, make_repo

TEST = ReproTest(path="tests/test_kulp_bench.py", code="def test_it():\n    assert True\n")


def entry(**fields) -> Entry:
    known = {
        "id": "o-r-5",
        "issue_url": "https://github.com/o/r/issues/5",
        "head_sha": "1" * 40,
        "culprit_sha": "abcdef1234" + "0" * 30,
        "fix_sha": "fedcba9876" + "0" * 30,
        "fix_pr": 99,
        "culprit_pr": 12,
        "test": TEST,
        "as_of": "2024-03-01T00:00:00Z",
        "confirmed": True,
    }
    return Entry(**{**known, **fields})


@pytest.mark.parametrize(
    "text",
    [
        "I bisected it to abcdef1.",
        f"Broken since {'ABCDEF1234' + '0' * 30}",
        "fedcba9876 puts it right",
        "Fixed by #99",
        "see https://github.com/o/r/pull/99",
        "see o/r#99",
        "This started with GH-12",
    ],
)
def test_leak_detected_for_culprit_sha_and_fix_pr(text):
    assert leaks_answer(text, entry())


@pytest.mark.parametrize(
    "text",
    [
        "It fails on version 2.1",
        "a deadbeef value",
        "commit abcdef is too short to tell",
        "#990 and #9 are something else",
        "other/project#99",
        "https://github.com/other/project/pull/99",
    ],
)
def test_an_issue_that_says_nothing_about_the_answer_is_no_leak(text):
    assert not leaks_answer(text, entry())


def test_leak_check_copes_with_unknown_pull_requests():
    assert not leaks_answer("#99 and #12", entry(fix_pr=None, culprit_pr=None))


@pytest.fixture
def history(tmp_path):
    """ok, ok (released), broken by pull request 12, unrelated, fixed."""
    states = [("ok", "start"), ("ok", "tidy"), ("broken", "Parse faster (#12)"), ("broken", "docs"), ("ok", "fix")]
    repo, shas = make_repo(tmp_path / "repo", [{"state.txt": "ok\n"}])
    for number, (state, subject) in enumerate(states[1:], start=1):
        (repo / "state.txt").write_text(f"{state}\n", encoding="utf-8")
        (repo / f"n{number}").write_text("x", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", subject)
        shas.append(git(repo, "rev-parse", "HEAD"))
    git(repo, "tag", "v1.0", shas[1])
    return repo, shas


def candidate(history, **fields) -> dict:
    repo, shas = history
    known = {
        "id": "o-r-5",
        "issue_url": "https://github.com/o/r/issues/5",
        "repo_dir": str(repo),
        "head_sha": shas[3],
        "fix_sha": shas[4],
        "fix_pr": 99,
        "as_of": "2024-03-01T00:00:00Z",
        "issue_text": "parse fails",
        "test": {"path": TEST.path, "code": TEST.code},
    }
    return {**known, **fields}


def evaluator(history, answers=None):
    """A factory whose evaluator reads state.txt at the commit; `answers` overrides single commits."""
    repo, _ = history

    def factory(case):
        def evaluate(sha, cap_date=None):
            if cap_date and answers and "undone" in answers:  # only the undone suspect is given a date
                return answers["undone"]
            if answers and sha in answers:
                return answers[sha]
            return "bad" if git(repo, "show", f"{sha}:state.txt") == "broken" else "good"

        return evaluate

    return factory


def test_entry_built_for_confirmed_regression(history):
    _, shas = history
    built = build_entry(candidate(history), evaluator(history))
    assert isinstance(built, Entry), built
    assert (built.culprit_sha, built.head_sha, built.fix_sha) == (shas[2], shas[3], shas[4])
    assert (built.fix_pr, built.culprit_pr, built.test) == (99, 12, TEST)
    assert built.verified_by_hand is False


@pytest.mark.parametrize("verdict, why", [("good", "passes before the fix"), ("skip", "cannot be judged")])
def test_entry_rejected_if_fix_test_passes_before_fix(history, verdict, why):
    _, shas = history
    assert why in build_entry(candidate(history), evaluator(history, {shas[3]: verdict}))


def test_entry_rejected_if_fix_test_does_not_pass_with_the_fix(history):
    _, shas = history
    assert "does not pass with the fix" in build_entry(candidate(history), evaluator(history, {shas[4]: "bad"}))


def test_entry_rejected_without_an_earlier_release(history):
    _, shas = history
    built = build_entry(candidate(history), evaluator(history, {shas[1]: "bad"}))
    assert "no earlier release" in built


def test_entry_rejected_if_the_search_finds_no_commit(history):
    _, shas = history
    built = build_entry(candidate(history), evaluator(history, {shas[2]: "skip"}))
    assert built.startswith("the search found no commit")


@pytest.mark.parametrize("verdict", ["bad", "skip"])
def test_suspect_is_kept_marked_when_only_undoing_it_shows_nothing(history, verdict):
    built = build_entry(candidate(history), evaluator(history, {"undone": verdict}))
    assert isinstance(built, Entry), built
    assert built.culprit_sha == history[1][2]
    assert built.confirmed is False and built.verified_by_hand is False


def test_a_confirmed_entry_says_so(history):
    assert build_entry(candidate(history), evaluator(history)).confirmed is True


@pytest.mark.parametrize("commit, second", [(2, "good"), (2, "skip"), (1, "bad")])
def test_entry_rejected_if_culprit_unconfirmed(history, commit, second):
    """The search saw one thing at the suspect or just before it, and the check sees another."""
    _, shas = history
    steady, asked = evaluator(history), []

    def flaky(case):
        evaluate = steady(case)

        def check(sha, cap_date=None):
            if sha == shas[commit]:
                asked.append(sha)
                if len(asked) == 2:  # the first answer was the search's
                    return second
            return evaluate(sha, cap_date)

        return check

    built = build_entry(candidate(history), flaky)
    assert built.startswith("the culprit is not confirmed")
    assert shas[2][:12] in built  # a person labelling it by hand starts from the suspect


def test_an_unconfirmed_suspect_the_issue_names_is_refused(history):
    case = candidate(history, issue_text="Broke in #12, I think")
    assert "names the culprit or the fix" in build_entry(case, evaluator(history, {"undone": "bad"}))


def test_entry_rejected_if_the_issue_gives_the_answer(history):
    case = candidate(history, issue_text="Broke in #12, I think")
    assert "names the culprit or the fix" in build_entry(case, evaluator(history))


def test_a_sandbox_failure_is_not_recorded_as_a_rejection(history):
    def factory(case):
        def evaluate(sha, cap_date=None):
            raise RuntimeError("Docker is not running")

        return evaluate

    with pytest.raises(RuntimeError):
        build_entry(candidate(history), factory)


def write(path, *entries):
    path.write_text("".join(f"{one}\n" for one in entries), encoding="utf-8")
    return path


def test_load_skips_unverified(tmp_path):
    checked = entry(verified_by_hand=True).model_dump_json()
    unchecked = entry(id="o-r-6").model_dump_json()
    loaded = load(write(tmp_path / "bench.jsonl", checked, "", unchecked))
    assert [one.id for one in loaded] == ["o-r-5"]


def test_load_can_include_unverified_for_a_trial(tmp_path):
    path = write(tmp_path / "bench.jsonl", entry().model_dump_json())
    assert [one.id for one in load(path, unverified=True)] == ["o-r-5"]


def test_load_refuses_the_same_case_twice(tmp_path):
    line = entry(verified_by_hand=True).model_dump_json()
    with pytest.raises(ValueError, match="o-r-5"):
        load(write(tmp_path / "bench.jsonl", line, line))


def test_load_refuses_a_broken_line(tmp_path):
    with pytest.raises(ValidationError):
        load(write(tmp_path / "bench.jsonl", json.dumps({"id": "x"})))
