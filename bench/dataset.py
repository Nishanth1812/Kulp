"""The benchmark's cases. One is kept only if the fix's test passes just before a commit and fails at it."""

import re
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from kulp.analysis.bisect import bisect
from kulp.analysis.confirm import confirm
from kulp.analysis.good_point import find_good
from kulp.models import ReproTest
from kulp.services.gitrepo import subject

# How a commit's title names its pull request, for a squash and for a merge.
PR_IN_SUBJECT = re.compile(r"\(#(\d+)\)\s*$|^Merge pull request #(\d+)")


class Entry(BaseModel):
    id: str
    issue_url: str
    head_sha: str  # the fix's parent
    culprit_sha: str
    fix_sha: str
    fix_pr: int | None = None
    culprit_pr: int | None = None
    test: ReproTest  # the fix's test, never shown to any system
    as_of: str  # when the fix's pull request was opened: nothing written later may be read
    verified_by_hand: bool = False
    confirmed: bool = True  # False: undoing the culprit did not show it, so only the hand check holds it


def leaks_answer(issue_text: str, entry: Entry) -> bool:
    """True if the issue names the breaking commit or the fix, by hash or pull request number."""
    text = issue_text.lower()
    shas = (entry.culprit_sha, entry.fix_sha)
    if any(sha.startswith(word) for word in re.findall(r"\b[0-9a-f]{7,40}\b", text) for sha in shas):
        return True
    repo = re.escape("/".join(entry.issue_url.split("/")[3:5]).lower())
    return any(
        re.search(rf"(?:(?<![\w/])(?:#|gh-)|{repo}(?:#|/pull/)){number}\b", text)
        for number in (entry.fix_pr, entry.culprit_pr)
        if number
    )


def build_entry(candidate: dict, evaluate_factory: Callable) -> Entry | str:
    """The confirmed entry for a merged fix, or why it cannot be one.

    `evaluate_factory(candidate)` gives `evaluate(sha)` for the fix's test. An outage raises, so that
    it is never recorded as a rejection.
    """
    repo_dir, head, fix = candidate["repo_dir"], candidate["head_sha"], candidate["fix_sha"]
    evaluate = evaluate_factory(candidate)
    if (verdict := evaluate(head)) != "bad":
        why = "passes before the fix" if verdict == "good" else "cannot be judged before the fix"
        return f"the fix's test {why}"
    if (verdict := evaluate(fix)) != "good":
        return f'the fix\'s test does not pass with the fix (it is "{verdict}")'
    good = find_good(repo_dir, head, None, evaluate)
    if good is None:
        return "no earlier release where the fix's test passes"
    found = bisect(repo_dir, good, head, evaluate)
    if found.culprit is None:
        return f"the search found no commit: {found.reason}"
    ok, why, suspect = confirm(repo_dir, head, found.culprit, evaluate)
    if not (ok or suspect):
        return f"the culprit is not confirmed ({found.culprit[:12]}): {why}"

    named = PR_IN_SUBJECT.search(subject(repo_dir, found.culprit))
    kept = {name: candidate[name] for name in ("id", "issue_url", "head_sha", "fix_sha", "fix_pr", "test", "as_of")}
    number = int(named[1] or named[2]) if named else None
    entry = Entry(**kept, culprit_sha=found.culprit, culprit_pr=number, confirmed=ok)
    if leaks_answer(candidate["issue_text"], entry):
        return "the issue already names the culprit or the fix"
    return entry


def load(path: Path, unverified: bool = False) -> list[Entry]:
    """The entries a person has checked. With `unverified`, all of them: for a trial, not for results."""
    entries = [Entry.model_validate_json(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    ids = [entry.id for entry in entries]
    if repeated := sorted({one for one in ids if ids.count(one) > 1}):
        raise ValueError(f"{path.name} holds these cases twice: {', '.join(repeated)}")
    return [entry for entry in entries if unverified or entry.verified_by_hand]
