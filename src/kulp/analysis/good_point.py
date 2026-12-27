"""Find a release where the test passes, to search forward from."""

from collections.abc import Callable

from kulp.services.gitrepo import commit_date, full_sha, release_tags, resolve_version


def _spread(tags: list[str]) -> list[str]:
    """The 1st, 2nd, 4th, 8th... release and the oldest, so a few checks reach a long way back."""
    picks = [tags[(1 << step) - 1] for step in range(len(tags).bit_length())]
    return picks if not tags or picks[-1] == tags[-1] else [*picks, tags[-1]]


def reported_release(repo_dir: str, head: str, worked_in: str | None) -> str | None:
    """The commit of the release the reporter says worked, if it is one made before `head`."""
    sha = resolve_version(repo_dir, worked_in) if worked_in else None
    # A release made after HEAD might pass only because it already holds the fix.
    if sha and sha != head and commit_date(repo_dir, sha) <= commit_date(repo_dir, head):
        return sha
    return None


def find_good(
    repo_dir: str, head: str, worked_in: str | None, evaluate: Callable, max_tags: int = 10
) -> str | None:
    """A release commit that evaluates "good": the reported one, else one reached back from `head`."""
    tried = {head}
    if reported := reported_release(repo_dir, head, worked_in):
        tried.add(reported)
        if evaluate(reported) == "good":
            return reported

    left = max_tags
    for tag in _spread(release_tags(repo_dir, head)):
        sha = full_sha(repo_dir, f"refs/tags/{tag}")  # this tag, not another with the same number
        if sha in tried:
            continue
        if not left:
            break
        tried.add(sha)
        left -= 1
        if evaluate(sha) == "good":
            return sha
    return None
