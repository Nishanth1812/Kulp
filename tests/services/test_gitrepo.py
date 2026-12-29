import subprocess
from types import SimpleNamespace

import pytest

from kulp.services.gitrepo import (
    changed_paths,
    commit_date,
    commits_after,
    commit_files,
    diff,
    diff_between,
    merge_base,
    read_file,
    release_tags,
    resolve_version,
    revert_on,
    subject,
)
from tests.fixtures.fakes import git, write_files


def commit(root, files, message="c"):
    write_files(root, files)
    git(root, "add", "-A")
    git(root, "commit", "--allow-empty", "-m", message)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def tagged_repo(make_repo):
    root, shas = make_repo([{"a.txt": "1\n"}, {"a.txt": "2\n"}, {"a.txt": "3\n"}])
    git(root, "tag", "-a", "v1.0", "-m", "release", shas[0])  # annotated, as many projects do
    git(root, "tag", "v1.1", shas[1])
    git(root, "tag", "v2.0rc1", shas[2])
    git(root, "tag", "latest", shas[2])
    by_tag = {"v1.0": shas[0], "v1.1": shas[1]}
    return SimpleNamespace(path=str(root), root=root, sha=by_tag.get)


@pytest.fixture
def conflicting_repo(make_repo):
    root, shas = make_repo([{"a.txt": "1\n"}, {"a.txt": "2\n"}, {"a.txt": "3\n"}])
    return SimpleNamespace(path=str(root), root=root, culprit=shas[1])  # a later commit changed the same line


@pytest.fixture
def merge_repo(make_repo):
    root, _ = make_repo([{"a.txt": "1\n"}])
    main = git(root, "branch", "--show-current")
    git(root, "switch", "-c", "feature")
    commit(root, {"b.txt": "from the branch\n"})
    git(root, "switch", main)
    commit(root, {"c.txt": "meanwhile\n"})
    git(root, "merge", "--no-ff", "-m", "Merge the feature", "feature")
    return SimpleNamespace(path=str(root), root=root, merge_sha=git(root, "rev-parse", "HEAD"))


def test_release_tags_newest_first_skips_prereleases(tagged_repo):
    assert release_tags(tagged_repo.path, "HEAD") == ["v1.1", "v1.0"]


def test_release_tags_are_ordered_by_number_not_by_text(make_repo):
    root, _ = make_repo([{"a.txt": "1\n"}])
    for name in ("1.2", "1.10", "1.9.1"):
        git(root, "tag", name)
    assert release_tags(str(root), "HEAD") == ["1.10", "1.9.1", "1.2"]


def test_release_tags_leave_out_releases_made_after_head(make_repo, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2020-01-01T00:00:00+00:00")
    root, shas = make_repo([{"a.txt": "1\n"}])
    git(root, "tag", "v1.0")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2021-01-01T00:00:00+00:00")
    commit(root, {"a.txt": "2\n"})
    git(root, "tag", "v1.1")
    assert release_tags(str(root), shas[0]) == ["v1.0"]


def test_release_tags_keep_a_release_made_on_another_branch(make_repo, monkeypatch):
    def dated(year):  # fixed dates: commits made "now" may or may not share a second
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"{year}-01-01T00:00:00+00:00")

    dated(2020)
    root, _ = make_repo([{"a.txt": "1\n"}])
    main = git(root, "branch", "--show-current")
    git(root, "switch", "-c", "1.x")
    dated(2021)
    commit(root, {"a.txt": "fix\n"})
    git(root, "tag", "v1.0.1")
    git(root, "switch", main)
    dated(2022)
    commit(root, {"b.txt": "1\n"})
    assert release_tags(str(root), "HEAD") == ["v1.0.1"]


def test_release_tags_of_a_repository_without_any(make_repo):
    root, _ = make_repo([{"a.txt": "1\n"}])
    assert release_tags(str(root), "HEAD") == []


def test_release_tags_may_start_with_the_project_name(make_repo):
    root, shas = make_repo([{"a.txt": "1\n"}])
    for name in ("pyparsing_3.0.9", "release-2.4", "2.0"):
        git(root, "tag", name)
    for name in ("pkg_4.0rc1", "3.2.0_docs", "build42"):  # still not releases
        git(root, "tag", name)
    assert release_tags(str(root), "HEAD") == ["pyparsing_3.0.9", "release-2.4", "2.0"]
    assert resolve_version(str(root), "3.0.9") == shas[0]
    assert resolve_version(str(root), "4.0") is None


@pytest.mark.parametrize("asked", ["1.1", "v1.1", "1.1.0"])
def test_resolve_version(tagged_repo, asked):
    assert resolve_version(tagged_repo.path, asked) == tagged_repo.sha("v1.1")


def test_resolve_version_gives_the_commit_behind_an_annotated_tag(tagged_repo):
    assert resolve_version(tagged_repo.path, "1.0") == tagged_repo.sha("v1.0")


@pytest.mark.parametrize("asked", ["9.9", "9.9; rm -rf /", "2.0rc1", "latest", ""])
def test_resolve_unknown_version(tagged_repo, asked):
    assert resolve_version(tagged_repo.path, asked) is None


def test_commit_date_is_the_committer_date_in_utc(make_repo, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2022-01-15T02:00:00+05:30")
    root, shas = make_repo([{"a.txt": "1\n"}])
    assert commit_date(str(root), shas[0]) == "2022-01-14T20:30:00Z"


def test_merge_base_of_two_branches(make_repo):
    root, shas = make_repo([{"a.txt": "1\n"}])
    main = git(root, "branch", "--show-current")
    git(root, "switch", "-c", "side")
    side = commit(root, {"b.txt": "1\n"})
    git(root, "switch", main)
    commit(root, {"c.txt": "1\n"})
    assert merge_base(str(root), side, "HEAD") == shas[0]


def test_merge_base_of_unrelated_histories_fails(make_repo):
    root, shas = make_repo([{"a.txt": "1\n"}])
    git(root, "switch", "--orphan", "alone")
    commit(root, {"z.txt": "1\n"})
    with pytest.raises(RuntimeError):
        merge_base(str(root), shas[0], "HEAD")


def worktrees(root):
    return git(root, "worktree", "list").splitlines()


def test_revert_on_makes_a_commit_without_the_culprit(make_repo):
    root, shas = make_repo([{"a.txt": "good\n"}, {"a.txt": "bad\n"}, {"b.txt": "later\n"}])
    reverted = revert_on(str(root), "HEAD", shas[1])
    assert git(root, "show", f"{reverted}:a.txt") == "good"
    assert git(root, "show", f"{reverted}:b.txt") == "later"
    assert git(root, "rev-parse", "kulp-revert") == reverted  # reachable, so a clone gets it
    assert git(root, "rev-parse", "HEAD") == shas[2]
    assert (root / "a.txt").read_text(encoding="utf-8") == "bad\n"
    assert len(worktrees(root)) == 1


def test_revert_conflict_returns_none(conflicting_repo):
    # Taking the older text instead would throw away the later change, so a passing test would prove nothing.
    assert revert_on(conflicting_repo.path, "HEAD", conflicting_repo.culprit) is None
    assert len(worktrees(conflicting_repo.root)) == 1


CODE = "def parse(x):\n    return x\n\n\ndef extra():\n    a = 1\n    b = 2\n    c = 3\n    return a + b + c\n"
BROKEN = CODE.replace("return x", "return None")


@pytest.mark.parametrize("setting", [None, "diff.noprefix", "diff.context", "color.diff", "merge.conflictstyle"])
def test_a_clash_elsewhere_keeps_the_later_text_and_undoes_the_rest(make_repo, setting):
    later = BROKEN.replace("c = 3", "c = 30")
    root, shas = make_repo(
        [{"code.py": CODE, "CHANGES": "1\n"}, {"code.py": BROKEN, "CHANGES": "2\n"}, {"code.py": later, "CHANGES": "3\n"}]
    )
    if setting:  # how this machine likes its diffs must not change what is undone
        git(root, "config", setting, {"diff.context": "0", "color.diff": "always", "merge.conflictstyle": "diff3"}.get(setting, "true"))
    undone = revert_on(str(root), "HEAD", shas[1])
    assert git(root, "show", f"{undone}:code.py") == CODE.replace("c = 3", "c = 30").strip()
    assert git(root, "show", f"{undone}:CHANGES") == "3"  # the clash: the later text stays
    assert git(root, "rev-parse", "kulp-revert") == undone
    assert git(root, "rev-parse", f"{undone}^") == shas[2]
    assert git(root, "rev-parse", "HEAD") == shas[2]


def test_lines_added_right_next_to_the_culprits_cannot_be_separated(make_repo):
    root, shas = make_repo(
        [
            {"code.py": "top\n\nbottom\n"},
            {"code.py": "top\n\nbug\n\nbottom\n"},
            {"code.py": "top\n\nlater\n\nbug\n\nbottom\n"},
        ]
    )
    assert revert_on(str(root), "HEAD", shas[1]) is None


def test_a_conflict_over_a_file_the_culprit_added_is_not_already_undone(make_repo):
    root, shas = make_repo([{"a.txt": "1\n"}, {"new.txt": "1\n"}, {"new.txt": "2\n"}])
    assert revert_on(str(root), "HEAD", shas[1]) is None


def test_revert_of_something_already_undone_gives_head(make_repo):
    root, shas = make_repo([{"a.txt": "good\n"}, {"a.txt": "bad\n"}, {"a.txt": "good\n"}])
    assert revert_on(str(root), "HEAD", shas[1]) == shas[2]
    assert len(worktrees(root)) == 1


def test_revert_of_a_file_since_deleted_returns_none(make_repo):
    root, shas = make_repo([{"a.txt": "1\n"}, {"a.txt": "2\n"}])
    git(root, "rm", "-q", "a.txt")
    git(root, "commit", "-m", "delete it")
    assert revert_on(str(root), "HEAD", shas[1]) is None
    assert len(worktrees(root)) == 1


def test_revert_merge_commit_uses_first_parent(merge_repo):
    reverted = revert_on(merge_repo.path, "HEAD", merge_repo.merge_sha)
    files = git(merge_repo.root, "ls-tree", "--name-only", reverted).split()
    assert files == ["a.txt", "c.txt"]  # the branch is gone, the other side stays


def test_revert_runs_no_hooks_from_the_repository(make_repo):
    root, shas = make_repo([{"a.txt": "good\n"}, {"a.txt": "bad\n"}])
    marker = root.parent / "ran"
    script = f"#!/bin/sh\necho ran > '{marker.as_posix()}'\n"
    write_files(root, {"hooks/post-checkout": script, "hooks/prepare-commit-msg": script})
    git(root, "add", "-A")
    git(root, "update-index", "--chmod=+x", "hooks/post-checkout", "hooks/prepare-commit-msg")
    git(root, "commit", "-m", "hooks")
    git(root, "config", "core.hooksPath", "hooks")  # as some machines are set up
    assert revert_on(str(root), "HEAD", shas[1])
    assert not marker.exists()


def test_subject_and_diff(make_repo):
    root, _ = make_repo([{"a.txt": "one\n"}])
    sha = commit(root, {"a.txt": "two\n"}, "Change the number")
    assert subject(str(root), sha) == "Change the number"
    assert "-one" in diff(str(root), sha) and "+two" in diff(str(root), sha)


def test_diff_of_a_merge_shows_what_the_branch_brought_in(merge_repo):
    assert "+from the branch" in diff(merge_repo.path, merge_repo.merge_sha)


def test_a_huge_diff_is_cut_short(make_repo):
    root, _ = make_repo([{"a.txt": "one\n"}])
    sha = commit(root, {"big.txt": "line\n" * 50_000})
    assert len(diff(str(root), sha)) == 100_000


def test_a_git_error_names_the_command(tagged_repo):
    with pytest.raises(RuntimeError, match="git log failed"):
        subject(tagged_repo.path, "0" * 40)


@pytest.fixture
def two_commits(make_repo):
    root, shas = make_repo([
        {"pkg/a.py": "old\n", "gone.py": "1\n"},
        {"pkg/a.py": "  new, spaced\n\n", "é name.py": "x\n"},
    ])
    git(root, "rm", "-q", "gone.py")
    git(root, "commit", "-m", "drop it")
    return SimpleNamespace(root=root, path=str(root), first=shas[0], head=git(root, "rev-parse", "HEAD"))


def test_read_file_gives_the_text_exactly(two_commits):
    on_disk = (two_commits.root / "pkg/a.py").read_bytes().decode()  # CRLF on Windows
    assert read_file(two_commits.path, "HEAD", "pkg/a.py") == on_disk and on_disk.startswith("  new")
    assert read_file(two_commits.path, two_commits.first, "gone.py").splitlines() == ["1"]


@pytest.mark.parametrize("path", ["gone.py", "pkg", "missing.py", "pkg/*.py", ":(top)pkg/a.py"])
def test_read_file_gives_none_for_what_is_not_a_file_there(two_commits, path):
    assert read_file(two_commits.path, "HEAD", path) is None


def test_read_file_gives_none_for_bytes_that_are_not_text(make_repo):
    root, _ = make_repo([{"a.txt": "1\n"}])
    (root / "b.bin").write_bytes(b"\xff\xfe\x00")
    git(root, "add", "-A")
    git(root, "commit", "-m", "binary")
    assert read_file(str(root), "HEAD", "b.bin") is None


def link_to(root, path, target):
    """A symlink in the history, without needing one on this disk."""
    blob = git_input(root, target, "hash-object", "-w", "--stdin")
    git(root, "update-index", "--add", "--cacheinfo", f"120000,{blob},{path}")
    git(root, "commit", "-m", "a link")


def git_input(root, text, *args):
    return subprocess.run(["git", "-C", str(root), *args], input=text, capture_output=True, text=True, check=True).stdout.strip()


def test_read_file_does_not_follow_a_link(make_repo):
    root, _ = make_repo([{"a.py": "1\n"}])
    link_to(root, "link.py", "a.py")
    assert read_file(str(root), "HEAD", "link.py") is None


def test_changed_paths_lists_each_change(two_commits):
    changes = changed_paths(two_commits.path, two_commits.first, two_commits.head)
    assert sorted(changes) == [("A", "é name.py"), ("D", "gone.py"), ("M", "pkg/a.py")]
    assert changed_paths(two_commits.path, two_commits.head, two_commits.head) == []


def test_commit_files_makes_a_commit_and_leaves_the_checkout_alone(two_commits):
    made = commit_files(two_commits.path, two_commits.head, {"pkg/a.py": "fixed\r\n", "pkg/new.py": "n\n"})
    assert read_file(two_commits.path, made, "pkg/a.py") == "fixed\r\n"
    assert read_file(two_commits.path, made, "pkg/new.py") == "n\n"
    assert git(two_commits.root, "rev-parse", f"{made}^") == two_commits.head
    assert git(two_commits.root, "rev-parse", "HEAD") == two_commits.head
    assert git(two_commits.root, "status", "--porcelain") == ""
    assert "+fixed" in diff_between(two_commits.path, two_commits.head, made)
    assert "new.py" not in diff_between(two_commits.path, two_commits.head, made, "pkg/a.py")


def test_commit_files_keeps_a_file_executable(make_repo):
    root, _ = make_repo([{"run.py": "1\n"}])
    git(root, "update-index", "--chmod=+x", "run.py")
    git(root, "commit", "-m", "executable")
    made = commit_files(str(root), "HEAD", {"run.py": "2\n"})
    assert git(root, "ls-tree", made, "run.py").startswith("100755")


@pytest.mark.parametrize("path", ["../outside.py", ".git/config"])
def test_commit_files_refuses_a_path_outside_the_project(two_commits, path):
    with pytest.raises(RuntimeError):
        commit_files(two_commits.path, "HEAD", {path: "x\n"})


def test_commits_after_counts_what_came_later(tagged_repo):
    assert commits_after(tagged_repo.path, "v1.0", "HEAD") == 2
    assert commits_after(tagged_repo.path, "HEAD", "HEAD") == 0
