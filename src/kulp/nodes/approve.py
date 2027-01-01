"""Fifth and sixth steps: put the result where a maintainer can see it, then wait for their answer."""

import logging
import secrets

from langgraph.types import interrupt

from kulp.deps import Deps
from kulp.models import Decision, RunState
from kulp.nodes.post import render_comment, render_evidence

log = logging.getLogger(__name__)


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
            "model": state.model,
            "tested": [plain(tried) for tried in state.tested],
            "comment": render_comment(state),
            "evidence": render_evidence(state),
        },
    )
    log.info("Run %s is waiting for approval", state.run_id)
    return {"status": "awaiting_approval", "post_key": secrets.token_hex(16)}


def decided(decision: dict) -> dict:
    """The state a decision from the store leads to."""
    chosen = Decision.model_validate(decision)
    return {"decision": chosen, "status": "approved" if chosen.action == "approve" else "rejected"}


def approve(state: RunState) -> dict:
    # Resuming runs this step again from the top, so nothing may come before the interrupt.
    return decided(interrupt({"run_id": state.run_id}))
