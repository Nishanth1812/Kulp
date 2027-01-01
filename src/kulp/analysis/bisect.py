"""Is the bug there at a commit? No model is asked: running the test decides."""

import logging
import re
import time
from collections.abc import Callable
from contextlib import suppress
from typing import Literal

from pydantic import BaseModel

from kulp.deps import Deps
from kulp.models import RunResult, RunState
from kulp.services.gitrepo import bisect_command, commit_date, full_sha, merge_base

Verdict = Literal["good", "bad", "skip"]
log = logging.getLogger(__name__)


class BisectResult(BaseModel):
    culprit: str | None  # the first bad commit, or None with a reason
    reason: str = ""
    steps: list[tuple[str, Verdict]] = []  # every commit checked, in order


def classify(runs: list[RunResult], exception_type: str | None) -> Verdict:
    """Good: every run passed. Bad: every run failed the way it does on HEAD. Anything else: skip."""
    if runs and all(run.outcome == "passed" for run in runs):
        return "good"
    if not runs or not all(run.outcome == "failed" for run in runs):
        return "skip"
    if exception_type is None or any(run.exception_type is None for run in runs):
        return "skip"
    if all(run.exception_type == exception_type for run in runs):
        return "bad"
    return "skip"


NOT_INSTALLED = "it could not be installed"
NOT_CHECKED_OUT = "it could not be checked out"
# git also prints the next commit's title, so only a whole line of its own wording counts.
FIRST_BAD = re.compile(r"^[0-9a-f]{40,64} is the first '?bad'? commit$", re.MULTILINE)  # 2.56 added the quotes
ONLY_SKIPPED = re.compile(r"^There are only 'skip'ped commits left", re.MULTILINE)


def _why_skipped(runs: list[RunResult]) -> str:
    outcomes = {run.outcome for run in runs}
    if {"passed", "failed"} <= outcomes:
        return "the test is flaky: it passed in some runs and failed in others"
    last = runs[-1]
    how = " ".join(filter(None, [last.outcome, last.exception_type]))
    return f"the test did not fail the same way ({how})"


def make_evaluator(
    deps: Deps, state: RunState, skips: list[str] | None = None, dated: bool = True
) -> Callable[..., Verdict]:
    """`evaluate(sha)` for the state's test; `cap_date` replaces the commit's own date.

    Every "skip" adds the reason for it to `skips`. Without `dated`, packages are those of today.
    """
    skips = [] if skips is None else skips

    def judge(workspace_id: str, sha: str, cap_date: str | None) -> Verdict:
        day = (cap_date or commit_date(state.repo_dir, sha)) if dated else None
        installed = deps.sandbox.install(workspace_id, day)
        if not installed.ok:
            skips.append(f"{NOT_INSTALLED}: {installed.log_tail[-300:]}")
            return "skip"
        expected = state.head_run.exception_type
        runs = [deps.sandbox.run_test(workspace_id, state.test.path, state.test.code)]
        # Once it is "skip", more runs cannot change it.
        while len(runs) < deps.settings.repeats and classify(runs, expected) != "skip":
            runs.append(deps.sandbox.run_test(workspace_id, state.test.path, state.test.code))
        verdict = classify(runs, expected)
        if verdict == "skip":
            skips.append(_why_skipped(runs))
        return verdict

    def evaluate(sha: str, cap_date: str | None = None) -> Verdict:
        started = time.monotonic()
        try:
            workspace = deps.sandbox.checkout(state.repo_dir, sha)
        except Exception as error:  # such as a file name this machine cannot write
            skips.append(f"{NOT_CHECKED_OUT}: {error}")
            verdict = "skip"
        else:
            try:
                verdict = judge(workspace.id, sha, cap_date)
            finally:  # a search checks dozens of commits: keep none of their checkouts or images
                with suppress(Exception):  # failing to tidy must not replace the answer or the real error
                    deps.sandbox.remove(workspace.id)
        log.info("  commit %s: %s (%.0fs)", sha[:12], verdict, time.monotonic() - started)
        return verdict

    return evaluate


def bisect(repo_dir: str, good: str, bad: str, evaluate: Callable, max_steps: int = 40) -> BisectResult:
    """The first bad commit between `good` and `bad`, found by halving. The checkout is not moved."""
    good, bad = full_sha(repo_dir, good), full_sha(repo_dir, bad)
    steps: list[tuple[str, Verdict]] = []

    def check(sha: str) -> Verdict:
        steps.append((sha, evaluate(sha)))
        return steps[-1][1]

    def unsure(reason: str) -> BisectResult:
        return BisectResult(culprit=None, reason=reason, steps=steps)

    try:
        base = merge_base(repo_dir, good, bad)
    except RuntimeError:
        return unsure("the good release shares no history with this code")
    if base != good:  # the release is on its own branch: search from where that branch left
        if (verdict := check(base)) != "good":
            return unsure(f'where the good release branched off is "{verdict}", not "good"')
        good = base

    try:
        printed = bisect_command(repo_dir, "start", "--no-checkout", bad, good)
        while True:
            if FIRST_BAD.search(printed):
                return BisectResult(culprit=full_sha(repo_dir, "refs/bisect/bad"), steps=steps)
            if ONLY_SKIPPED.search(printed):
                return unsure("the commits around the change were skipped, so it cannot be told which one it is")
            if len(steps) >= max_steps:
                return unsure(f"gave up after {max_steps} checks")
            sha = full_sha(repo_dir, "BISECT_HEAD")
            printed = bisect_command(repo_dir, check(sha), sha)
    finally:
        bisect_command(repo_dir, "reset")
