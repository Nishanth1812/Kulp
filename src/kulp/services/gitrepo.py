"""Questions about a checkout's history: releases, dates, and undoing one commit."""

import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone

from kulp.sandbox.docker import GIT_SETTINGS, _call, _git

# A final release: 1, v1.2.3, or with a name first (pyparsing_3.0.9). Anything else (rc1, post1, "latest") is left out.
RELEASE = re.compile(r"(?:[A-Za-z][A-Za-z_-]*[_-])?v?(\d+(?:\.\d+)*)")

# For the one commit made here. `_git` has already switched hooks off.
IDENTITY = [
    "-c", "commit.gpgsign=false",
    "-c", "user.name=kulp",
    "-c", "user.email=kulp@localhost",
]  # fmt: skip


def _run(repo_dir: str, *args: str) -> str:
    return _git(subprocess.run, "-C", repo_dir, *IDENTITY, *args)


def _numbers(match: re.Match) -> list[int]:
    numbers = [int(part) for part in match[1].split(".")]
    while numbers and not numbers[-1]:  # 1.1.0 is 1.1
        numbers.pop()
    return numbers


def _releases(repo_dir: str) -> list[tuple[list[int], str, int]]:
    """Every release tag as (version numbers, name, when its commit was made), newest version first."""
    # An annotated tag points at a tag object; the starred field is the commit behind it.
    lines = _run(repo_dir, "for-each-ref", "--format=%(refname:strip=2) %(committerdate:unix)%(*committerdate:unix)",
                 "refs/tags")  # fmt: skip
    found = []
    for line in lines.splitlines():
        name, _, when = line.rpartition(" ")
        if (match := RELEASE.fullmatch(name)) and when:
            found.append((_numbers(match), name, int(when)))
    return sorted(found, reverse=True)


def _timestamp(repo_dir: str, sha: str) -> int:
    return int(_run(repo_dir, "log", "-1", "--format=%ct", sha, "--"))


def full_sha(repo_dir: str, ref: str) -> str:
    return _run(repo_dir, "rev-parse", "--verify", f"{ref}^{{commit}}")


def bisect_command(repo_dir: str, *args: str) -> str:
    """One `git bisect` command, giving what it printed.

    Exit code 2 is not a failure: only commits that had to be skipped are left.
    """
    argv = ["git", *GIT_SETTINGS, "-C", repo_dir, "bisect", *args]
    code, out, err = _call(subprocess.run, argv, timeout=600)
    if code not in (0, 2):
        raise RuntimeError(f"git bisect {args[0]} failed: {err.strip()[-500:]}")
    return out


def commit_date(repo_dir: str, sha: str) -> str:
    made = datetime.fromtimestamp(_timestamp(repo_dir, sha), timezone.utc)
    return made.strftime("%Y-%m-%dT%H:%M:%SZ")


def release_tags(repo_dir: str, head: str) -> list[str]:
    """Releases made no later than `head`, including ones from release branches."""
    until = _timestamp(repo_dir, head)
    return [name for _, name, when in _releases(repo_dir) if when <= until]


def resolve_version(repo_dir: str, version: str) -> str | None:
    """The commit of the release the reporter named, if the repository has it."""
    asked = RELEASE.fullmatch(version)
    if asked:
        for numbers, name, _ in _releases(repo_dir):
            if numbers == _numbers(asked):
                return _run(repo_dir, "rev-parse", f"refs/tags/{name}^{{commit}}")
    return None


def merge_base(repo_dir: str, a: str, b: str) -> str:
    return _run(repo_dir, "merge-base", a, b)


def _succeeds(repo_dir: str, *args: str) -> bool:
    try:
        _run(repo_dir, *args)
    except RuntimeError:
        return False
    return True


def revert_on(repo_dir: str, head: str, culprit: str) -> list[str]:
    """Commits that are `head` with `culprit` undone, best first. Empty if it cannot be undone.

    A clean revert is the only one needed. When later changes conflict with it there are two
    approximations, and only the test can say whether one of them works: the culprit's hunks that
    still fit, and a revert that takes the older text wherever the two clash.
    """
    merge = len(_run(repo_dir, "rev-list", "--parents", "-n", "1", culprit, "--").split()) > 2
    revert = ["revert", "--no-edit", *(["-m", "1"] if merge else [])]
    head = full_sha(repo_dir, head)  # a name like HEAD would move with the first attempt's commit
    with tempfile.TemporaryDirectory() as temp:
        tree, patch = os.path.join(temp, "revert"), os.path.join(temp, "culprit.patch")
        _run(repo_dir, "worktree", "add", "--detach", tree, head)  # the checkout itself is not touched

        def kept(branch: str) -> str:
            sha = _run(tree, "rev-parse", "HEAD")
            _run(repo_dir, "update-ref", f"refs/heads/{branch}", sha)  # so a clone gets it
            return sha

        try:
            if _succeeds(tree, *revert, culprit):
                return [kept("kulp-revert")]
            found = []
            _run(tree, "reset", "--hard", head)
            _run(tree, "diff", "--binary", "--no-ext-diff", "--no-textconv", f"--output={patch}", f"{culprit}^", culprit)
            _succeeds(tree, "apply", "-R", "-C1", "--reject", patch)  # "fails" if any hunk did not fit
            _run(tree, "clean", "-fq", "--", "*.rej")
            _run(tree, "add", "-A")
            if not _succeeds(tree, "diff", "--cached", "--quiet"):  # something was undone
                _run(tree, "commit", "-m", "Undo what still fits")
                found.append(kept("kulp-revert-hunks"))
            _run(tree, "reset", "--hard", head)
            if _succeeds(tree, *revert, "-X", "theirs", culprit):
                found.append(kept("kulp-revert-theirs"))
            return found
        finally:
            _run(repo_dir, "worktree", "remove", "--force", tree)


def subject(repo_dir: str, sha: str) -> str:
    return _run(repo_dir, "log", "-1", "--format=%s", sha, "--")


def diff(repo_dir: str, sha: str) -> str:
    """What the commit changed; for a merge, what it brought in."""
    return _run(repo_dir, "show", "--format=", "--diff-merges=first-parent", "--no-ext-diff", "--no-textconv", sha, "--")
