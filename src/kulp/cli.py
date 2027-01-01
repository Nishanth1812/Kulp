"""The `kulp` command."""

import argparse
import logging
import os
import re
import sys
from contextlib import nullcontext
from functools import partial
from threading import Thread

from kulp.config import Settings
from kulp.deps import Deps
from kulp.graph import open_checkpointer, resume, run
from kulp.models import RunState
from kulp.sandbox.client import Sandbox, server_process
from kulp.services import github_mcp
from kulp.services.github import (
    attach,
    changed_files,
    default_branch,
    fetch_issue,
    parse_issue_url,
    pull_request_url,
    render_markdown,
)
from kulp.services.llm import make_llm
from kulp.services.store import Store
from kulp.web.app import create_app

CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # all but newline and tab


def _tidy_environment() -> None:
    """A value pasted into a host's settings often keeps a new line, which a database address does not survive."""
    for name, value in list(os.environ.items()):
        ours = name.startswith(("KULP_", "LANGFUSE_")) or name.endswith("_API_KEY")
        if (ours or name in ("DATABASE_URL", "DATABASE_URL_UNPOOLED", "GITHUB_TOKEN")) and value != value.strip():
            os.environ[name] = value.strip()


def _show(text: str, file=None) -> None:
    # Text from the issue and the model ends up here; it must not be able to drive the terminal.
    print(CONTROL.sub("", text), file=file)


def _show_progress() -> None:
    log = logging.getLogger("kulp")
    log.handlers = [logging.StreamHandler()]  # stderr, so that stdout holds only the answer
    log.setLevel(logging.INFO)


def _summarize(text: str) -> None:
    """Add to the page GitHub Actions shows for a job. Anyone can read it on a public repository."""
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(f"{text}\n")


def _announce(state: RunState) -> None:
    """Say that a run is waiting, and where to approve it."""
    public = os.environ.get("KULP_WEB_URL")
    link = f"{(public or 'http://127.0.0.1:5000').rstrip('/')}/runs/{state.run_id}"
    where = "Review it at" if public else "Start the page with `kulp serve`, then open"
    _show(f"\nWaiting for your approval: run {state.run_id}")
    _show(f"{where} {link}")
    unlinked = f"Run `{state.run_id}` is waiting. Set KULP_WEB_URL to get a link to it here."
    _summarize(f"[Review this run]({link})" if public else unlinked)


def _report(state: RunState) -> int:
    # In a job, the log may be public, and nothing Kulp found is published before someone approves it.
    if state.status == "awaiting_approval" and os.environ.get("GITHUB_STEP_SUMMARY"):
        _announce(state)
        return 0 if state.culprit else 2
    if state.status in ("culprit_found", "not_sure", "awaiting_approval"):
        found = state.culprit
        answer = f"Culprit: {found.sha[:12]} {found.subject}" if found else f"Not sure: {state.reason}"
        if maybe := state.suspect:
            answer += f"\nSuspect, not confirmed: {maybe.sha[:12]} {maybe.subject}"
        shown = f"\nTest ({state.test.path}):\n\n{state.test.code}" if state.test else ""
        _show(f"{answer}\nCommit: {state.head_sha}{shown}")
        if state.explanation:
            _show(f"\nWhy: {state.explanation}")
        if state.fix:
            source = "the commit undone" if state.fix.source == "revert" else "written by the model"
            _show(f"\nFix ({source}; {state.suite_note}):\n\n{state.fix.diff}")
        elif state.suite_note:
            _show(f"\n{state.suite_note}")
        if state.status == "awaiting_approval":
            _announce(state)
        return 0 if found else 2
    if state.status == "not_reproduced":
        _show(f"Could not reproduce: {state.reason}")
        _summarize("Kulp could not reproduce this, so there is nothing to review. The log says why.")
        return 2
    _show(f"Error: {state.reason}", file=sys.stderr)
    return 1


def _readable(error: Exception) -> str:
    message = f"{type(error).__name__}: {error}"
    secrets = ("DATABASE_URL", "DATABASE_URL_UNPOOLED", "GITHUB_TOKEN", "LANGFUSE_SECRET_KEY")
    for name, value in list(os.environ.items()):  # errors like to quote a password or key back
        if len(value) >= 8 and (name in secrets or name.endswith("_API_KEY")):
            message = message.replace(value, name)
    return message


def _fail(error: Exception) -> int:
    _show(f"Error: {_readable(error)}", file=sys.stderr)
    return 1


def _required(name: str) -> str:
    if value := os.environ.get(name):
        return value
    raise ValueError(f"{name} is not set")


def _db_setup() -> int:
    # Hosts with a connection pooler give a second, direct address and ask for schema changes to go over it.
    url = os.environ.get("DATABASE_URL_UNPOOLED") or _required("DATABASE_URL")
    Store(url).create_schema()  # first, because a bad address fails quickly and clearly here
    with open_checkpointer(url) as saver:
        saver.setup()
    _show("The database is ready.")
    return 0


def _carry_on(url: str, run_id: str) -> RunState:
    token = os.environ.get("GITHUB_TOKEN", "")
    deps = Deps(
        None, None, None, None,  # no model and no checkout: all that is left is posting
        store=Store(url),
        github=lambda: github_mcp.GitHub(github_mcp.server_process(token)),  # in Docker, started only to post
        default_branch=partial(default_branch, token=token),
        changed_files=partial(changed_files, token=token),
        pull_request_url=partial(pull_request_url, token=token),
        attach=partial(attach, token=token),
    )  # fmt: skip
    with open_checkpointer(url) as saver:
        return resume(run_id, deps, saver)


def _carry_on_or_reopen(url: str, run_id: str) -> RunState:
    try:
        return _carry_on(url, run_id)
    except Exception as error:
        store = Store(url)
        if (row := store.get(run_id)) and row["status"] == "approved":
            store.reopen(run_id, _readable(error))  # so that Approve can be clicked again, knowing why
        raise


def _resume(run_id: str) -> int:
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):  # in a workflow it arrives from outside
        raise ValueError("that is not a run id")
    url = _required("DATABASE_URL")
    _show_progress()
    state = _carry_on_or_reopen(url, run_id)
    _show(f"Run {run_id}: {state.status} {state.posted_url}".rstrip())
    return 0


def _resume_behind_the_page(url: str, run_id: str) -> None:
    try:
        _carry_on_or_reopen(url, run_id)
    except Exception as error:
        _fail(error)


def _serve() -> int:
    url = _required("DATABASE_URL")
    password, key = _required("KULP_WEB_PASSWORD"), _required("KULP_SECRET_KEY")
    token = _required("GITHUB_TOKEN")  # better to refuse now than after the maintainer has clicked Approve

    def resume_later(run_id: str) -> None:
        Thread(target=_resume_behind_the_page, args=(url, run_id)).start()  # not a daemon: a post may finish

    app = create_app(Store(url), resume_later, password, key, partial(render_markdown, token=token))
    app.config["SESSION_COOKIE_SECURE"] = False  # it listens on this machine only, over plain http
    _show_progress()
    app.run(host="127.0.0.1", port=5000, debug=False)  # debug would let the browser run code here
    return 0


def main(argv: list[str] | None = None) -> int:
    """Exit code: 0 culprit found, 2 not reproduced or not sure, 1 error."""
    _tidy_environment()
    for stream in (sys.stdout, sys.stderr):  # a redirected Windows console cannot print every character
        stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="kulp", description="Find the commit behind a GitHub issue.")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("run", help="reproduce one issue and find what broke it")
    command.add_argument("issue_url")
    command.add_argument("--ref", help="commit to treat as HEAD")
    commands.add_parser("db-setup", help="create the tables in the database at DATABASE_URL")
    command = commands.add_parser("resume", help="carry on a run that has been approved or rejected")
    command.add_argument("run_id")
    commands.add_parser("serve", help="run the review page on this machine")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:  # argparse exits with 2, which here means "no answer"
        return 1 if stop.code else 0

    try:
        if args.command == "db-setup":
            return _db_setup()
        if args.command == "resume":
            return _resume(args.run_id)
        if args.command == "serve":
            return _serve()
        parse_issue_url(args.issue_url)  # a bad address should fail before anything starts
        settings = Settings.from_env()
        _show_progress()
        url = settings.database_url
        saved = open_checkpointer(url) if url else nullcontext()
        with Sandbox(server_process(settings.workdir)) as sandbox, saved as saver:
            store = Store(url) if url else None
            deps = Deps(make_llm(settings), sandbox, settings, fetch_issue, store=store)
            state = run(args.issue_url, deps, ref=args.ref, checkpointer=saver)
    except Exception as error:  # last line of defence: one readable line, not a traceback
        return _fail(error)
    return _report(state)
