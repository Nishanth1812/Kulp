"""Find a release where the test passes, to search forward from."""

from collections.abc import Callable

from kulp.services.gitrepo import commit_date, release_tags, resolve_version


def find_good(
    repo_dir: str, head: str, worked_in: str | None, evaluate: Callable, max_tags: int = 10
) -> str | None:
    """A release commit that evaluates "good": the reported one, else the newest before `head`."""
    tried = {head}
    reported = resolve_version(repo_dir, worked_in) if worked_in else None
    # A release made after HEAD might pass only because it already holds the fix.
    if reported and reported not in tried and commit_date(repo_dir, reported) <= commit_date(repo_dir, head):
        tried.add(reported)
        if evaluate(reported) == "good":
            return reported

    left = max_tags  # shortcut: only the newest releases; skip some if evals show bugs older than these
    for tag in release_tags(repo_dir, head):
        sha = resolve_version(repo_dir, tag)
        if sha in tried:
            continue
        if not left:
            break
        tried.add(sha)
        left -= 1
        if evaluate(sha) == "good":
            return sha
    return None
