"""Find a release where the test passes, to search forward from."""

from collections.abc import Callable

from kulp.services.gitrepo import commit_date, full_sha, release_tags, resolve_version


def _spread(tags: list[str], max_tags: int) -> list[str]:
    """The 1st, 2nd, 4th, 8th... release and the oldest, within the tag budget."""
    if not tags:
        return []
    picks = [tags[(1 << step) - 1] for step in range(len(tags).bit_length())]
    if picks[-1] != tags[-1]:
        picks = [*picks, tags[-1]]
    if len(picks) <= max_tags:
        return picks
    oldest = tags[-1]
    without_oldest = [name for name in picks if name != oldest]
    return [*without_oldest[: max(0, max_tags - 1)], oldest]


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

    tags = release_tags(repo_dir, head)
    left = max_tags
    for tag in _spread(tags, max_tags):
        sha = full_sha(repo_dir, f"refs/tags/{tag}")  # this tag, not another with the same number
        if sha in tried:
            continue
        if not left:
            break
        tried.add(sha)
        left -= 1
        if evaluate(sha) == "good":
            return sha

    for tag in tags:
        if not left:
            break
        sha = full_sha(repo_dir, f"refs/tags/{tag}")
        if sha in tried:
            continue
        tried.add(sha)
        left -= 1
        if evaluate(sha) == "good":
            return sha
    return None
