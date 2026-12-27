from types import SimpleNamespace

import pytest

from kulp.analysis.confirm import confirm
from kulp.services.gitrepo import commit_date
from tests.fixtures.fakes import git, make_repo


class Evaluate:
    """The bug is "state.txt says broken". `answers` overrides the verdict for a commit."""

    def __init__(self, root, answers=()):
        self.root, self.answers = root, dict(answers)
        self.asked, self.cap_dates = [], []

    def __call__(self, sha, cap_date=None):
        self.asked.append(sha)
        self.cap_dates.append(cap_date)
        state = git(self.root, "show", f"{sha}:state.txt")
        return self.answers.get(sha) or ("bad" if "broken" in state else "good")


def repository(root, states, monkeypatch):
    """One commit a year, each also adding a file of its own, so only state.txt can conflict."""
    shas = []
    for number, state in enumerate(states):
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"{2020 + number}-01-01T00:00:00+00:00")
        files = {"state.txt": f"{state}\n", f"note{number}.txt": "x\n"}
        if not shas:
            _, shas = make_repo(root, [files])
        else:
            for name, text in files.items():
                (root / name).write_text(text, encoding="utf-8")
            git(root, "add", "-A")
            git(root, "commit", "-m", "c")
            shas.append(git(root, "rev-parse", "HEAD"))
    return SimpleNamespace(root=root, path=str(root), shas=shas)


@pytest.fixture
def broken_repo(tmp_path, monkeypatch):
    repo = repository(tmp_path / "repo", ["ok", "ok", "broken", "broken"], monkeypatch)
    repo.parent, repo.culprit, repo.head = repo.shas[1], repo.shas[2], repo.shas[3]
    return repo


def test_confirmed_when_all_three_hold(broken_repo):
    evaluate = Evaluate(broken_repo.root)
    assert confirm(broken_repo.path, broken_repo.head, broken_repo.culprit, evaluate) == (True, "", False)
    assert evaluate.asked[:2] == [broken_repo.culprit, broken_repo.parent]
    reverted = evaluate.asked[2]
    assert git(broken_repo.root, "show", f"{reverted}:state.txt") == "ok"
    assert "note3.txt" in git(broken_repo.root, "ls-tree", "--name-only", reverted)  # later work is kept
    assert git(broken_repo.root, "rev-parse", "HEAD") == broken_repo.head


def test_reverted_head_uses_head_date(broken_repo):
    evaluate = Evaluate(broken_repo.root)
    confirm(broken_repo.path, "HEAD", broken_repo.culprit, evaluate)
    # The revert commit is dated today; the others are built as of their own dates.
    assert evaluate.cap_dates == [None, None, commit_date(broken_repo.path, "HEAD")]


@pytest.mark.parametrize(
    "check, verdict, words",
    [
        ("culprit", "good", "at the suspect"),
        ("culprit", "skip", "at the suspect"),
        ("parent", "bad", "just before"),
        ("parent", "skip", "just before"),
        ("reverted", "bad", "undone"),
        ("reverted", "skip", "undone"),
    ],
)
def test_any_check_failing_is_not_confirmed(broken_repo, check, verdict, words):
    known = {broken_repo.culprit: "bad", broken_repo.parent: "good"}
    wrong = {"culprit": broken_repo.culprit, "parent": broken_repo.parent}

    def evaluate(sha, cap_date=None):
        if sha == wrong.get(check) or (check == "reverted" and sha not in known):
            return verdict
        return known.get(sha, "good")

    ok, reason, suspect = confirm(broken_repo.path, broken_repo.head, broken_repo.culprit, evaluate)
    assert not ok and words in reason and verdict in reason
    # Worth naming only if the commit and its parent still behave as the search saw them.
    assert suspect is (check == "reverted")


def test_revert_conflict_is_confirmed_by_an_approximate_undo(tmp_path, monkeypatch):
    repo = repository(tmp_path / "repo", ["ok", "broken", "broken still"], monkeypatch)
    assert confirm(repo.path, "HEAD", repo.shas[1], Evaluate(repo.root)) == (True, "", False)


@pytest.mark.parametrize("works, confirmed", [(1, True), (2, True), (None, False)])
def test_each_way_of_undoing_is_tried_until_one_passes(broken_repo, monkeypatch, works, confirmed):
    monkeypatch.setattr("kulp.analysis.confirm.revert_on", lambda *_: ["first", "second"])
    monkeypatch.setattr("kulp.analysis.confirm.commit_date", lambda *_: "date")
    asked = []

    def evaluate(sha, cap_date=None):
        if sha in ("first", "second"):
            asked.append(sha)
            return "good" if len(asked) == works else "skip"
        return "bad" if sha == broken_repo.culprit else "good"

    ok, reason, _ = confirm(broken_repo.path, broken_repo.head, broken_repo.culprit, evaluate)
    assert ok is confirmed
    assert asked == ["first", "second"][: works or 2]
    assert confirmed or ("undone" in reason and "skip" in reason)


def test_a_suspect_that_cannot_be_undone_is_not_confirmed(broken_repo, monkeypatch):
    monkeypatch.setattr("kulp.analysis.confirm.revert_on", lambda *_: [])
    evaluate = Evaluate(broken_repo.root)
    ok, reason, suspect = confirm(broken_repo.path, broken_repo.head, broken_repo.culprit, evaluate)
    assert not ok and "revert conflicts" in reason and suspect
    assert evaluate.asked == []  # nothing was built
