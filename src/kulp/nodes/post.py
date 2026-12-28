"""Last step: put the approved result on GitHub, once."""

import logging
import re

from kulp.deps import Deps
from kulp.models import COMMENT_LIMIT, RunState
from kulp.services.github_mcp import GitHubError

log = logging.getLogger(__name__)

# What GitHub reads as code already, so it is left as written. Anything less clear-cut is treated as text.
CODE_SPAN = re.compile(r"(?<![\\`])(`[^`\n]+`)(?!`)")
# A mention notifies a real person. After a letter or digit it is an email address instead.
MENTION = re.compile(r"\\*(?<![A-Za-z0-9_])(@[A-Za-z0-9](?:[A-Za-z0-9_-]|/(?=[A-Za-z0-9]))*)")


def safe_markdown(text: str) -> str:
    """Text from the issue, the repository or the model, made unable to notify anyone or swallow what follows."""
    parts = CODE_SPAN.split(text)
    for position in range(0, len(parts), 2):  # the odd ones are code
        plain = parts[position].replace("`", "'").replace("~~~", "~ ~ ~").replace("<", "&lt;")
        parts[position] = MENTION.sub(r"`\1`", plain)
    return "".join(parts)


def _fenced(code: str, language: str) -> str:
    code = code.replace("\r\n", "\n").rstrip()
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    fence = "`" * max(3, longest + 1)  # longer than any run inside, so nothing inside can close it
    return f"{fence}{language}\n{code}\n{fence}"


def render_comment(state: RunState) -> str:
    """The draft the maintainer reads and edits. What they approve is posted as it stands."""
    if state.culprit:
        found = f"Commit {state.culprit.sha[:12]} ({safe_markdown(state.culprit.subject)}) broke this."
    else:
        found = f"Could not say which commit broke this: {safe_markdown(state.reason)}"
    parts = [found, safe_markdown(state.explanation)]
    if state.test:
        parts += [f"A test for this, run on `{state.head_sha[:12]}`:", _fenced(state.test.code, "python")]
    if state.fix:
        undone = state.fix.source == "revert"
        lead = f"Undoing commit {state.culprit.sha[:12]}" if undone else "This change"
        note = safe_markdown(state.suite_note)
        change = [f"{lead} makes the test pass:", _fenced(state.fix.diff, "diff"), note]
        if len("\n\n".join(parts + change)) > COMMENT_LIMIT:
            change = [f"{lead} makes the test pass. It is too long to show here.", note]
        parts += change
    return "\n\n".join(filter(None, parts))[:COMMENT_LIMIT]


def _pull_request(state: RunState, deps: Deps, github) -> list[str]:
    """Open a draft with the fix and the test, if that is still safe. What to add to the comment."""
    repo, number = state.report.repo, state.report.issue_number
    files = {**state.fix.files, state.test.path: state.test.code}
    base = deps.default_branch(repo)
    changed = deps.changed_files(repo, state.head_sha, base)
    if changed is None or files.keys() & set(changed):  # pushing whole files would undo someone's work
        note = f"No pull request was opened: the files it would change may have moved on since `{state.head_sha[:12]}`."
        diff = _fenced(state.fix.diff, "diff")
        repeated = diff in state.decision.comment or len(state.decision.comment) + len(diff) > COMMENT_LIMIT
        return [note] if repeated else [note, diff]
    branch, title = f"kulp/issue-{number}-{state.run_id[:8]}", f"Proposed fix for #{number}"
    github.create_branch(repo, branch)
    github.push_files(repo, branch, files, title)
    try:
        url = github.open_draft_pr(repo, title, f"For #{number}.\n\n{state.decision.comment}", branch, base)
    except GitHubError as error:
        if "already exists" not in str(error):  # an earlier try got this far and no further
            raise
        return [f"A draft pull request is already open from branch `{branch}`."]
    return [f"Draft pull request: {url}"]


def _comment_once(state: RunState, deps: Deps, github) -> str:
    """The address of this run's comment, posting it only if it is not there."""
    repo, number = state.report.repo, state.report.issue_number
    marker = f"<!-- kulp-run:{state.run_id} -->"  # invisible on GitHub; how a retry knows it already posted
    for comment in github.comments(repo, number):
        if marker in comment.get("body", ""):
            return comment["html_url"]
    parts = [state.decision.comment]
    if state.decision.open_pr and state.fix:
        parts += _pull_request(state, deps, github)
    return github.comment(repo, number, "\n\n".join([*parts, marker]))


def post(state: RunState, deps: Deps) -> dict:
    if not state.decision or state.decision.action != "approve":
        return {"status": "rejected"}
    with deps.store.only_one(state.run_id), deps.github() as github:  # two resumes must not both post
        url = _comment_once(state, deps, github)
    deps.store.mark(state.run_id, "posted", url)
    log.info("Posted: %s", url)
    return {"status": "posted", "posted_url": url}
