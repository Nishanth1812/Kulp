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


def test_a_later_cause_of_the_same_failure_is_not_blamed_on_the_suspect(tmp_path, monkeypatch):
    # Broken, fixed, broken again: the search may land on the first break, but the last one is the cause now.
    repo = repository(tmp_path / "repo", ["ok", "broken", "ok", "broken again"], monkeypatch)
    ok, reason, _ = confirm(repo.path, "HEAD", repo.shas[1], Evaluate(repo.root))
    assert not ok and "undone" in reason


def test_a_suspect_that_cannot_be_undone_is_still_named(broken_repo, monkeypatch):
    monkeypatch.setattr("kulp.analysis.confirm.revert_on", lambda *_: None)
    evaluate = Evaluate(broken_repo.root)
    ok, reason, suspect = confirm(broken_repo.path, broken_repo.head, broken_repo.culprit, evaluate)
    assert not ok and "revert conflicts" in reason and suspect
    assert evaluate.asked == [broken_repo.culprit, broken_repo.parent]  # it still has to hold up


def test_a_suspect_already_undone_is_not_the_cause(tmp_path):
    # The second commit is undone by the third; whatever breaks HEAD now came later.
    commits = [{"a.txt": "1\n"}, {"a.txt": "2\n"}, {"a.txt": "1\n"}, {"b.txt": "breaks\n"}]
    root, shas = make_repo(tmp_path / "repo", commits)

    def evaluate(sha, cap_date=None):
        return "good" if sha == shas[0] else "bad"

    ok, reason, suspect = confirm(str(root), "HEAD", shas[1], evaluate)
    assert not ok and "already undone" in reason and not suspect


FILLER = "    a = 1\n    b = 2\n    c = 3\n"


@pytest.mark.parametrize("around", ["", FILLER], ids=["short functions", "copied code around the line"])
def test_an_undo_never_moves_into_another_function(tmp_path, around):
    # One function loses its check and gets it back; later the other loses the same line. That is the cause now.
    def code(parse_checks, render_checks, number):
        def function(name, checks):
            return f"def {name}(x):\n{around}" + ("    check(x)\n" if checks else "") + f"{around}    return x\n\n\n"

        return {"code.py": function("parse", parse_checks) + function("render", render_checks), "CHANGES": f"{number}\n"}

    commits = [code(True, True, 1), code(False, True, 2), code(True, True, 3), code(True, False, 4)]
    root, shas = make_repo(tmp_path / "repo", commits)

    def evaluate(sha, cap_date=None):
        return "good" if git(root, "show", f"{sha}:code.py").count("check(x)") == 2 else "bad"

    ok, _, _ = confirm(str(root), "HEAD", shas[1], evaluate)
    assert not ok


@pytest.mark.parametrize(
    "paths, named",
    [
        (["README.md"], False),
        (["docs/conf.py", "CHANGES.rst", "LICENSE", "pkg/notes.md"], False),
        (["README.md", "setup.cfg"], True),
        (["requirements-dev.txt"], True),
        (["pkg/changes.py"], True),
    ],
)
def test_a_commit_that_changes_only_documents_is_never_the_suspect(tmp_path, paths, named):
    """The test flips there because of something outside the code, such as the packages of that date."""
    root, shas = make_repo(tmp_path / "repo", [{"state.txt": "ok\n"}, {path: "x\n" for path in paths}, {"n": "x\n"}])
    ok, why, suspect = confirm(str(root), shas[2], shas[1], Evaluate(root, {shas[1]: "bad", shas[0]: "good"}))
    assert ok is named and suspect is False
    assert ("only documents" in why) is not named
