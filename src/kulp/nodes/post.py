"""Last step: put the approved result on GitHub."""

import logging

from kulp.deps import Deps
from kulp.models import RunState

log = logging.getLogger(__name__)


def post(state: RunState, deps: Deps) -> dict:
    log.info("Posting to GitHub is not built yet, so nothing was posted")
    return {}
