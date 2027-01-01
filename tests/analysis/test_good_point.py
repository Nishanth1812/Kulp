from types import SimpleNamespace

import pytest

from kulp.analysis.good_point import find_good, reported_release
from tests.fixtures.fakes import git, make_repo


class Evaluate:
    """Answers from `{sha: verdict}`, "bad" for the rest, and remembers what it was asked."""

    def __init__(self, verdicts=()):
        self.verdicts, self.asked = dict(verdicts), []

    def __call__(self, sha):
        self.asked.append(sha)
        return self.verdicts.get(sha, "bad")


def repository(root, monkeypatch, tags, commits=5):
    """One commit a year from 2020, the last being HEAD; `tags` names a release for a commit's position."""
    shas = []
    for year in range(2020, 2020 + commits):
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"{year}-01-01T00:00:00+00:00")
        if not shas:
            _, shas = make_repo(root, [{"a.txt": "0\n"}])
        else:
            git(root, "commit", "--allow-empty", "-m", "c")
            shas.append(git(root, "rev-parse", "HEAD"))
    for name, position in tags.items():
        git(root, "tag", name, shas[position])
    return SimpleNamespace(path=str(root), shas=shas, head=shas[-1])


@pytest.fixture
def tagged_repo(tmp_path, monkeypatch):
    return repository(tmp_path / "repo", monkeypatch, {"v1.0": 0, "v1.1": 1, "v1.2": 2})


def test_reported_version_tried_first(tagged_repo):
    evaluate = Evaluate({tagged_repo.shas[0]: "good", tagged_repo.shas[2]: "good"})
    assert find_good(tagged_repo.path, tagged_repo.head, "1.0", evaluate) == tagged_repo.shas[0]
    assert evaluate.asked == [tagged_repo.shas[0]]


def test_falls_back_to_tags_when_reported_version_is_bad(tagged_repo):
    evaluate = Evaluate({tagged_repo.shas[1]: "good"})
    assert find_good(tagged_repo.path, tagged_repo.head, "1.0", evaluate) == tagged_repo.shas[1]
    assert evaluate.asked == [tagged_repo.shas[0], tagged_repo.shas[2], tagged_repo.shas[1]]


def test_the_newest_passing_release_wins(tagged_repo):
    evaluate = Evaluate({sha: "good" for sha in tagged_repo.shas[:3]})
    assert find_good(tagged_repo.path, tagged_repo.head, None, evaluate) == tagged_repo.shas[2]


@pytest.mark.parametrize("worked_in", [None, "9.9", "1.x"])
def test_skip_tag_does_not_stop_the_walk(tagged_repo, worked_in):
    evaluate = Evaluate({tagged_repo.shas[2]: "skip", tagged_repo.shas[1]: "good"})
    assert find_good(tagged_repo.path, tagged_repo.head, worked_in, evaluate) == tagged_repo.shas[1]


def test_all_bad_returns_none(tagged_repo):
    evaluate = Evaluate()
    assert find_good(tagged_repo.path, tagged_repo.head, "1.1", evaluate) is None
    assert sorted(evaluate.asked) == sorted(tagged_repo.shas[:3])  # each release once


def test_no_tags_returns_none(tmp_path, monkeypatch):
    repo = repository(tmp_path / "repo", monkeypatch, {})
    evaluate = Evaluate()
    assert find_good(repo.path, repo.head, "1.0", evaluate) is None
    assert evaluate.asked == []


def test_stops_at_max_tags(tmp_path, monkeypatch):
    repo = repository(tmp_path / "repo", monkeypatch, {f"1.{n}": n for n in range(5)})
    evaluate = Evaluate()
    assert find_good(repo.path, "HEAD", None, evaluate, max_tags=3) is None
    assert len(evaluate.asked) == 3


def test_head_and_a_commit_tagged_twice_are_not_checked_again(tmp_path, monkeypatch):
    repo = repository(tmp_path / "repo", monkeypatch, {"1.0": 0, "1.0.1": 0, "2.0": 4})
    evaluate = Evaluate()
    assert find_good(repo.path, repo.head, None, evaluate) is None
    assert evaluate.asked == [repo.shas[0]]


def test_a_reported_version_released_after_head_is_not_tried(tagged_repo):
    # It might pass only because it already holds the fix.
    evaluate = Evaluate({tagged_repo.shas[2]: "good"})
    assert find_good(tagged_repo.path, tagged_repo.shas[1], "1.2", evaluate) is None
    assert tagged_repo.shas[2] not in evaluate.asked


@pytest.fixture
def many_releases(tmp_path, monkeypatch):
    return repository(tmp_path / "repo", monkeypatch, {f"1.{n}": n for n in range(20)}, commits=21)


def test_older_releases_are_reached_in_growing_steps(many_releases):
    evaluate = Evaluate()
    assert find_good(many_releases.path, many_releases.head, None, evaluate) is None
    newest_first = many_releases.shas[:20][::-1]
    # The 1st, 2nd, 4th, 8th, 16th, and the oldest, then more releases while budget remains.
    assert evaluate.asked[:6] == [newest_first[i] for i in (0, 1, 3, 7, 15, 19)]
    assert len(evaluate.asked) == 10


def test_a_good_release_far_back_is_found(many_releases):
    evaluate = Evaluate({sha: "good" for sha in many_releases.shas[:8]})
    assert find_good(many_releases.path, many_releases.head, None, evaluate) == many_releases.shas[4]


@pytest.mark.parametrize("version, position", [("1.1", 1), ("9.9", None), (None, None), ("", None)])
def test_reported_release(tagged_repo, version, position):
    want = None if position is None else tagged_repo.shas[position]
    assert reported_release(tagged_repo.path, tagged_repo.head, version) == want


def test_reported_release_must_be_older_than_head(tagged_repo):
    assert reported_release(tagged_repo.path, tagged_repo.shas[1], "1.2") is None  # made later
    assert reported_release(tagged_repo.path, tagged_repo.shas[1], "1.1") is None  # it is HEAD itself


def test_the_listed_tag_is_the_one_checked(tmp_path, monkeypatch):
    # docs-2.0 and v2.0 carry the same number; v2.0 was made after HEAD and may already hold the fix.
    repo = repository(tmp_path / "repo", monkeypatch, {"docs-2.0": 1, "v2.0": 4})
    evaluate = Evaluate({repo.shas[1]: "good"})
    assert find_good(repo.path, repo.shas[3], None, evaluate) == repo.shas[1]
    assert repo.shas[4] not in evaluate.asked
