"""Last step: put the approved result on GitHub, once."""

import logging
import re
from collections.abc import Callable

from kulp.deps import Deps
from kulp.models import COMMENT_LIMIT, Decision, RunResult, RunState
from kulp.services.github_mcp import GitHubError

log = logging.getLogger(__name__)

# What GitHub reads as code already, so it is left as written. Anything less clear-cut is treated as text.
CODE_SPAN = re.compile(r"(?<![\\`])(`[^`\n]+`)(?!`)")
# A mention notifies a real person. After a letter or digit it is an email address instead.
MENTION = re.compile(r"\\*(?<![A-Za-z0-9_])(@[A-Za-z0-9](?:[A-Za-z0-9_-]|/(?=[A-Za-z0-9]))*)")
# An address or an issue number links the issue it names, and "fixes #3" would close it.
LINKS = re.compile(r"(https?://[^\s)>\]`]+|(?<![\w/&])(?:[\w.-]+/[\w.-]+)?(?:#|\b[Gg][Hh]-)\d+\b)")
# Test output can hold these, and GitHub refuses some of them.
UNPRINTABLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]")
EVIDENCE = "Kulp evidence"  # the artifact's name; publishing it again replaces it
VERDICTS = {"good": "✅ passes", "bad": "❌ fails", "skip": "❔ no clear answer"}


def safe_markdown(text: str) -> str:
    """Text from the issue, the repository or the model, made unable to notify anyone or swallow what follows."""
    parts = CODE_SPAN.split(text)
    for position in range(0, len(parts), 2):  # the odd ones are code
        plain = parts[position].replace("`", "'").replace("~~~", "~ ~ ~").replace("<", "&lt;")
        pieces = LINKS.split(plain)  # the odd ones are links, and go in code whole
        parts[position] = "".join(
            f"`{piece}`" if number % 2 else MENTION.sub(r"`\1`", piece) for number, piece in enumerate(pieces)
        )
    return "".join(parts)


def _fit_markdown(text: str, limit: int) -> str:
    """`text`, or as many of its lines as fit and leave no code fence or folded block open."""
    if len(text) <= limit:
        return text
    note = "\n\n(Cut to fit.)"
    lines = text[: limit - len(note)].split("\n")[:-1]  # the last one is cut in the middle
    fence, folds, whole = "", 0, 0
    for number, line in enumerate(lines, start=1):
        marks = re.match(r"\s*(`{3,}|~{3,})", line)
        if fence:
            if marks and marks[1].startswith(fence) and line.strip() == marks[1]:
                fence = ""
        elif marks:
            fence = marks[1]
        else:
            folds += line.count("<details>") - line.count("</details>")
        if not fence and not folds:
            whole = number
    return "\n".join(lines[:whole]).rstrip() + note


def _fenced(code: str, language: str) -> str:
    code = UNPRINTABLE.sub("", code.replace("\r\n", "\n")).rstrip()
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    fence = "`" * max(3, longest + 1)  # longer than any run inside, so nothing inside can close it
    return f"{fence}{language}\n{code}\n{fence}"


def _table(heads: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    return "\n".join(f"| {' | '.join(cells)} |" for cells in [heads, ("---",) * len(heads), *rows])


def _cell(text: str) -> str:
    """Untrusted text on one line of a table."""
    return safe_markdown(" ".join(text.split())).replace("|", "\\|")


def _folded(title: str, content: str) -> str:
    return f"<details>\n<summary>{title}</summary>\n\n{content}\n\n</details>"


def _run_row(label: str, run: RunResult) -> tuple[str, str]:
    if run.outcome == "passed":
        return label, "✅ passes"
    if run.outcome == "failed":
        how = f" with `{run.exception_type}`" if run.exception_type else ""
        return label, f"❌ fails{how}"
    return label, f"❔ {run.outcome} ({_cell(run.message[:80])})" if run.message else f"❔ {run.outcome}"


def _checks(state: RunState) -> str:
    """What running the code showed. Nothing here is a model's opinion."""
    rows = []
    if state.head_run:
        rows.append(_run_row(f"New test on `{state.head_sha[:12]}`", state.head_run))
    if state.culprit:  # it is only named once this holds
        rows.append((f"New test with {state.culprit.sha[:12]} undone", "✅ passes"))
    if state.fix and state.test_after:
        rows.append(_run_row("New test with the fix", state.test_after))
        if state.suite_note:
            note = _cell(state.suite_note)
            rows.append(("The project's own tests", f"✅ {note[0].upper()}{note[1:]}"))
    return _table(("Check", "Result"), rows) if rows else ""


def _authorship(state: RunState) -> str:
    """Where this comes from, and which of it a model wrote."""
    checked = "Kulp checked this by running the code, and a maintainer approved it."
    parts = ["The explanation"] if state.model_explained else []
    if state.fix and state.fix.source == "model":
        parts.append("the fix" if parts else "The fix")
    if not parts:
        return checked
    name = f" (`{state.model}`)" if state.model else ""
    were = "were" if len(parts) > 1 else "was"
    return f"{checked} {' and '.join(parts)} {were} written by a model{name}, so read with care."


def render_evidence(state: RunState) -> str:
    """What was run and what came out, for whoever has to trust the pull request."""
    issue = f"[issue #{state.report.issue_number}]({state.issue_url})"
    parts = [
        f"## Evidence for the fix to {issue}",
        _authorship(state),
        _checks(state),
    ]
    if state.tested:
        rows = []
        for tried in state.tested:
            first = ", and is where it starts" if state.culprit and tried.sha == state.culprit.sha else ""
            rows.append((tried.sha, _cell(tried.subject), VERDICTS[tried.verdict] + first))
        parts += [
            "### Commits tested",
            f"Kulp tested {len(rows)} of the {state.tested[0].back + 1} commits in this stretch, oldest first.",
            _table(("Commit", "Subject", "New test"), rows),
        ]
    runs = [(f"Before the fix, on {state.head_sha[:12]}", state.head_run), ("With the fix", state.test_after)]
    shown = [_folded(title, _fenced(run.log_tail, "text")) for title, run in runs if run and run.log_tail]
    parts += ["### Test output", *shown] if shown else []
    parts += ["### This run", f"- Kulp run: `{state.run_id}`\n- Code tested: {state.head_sha}"]
    return _fit_markdown("\n\n".join(filter(None, parts)), COMMENT_LIMIT)


def render_comment(state: RunState) -> str:
    """The draft the maintainer reads and edits. What they approve is posted as it stands."""
    if state.culprit:
        found = f"Commit {state.culprit.sha[:12]} ({safe_markdown(state.culprit.subject)}) broke this."
    else:
        found = f"Could not say which commit broke this: {safe_markdown(state.reason)}"
    parts = ["### Cause", found, safe_markdown(state.explanation), _checks(state)]
    if state.test:
        parts.append(_folded("The test that shows the bug", _fenced(state.test.code, "python")))
    if state.fix:
        undone = state.fix.source == "revert"
        lead = f"Undoing commit {state.culprit.sha[:12]}" if undone else "This change"
        change = ["### Proposed fix", f"{lead} makes the test pass:", _fenced(state.fix.diff, "diff")]
        if len("\n\n".join(parts + change)) > COMMENT_LIMIT - 1000:  # room for the last line
            change = ["### Proposed fix", f"{lead} makes the test pass. It is too long to show here."]
        parts += change
    parts.append(_authorship(state))
    return _fit_markdown("\n\n".join(filter(None, parts)), COMMENT_LIMIT)


def _pull_request(state: RunState, deps: Deps, github) -> list[str]:
    """Open a pull request with the fix and the test, if that is still safe. What to add to the comment."""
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
    # Again, now that the branch is fixed: the default branch may have moved since it was compared.
    changed = deps.changed_files(repo, state.head_sha, base)
    if changed is None or files.keys() & set(changed):
        return [f"No pull request was opened: the default branch moved while `{branch}` was being made."]
    github.push_files(repo, branch, files, title)
    try:
        # A fixed text: the approved comment is on the issue, and repeating it here could close other issues.
        body = f"For #{number}. What was found is in a comment there; the results are attached here."
        url = github.open_pr(repo, title, body, branch, base)
    except GitHubError as error:
        if "already exists" not in str(error):  # an earlier try got this far and no further
            raise
        url = deps.pull_request_url(repo, branch)
    if not (opened := re.search(r"/pull/(\d+)", url)):
        raise GitHubError(f"GitHub gave an address that is not a pull request's: {url}")
    _attach_evidence(state, deps, github, int(opened[1]))
    return [f"Pull request: {url}"]


def _attach_evidence(state: RunState, deps: Deps, github, number: int) -> None:
    text = render_evidence(state)
    try:
        deps.attach(state.report.repo, number, EVIDENCE, text)
    except RuntimeError as error:  # a preview feature, which this token or repository may not have
        log.warning("The evidence goes in a comment, because it could not be attached: %s", error)
        _comment_once(state, github, number, lambda: text)


def _comment_once(state: RunState, github, number: int, write: Callable[[], str], approved: str = "") -> str:
    """The address of this run's comment on `number`. `write` is asked for the text only if it is not there yet.

    The marker is invisible on GitHub and is how a retry knows it already posted. It ends in a key that is
    nowhere public until Kulp writes it, so nobody else can make a run look posted.
    """
    key = f":{state.post_key}" if state.post_key else ""  # runs saved before there was a key have none
    marker = f"<!-- kulp-run:{state.run_id}{key} -->"
    for comment in github.comments(state.report.repo, number):
        body = (comment.get("body") or "").replace("\r\n", "\n")
        if marker in body:
            if approved.strip() not in body:
                raise GitHubError(
                    f"an earlier approval already posted a different comment: {comment['html_url']}. "
                    "Delete it on GitHub, then approve again"
                )
            return comment["html_url"]
    return github.comment(state.report.repo, number, f"{write()}\n\n{marker}")


def post(state: RunState, deps: Deps) -> dict:
    if not state.decision or state.decision.action != "approve":
        return {"status": "rejected"}
    with deps.store.only_one(state.run_id), deps.github() as github:  # two resumes must not both post
        # The store's decision, not the one this resume began with: it may have changed while waiting.
        row = deps.store.get(state.run_id)
        if row and row["status"] == "posted":
            return {"status": "posted", "posted_url": row["url"]}
        if not row or row["status"] != "approved" or not row.get("decision"):
            raise GitHubError("the run is no longer approved, so nothing was posted")
        decision = Decision(**row["decision"])
        state = state.model_copy(update={"decision": decision})

        def write() -> str:
            wanted = decision.open_pr and state.fix
            return "\n\n".join([decision.comment, *(_pull_request(state, deps, github) if wanted else [])])

        url = _comment_once(state, github, state.report.issue_number, write, approved=decision.comment)
    if not deps.store.mark(state.run_id, "posted", url):
        raise GitHubError("the comment is on GitHub, but the run is no longer approved, so it was not marked posted")
    log.info("Posted: %s", url)
    return {"status": "posted", "posted_url": url}
