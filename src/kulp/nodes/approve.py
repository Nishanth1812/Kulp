"""Fifth and sixth steps: put the result where a maintainer can see it, then wait for their answer."""

import logging

from langgraph.types import interrupt

from kulp.deps import Deps
from kulp.models import Decision, RunState

log = logging.getLogger(__name__)


def _draft_comment(state: RunState) -> str:
    """What would be posted, for the maintainer to edit."""
    if state.culprit:
        found = f"Commit {state.culprit.sha[:12]} ({state.culprit.subject}) broke this."
    else:
        found = f"Could not say which commit broke this: {state.reason}"
    fix = "A fix that passes a new test for this is ready for review." if state.fix else ""
    return "\n\n".join(filter(None, [found, state.explanation, fix]))


def publish_review(state: RunState, deps: Deps) -> dict:
    """Everything the review page shows. It has no workspace and no repository, only this."""

    def plain(model):
        return model and model.model_dump()

    deps.store.publish(
        state.run_id,
        {
            "repo": state.report.repo,
            "issue_number": state.report.issue_number,
            "title": state.report.title,
            "head_sha": state.head_sha,
            "reason": state.reason,
            "test": plain(state.test),
            "head_run": plain(state.head_run),
            "test_after": plain(state.test_after),
            "culprit": plain(state.culprit),
            "suspect": plain(state.suspect),
            "explanation": state.explanation,
            "fix_diff": state.fix and state.fix.diff,
            "fix_source": state.fix and state.fix.source,
            "suite_note": state.suite_note,
            "comment": _draft_comment(state),
        },
    )
    log.info("Run %s is waiting for approval", state.run_id)
    return {"status": "awaiting_approval"}


def decided(decision: dict) -> dict:
    """The state a decision from the store leads to."""
    chosen = Decision.model_validate(decision)
    return {"decision": chosen, "status": "approved" if chosen.action == "approve" else "rejected"}


def approve(state: RunState) -> dict:
    # Resuming runs this step again from the top, so nothing may come before the interrupt.
    return decided(interrupt({"run_id": state.run_id}))
