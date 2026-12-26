"""Is the bug there at a commit? No model is asked: running the test decides."""

from collections.abc import Callable
from typing import Literal

from kulp.deps import Deps
from kulp.models import RunResult, RunState
from kulp.services.gitrepo import commit_date

Verdict = Literal["good", "bad", "skip"]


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
