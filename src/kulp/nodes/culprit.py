"""Third step: name the commit that broke it, or say why not. No model is asked."""

import logging
from collections.abc import Callable

from kulp.analysis.bisect import NOT_CHECKED_OUT, NOT_INSTALLED, bisect, make_evaluator
from kulp.analysis.confirm import confirm
from kulp.analysis.good_point import find_good
from kulp.deps import Deps
from kulp.models import Culprit, RunState, Tried
from kulp.services.gitrepo import commits_after, diff, subject

log = logging.getLogger(__name__)


def _search(state: RunState, evaluate: Callable, skips: list[str]) -> tuple[str, str, str]:
    """(a good commit, the culprit, "") or (a good commit if one was found, a suspect if there is one, why not)."""
    log.info("Checking the test on HEAD, with the packages of its date")
    # HEAD again, built as of its own date: this is also what catches a flaky test.
    if (verdict := evaluate(state.head_sha)) != "bad":
        why = skips[-1] if verdict == "skip" else "the test passes"
        return "", "", f"on HEAD, with the packages of its date, {why}"
    log.info("Looking for a release where it passes")
    good = find_good(state.repo_dir, state.head_sha, state.report.worked_in, evaluate)
    if good is None:
        return "", "", "found no release where the test passes"
    log.info("Binary search between that release and HEAD")
    found = bisect(state.repo_dir, good, state.head_sha, evaluate)
    if found.culprit is None:
        return good, "", found.reason
    log.info("Confirming commit %s", found.culprit[:12])
    ok, why, suspect = confirm(state.repo_dir, state.head_sha, found.culprit, evaluate)
    return good, found.culprit if ok or suspect else "", why


def _recorded(evaluate: Callable, tested: dict[str, str]) -> Callable:
    """`evaluate`, with every answer kept, so that a maintainer can check the search.

    A commit that already answered "good" or "bad" is not installed and run a second time.
    """

    def recorded(sha: str, cap_date: str | None = None) -> str:
        if not cap_date and tested.get(sha) in ("good", "bad"):  # a "skip" may pass next time
            return tested[sha]
        verdict = evaluate(sha, cap_date)
        if not cap_date:  # with one, it is HEAD with the suspect undone, which exists only in this checkout
            tested[sha] = verdict
        return verdict

    return recorded


def _history(state: RunState, tested: dict[str, str]) -> list[Tried]:
    try:
        tried = [
            Tried(
                sha=sha,
                subject=subject(state.repo_dir, sha),
                verdict=verdict,
                back=commits_after(state.repo_dir, sha, state.head_sha),
                order=order,
            )
            for order, (sha, verdict) in enumerate(tested.items())
        ]
    except Exception as error:  # it only illustrates the answer, so it must not cost us the answer
        log.warning("The list of commits tested could not be made: %s", error)
        return []
    return sorted(tried, key=lambda one: -one.back)


def _describe(repo_dir: str, sha: str) -> Culprit:
    return Culprit(sha=sha, subject=subject(repo_dir, sha), diff=diff(repo_dir, sha))


def find_culprit(state: RunState, deps: Deps) -> dict:
    first_reason, first_good, unconfirmed = "", "", {}
    # shortcut: no cross-check between candidates, add one if Phase 5 shows wrong culprits from bad tests
    pairs = zip(state.candidates, state.candidate_runs, strict=True)
    for number, (test, head_run) in enumerate(pairs, start=1):
        log.info("Searching for the commit with test %d of %d", number, len(state.candidates))
        skips: list[str] = []
        tested: dict[str, str] = {}
        candidate = state.model_copy(update={"test": test, "head_run": head_run})
        suspect = None
        try:
            good, sha, reason = _search(state, _recorded(make_evaluator(deps, candidate, skips), tested), skips)
            first_good = first_good or good
            if sha and not reason and state.doubted:  # the answer would contradict the reporter
                reason = f"the test also fails on version {state.report.worked_in}, which the reporter says works"
            if sha and not reason:
                return {
                    "status": "culprit_found",
                    "reason": "the test fails at this commit, passes just before it and passes with it undone",
                    "culprit": _describe(state.repo_dir, sha), "good_sha": good, "test": test, "head_run": head_run,
                    "tested": _history(state, tested),
                }  # fmt: skip
            suspect = _describe(state.repo_dir, sha) if sha else None
        except Exception as error:  # the bug is already reproduced; a crash here must not lose that
            reason = f"the search failed: {type(error).__name__}: {error}"
        uninstalled = sum(skip.startswith(NOT_INSTALLED) for skip in skips)
        if uninstalled and NOT_INSTALLED not in reason:
            reason += f" ({uninstalled} of the commits tried could not be installed)"
        unread = [skip for skip in skips if skip.startswith(NOT_CHECKED_OUT)]
        if unread and NOT_CHECKED_OUT not in reason:  # keep the error, or a dead sandbox looks like a long search
            reason += f" ({len(unread)} of the commits tried could not be checked out: {unread[-1].partition(': ')[2]})"
        first_reason = first_reason or reason
        if suspect and not unconfirmed:  # it got furthest, so its reason and test are the ones to show
            unconfirmed = {
                "suspect": suspect, "reason": reason, "test": test, "head_run": head_run,
                "tested": _history(state, tested),
            }  # fmt: skip
    return {"status": "not_sure", "reason": first_reason, "good_sha": first_good, **unconfirmed}
