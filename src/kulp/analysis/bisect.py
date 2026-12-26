"""Is the bug there at a commit? No model is asked: running the test decides."""

from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel

from kulp.deps import Deps
from kulp.models import RunResult, RunState
from kulp.services.gitrepo import bisect_command, commit_date, full_sha, merge_base

Verdict = Literal["good", "bad", "skip"]


class BisectResult(BaseModel):
    culprit: str | None  # the first bad commit, or None with a reason
    reason: str = ""
    steps: list[tuple[str, Verdict]] = []  # every commit checked, in order


def classify(runs: list[RunResult], exception_type: str | None) -> Verdict:
    """Good: every run passed. Bad: every run failed the way it does on HEAD. Anything else: skip."""
    if runs and all(run.outcome == "passed" for run in runs):
        return "good"
    # shortcut: type only, compare normalised messages if Phase 2 evals show false "bad"
    if runs and all(run.outcome == "failed" and run.exception_type == exception_type for run in runs):
        return "bad"
    return "skip"


def make_evaluator(deps: Deps, state: RunState) -> Callable[..., Verdict]:
    """`evaluate(sha)` for the state's test; `cap_date` replaces the commit's own date."""

    def evaluate(sha: str, cap_date: str | None = None) -> Verdict:
        # shortcut: every checkout and image is kept; remove them here when disk use matters
        workspace = deps.sandbox.checkout(state.repo_dir, sha)
        if not deps.sandbox.install(workspace.id, cap_date or commit_date(state.repo_dir, sha)).ok:
            return "skip"
        expected = state.head_run.exception_type
        runs = [deps.sandbox.run_test(workspace.id, state.test.path, state.test.code)]
        # Once it is "skip", more runs cannot change it.
        while len(runs) < deps.settings.repeats and classify(runs, expected) != "skip":
            runs.append(deps.sandbox.run_test(workspace.id, state.test.path, state.test.code))
        return classify(runs, expected)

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
            if "is the first bad commit" in printed:
                return BisectResult(culprit=full_sha(repo_dir, "refs/bisect/bad"), steps=steps)
            if "only 'skip'ped commits left" in printed:
                return unsure("the commits around the change were skipped, so it cannot be told which one it is")
            if len(steps) >= max_steps:
                return unsure(f"gave up after {max_steps} checks")
            sha = full_sha(repo_dir, "BISECT_HEAD")
            printed = bisect_command(repo_dir, check(sha), sha)
    finally:
        bisect_command(repo_dir, "reset")
