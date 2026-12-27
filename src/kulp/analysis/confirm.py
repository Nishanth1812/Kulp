"""Check a suspect commit from three sides before naming it."""

from collections.abc import Callable

from kulp.services.gitrepo import commit_date, full_sha, revert_on


def confirm(repo_dir: str, head: str, culprit: str, evaluate: Callable) -> tuple[bool, str, bool]:
    """(True, "", False) only if the test fails at `culprit`, passes just before it, and passes on
    `head` with `culprit` undone. Otherwise (False, which of these did not hold, still a suspect):
    it is one if only the undoing could not be shown.
    """
    if (verdict := evaluate(culprit)) != "bad":
        return False, f'the test does not fail at the suspect (it is "{verdict}")', False
    if (verdict := evaluate(full_sha(repo_dir, f"{culprit}^"))) != "good":
        return False, f'the test does not pass just before the suspect (it is "{verdict}")', False
    undone = revert_on(repo_dir, head, culprit)
    if undone is None:
        return False, "the suspect could not be undone: the revert conflicts with later changes", True
    if undone == full_sha(repo_dir, head):
        return False, "the suspect is already undone on HEAD, so it is not what breaks it now", False
    # The revert commit was made today; its packages must be those of HEAD.
    if (verdict := evaluate(undone, cap_date=commit_date(repo_dir, head))) != "good":
        return False, f'the test does not pass with the suspect undone (it is "{verdict}")', True
    return True, "", False
